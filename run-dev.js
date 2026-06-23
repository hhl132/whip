#!/usr/bin/env node
// Cross-platform dev launcher: starts Python extractor (:8000) then Node (:3000).
// Ctrl-C stops both. Works on Windows (PowerShell/cmd) and Unix without bash.
import { spawn } from 'child_process';
import { existsSync } from 'fs';
import { resolve, dirname } from 'path';
import { fileURLToPath } from 'url';
import { get } from 'http';

const ROOT = dirname(fileURLToPath(import.meta.url));
const EXTRACTOR_PORT = process.env.EXTRACTOR_PORT || 8000;
const HEALTH_TIMEOUT_MS = 60_000;
const isWindows = process.platform === 'win32';

function log(msg) { process.stdout.write(msg + '\n'); }

// ── .env check ──
if (!existsSync(resolve(ROOT, '.env'))) {
  log('✗ No .env file found. Copy .env.example to .env and add your API keys.');
  process.exit(1);
}

// ── Resolve python executable ──
const pythonCandidates = isWindows
  ? ['.venv\\Scripts\\python.exe', 'python', 'python3']
  : ['.venv/bin/python', 'python3', 'python'];

function resolvePython() {
  for (const p of pythonCandidates) {
    const abs = resolve(ROOT, p);
    if (existsSync(abs)) return abs;
  }
  // Fall back to bare command (let PATH resolve it)
  return isWindows ? 'python' : 'python3';
}

// ── Health check ──
function checkHealth() {
  return new Promise((resolve) => {
    const req = get(`http://localhost:${EXTRACTOR_PORT}/health`, (res) => {
      resolve(res.statusCode >= 200 && res.statusCode < 300);
    });
    req.on('error', () => resolve(false));
    req.setTimeout(1000, () => { req.destroy(); resolve(false); });
  });
}

function waitForExtractor(pid) {
  return new Promise((resolve, reject) => {
    const start = Date.now();
    process.stdout.write('▶ Waiting for extractor to be ready');
    const iv = setInterval(async () => {
      if (await checkHealth()) {
        clearInterval(iv);
        process.stdout.write('\n✔ Extractor ready.\n');
        resolve();
        return;
      }
      if (Date.now() - start > HEALTH_TIMEOUT_MS) {
        clearInterval(iv);
        process.stdout.write('\n✗ Extractor did not become healthy within 60s.\n');
        reject(new Error('health-timeout'));
        return;
      }
      process.stdout.write('.');
    }, 1000);
  });
}

// ── Setup venv if missing ──
async function ensureVenv() {
  const venvPy = isWindows ? '.venv\\Scripts\\python.exe' : '.venv/bin/python';
  if (!existsSync(resolve(ROOT, venvPy))) {
    log('▶ Creating Python virtualenv at .venv…');
    await run(isWindows ? 'python' : 'python3', ['-m', 'venv', '.venv']);
  }
  log('▶ Ensuring Python dependencies are installed…');
  const py = resolvePython();
  await run(py, ['-m', 'pip', 'install', '--quiet', '--upgrade', 'pip']);
  await run(py, ['-m', 'pip', 'install', '--quiet', '-r', 'extractor_service/requirements.txt']);
  return py;
}

function run(cmd, args) {
  return new Promise((resolve, reject) => {
    const p = spawn(cmd, args, { cwd: ROOT, stdio: 'inherit', shell: false });
    p.on('close', (code) => code === 0 ? resolve() : reject(new Error(`${cmd} exited ${code}`)));
  });
}

// ── Main ──
let extractorProc = null;
let nodeProc = null;

function shutdown() {
  log('\n▶ Shutting down…');
  if (extractorProc) extractorProc.kill();
  if (nodeProc) nodeProc.kill();
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

const py = await ensureVenv();

log(`▶ Starting Python extractor service (:${EXTRACTOR_PORT})…`);
extractorProc = spawn(py, [resolve(ROOT, 'extractor_service/server.py')], {
  cwd: ROOT,
  stdio: 'inherit',
  shell: false,
});
extractorProc.on('exit', (code) => {
  if (code !== null && code !== 0 && code !== null) {
    log(`✗ Extractor process exited with code ${code}.`);
    process.exit(1);
  }
});

await waitForExtractor(extractorProc.pid);

log('▶ Starting Node web server (:3000)…');
log('\n  App ready at http://localhost:3000\n');
nodeProc = spawn(process.execPath, ['server.js'], {
  cwd: ROOT,
  stdio: 'inherit',
  shell: false,
});
nodeProc.on('exit', (code) => process.exit(code ?? 0));
