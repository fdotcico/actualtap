const { test } = require('node:test');
const assert = require('node:assert/strict');
const { build, send, tempDir } = require('./helpers');

const devices = [{ id: 'one', key: 'a'.repeat(40) }, { id: 'two', key: 'b'.repeat(40) }];

async function status(app, device = devices[0]) {
  const response = await app.inject({ url: '/status', headers: { 'x-api-key': device.key } });
  assert.equal(response.statusCode, 200);
  assert.equal(response.headers['cache-control'], 'no-store');
  return response.json();
}

test('per-device timestamps and rejection diagnostics survive a restart and payload cleanup', async (t) => {
  const directory = tempDir(t);
  let now = Date.UTC(2026, 11, 20, 9);
  const options = { directory, devices, outboxOptions: { clock: () => now, payloadDays: 0 } };
  const first = await build(t, options);
  const accepted = new Date(now).toISOString();
  first.app.actual.sync = async () => { now += 100; };
  const transaction = await send(first.app, 'event-diagnostics', { payee: 'PRIVATE' }, devices[0].key);
  assert.equal(transaction.statusCode, 200);
  const completed = new Date(now).toISOString();
  now += 1000;
  const rejected = await send(first.app, 'event-rejected', { account: 'PRIVATE' }, devices[0].key);
  assert.equal(rejected.statusCode, 400);
  await first.outbox.tick();
  assert.equal(first.outbox.get(transaction.json().id).payload, null);
  await first.app.close();
  const { app } = await build(t, options);
  const result = await status(app);
  assert.equal(result.lastAcceptedAt, accepted);
  assert.equal(result.lastSyncedAt, completed);
  assert.equal(result.synced, 1);
  assert.deepEqual(result.lastRejection, {
    at: new Date(now).toISOString(), statusCode: 400, reason: 'unknown_or_closed_account',
  });
  assert.ok(!JSON.stringify(result).includes('PRIVATE'));
  const other = await status(app, devices[1]);
  assert.equal(other.lastAcceptedAt, null);
  assert.equal(other.lastSyncedAt, null);
  assert.equal(other.lastRejection, null);
  assert.equal(other.synced, 0);
});

test('failed delivery exposes a safe retry reason and time only to the owner', async (t) => {
  let now = Date.UTC(2026, 11, 20, 9);
  const { app, outbox } = await build(t, { devices, outboxOptions: { clock: () => now, retryMs: 5000 } });
  app.actual.sync = async () => { throw Object.assign(new Error('PRIVATE'), { code: 'token-expired' }); };
  const response = await send(app, 'device-retry', {}, devices[0].key);
  assert.equal(response.statusCode, 202);
  const result = await status(app);
  assert.equal(result.lastSyncedAt, null);
  assert.equal(result.oldestPendingAt, result.lastAcceptedAt);
  assert.deepEqual(result.oldestPending, {
    attempts: 1, lastError: 'authentication', retryDueAt: new Date(now + 5000).toISOString(),
  });
  assert.equal((await status(app, devices[1])).oldestPending, null);
  now += 5000;
  app.actual.sync = async () => {};
  await outbox.tick();
  const recovered = await status(app);
  assert.equal(recovered.lastSyncedAt, new Date(now).toISOString());
  assert.equal(recovered.oldestPending, null);
});

test('unauthenticated requests are logged without attributing them to a phone or disclosing inputs', async (t) => {
  const lines = [];
  const { app } = await build(t, { devices, logger: { stream: { write(line) { lines.push(JSON.parse(line)); } } } });
  await send(app, 'private-event', { payee: 'PRIVATE' }, 'private-key');
  await app.inject({ method: 'POST', url: '/transaction', payload: {} });
  const denied = lines.filter((line) => line.msg === 'Transaction request rejected');
  assert.deepEqual(denied.map((line) => line.reason), ['invalid_key', 'missing_key']);
  assert.ok(denied.every((line) => line.device === undefined && line.statusCode === 401));
  assert.doesNotMatch(JSON.stringify(denied), /PRIVATE|private-key|private-event/);
  assert.equal((await status(app)).lastRejection, null);
});

test('a completed replay never waits behind an unrelated blocked delivery', async (t) => {
  const { app, control } = await build(t);
  const completed = await send(app);
  let release, started;
  const waiting = new Promise((resolve) => { release = resolve; });
  const blocked = new Promise((resolve) => { started = resolve; });
  app.actual.sync = async () => { started(); await waiting; };
  const second = send(app, 'event-00002').then((r) => r);
  let timer;
  try {
    await blocked;
    const replay = await Promise.race([
      send(app),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('Replay blocked')), 2000); }),
    ]);
    assert.equal(replay.statusCode, 200);
    assert.equal(replay.json().id, completed.json().id);
    assert.equal(replay.json().replayed, true);
    assert.equal(control.adds, 1);
  } finally {
    clearTimeout(timer);
    release();
    await second;
  }
});
