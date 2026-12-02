import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { chmodSync, mkdtempSync, mkdirSync, writeFileSync, realpathSync, symlinkSync, readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { loadLiveEnvironment } from '../e2e-live/environment.ts';
import { checkFrontendStyles, childEnvironment, prepareEnvironment } from './live-environment.ts';

function fixture() {
  const root = mkdtempSync(join(realpathSync('/tmp'), 'kdna-work-live-'));
  for (const name of ['state', 'workspace', 'scratch']) mkdirSync(join(root, name), { mode: 0o700 });
  writeFileSync(join(root, 'token'), 'a'.repeat(64), { mode: 0o600 });
  writeFileSync(join(root, 'vault.json'), '{}', { mode: 0o600 });
  const value = { root, state: join(root, 'state'), workspace: join(root, 'workspace'),
    scratch: join(root, 'scratch'), vault: join(root, 'vault.json'), tokenFile: join(root, 'token'),
    backend: 'http://127.0.0.1:31231', websocket: 'ws://127.0.0.1:31231', frontend: 'http://127.0.0.1:31232' };
  const save = () => writeFileSync(join(root, 'environment.json'), JSON.stringify(value), { mode: 0o600 });
  save();
  return { root, value, save };
}

test('no explicit environment fails before token discovery', () => {
  assert.throws(() => loadLiveEnvironment({}), /NOT_RUN/);
});
test('valid isolated environment resolves explicit token and ports', () => {
  const f = fixture();
  assert.equal(loadLiveEnvironment({ KDNWORK_LIVE_ROOT: f.root }).token, 'a'.repeat(64));
});
for (const [key, value] of [['backend', 'http://example.com:31231'],
  ['websocket', 'ws://127.0.0.1:31233'], ['frontend', 'http://127.0.0.1:31231'],
  ['scratch', '/tmp/outside-escape'], ['tokenFile', '/tmp/outside-secret']]) {
  test(`reject invalid ${key} before token read`, () => {
    const f = fixture();
    Object.assign(f.value, { [key]: value }); f.save();
    assert.throws(() => loadLiveEnvironment({ KDNWORK_LIVE_ROOT: f.root }), /NOT_RUN/);
  });
}
test('reject symlink path even when it points inside the run', () => {
  const f = fixture();
  symlinkSync(f.root, join(f.root, 'link'));
  assert.throws(() => loadLiveEnvironment({ KDNWORK_LIVE_ROOT: join(f.root, 'link') }), /NOT_RUN/);
});
test('reject exposed state permissions', () => {
  const f = fixture();
  chmodSync(f.value.state, 0o755);
  assert.throws(() => loadLiveEnvironment({ KDNWORK_LIVE_ROOT: f.root }), /NOT_RUN/);
});
test('reject token file symlink', () => {
  const f = fixture();
  f.value.tokenFile = join(f.root, 'other-token'); f.save();
  symlinkSync(join(f.root, 'token'), f.value.tokenFile);
  assert.throws(() => loadLiveEnvironment({ KDNWORK_LIVE_ROOT: f.root }), /NOT_RUN/);
});
test('launcher prepares a keyless explicit environment and never copies parent secrets', async () => {
  const environment = await prepareEnvironment();
  const children = childEnvironment(environment);
  for (const key of ['HOME', 'CODEX_HOME', 'OPENAI_API_KEY', 'HTTPS_PROXY', 'NODE_OPTIONS']) {
    assert.equal(Object.hasOwn(children, key), false);
  }
  assert.equal(children.COWORKER_STATE_DIR, environment.state);
  assert.equal(children.VITE_COWORKER_API_TOKEN, environment.token);
  assert.equal(loadLiveEnvironment({ KDNWORK_LIVE_ROOT: environment.root }).scratch, environment.scratch);
  assert.equal(loadLiveEnvironment(children).root, environment.root);
});

test('healthy HTTP with uncompiled Tailwind source is rejected', async () => {
  const server = createServer((_request, response) => {
    response.writeHead(200, { 'Content-Type': 'text/css', 'X-Kdnawork-Live-Run': 'controlled' });
    response.end('@tailwind base; @tailwind components; @tailwind utilities;');
  });
  await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok));
  try {
    const port = (server.address() as { port: number }).port;
    await assert.rejects(checkFrontendStyles({ frontend: `http://127.0.0.1:${port}`, root: 'controlled' }),
      /compiled Tailwind utilities missing: w-7, h-7, grid, place-items-center/);
  } finally {
    await new Promise<void>((ok, bad) => server.close(error => error ? bad(error) : ok()));
  }
});

test('keyless launcher from a non-GUI cwd serves real compiled utilities and cleans up', { timeout: 45000 }, async () => {
  const cwd = mkdtempSync(join(realpathSync('/tmp'), 'kdna-work-launcher-cwd-'));
  const launcher = fileURLToPath(new URL('./live-environment.ts', import.meta.url));
  const { stdout } = await promisify(execFile)(process.execPath, [launcher, '--check-only'], {
    cwd, env: { PATH: '/usr/bin:/bin:/usr/sbin:/sbin', TMPDIR: cwd }, timeout: 40000,
  });
  const result = JSON.parse(stdout.trim()) as { root: string; status: string; services: string };
  assert.equal(result.status, 'INFRA_CHECK_PASSED');
  assert.equal(result.services, 'STOPPED');
  const check = JSON.parse(readFileSync(join(result.root, 'check.json'), 'utf8'));
  assert.equal(check.frontendStyles, 'TAILWIND_UTILITIES_VERIFIED');
  assert.equal(check.backendRestarted, true);
  assert.equal(check.model, 'NOT_RUN');
  assert.equal(check.humanAcceptance, 'NOT_RUN');
});
