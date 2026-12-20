import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdir, mkdtemp, readdir, realpath, rename, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import setup from './runtime_setup.cjs';

async function fixture(t) {
  const scratch = await mkdtemp(join(tmpdir(), 'ai-journal-runtimes-'));
  t.after(() => rm(scratch, { recursive: true, force: true }));
  const root = await realpath(scratch);
  const vault = join(root, 'vault'), profile = join(root, 'profile');
  await mkdir(vault);
  await mkdir(profile);
  const env = { ...process.env, LOCALAPPDATA: profile };
  const store = join(profile, 'AIJournal-Desktop', 'runtimes');
  return { store, vault, env };
}

async function mockExtraction(spec, stage) {
  const files = join(stage, 'files');
  await mkdir(files);
  await writeFile(join(files, spec.kind + '.exe'), 'Synthetic ' + spec.version);
}

test('packages pin vendor HTTPS URLs, versions, architectures and byte sizes', () => {
  for (const arch of ['x64', 'arm64']) for (const component of ['python', 'node']) {
    const spec = setup.packageFor(component, arch);
    const url = new URL(spec.url);
    assert.equal(url.protocol, 'https:');
    assert.equal(url.hostname, component === 'python' ? 'www.python.org' : 'nodejs.org');
    assert.match(spec.sha256, /^[0-9a-f]{64}$/);
    assert.ok(spec.bytes > 10_000_000 && spec.bytes < 64_000_000);
  }
  assert.equal(setup.packageFor('python', 'ia32'), null);
  assert.equal(setup.packageFor('constructor', 'x64'), null);
});

test('clean profiles retain successful components and skip their download on subsequent installs', async t => {
  const { store, vault, env } = await fixture(t);
  const arch = 'x64';
  const downloaded = [];
  const install = kind => {
    const spec = setup.packageFor(kind, arch);
    return setup.installRuntime(spec, { vault, env, progress() {},
      probe: async (_, file) => basename(file) === kind + '.exe' && spec.version,
      download: async (pkg, stage) => { downloaded.push(pkg.kind); await mockExtraction(pkg, stage); } });
  };
  for (const kind of ['python', 'node']) assert.equal(await setup.findManaged(kind, vault, env, arch), null);
  const python = await install('python');
  assert.equal(await setup.findManaged('python', vault, env, arch), python);
  assert.equal(await setup.findManaged('node', vault, env, arch), null);
  assert.equal(await install('python'), python);
  const node = await install('node');
  assert.equal(await install('node'), node);
  assert.deepEqual(downloaded, ['python', 'node']);
  assert.equal((await readdir(store)).length, 2);

  await writeFile(python, 'Damaged test file');
  assert.equal(await setup.findManaged('python', vault, env, arch), null);
  await assert.rejects(install('python'), { code: 'setup_existing' });
  assert.deepEqual(downloaded, ['python', 'node']);
});

test('network errors, cancellation, bad archive and failed probe leave no active partial installation', async t => {
  const { store, vault, env } = await fixture(t);
  const spec = setup.packageFor('python', 'x64');
  const interrupted = new AbortController();
  const good = { vault, env, progress() {}, probe: async () => spec.version };
  const failed = [
    [{ download: async () => { throw Object.assign(new Error(), { code: 'setup_network' }); } }, 'setup_network'],
    [{ download: async () => { throw Object.assign(new Error(), { code: 'setup_integrity' }); } }, 'setup_integrity'],
    [{ signal: interrupted.signal, download: async (pkg, stage) => {
      await mockExtraction(pkg, stage); interrupted.abort();
    } }, 'setup_cancelled'],
    [{ download: async (_, stage) => { await mkdir(join(stage, 'files', 'unexpected'), { recursive: true }); } }, 'setup_path'],
    [{ probe: async () => null, download: mockExtraction }, 'setup_incompatible'],
  ];
  for (const [options, code] of failed) {
    await assert.rejects(setup.installRuntime(spec, { ...good, ...options }), { code });
    assert.deepEqual(await readdir(store), []);
    assert.equal(await setup.findManaged('python', vault, env, 'x64'), null);
  }
  const stale = join(store, '.install-stale');
  await mkdir(stale);
  await rename(stale, join(store, '.install-interrupted'));
  await setup.installRuntime(spec, { ...good, download: mockExtraction });
  assert.ok(await setup.findManaged('python', vault, env, 'x64'));
});

test('the downloader emits progress and cancellation terminates its subprocess', async t => {
  const spec = setup.packageFor('node', 'x64');
  const controller = new AbortController();
  const events = [];
  const child = new EventEmitter();
  child.stdout = new PassThrough();
  child.stdin = new PassThrough();
  child.kill = () => { queueMicrotask(() => child.emit('close', 1)); };
  t.after(() => { child.stdin.destroy(); child.stdout.destroy(); });
  const started = setup.windowsDownload(spec, tmpdir(), {
    env: process.env, signal: controller.signal, helper: new URL('./runtime_setup.ps1', import.meta.url),
    progress: event => { events.push(event); controller.abort(); },
    spawnProcess: (exe, args, options) => {
      assert.equal(basename(exe).toLowerCase(), 'powershell.exe');
      assert.equal(args.includes('-ExecutionPolicy'), false);
      assert.equal(options.env.OPENAI_API_KEY, undefined);
      queueMicrotask(() => child.stdout.write('{"stage":"download","bytes":1024}\n'));
      return child;
    },
  });
  await assert.rejects(started, { code: 'setup_cancelled' });
  assert.deepEqual(events, [{ kind: 'node', stage: 'download', bytes: 1024, total: spec.bytes }]);
});

test('managed runtime root cannot be created in a source or publication Vault', async t => {
  const { vault, env } = await fixture(t);
  const parent = join(env.LOCALAPPDATA, 'AIJournal-Desktop', 'runtimes');
  await assert.rejects(setup.installRuntime(setup.packageFor('python', 'x64'), {
    vault: parent, env, download: () => assert.fail('blocked calls do not download'),
  }), { code: 'setup_path' });
  assert.equal(await setup.findManaged('python', vault, env, 'x64'), null);
});


test('Windows extractor rejects nested and case-colliding Python entries', { skip: process.platform !== 'win32' }, async t => {
  const { spawnSync } = await import('node:child_process');
  const { readFile } = await import('node:fs/promises');
  const { env } = await fixture(t);
  const root = env.LOCALAPPDATA;
  const python = process.env.AI_JOURNAL_TEST_PYTHON ?? 'python';
  const good = [['python.exe', 'synthetic'], ['LICENSE.txt', 'sample']];
  const malformed = [good.concat([['nested/sample.txt', 'synthetic']]), good.concat([['PYTHON.EXE', 'synthetic']])];
  const archives = [good, ...malformed];
  const helper = await readFile(new URL('./runtime_setup.ps1', import.meta.url), 'utf8');
  assert.match(helper, /\nStart-Setup\s*$/);
  const library = helper.replace(/\nStart-Setup\s*$/, '\n');
  const system = join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  for (const [index, entries] of archives.entries()) {
    const base = join(root, String(index));
    await mkdir(base);
    const fixture = spawnSync(python, ['-I', '-S', '-c',
      'import json,sys,zipfile;z=zipfile.ZipFile("fixture.zip","w"); [z.writestr(n,v) for n,v in json.loads(sys.argv[1])]; z.close()',
      JSON.stringify(entries)], { cwd: base, encoding: 'utf8' });
    assert.equal(fixture.status, 0, fixture.stderr);
    const target = join(base, 'files');
    await mkdir(target);
    const run = spawnSync(system, ['-NoProfile', '-NonInteractive', '-Command',
      library + "\ntry { Expand-Runtime @{kind='python'} 'fixture.zip' 'files'; exit 0 } catch { exit 9 }\n"],
    { cwd: base, windowsHide: true, encoding: 'utf8', timeout: 15000 });
    assert.equal(run.status, index === 0 ? 0 : 9, run.stderr);
    if (index === 0) assert.deepEqual((await readdir(target)).sort(), ['LICENSE.txt', 'python.exe']);
  }
});
