import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { spawn, spawnSync, execFileSync } from 'node:child_process';
import path from 'node:path';
import EmbeddedPostgres from 'embedded-postgres';

const env = { ...process.env, PYTHONUTF8: '1' };
const directory = path.resolve('.local/pg');
let stopDatabase = () => {};
if (!env.SERVICE_DATABASE_URL) {
  mkdirSync('.local', { recursive: true });
  const secret = '.local/pg-password';
  if (!existsSync(secret)) writeFileSync(secret, randomBytes(24).toString('hex'), { flag: 'wx', mode: 0o600 });
  const password = readFileSync(secret, 'utf8').trim();
  const port = Number(env.SERVICE_PG_PORT || 55439);
  const db = new EmbeddedPostgres({ databaseDir: directory, port, password, user: 'postgres',
    authMethod: 'scram-sha-256', initdbFlags: ['--encoding=UTF8', '--locale=C'], persistent: true });
  if (!existsSync(path.join(directory, 'PG_VERSION'))) await db.initialise();
  const platform = { win32: 'windows', linux: 'linux', darwin: 'darwin' }[process.platform];
  const { pg_ctl } = await import(`@embedded-postgres/${platform}-${process.arch}`);
  if (spawnSync(pg_ctl, ['status', '-D', directory], {stdio:'ignore', windowsHide:true}).status !== 0) {
    execFileSync(pg_ctl, ['start', '-w', '-D', directory, '-l', path.resolve('.local/postgres.log'),
      '-o', `-p ${port} -h 127.0.0.1`], { stdio: 'inherit', windowsHide: true });
    stopDatabase = () => execFileSync(pg_ctl, ['stop', '-w', '-D', directory, '-m', 'fast'], { stdio: 'inherit', windowsHide: true });
  }
  env.SERVICE_DATABASE_URL = `postgresql://postgres:${password}@127.0.0.1:${port}/postgres`;
}

const localPython = process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python';
const python = env.SERVICE_PYTHON || (existsSync(localPython) ? path.resolve(localPython) : 'python');
const children = new Set();

function launch(args) {
  const child = spawn(python, args, {env, stdio: 'inherit', windowsHide: true});
  children.add(child);
  return new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('exit', code => {
      children.delete(child);
      resolve(code ?? 1);
    });
  });
}

function stopChildren() {
  for (const child of children) {
    if (!child.pid) continue;
    if (process.platform === 'win32') {
      // A Windows virtualenv launcher owns a second Python process.
      try { execFileSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {stdio: 'ignore', windowsHide: true}); }
      catch { /* The child may already have exited. */ }
    } else {
      child.kill('SIGTERM');
    }
  }
}

for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, stopChildren);

try {
  // The independent refund worker needs migrated tables on its first poll.
  execFileSync(python, ['-m', 'service.migrate'], {env, stdio: 'inherit', windowsHide: true});
  const api = launch(['-m', 'uvicorn', 'service.app:app',
    '--host', '127.0.0.1', '--port', env.SERVICE_PORT || '8768']);
  const refunds = launch(['-m', 'service.refund_worker']);
  try {
    process.exitCode = await Promise.race([api, refunds]);
  } finally {
    stopChildren();
    await Promise.allSettled([api, refunds]);
  }
} finally {
  stopDatabase();
}
