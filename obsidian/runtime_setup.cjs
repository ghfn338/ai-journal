const { spawn } = require('node:child_process');
const { createHash, randomUUID } = require('node:crypto');
const { createReadStream } = require('node:fs');
const fs = require('node:fs/promises');
const path = require('node:path');

const python = '3.14.11', node = '26.15.1';
const artifacts = {
  x64: {
    python: [12663205, '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'],
    node: [41382715, 'd2547f11d5f9b9d227c73ae32ce7c47ea9acfdf1fe77421268909c5e0c37de1e'],
  },
  arm64: {
    python: [12007005, 'e3468b4af2bec7dd6390a271f347213b1a18658b0bf33a9d2b73554a2fba536e'],
    node: [36992411, '41319cc1ed09ff2ec785fcc23343867d03e9479c5ebed3546a7fa50fb220729a'],
  },
};

function setupError(code) {
  return Object.assign(new Error(code), { code });
}

function packageFor(kind, arch = process.arch) {
  if (!Object.hasOwn(artifacts, arch) || !Object.hasOwn(artifacts[arch], kind)) return null;
  const [bytes, sha256] = artifacts[arch][kind];
  const version = kind === 'python' ? python : node;
  const base = kind === 'node' ? 'node-v' + version + '-win-' + arch : '';
  const url = kind === 'python'
    ? 'https://www.python.org/ftp/python/' + version + '/python-' + version + '-embed-' + (arch === 'x64' ? 'amd64' : arch) + '.zip'
    : 'https://nodejs.org/download/release/v' + version + '/' + base + '.zip';
  return { kind, version, arch, bytes, sha256, base, url, directory: kind + '-' + version + '-' + arch };
}

function isWithin(target, root) {
  const relative = path.relative(root, target);
  return relative === '' || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep));
}

async function plainDirectory(dir) {
  const st = await fs.lstat(dir);
  if (!st.isDirectory() || st.isSymbolicLink() || (await fs.realpath(dir)).toLowerCase() !== dir.toLowerCase()) {
    throw setupError('setup_path');
  }
}

async function runtimeStore(vault, env, create = false) {
  if (!env.LOCALAPPDATA || !path.isAbsolute(env.LOCALAPPDATA)) throw setupError('setup_path');
  const base = path.normalize(env.LOCALAPPDATA);
  const parent = path.join(base, 'AIJournal-Desktop');
  const store = path.join(parent, 'runtimes');
  if (process.platform === 'win32' && !/^[a-z]:[\\\\/]/i.test(base)) throw setupError('setup_path');
  if (/[/\\]OneDrive(?:[ /\\]|$)/i.test(store) || isWithin(store, vault) || isWithin(vault, store)) {
    throw setupError('setup_path');
  }
  await plainDirectory(base);
  for (const dir of [parent, store]) {
    if (create) {
      await fs.mkdir(dir).catch(error => { if (error.code !== 'EEXIST') throw error; });
    }
    await plainDirectory(dir);
  }
  return store;
}

const fileName = /^(?!\.{1,2}$)(?!.*\.$)(?!(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$))[a-z0-9_.-]{1,80}$/i;
async function artifactFiles(dir, marker = false) {
  await plainDirectory(dir);
  const result = {};
  const entries = await fs.readdir(dir);
  if (!entries.length || entries.length > 90) throw setupError('setup_archive');
  let bytes = 0;
  for (const name of entries.sort()) {
    const target = path.join(dir, name);
    const entry = await fs.lstat(target);
    if (!fileName.test(name) || !entry.isFile() || entry.isSymbolicLink() || entry.nlink !== 1
      || (await fs.realpath(target)).toLowerCase() !== target.toLowerCase()) {
      throw setupError('setup_path');
    }
    if (marker && name === 'ready.json') continue;
    bytes += entry.size;
    if (name === 'ready.json' || bytes > 160 * 1024 * 1024) throw setupError('setup_archive');
    const hash = createHash('sha256');
    for await (const chunk of createReadStream(target)) hash.update(chunk);
    result[name] = hash.digest('hex');
  }
  return result;
}

async function managedExecutable(dir, spec) {
  await plainDirectory(dir);
  const marker = path.join(dir, 'ready.json');
  const st = await fs.lstat(marker);
  if (!st.isFile() || st.isSymbolicLink() || st.nlink !== 1 || st.size > 16384) throw setupError('setup_path');
  const details = JSON.parse(await fs.readFile(marker, 'utf8'));
  if (details.sha256 !== spec.sha256 || !Object.hasOwn(details.files ?? {}, spec.kind + '.exe')
    || JSON.stringify(details.files) !== JSON.stringify(await artifactFiles(dir, true))) {
    throw setupError('setup_integrity');
  }
  return path.join(dir, spec.kind + '.exe');
}

async function findManaged(kind, vault, env, arch) {
  const spec = packageFor(kind, arch);
  if (!spec) return null;
  try {
    const dir = path.join(await runtimeStore(vault, env), spec.directory);
    return await managedExecutable(dir, spec);
  } catch {
    return null;
  }
}

function abortIfNeeded(signal) {
  if (signal?.aborted) throw setupError('setup_cancelled');
}

const stages = new Set(['download', 'verify', 'extract']);
const failures = new Set(['setup_network', 'setup_timeout', 'setup_proxy', 'setup_integrity', 'setup_archive', 'setup_path', 'setup_space']);

async function windowsDownload(spec, staging, { env, signal, progress, helper, spawnProcess = spawn }) {
  abortIfNeeded(signal);
  if (!env.SystemRoot || !path.isAbsolute(env.SystemRoot)) throw setupError('setup_unavailable');
  const system = path.join(env.SystemRoot, 'System32');
  const powershell = path.join(system, 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const script = await fs.readFile(helper, 'utf8');
  abortIfNeeded(signal);
  await new Promise((resolve, reject) => {
    const childEnv = Object.fromEntries(['SystemRoot', 'WINDIR', 'TEMP', 'TMP']
      .filter(key => Object.hasOwn(env, key)).map(key => [key, env[key]]));
    childEnv.PATH = system;
    const child = spawnProcess(powershell, ['-NoProfile', '-NonInteractive', '-Command', script], {
      cwd: staging, env: childEnv, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
    });
    let result;
    let buffer = '';
    let stopped;
    const stop = code => {
      stopped ??= code;
      child.kill();
    };
    const abort = () => stop('setup_cancelled');
    const deadline = setTimeout(() => stop('setup_timeout'), 360_000);
    signal?.addEventListener('abort', abort, { once: true });
    if (signal?.aborted) abort();
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(spec) + '\n');
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      if (stopped) return;
      buffer += chunk;
      for (let end; (end = buffer.indexOf('\n')) !== -1;) {
        if (end > 4096) { stop('setup_unavailable'); return; }
        let event;
        try { event = JSON.parse(buffer.slice(0, end)); }
        catch { stop('setup_unavailable'); return; }
        buffer = buffer.slice(end + 1);
        if (result) { stop('setup_unavailable'); return; }
        if (stages.has(event?.stage) && Number.isSafeInteger(event.bytes)
          && event.bytes >= 0 && event.bytes <= spec.bytes) {
          progress({ kind: spec.kind, stage: event.stage, bytes: event.bytes, total: spec.bytes });
        } else if (event?.done === true || failures.has(event?.error)) {
          result = event;
        } else {
          stop('setup_unavailable');
        }
      }
      if (buffer.length > 4096) stop('setup_unavailable');
    });
    child.once('error', () => { stopped ??= 'setup_unavailable'; });
    child.once('close', code => {
      clearTimeout(deadline);
      signal?.removeEventListener('abort', abort);
      if (code === 0 && result?.done === true && !stopped && !buffer) resolve();
      else reject(setupError(stopped ?? result?.error ?? 'setup_unavailable'));
    });
  });
}

async function installRuntime(spec, { vault, env, signal, progress, helper, probe, download = windowsDownload }) {
  abortIfNeeded(signal);
  const store = await runtimeStore(vault, env, true).catch(error => {
    throw error.code === 'setup_path' ? error : setupError(error.code === 'ENOSPC' ? 'setup_space' : 'setup_path');
  });
  const destination = path.join(store, spec.directory);
  try {
    const executable = await managedExecutable(destination, spec);
    if (await probe(spec.kind, executable) !== spec.version) throw setupError('setup_incompatible');
    return executable;
  } catch (error) {
    if (error.code !== 'ENOENT' || await fs.lstat(destination).then(() => true, err => {
      if (err.code === 'ENOENT') return false;
      throw err;
    })) {
      throw setupError('setup_existing');
    }
  }
  const staging = path.join(store, '.install-' + randomUUID());
  await fs.mkdir(staging);
  try {
    const extracted = path.join(staging, 'files');
    await download(spec, staging, { env, signal, progress, helper });
    abortIfNeeded(signal);
    await plainDirectory(staging);
    const files = await artifactFiles(extracted);
    const executable = spec.kind + '.exe';
    if (!Object.hasOwn(files, executable)) throw setupError('setup_archive');
    progress({ kind: spec.kind, stage: 'test', bytes: spec.bytes, total: spec.bytes });
    if (await probe(spec.kind, path.join(extracted, executable)) !== spec.version) throw setupError('setup_incompatible');
    abortIfNeeded(signal);
    await fs.writeFile(path.join(extracted, 'ready.json'), JSON.stringify({ sha256: spec.sha256, files }), { flag: 'wx' });
    abortIfNeeded(signal);
    await plainDirectory(store);
    try { await fs.rename(extracted, destination); }
    catch (error) {
      if (!['EEXIST', 'ENOTEMPTY', 'EPERM'].includes(error.code)) throw error;
      // Another Obsidian window may have finished the same pinned package.
      await managedExecutable(destination, spec);
    }
    return await managedExecutable(destination, spec);
  } catch (error) {
    if (error.code === 'ENOSPC') throw setupError('setup_space');
    if (error.code === 'EACCES' || error.code === 'EPERM') throw setupError('setup_path');
    throw error;
  } finally {
    await plainDirectory(staging).then(() => fs.rm(staging, { recursive: true, force: true })).catch(() => {});
  }
}

module.exports = { packageFor, findManaged, installRuntime, windowsDownload };
