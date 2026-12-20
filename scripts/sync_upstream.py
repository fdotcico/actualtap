"""Prepare a reviewed fork merge using only Git and the Python standard library."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


PUBLISH = '.github/workflows/publish.yaml'
MANIFEST = 'package.json'
LOCK = 'package-lock.json'
MISSING = object()


def git(*args):
    return subprocess.check_output(['git', *args], text=True, encoding='utf-8')


def summary(message):
    print(message, flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as file:
            print(message + '\n', file=file)


def combine(base, ours, theirs, label):
    """Merge independent keys; refuse different changes to the same entry."""
    result = {}
    for key in dict.fromkeys([*theirs, *ours, *base]):
        old, local, incoming = (obj.get(key, MISSING) for obj in (base, ours, theirs))
        if local == old:
            value = incoming
        elif incoming == old or incoming == local:
            value = local
        else:
            raise ValueError(f'Both sides changed {label}/{key}')
        if value is not MISSING:
            result[key] = value
    return result


def packages(manifests, locks):
    base, ours, theirs = manifests
    # Changes to scripts, install hooks or other metadata require human review.
    def metadata(pkg):
        return {k: v for k, v in pkg.items() if k not in ('version', 'dependencies', 'devDependencies')}

    if metadata(base) != metadata(theirs):
        raise ValueError('Review npm scripts, metadata or development dependencies')
    if set(theirs.get('devDependencies', {})) != set(base.get('devDependencies', {})):
        raise ValueError('Review the upstream development dependency set')
    if set(base['dependencies']) != set(theirs['dependencies']):
        raise ValueError('Review added or removed upstream dependencies')
    if any(not re.fullmatch(r'[\^~]?\d+\.\d+\.\d+', v) for v in theirs['dependencies'].values()):
        raise ValueError('Review nonstandard upstream dependency versions')
    manifest = dict(ours)
    if ours.get('devDependencies'):
        manifest['devDependencies'] = combine(*(p.get('devDependencies', {}) for p in manifests),
                                              'devDependencies')
    if ours['version'] not in (base['version'], theirs['version']):
        raise ValueError('Review diverging application versions')
    manifest['version'] = theirs['version']
    manifest['dependencies'] = dict(sorted(combine(*(p['dependencies'] for p in manifests),
                                                   'dependencies').items()))
    if not re.fullmatch(r'\d+\.\d+\.\d+', manifest['version']) or 'better-sqlite3' not in manifest['dependencies']:
        raise ValueError('Review upstream version and SQLite dependency')

    # The fork uses node --watch. Strip only dev-only packages from upstream.
    # Keep fork-only production lock entries and fail on incompatible resolutions.
    def modules_for_fork(lock):
        if lock.get('lockfileVersion') != 3:
            raise ValueError('Review new npm lockfile format')
        return {k: v for k, v in lock['packages'].items()
                if k and (ours.get('devDependencies') or not v.get('dev'))}

    modules = combine(*(modules_for_fork(lock) for lock in locks), 'lock')
    lock = dict(locks[1])
    root = dict(lock['packages'][''])
    lock['version'] = root['version'] = manifest['version']
    root['dependencies'] = manifest['dependencies']
    if manifest.get('devDependencies'):
        root['devDependencies'] = manifest['devDependencies']
    lock['packages'] = {'': root, **dict(sorted(modules.items()))}
    return manifest, lock


def publisher_bumps(old, new):
    """Only numeric action tag updates are independent of our publisher."""
    uses = re.compile(r'^(\s*(?:-\s+)?uses: [\w./-]+@)v\d+(?:\.\d+){0,2}$', re.M)
    if uses.sub(r'\1', old) != uses.sub(r'\1', new):
        raise ValueError('Review upstream publisher logic')


def prepare(upstream):
    base = git('merge-base', 'HEAD', upstream).strip()
    changed = set(git('diff', '--no-renames', '--name-only', '-z', base, upstream).split('\0')) - {''}
    workflows = {p for p in changed if p.startswith('.github/workflows/')}
    if workflows - {PUBLISH}:
        raise ValueError('Review upstream workflow changes in ' + ', '.join(sorted(workflows - {PUBLISH})))
    if PUBLISH in changed:
        old, new = (git('show', f'{rev}:{PUBLISH}') for rev in (base, upstream))
        publisher_bumps(old, new)
        summary('Upstream updated action tags. The fork publishes independently. Review these changes separately.')
        bumps = {line[1:].strip() for line in git('diff', base, upstream, '--', PUBLISH).splitlines()
                 if line.startswith('+') and 'uses:' in line}
        for bump in sorted(bumps):
            summary(bump)

    # Use immutable Git objects, never run scripts from the incoming tree here.
    merged = {}
    if changed & {MANIFEST, LOCK}:
        def versions(path):
            return [json.loads(git('show', f'{rev}:{path}')) for rev in (base, 'HEAD', upstream)]
        manifest, lock = packages(versions(MANIFEST), versions(LOCK))
        merged = {MANIFEST: manifest, LOCK: lock}

    status = subprocess.run(['git', 'merge', '--no-ff', '--no-commit', upstream]).returncode
    conflicts = set(git('diff', '--name-only', '--diff-filter=U', '-z').split('\0')) - {''}
    if status != 0 and (status != 1 or not conflicts):
        raise ValueError('Git could not prepare the merge')
    unexpected = conflicts - set(merged) - workflows
    if unexpected:
        raise ValueError('Manual merge required for ' + ', '.join(sorted(unexpected)))
    if workflows:
        git('restore', '--source=HEAD', '--staged', '--worktree', '--', PUBLISH)
    for path, data in merged.items():
        if Path(path).is_symlink():
            raise ValueError('Unexpected npm file type')
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        git('add', '--', path)
    git('diff', '--cached', '--check')
    tree = git('write-tree').strip()
    summary(f'Prepared upstream {upstream[:12]} on {git("rev-parse", "--short", "HEAD").strip()}')
    return tree


if __name__ == '__main__':
    try:
        ref = git('rev-parse', '--verify', 'refs/remotes/upstream/main^{commit}').strip()
        tree = prepare(ref)
        if os.getenv('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as file:
                print(f'tree={tree}', file=file)
    except (ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        summary(f'Sync stopped before pushing. {error}')
        sys.exit(1)
