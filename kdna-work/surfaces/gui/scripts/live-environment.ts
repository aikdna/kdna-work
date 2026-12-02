import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { chmodSync, closeSync, mkdirSync, mkdtempSync, openSync, realpathSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadLiveEnvironment, type LiveEnvironment } from '../e2e-live/environment.ts';

const gui = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const product = resolve(gui, '../..');
const repository = resolve(product, '..');
const ownedChildren = new WeakSet<ChildProcess>();

async function freePort(): Promise<number> {
  const server = createServer();
  await new Promise<void>((ok, bad) => { server.once('error', bad); server.listen(0, '127.0.0.1', ok); });
  const port = (server.address() as { port: number }).port;
  await new Promise<void>((ok, bad) => server.close(error => error ? bad(error) : ok()));
  return port;
}

function privateJson(path: string, value: unknown) {
  writeFileSync(path, JSON.stringify(value), { mode: 0o600, flag: 'wx' });
}

export async function prepareEnvironment(): Promise<LiveEnvironment> {
  if (process.platform === 'win32') throw new Error('NOT_RUN: POSIX process ownership required');
  const root = mkdtempSync(join(realpathSync('/tmp'), 'kdna-work-live-'));
  chmodSync(root, 0o700);
  for (const name of ['state', 'workspace', 'scratch', 'tmp']) mkdirSync(join(root, name), { mode: 0o700 });
  const backendPort = await freePort();
  let frontendPort = await freePort();
  while (frontendPort === backendPort) frontendPort = await freePort();
  const environment = { root, state: join(root, 'state'), workspace: join(root, 'workspace'),
    scratch: join(root, 'scratch'), vault: join(root, 'vault.json'), tokenFile: join(root, 'token'),
    backend: `http://127.0.0.1:${backendPort}`, websocket: `ws://127.0.0.1:${backendPort}`,
    frontend: `http://127.0.0.1:${frontendPort}` };
  writeFileSync(environment.tokenFile, randomBytes(32).toString('hex'), { mode: 0o600, flag: 'wx' });
  privateJson(environment.vault, {});
  // No inherited prefs, connector tokens, cloud endpoints, MCP or scheduled jobs.
  privateJson(join(environment.state, 'prefs.json'), { scratch_base: environment.scratch });
  // Liveness checks cannot accidentally discover the user's real Ollama service.
  privateJson(join(environment.state, 'secrets.json'), { 'provider:ollama': { base_url: environment.backend } });
  privateJson(join(root, 'environment.json'), environment);
  return loadLiveEnvironment({ KDNWORK_LIVE_ROOT: root });
}

/** Deliberately not {...process.env}: no keys, proxies, personal homes or service settings. */
export function childEnvironment(environment: LiveEnvironment): NodeJS.ProcessEnv {
  return { PATH: '/usr/bin:/bin:/usr/sbin:/sbin', LANG: 'en_US.UTF-8',
    TMPDIR: join(environment.root, 'tmp'), PYTHONDONTWRITEBYTECODE: '1',
    PYTHONPATH: product, COWORKER_STATE_DIR: environment.state,
    COWORKER_API_TOKEN: environment.token, KDNWORK_WALL_VAULT: 'file',
    KDNWORK_WALL_VAULT_FILE: environment.vault, KDNWORK_LIVE_ROOT: environment.root,
    VITE_COWORKER_HTTP: environment.backend, VITE_COWORKER_WS: environment.websocket,
    VITE_COWORKER_API_TOKEN: environment.token };
}

export async function stopOwned(child: ChildProcess): Promise<void> {
  if (!ownedChildren.has(child)) throw new Error('NOT_RUN: refusing to stop an unowned process');
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  const wait = async (milliseconds: number) => {
    const until = Date.now() + milliseconds;
    while (child.exitCode === null && child.signalCode === null && Date.now() < until) {
      await new Promise(ok => setTimeout(ok, 40));
    }
    return child.exitCode !== null || child.signalCode !== null;
  };
  // Each child was spawned detached by this launcher; never target unrelated pids.
  try { process.kill(-child.pid, 'SIGTERM'); } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ESRCH') throw error;
  }
  if (await wait(2000)) return;
  try { process.kill(-child.pid, 'SIGKILL'); } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ESRCH') throw error;
  }
  if (!await wait(2000)) throw new Error('NOT_RUN: owned child did not stop');
}

async function waitReady(child: ChildProcess, url: string, token?: string, marker?: string) {
  const until = Date.now() + 15000;
  while (Date.now() < until) {
    if (child.exitCode !== null || child.signalCode !== null) throw new Error('NOT_RUN: owned service exited');
    const spawnError = (child as ChildProcess & { spawnError?: Error }).spawnError;
    if (spawnError) throw spawnError;
    try {
      const response = await fetch(url, { headers: token ? { 'X-Kdna-Work-Token': token } : {},
        signal: AbortSignal.timeout(500), redirect: 'error' });
      if (response.ok && (!marker || response.headers.get('x-kdnawork-live-run') === marker)) return;
    } catch { /* Startup only; the bounded deadline owns failure. */ }
    await new Promise(ok => setTimeout(ok, 100));
  }
  throw new Error('NOT_RUN: owned service startup timed out');
}

export async function checkFrontendStyles(environment: Pick<LiveEnvironment, 'frontend' | 'root'>): Promise<void> {
  // Fetch Vite's compiled stylesheet, not the @tailwind source or a healthy HTML shell.
  const response = await fetch(`${environment.frontend}/src/tailwind.css?direct`, {
    headers: { Accept: 'text/css' }, signal: AbortSignal.timeout(10000), redirect: 'error',
  });
  if (!response.ok || response.headers.get('x-kdnawork-live-run') !== environment.root ||
      !response.headers.get('content-type')?.includes('text/css')) {
    throw new Error('NOT_RUN: owned frontend compiled stylesheet unavailable');
  }
  const css = await response.text();
  const required = [
    ['w-7', /\.w-7\s*\{[^}]*\bwidth:\s*1\.75rem\s*;/],
    ['h-7', /\.h-7\s*\{[^}]*\bheight:\s*1\.75rem\s*;/],
    ['grid', /\.grid\s*\{[^}]*\bdisplay:\s*grid\s*;/],
    ['place-items-center', /\.place-items-center\s*\{[^}]*\bplace-items:\s*center\s*;/],
  ] as const;
  const missing = required.filter(([, rule]) => !rule.test(css)).map(([name]) => name);
  if (missing.length) throw new Error(`NOT_RUN: compiled Tailwind utilities missing: ${missing.join(', ')}`);
}

export async function checkInfrastructure(): Promise<string> {
  const environment = await prepareEnvironment();
  const children: ChildProcess[] = [];
  const launch = (command: string, args: string[], name: string, cwd = environment.workspace) => {
    const log = openSync(join(environment.root, `${name}.log`), 'wx', 0o600);
    const child = spawn(command, args, { cwd,
      env: childEnvironment(environment), detached: true, stdio: ['ignore', log, log] });
    closeSync(log);
    child.on('error', error => { (child as ChildProcess & { spawnError?: Error }).spawnError = error; });
    children.push(child);
    ownedChildren.add(child);
    return child;
  };
  const backendArgs = ['-m', 'coworker.server.run', '--cwd', environment.workspace,
    '--model', '', '--host', '127.0.0.1', '--port', new URL(environment.backend).port];
  const startBackend = (name: string) => launch(join(repository, '.venv/bin/python'), backendArgs, name);
  const stopAll = async () => {
    const errors: unknown[] = [];
    for (const child of [...children].reverse()) {
      try { await stopOwned(child); } catch (error) { errors.push(error); }
    }
    if (errors.length) throw new AggregateError(errors, 'NOT_RUN: owned service cleanup failed');
  };
  const interrupted = () => { void stopAll().finally(() => process.exit(130)); };
  process.once('SIGINT', interrupted); process.once('SIGTERM', interrupted);
  try {
    let backend = startBackend('backend');
    await waitReady(backend, `${environment.backend}/v1/settings`, environment.token);
    const unauthenticated = await fetch(`${environment.backend}/v1/settings`, { signal: AbortSignal.timeout(2000) });
    if (unauthenticated.status !== 401) throw new Error('NOT_RUN: authentication boundary missing');
    const settings = async () => {
      const response = await fetch(`${environment.backend}/v1/settings`, {
        headers: { 'X-Kdna-Work-Token': environment.token }, signal: AbortSignal.timeout(2000) });
      if (!response.ok) throw new Error('NOT_RUN: authenticated settings failed');
      const value = await response.json() as { scratch_base?: string; model_ready?: boolean };
      if (value.scratch_base !== environment.scratch || value.model_ready !== false) {
        throw new Error('NOT_RUN: isolated no-model settings mismatch');
      }
    };
    await settings();
    const vite = pathToFileURL(join(gui, 'node_modules/vite/dist/node/index.js')).href;
    const react = pathToFileURL(join(gui, 'node_modules/@vitejs/plugin-react/dist/index.js')).href;
    // Programmatic Vite avoids config bundling timestamps/cache in the repository.
    const code = `import {createServer} from ${JSON.stringify(vite)}; import react from ${JSON.stringify(react)};
      const server=await createServer({configFile:false,root:${JSON.stringify(gui)},envDir:${JSON.stringify(environment.root)},
      cacheDir:${JSON.stringify(join(environment.root, 'vite-cache'))},plugins:[react()],
      server:{host:'127.0.0.1',port:${new URL(environment.frontend).port},strictPort:true,
      headers:{'X-Kdnawork-Live-Run':${JSON.stringify(environment.root)}}}}); await server.listen();`;
    // Tailwind resolves its config/content from cwd; only the frontend needs the GUI root.
    const frontend = launch(process.execPath, ['--input-type=module', '-e', code], 'frontend', gui);
    await waitReady(frontend, environment.frontend, undefined, environment.root);
    await checkFrontendStyles(environment);
    await stopOwned(backend);
    backend = startBackend('backend-restarted');
    await waitReady(backend, `${environment.backend}/v1/settings`, environment.token);
    await settings();
  } finally {
    await stopAll();
    process.removeListener('SIGINT', interrupted); process.removeListener('SIGTERM', interrupted);
  }
  privateJson(join(environment.root, 'check.json'), { status: 'INFRA_CHECK_PASSED',
    model: 'NOT_RUN', humanAcceptance: 'NOT_RUN', backendRestarted: true,
    frontendStyles: 'TAILWIND_UTILITIES_VERIFIED', services: 'STOPPED' });
  return environment.root;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  if (process.argv.length !== 3 || process.argv[2] !== '--check-only') {
    console.error('NOT_RUN: use --check-only; live model tasks are not authorized'); process.exitCode = 2;
  } else {
    checkInfrastructure().then(root => console.log(JSON.stringify({ status: 'INFRA_CHECK_PASSED',
      root, model: 'NOT_RUN', humanAcceptance: 'NOT_RUN', services: 'STOPPED' })))
      .catch(error => { console.error(String(error)); process.exitCode = 1; });
  }
}
