import copy
import unittest

from sync_upstream import packages, publisher_bumps


class SyncTests(unittest.TestCase):
    def setUp(self):
        base = {
            'version': '1.0.39',
            'dependencies': {'fastify': '^5.12.7', '@actual-app/api': '^26.10.0'},
            'devDependencies': {'nodemon': '^3.1.14'},
            'scripts': {'test': 'node --test'},
        }
        ours = copy.deepcopy(base)
        ours['dependencies']['better-sqlite3'] = '^13.0.3'
        ours['scripts'] = {'test': 'npm run test:offline', 'dev': 'node --watch src/server.js'}
        ours['forkVersion'] = '1.2.0'
        del ours['devDependencies']
        theirs = copy.deepcopy(base)
        theirs['version'] = '1.0.41'
        theirs['dependencies'].update({'fastify': '^5.12.8', '@actual-app/api': '^26.12.0'})
        self.manifests = [base, ours, theirs]
        self.locks = [{
            'lockfileVersion': 3,
            'version': '1.0.39',
            'packages': {
                '': {'name': 'actualtap', 'version': '1.0.39'},
                'node_modules/fastify': {'version': '5.12.7'},
                'node_modules/semver': {'version': '7.8.5'},
                'node_modules/better-sqlite3': {'version': '13.0.3'},
                'node_modules/nodemon': {'version': '3.1.14', 'dev': True},
            },
        } for _ in range(3)]
        del self.locks[1]['packages']['node_modules/nodemon']
        self.locks[1]['packages']['node_modules/semver']['version'] = '7.8.6'
        self.locks[2]['packages']['node_modules/fastify']['version'] = '5.12.8'
        self.locks[2]['packages']['node_modules/better-sqlite3']['version'] = '13.2.0'

    def test_upstream_bumps_keep_fork_dependencies_scripts_and_lock_fixes(self):
        manifest, lock = packages(self.manifests, self.locks)
        self.assertEqual(manifest['forkVersion'], '1.2.0')
        self.assertEqual(manifest['scripts'], self.manifests[1]['scripts'])
        self.assertEqual(manifest['dependencies']['better-sqlite3'], '^13.0.3')
        self.assertEqual(manifest['dependencies']['@actual-app/api'], '^26.12.0')
        self.assertEqual(lock['version'], '1.0.41')
        self.assertEqual(lock['packages']['']['version'], manifest['version'])
        self.assertEqual(lock['packages']['']['dependencies'], manifest['dependencies'])
        self.assertEqual(lock['packages']['node_modules/semver']['version'], '7.8.6')
        self.assertEqual(lock['packages']['node_modules/better-sqlite3']['version'], '13.2.0')
        self.assertNotIn('node_modules/nodemon', lock['packages'])

    def test_conflicting_versions_need_review(self):
        self.manifests[1]['dependencies']['fastify'] = '^6.0.0'
        with self.assertRaisesRegex(ValueError, 'fastify'):
            packages(self.manifests, self.locks)

    def test_different_transitive_changes_need_review(self):
        self.locks[2]['packages']['node_modules/semver']['version'] = '8.0.0'
        with self.assertRaisesRegex(ValueError, 'semver'):
            packages(self.manifests, self.locks)

    def test_script_change_needs_review(self):
        self.manifests[2]['scripts']['postinstall'] = 'other-script'
        with self.assertRaisesRegex(ValueError, 'scripts'):
            packages(self.manifests, self.locks)

    def test_only_version_changes_in_upstream_publisher_are_accepted(self):
        old = '      - uses: docker/login-action@v4.6.0\n'
        new = old.replace('4.6.0', '4.7.0')
        publisher_bumps(old, new)
        for change in (new + '      - run: echo new\n', new.replace('docker/', 'other/'), new.replace('v4.7.0', 'main')):
            with self.assertRaisesRegex(ValueError, 'publisher'):
                publisher_bumps(old, change)
