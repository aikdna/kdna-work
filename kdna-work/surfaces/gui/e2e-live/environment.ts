import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';

export type LiveEnvironment = {
  root: string; state: string; workspace: string; scratch: string; vault: string;
  tokenFile: string; backend: string; websocket: string; frontend: string; token: string;
};

function refuse(reason: string): never {
  throw new Error(`NOT_RUN: isolated live environment ${reason}`);
}

function owned(path: string, directory: boolean) {
  const stat = lstatSync(path);
  if (stat.isSymbolicLink() || (directory ? !stat.isDirectory() : !stat.isFile()) ||
      typeof process.getuid !== 'function' || stat.uid !== process.getuid() ||
      (stat.mode & 0o077) !== 0) refuse('requires private, owned, non-symlink paths');
}

function endpoint(value: unknown, protocol: string): URL {
  if (typeof value !== 'string') refuse('endpoint missing');
  const url = new URL(value);
  if (url.protocol !== protocol || url.hostname !== '127.0.0.1' ||
      !/^\d+$/.test(url.port) || Number(url.port) < 1024 ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash ||
      value !== `${protocol}//127.0.0.1:${url.port}`) refuse('endpoint must be explicit loopback origin');
  return url;
}

/** One shared fail-closed entrance for configuration and live helpers. No defaults. */
export function loadLiveEnvironment(env: NodeJS.ProcessEnv = process.env): LiveEnvironment {
  try {
    const root = env.KDNWORK_LIVE_ROOT;
    if (!root) refuse('missing KDNWORK_LIVE_ROOT');
    // The child TMPDIR lives inside the run; resolve the launcher's system temp
    // anchor independently so the same manifest works in parent and child.
    const temporary = realpathSync('/tmp');
    if (resolve(root) !== root || dirname(root) !== temporary ||
        !basename(root).startsWith('kdna-work-live-')) refuse('root must be a dedicated temporary run');
    owned(root, true);
    const manifest = join(root, 'environment.json');
    owned(manifest, false);
    if (lstatSync(manifest).size > 8192) refuse('manifest too large');
    const value = JSON.parse(readFileSync(manifest, 'utf8'));
    if (!value || value.root !== root) refuse('root mismatch');
    for (const name of ['state', 'workspace', 'scratch']) {
      if (value[name] !== join(root, name)) refuse(`${name} escapes run root`);
      owned(value[name], true);
    }
    for (const [name, file] of [['vault', 'vault.json'], ['tokenFile', 'token']]) {
      if (value[name] !== join(root, file)) refuse(`${name} escapes run root`);
      owned(value[name], false);
    }
    const backend = endpoint(value.backend, 'http:');
    const websocket = endpoint(value.websocket, 'ws:');
    const frontend = endpoint(value.frontend, 'http:');
    if (backend.port !== websocket.port || backend.port === frontend.port) refuse('port mismatch');
    if (lstatSync(value.tokenFile).size > 128) refuse('token too large');
    // Only after every location/origin is validated may authentication bytes be read.
    const token = readFileSync(value.tokenFile, 'utf8').trim();
    if (!/^[a-f0-9]{64}$/.test(token)) refuse('token invalid');
    return { root, state: value.state, workspace: value.workspace, scratch: value.scratch,
      vault: value.vault, tokenFile: value.tokenFile, backend: value.backend,
      websocket: value.websocket, frontend: value.frontend, token };
  } catch (error) {
    if (error instanceof Error && error.message.startsWith('NOT_RUN:')) throw error;
    refuse('unreadable or malformed');
  }
}
