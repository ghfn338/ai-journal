import assert from 'node:assert/strict';
import { generateKeyPairSync, sign } from 'node:crypto';
import { mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, win32 } from 'node:path';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { authFailure, authStatus, checkProtection, publicError, signIn, signOut, withAccess } from './auth.mjs';
import { updateDesktop } from './worker.mjs';

const python = process.env.AI_JOURNAL_TEST_PYTHON;
const root = await mkdtemp(join(tmpdir(), 'ai-journal-desktop-tests-'));

test('SDK and Python publish a selected synthetic project, skip unchanged sources and preserve edits', async () => {
  const events = [];
  const run = options => updateDesktop({ python, root, selected: ['sensor-bench'], ...options },
    event => events.push(event));
  assert.equal(await run(), 0);
  const result = events.at(-1);
  assert.equal(result.type, 'result');
  assert.equal(result.changed, true);
  assert.match(await readFile(result.home, 'utf8'), /Проекты/u);
  const projectIndex = await readFile(join(result.home, '..', 'Проекты.md'), 'utf8');
  assert.match(projectIndex, /Стенд испытаний датчиков/u);
  assert.doesNotMatch(projectIndex, /Учебная мастерская/u);
  assert.deepEqual(events.filter(e => e.type === 'usage').map(e => e.simulated), [true]);

  events.length = 0;
  assert.equal(await run({ fetchResponse: () => assert.fail('Unchanged sources called SDK') }), 0);
  assert.equal(events.at(-1).changed, false);
  assert.ok(!events.some(e => e.stage === 'model'));

  const edited = '# Правка владельца\n';
  await writeFile(result.home, edited);
  events.length = 0;
  assert.equal(await run({ fetchResponse: () => assert.fail('Unchanged sources called SDK') }), 1);
  assert.equal(events.at(-1).code, 'publication_failed');
  assert.equal(await readFile(result.home, 'utf8'), edited);
  console.log('Synthetic Vault:', join(root, 'synthetic-offline', 'AI Journal Vault'));
});

test('forged citation and unapproved project do not advance the checkpoint', async () => {
  const isolated = join(root, 'rejected');
  const events = [];
  await assert.rejects(updateDesktop({ python, root: isolated, selected: ['unassigned'] },
    event => events.push(event)), /approved synthetic projects/);
  const status = await updateDesktop({ python, root: isolated, selected: ['workshop'],
    fetchResponse: async (_, opts) => {
      const data = JSON.parse(opts.body);
      const [snap] = JSON.parse(data.input[0].content.slice('DATA JSON\n'.length)).snapshots;
      const proposal = { operations: [{
        action: 'create', knowledge_id: null, expected_version: null, kind: 'decision',
        status: 'user_decision', review_status: 'unreviewed', content: 'Питание 12 В.',
        title: 'Питание', category: 'Требования', placement: 'assigned',
        source_refs: [{ source_id: snap.source_id, snapshot_id: snap.snapshot_id, author: 'user',
          locator: 0, quote: 'Сфабрикованная цитата' }],
      }], summary: '' };
      const completion = { type: 'response.completed', response: { status: 'completed', output: [{
        type: 'message', role: 'assistant', status: 'completed',
        content: [{ type: 'output_text', text: JSON.stringify(proposal) }],
      }] } };
      return new Response('data: ' + JSON.stringify(completion) + '\n\n',
        { headers: { 'Content-Type': 'text/event-stream' } });
    },
  }, event => events.push(event));
  assert.equal(status, 1);
  assert.equal(events.at(-1).stage, 'validation');
  await assert.rejects(readFile(join(isolated, 'synthetic-offline', 'runtime', 'state.json')), { code: 'ENOENT' });
});

test('DPAPI session reuses registration, rotates refresh and revokes without any network', async () => {
  const profile = join(root, 'profile');
  await checkProtection(profile);
  const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const key = { ...publicKey.export({ format: 'jwk' }), kid: 'fixture' };
  const client = 'oaiapp_synthetic';
  const accesses = [];
  const revocations = [];
  const seenClients = [];
  const session = {
    id_token: '', access_token: 'SYNTHETIC_FIRST_ACCESS', refresh_token: 'SYNTHETIC_FIRST_REFRESH',
    token_type: 'Bearer', expires_in: 30, scope: 'openid offline_access resource.invoke chatgpt.tokens.use.direct',
  };
  function identity() {
    const now = Math.floor(Date.now() / 1000);
    const claims = { iss: 'https://auth.openai.com', sub: 'synthetic-user', aud: client,
      nonce: 'synthetic-nonce', exp: now + 300, iat: now };
    const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
    const header = encode({ alg: 'RS256', kid: 'fixture' }) + '.' + encode(claims);
    return header + '.' + sign('RSA-SHA256', Buffer.from(header), privateKey).toString('base64url');
  }
  const services = {
    async authorize(host, issued) {
      assert.match(host, /^urn:uuid:/);
      seenClients.push(issued);
      return { client, code: 'synthetic-code', verifier: 'synthetic-verifier',
        redirectUri: 'http://127.0.0.1:1455/auth/callback', nonce: 'synthetic-nonce' };
    },
    async discoverProvider() {
      return { jwks_uri: 'https://auth.openai.com/.well-known/jwks.json',
        revocation_endpoint: 'https://auth.openai.com/api/accounts/oauth/revoke' };
    },
    async request(stage, _url, request) {
      if (stage === 'oidc_jwks') return Response.json({ keys: [key] });
      assert.equal(request.body.get('client_id'), client);
      switch (stage) {
        case 'oauth_code_exchange': return Response.json({ ...session, id_token: identity() });
        case 'oauth_refresh':
          assert.equal(request.body.get('refresh_token'), 'SYNTHETIC_FIRST_REFRESH');
          assert.equal(request.body.get('scope'), null);
          return Response.json({ id_token: identity(), access_token: 'SYNTHETIC_NEW_ACCESS',
            refresh_token: 'SYNTHETIC_NEW_REFRESH',
            token_type: 'Bearer', expires_in: 3600 });
        case 'oauth_revoke':
          revocations.push(request.body.get('token'));
          return new Response(null, { status: 200 });
        default: assert.fail(stage);
      }
    },
  };
  assert.deepEqual(await signIn(profile, services), { connected: true, registered: true });
  assert.ok(!(await readFile(join(profile, 'session.dpapi'))).includes(Buffer.from('SYNTHETIC_FIRST_ACCESS')));
  await withAccess(profile, token => accesses.push(token), services);
  await withAccess(profile, token => accesses.push(token), services);
  assert.deepEqual(accesses, ['SYNTHETIC_NEW_ACCESS', 'SYNTHETIC_NEW_ACCESS']);
  assert.deepEqual(await signOut(profile, services), { connected: false, remoteRevoked: true });
  assert.deepEqual(revocations, ['SYNTHETIC_NEW_REFRESH']);
  assert.deepEqual(await authStatus(profile), { connected: false, registered: true });
  await signIn(profile, services);
  assert.deepEqual(seenClients, [undefined, client]);
  assert.equal(publicError(new Error('{"status":429}')), 'usage_limit');
  await signOut(profile, services);
});


function pluginFixture(system, parent, { realpath } = {}) {
  const launches = [];
  let registryReads = 0;
  const fixture = { exports: {} };
  runInNewContext(pluginCode, { module: fixture, process: { env: parent }, URL, Buffer, setTimeout, clearTimeout,
    require: name => {
      if (name === 'obsidian') return { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} };
      if (name === 'electron') return { shell: {} };
      if (name === 'node:path') return win32;
      if (name === 'node:fs') return { realpathSync: { native: realpath } };
      assert.equal(name, 'node:child_process');
      return {
        execFileSync: () => { registryReads++; return JSON.stringify(system); },
        spawn: (_, args, options) => {
          launches.push({ args, env: options.env });
          const child = new EventEmitter();
          child.stdout = new PassThrough();
          queueMicrotask(() => {
            child.stdout.end('{"type":"failure","code":"request_failed"}\n');
            child.emit('close', 1);
          });
          return child;
        },
      };
    },
  });
  const plugin = new fixture.exports();
  plugin.settings = { root: 'C:\\AIJournal', node: 'C:\\node.exe', python: 'C:\\python.exe', selected: [] };
  plugin.resolveRuntime = async () => ({ root: plugin.settings.root, node: plugin.settings.node, python: plugin.settings.python });
  return { plugin, launches, registryReads: () => registryReads };
}

const pluginCode = await readFile(new URL('./main.js', import.meta.url), 'utf8');

test('automatic discovery skips unsupported versions and accepts a compatible PATH install', async () => {
  const fixture = { exports: {} };
  const probes = [];
  const available = new Map([
    ['C:\\Old\\node.exe', 'v20.18.0'], ['C:\\Runtimes\\node.exe', 'v26.13.0'],
    ['C:\\Old\\python.exe', '3.12.8'], ['C:\\Runtimes\\python.exe', '3.13.3'],
  ]);
  const bundle = 'C:\\Vault\\.obsidian\\plugins\\ai-journal\\bundle';
  runInNewContext(pluginCode, { module: fixture, process: { env: { PATH: 'C:\\Old;C:\\Runtimes' } },
    require: name => {
      if (name === 'obsidian') return { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} };
      if (name === 'electron') return {};
      if (name === 'node:path') return win32;
      if (name === 'node:fs') return {
        realpathSync: { native: value => value },
        statSync: value => ({ isFile: () => value.startsWith(bundle + '\\') || available.has(value) }),
      };
      assert.equal(name, 'node:child_process');
      return { execFile: (exe, args, options, callback) => {
        probes.push({ exe, args, options });
        callback(null, available.get(exe));
      } };
    } });
  const plugin = new fixture.exports();
  plugin.app = { vault: { adapter: { getBasePath: () => 'C:\\Vault' } } };
  plugin.settings = {};
  const resolved = await plugin.runtime();
  assert.equal(resolved.root, bundle);
  assert.equal(resolved.node, 'C:\\Runtimes\\node.exe');
  assert.equal(resolved.python, 'C:\\Runtimes\\python.exe');
  assert.equal(probes.length, 4);
  assert.ok(probes.every(probe => probe.options.timeout === 3000 && probe.options.maxBuffer === 4096));
  assert.ok(probes.filter(probe => probe.exe.endsWith('\\node.exe')).every(probe => probe.args[0] === '--use-env-proxy'));
  available.delete('C:\\Runtimes\\python.exe');
  await assert.rejects(plugin.runtime(true), { code: 'python_unavailable' });
  available.set('C:\\Backup\\python.exe', '3.14.1');
  plugin.settings.python = 'C:\\Backup\\python.exe';
  await assert.rejects(plugin.runtime(true), { code: 'python_unavailable' });
});

test('a freshly installed ZIP runs the local dependency check without manual paths', async () => {
  const { execFile, execFileSync, spawn } = await import('node:child_process');
  const fs = await import('node:fs');
  const path = await import('node:path');
  const { fileURLToPath } = await import('node:url');
  const repo = fileURLToPath(new URL('../', import.meta.url));
  const scratch = await mkdtemp(join(tmpdir(), 'ai-journal-package-'));
  const outfile = join(scratch, 'ai-journal.zip');
  const target = join(scratch, 'Clean Vault', '.obsidian', 'plugins');
  execFileSync(python, ['-B', '-m', 'tools.build_plugin', outfile], { cwd: repo });
  execFileSync(python, ['-B', '-m', 'zipfile', '-e', outfile, target]);
  const installed = await readFile(join(target, 'ai-journal', 'main.js'), 'utf8');
  const fixture = { exports: {} };
  const isolatedEnv = { ...process.env, LOCALAPPDATA: scratch,
    PATH: [path.dirname(process.execPath), path.dirname(python)].join(path.delimiter) };
  runInNewContext(installed, { module: fixture, process: { env: isolatedEnv }, URL, Buffer, setTimeout, clearTimeout,
    require: name => {
      if (name === 'obsidian') return { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} };
      if (name === 'electron') return {};
      if (name === 'node:path') return path.default;
      if (name === 'node:fs') return fs;
      assert.equal(name, 'node:child_process');
      return { execFile, execFileSync, spawn };
    } });
  const plugin = new fixture.exports();
  plugin.app = { vault: { configDir: '.obsidian', adapter: { getBasePath: () => join(scratch, 'Clean Vault') } } };
  plugin.settings = { selected: [] };
  const results = [];
  assert.equal(await plugin.execute('check', value => results.push(value)), 0);
  assert.deepEqual(JSON.parse(JSON.stringify(results)), [{ type: 'dependencies', ready: true }]);
  plugin.settings.selected = ['sensor-bench'];
  const events = [];
  assert.equal(await plugin.execute('run-offline', value => events.push(value)), 0);
  assert.ok(events.some(event => event.type === 'usage' && event.simulated === true));
  assert.equal(events.at(-1).type, 'result');
  assert.equal(path.basename(events.at(-1).home), 'AI Journal.md');
  assert.match(await readFile(events.at(-1).home, 'utf8'), /\[Проекты\]/u);
  const review = [];
  const reviewInput = { action: 'list', scope: 'offline', host_vault: null };
  assert.equal(await plugin.execute('review-local', event => review.push(event), reviewInput), 0);
  assert.deepEqual(JSON.parse(JSON.stringify(review)), [{ type: 'review_page', items: [], total: 0 }]);
});

test('login propagates the Windows proxy to Node when Obsidian has no proxy environment', async () => {
  const testPlugin = pluginFixture({ enabled: true, server: '127.0.0.1:10809', pac: false },
    { SystemRoot: 'C:\\Windows', OPENAI_API_KEY: 'SYNTHETIC_MUST_NOT_PASS' });
  const events = [];
  assert.equal(await testPlugin.plugin.execute('login', event => events.push(event)), 1);
  assert.equal(testPlugin.registryReads(), 1);
  assert.equal(testPlugin.launches[0].args[0], '--use-env-proxy');
  assert.equal(testPlugin.launches[0].env.HTTPS_PROXY, 'http://127.0.0.1:10809');
  assert.match(testPlugin.launches[0].env.NO_PROXY, /localhost,127\.0\.0\.1/);
  assert.equal(testPlugin.launches[0].env.OPENAI_API_KEY, undefined);
  assert.equal(events[0].proxy, 'windows');
  await testPlugin.plugin.execute('check', () => {});
  assert.equal(testPlugin.registryReads(), 1);
  assert.equal(testPlugin.launches[1].env.HTTPS_PROXY, undefined);
});

test('explicit HTTPS proxy wins and unsupported Windows proxy fails before Node starts', async () => {
  const explicit = pluginFixture({ pac: true },
    { SystemRoot: 'C:\\Windows', https_proxy: 'http://localhost:9841', NO_PROXY: '.test' });
  await explicit.plugin.execute('login', () => {});
  assert.equal(explicit.registryReads(), 0);
  assert.equal(explicit.launches[0].env.HTTPS_PROXY, 'http://localhost:9841');
  assert.match(explicit.launches[0].env.NO_PROXY, /^\.test,localhost/);
  for (const settings of [
    { pac: true },
    { enabled: true, server: 'socks=127.0.0.1:10808' },
    { enabled: true, server: 'http://user:password@localhost:10809' },
  ]) {
    const unsupported = pluginFixture(settings, { SystemRoot: 'C:\\Windows' });
    await assert.rejects(unsupported.plugin.execute('login', () => {}), { code: 'proxy_unsupported' });
    assert.equal(unsupported.launches.length, 0);
  }
  const separate = pluginFixture({ enabled: true, server: 'http=127.0.0.1:1111;https=127.0.0.1:2222',
    exclude: '<local>;*.test' }, { SystemRoot: 'C:\\Windows' });
  await separate.plugin.execute('login', () => {});
  assert.equal(separate.launches[0].env.HTTPS_PROXY, 'http://127.0.0.1:2222');
  assert.equal(separate.launches[0].env.HTTP_PROXY, 'http://127.0.0.1:1111');
  assert.match(separate.launches[0].env.NO_PROXY, /^\*\.test,localhost/);
});

test('OIDC rejection reports stage, HTTP status and safe metadata before browser or registration', async () => {
  const { providerError, discovery } = await import('../research/siwc_transport.mjs');
  const diagnostic = await providerError('oidc_discovery', 'GET', discovery, new Response(
    '<html>SYNTHETIC_SECRET</html>', { status: 403, headers: {
      'content-type': 'text/html', 'x-request-id': 'req_test_discovery',
    } }));
  const services = { discoverProvider: async () => { throw diagnostic; },
    authorize: () => assert.fail('Browser or registration started after failed discovery') };
  await assert.rejects(signIn(join(root, 'discovery-failure'), services), error => {
    const event = authFailure(error);
    assert.deepEqual(event, { code: 'request_failed', auth: { stage: 'oidc_discovery',
      kind: 'html_response', status: 403, request_id: 'req_test_discovery' } });
    assert.doesNotMatch(JSON.stringify(event), /SYNTHETIC_SECRET/);
    return true;
  });
});


test('new cloud trial fixture has a stable independent checkpoint and skips the second request', async () => {
  const isolated = join(root, 'cloud-trial-fixture');
  const selected = ['coolant-pump-trial'];
  const events = [];
  const run = (projects, fetchResponse) => updateDesktop({ python, root: isolated, selected: projects,
    fetchResponse }, event => events.push(event));
  await assert.rejects(run(['sensor-bench', ...selected]), /Select the pump trial by itself/);
  assert.equal(await run(['sensor-bench']), 0);
  events.length = 0;
  assert.equal(await run(selected), 0);
  assert.equal(events.filter(event => event.type === 'usage').length, 1);
  const daily = await readFile(join(events.at(-1).home, '..', 'Проекты.md'), 'utf8');
  assert.match(daily, /Испытание насоса/u);
  assert.match(daily, /Стенд испытаний датчиков/u);
  events.length = 0;
  assert.equal(await run(selected, () => assert.fail('Unchanged trial fixture called SDK')), 0);
  assert.equal(events.at(-1).changed, false);
  assert.equal(events.filter(event => event.type === 'usage').length, 0);
});


test('Obsidian opens the cloud home by its path inside the active synthetic Vault', async () => {
  const base = 'C:\\Local';
  const active = join(base, 'AIJournal-Desktop', 'synthetic-offline', 'AI Journal Vault');
  const vaultPath = win32.normalize(active);
  const home = 'Облачное испытание/AI Journal.md';
  const cloud = win32.join(vaultPath, home);
  const { plugin } = pluginFixture({}, { LOCALAPPDATA: base }, {
    realpath: file => {
      if (![base, vaultPath, cloud].includes(file)) throw new Error('Not found');
      return file;
    },
  });
  const note = { path: home };
  let indexed = false;
  const opened = [];
  plugin.app = {
    vault: { adapter: { getBasePath: () => vaultPath },
      getFileByPath: relative => indexed && relative === home ? note : null },
    workspace: { getLeaf: () => ({ openFile: file => opened.push(file) }) },
  };
  assert.equal(plugin.matchesHome(cloud, home), true);
  assert.equal(plugin.matchesHome(win32.join(base, 'another', 'AI Journal.md'), home), false);
  assert.equal(await plugin.findHome(home), null);
  indexed = true;
  assert.equal(await plugin.openHome(), true);
  assert.deepEqual(opened, [note]);
  assert.equal(await plugin.findHome('../AI Journal.md'), null);
});


test('real transport waits for the matching approval and exposes only consent counts', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  for (const decision of ['cancel', 'wrong-id', 'approve']) {
    const stage = [];
    let calls = 0;
    const frame = { type: 'propose', instructions: 'safe instructions',
      schema: {}, context: 'SYNTHETIC_CONTEXT', verified_chats: 2, changed_chats: 1, export_bytes: 400 };
    let fakeChild;
    async function* fixture() {
      yield { type: 'batch_plan', planned_requests: 2, round_requests: 2,
        verified_chats: 2, changed_chats: 1, export_bytes: 400, approx_input_tokens: 2000, approx_round_tokens: 2000 };
      if (decision === 'approve') {
        yield frame;
        yield frame;
      }
      yield { type: 'result', changed: true };
      fakeChild.emit('close', 0);
    }
    let consent;
    const control = { next: async () => {
      assert.equal(calls, 0);
      return { value: { id: decision === 'wrong-id' ? 'stale' : consent.id, approved: decision !== 'cancel' } };
    } };
    const exit = await realTrial({ python, root, catalog: false, repository: root, env: process.env,
      frames: fixture, control, emit: event => {
        stage.push(event);
        if (event.type === 'consent') consent = event;
      }, sendRequest: async input => {
        calls++;
        assert.equal(input[0].content, 'DATA JSON\nSYNTHETIC_CONTEXT');
        return '{}';
      }, spawnWorker: () => {
        const child = new EventEmitter();
        child.stdin = new PassThrough();
        child.stdout = new PassThrough();
        child.exitCode = 0;
        child.stdin.resume();
        fakeChild = child;
        return child;
      } }, {});
    assert.equal(calls, decision === 'approve' ? 2 : 0);
    assert.equal(exit, decision === 'approve' ? 0 : 1);
    assert.equal(consent.changed_chats, 1);
    assert.ok(consent.round_requests === 2 && consent.approx_input_tokens > 0);
    assert.doesNotMatch(JSON.stringify(stage), /SYNTHETIC_CONTEXT/);
  }
});


test('series gates pause, resume, stop and provider quota after one scoped confirmation', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const { frames } = await import('./worker.mjs');
  const { ResponseDiagnostic } = await import('../research/siwc_transport.mjs');
  for (const mode of ['all', 'limited', 'stop', 'quota']) {
    const controls = new PassThrough();
    let consent;
    let offered = 0;
    let requests = 0;
    let saved = 0;
    let ready = 0;
    const events = [];
    const plan = mode === 'limited' ? 2 : 5;
    const frame = (stream, item) => stream.write(JSON.stringify(item) + '\n');
    const command = (name, id = consent.id) => frame(controls, { id, command: name });
    function spawnWorker(_python, args) {
      assert.equal(args[args.indexOf('--series-limit') + 1], mode === 'limited' ? '2' : 'all');
      const child = Object.assign(new EventEmitter(), { stdin: new PassThrough(), stdout: new PassThrough(),
        exitCode: null, signalCode: null });
      function finish(event, status) {
        frame(child.stdout, event);
        child.stdout.end();
        child.exitCode = status;
        child.emit('close', status);
      }
      function gate() {
        if (saved === plan) {
          finish({ type: 'result', changed: true, committed_batches: saved, remaining_batches: 5 - saved }, 0);
          return;
        }
        frame(child.stdout, { type: 'batch_ready', number: ++ready });
      }
      void (async () => {
        const input = frames(child.stdin);
        const initial = (await input.next()).value;
        assert.equal(initial.project, 'approved-project');
        frame(child.stdout, { type: 'batch_plan', round_requests: plan, planned_requests: 5, project_name: 'Demo' });
        assert.deepEqual((await input.next()).value, { continue: true });
        while (true) {
          gate();
          if (saved === plan) break;
          if (!(await input.next()).value?.continue) {
            finish({ type: 'result', stopped: true, committed_batches: saved, remaining_batches: 5 - saved }, 0);
            break;
          }
          offered++;
          const context = mode === 'all' ? JSON.stringify({text: 'x'.repeat(90 * 1024)}) : '{}';
          frame(child.stdout, { type: 'propose', instructions: 'instructions', context, schema: {} });
          if (!(await input.next()).value?.text) {
            finish({ type: 'failure', committed_batches: saved, remaining_batches: 5 - saved }, 1);
            break;
          }
          saved++;
          frame(child.stdout, { type: 'batch_progress', completed: saved, remaining: 5 - saved });
        }
      })().catch(error => { child.stdout.destroy(error); child.exitCode = 1; child.emit('close', 1); });
      return child;
    }
    const exit = await realTrial({ python, root, series: true, requestLimit: mode === 'limited' ? 2 : null,
      repository: root, env: process.env, frames, control: frames(controls), spawnWorker,
      emit: event => {
        events.push(event);
        if (event.type === 'consent') {
          consent = event;
          frame(controls, { id: consent.id, approved: true });
        }
        if (event.type === 'series_paused') {
          assert.equal(requests, 1);
          command('resume', 'stale-consent');
          setImmediate(() => {
            assert.equal(requests, 1);
            command(mode === 'stop' ? 'stop' : 'resume');
          });
        }
      },
      sendRequest: async () => {
        requests++;
        if (requests === 1 && (mode === 'all' || mode === 'stop')) {
          command('pause');
          await new Promise(resolve => setImmediate(resolve));
        }
        if (requests === 2 && mode === 'quota') {
          throw new ResponseDiagnostic(JSON.stringify({ status: 429, code: 'subscription_sharing_usage_limit_exceeded' }));
        }
        return '{}';
      } }, { project: 'approved-project' });
    controls.end();
    assert.equal(events.filter(e => e.type === 'consent').length, 1);
    assert.equal(events.filter(e => e.type === 'series_paused').length, ['all', 'stop'].includes(mode) ? 1 : 0);
    assert.equal(events.filter(e => e.type === 'series_resumed').length, mode === 'all' ? 1 : 0);
    assert.equal(exit, mode === 'quota' ? 1 : 0);
    assert.equal(offered, requests);
    assert.equal(requests, mode === 'stop' ? 1 : plan === 2 || mode === 'quota' ? 2 : 5);
    assert.equal(events.at(-1).committed_batches, ['stop', 'quota'].includes(mode) ? 1 : plan);
    if (mode === 'quota') assert.equal(events.at(-1).code, 'usage_limit');
    if (mode === 'stop') assert.ok(events.at(-1).stopped);
  }
});

test('series window shows committed progress and sums reported token usage', async () => {
  for (const scope of [null, ['11111111-1111-4111-8111-111111111111']]) {
    let dialog;
    const ctx = { module: { exports: {} }, require: name => name === 'obsidian' ? {
      Plugin: class {}, PluginSettingTab: class {}, Setting: class {},
      Modal: class { constructor(app) { this.app = app; } open() { dialog = this; } close() {} },
    } : {} };
    runInNewContext(pluginCode + '\nObject.assign(globalThis, { JournalWindow });', ctx);
    const node = () => ({ setText(text) { this.text = text; } });
    const control = { setButtonText() { return this; }, setDisabled() { return this; } };
    const entries = [];
    const commands = [];
    const plugin = { app: {}, settings: { real: { project: 'approved-project', account: 'trial', chat_ids: scope } }, isTestVault: () => true,
      matchesHome: () => true, findHome: async () => true,
      execute: async (action, emit, input) => {
        assert.equal(action, 'run-real-series');
        assert.equal(input.request_limit, 2);
        emit({ type: 'consent', id: 'one-approval', project_name: 'Стенд', round_requests: 2, planned_requests: 5 },
          command => commands.push(command));
        dialog.finish(true);
        emit({ type: 'usage', usage: { input: 17, output: 4, total: 21 } });
        emit({ type: 'batch_progress', completed: 1, remaining: 4 });
        emit({ type: 'series_paused' });
        assert.equal(window.seriesState, 'paused');
        window.togglePause();
        assert.equal(window.seriesState, 'resuming');
        window.togglePause();
        emit({ type: 'series_resumed' });
        assert.equal(window.seriesState, 'running');
        emit({ type: 'usage', usage: { input: 9, output: 4, total: 13 } });
        emit({ type: 'batch_progress', completed: 2, remaining: 3 });
        emit({ type: 'result', changed: true, committed_batches: 2, remaining_batches: 3, home: 'ai-journal' });
        return 0;
      } };
    const window = new ctx.JournalWindow(plugin);
    Object.assign(window, { project: node(), counts: node(), estimate: node(), stage: node(), status: node(), tokens: node(), meter: {},
      controls: { settingEl: {} }, pauseButton: control,
      progress: { empty() {}, createEl: (_, { text }) => entries.push(text) } });
    await window.run('run-real-series', 2);
    assert.equal(window.project.text, 'Стенд');
    assert.equal(window.meter.value, 2);
    assert.equal(window.meter.max, 2);
    assert.match(window.counts.text, /2 из 2/u);
    assert.match(window.estimate.text, scope === null ? /Оценка оставшихся запросов по проекту: 3/u
      : /Оценка оставшихся запросов для выбранных переписок: 3/u);
    assert.equal(window.seriesState, 'idle');
    assert.match(window.tokens.text, /вход: 26 · выход: 8$/u);
    assert.match(window.status.text, /Выполнен выбранный объём/u);
    assert.equal(commands[1].id, 'one-approval');
    assert.equal(commands[1].command, 'resume');
    assert.equal(commands.length, 2);
  }
});

test('Desktop SDK accepts 128 KiB and rejects one extra byte', async () => {
  const { loadSdk, sdkProbe, sdkRequest, desktopRequestLimit, responsesUrl } = await import('../research/siwc_transport.mjs');
  const client = await loadSdk();
  const model = 'gpt-6.2-sol';
  const schema = { type: 'object', properties: {}, required: [], additionalProperties: false };
  const instructions = 'Synthetic test.';
  const payload = [{ role: 'user', content: '' }];
  const baseline = Buffer.byteLength(JSON.stringify(sdkRequest(model, payload, { instructions, schema })));
  payload[0].content = 'x'.repeat(desktopRequestLimit - baseline);
  let fetches = 0;
  const reply = { type: 'response.completed', response: { model, status: 'completed', output: [
    { type: 'message', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text: '{}' }] },
  ] } };
  const fetchResponse = async (url, opts) => {
    fetches++;
    assert.equal(String(url), responsesUrl);
    assert.equal(Buffer.byteLength(opts.body), desktopRequestLimit);
    return new Response('data: ' + JSON.stringify(reply) + '\n\n', {
      headers: { 'Content-Type': 'text/event-stream' },
    });
  };
  const send = (requestLimitBytes) => sdkProbe(client, 'TEST', model, payload, {
    instructions, schema, requestLimitBytes, fetchResponse, onComplete: () => {},
  });
  await assert.rejects(send(), /64 KiB/);
  assert.equal(await send(desktopRequestLimit), '{}');
  payload[0].content += 'x';
  await assert.rejects(send(desktopRequestLimit), /128 KiB/);
  assert.equal(fetches, 1);
});

test('the update summary reads confirmed runs and opens the published diary', async () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian'
    ? { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} } : {} };
  runInNewContext(pluginCode + '\nglobalThis.JournalWindow = JournalWindow;', ctx);
  const runs = new Set(['a'.repeat(32), 'b'.repeat(32)]);
  const items = [];
  let click;
  let opened;
  const window = Object.create(ctx.JournalWindow.prototype);
  window.close = () => {};
  window.summary = { createEl(tag, { text }) {
    items.push(text);
    return { addEventListener(name, callback) { if (name === 'click') click = callback; } };
  } };
  window.plugin = {
    execute: async (action, handler, ids) => {
      assert.equal(action, 'summarize-real');
      assert.deepEqual([...ids], [...runs]);
      handler({ type: 'committed_summary', days: ['2026-12-19'], published: true,
        groups: { created: { count: 2, titles: ['Условия испытания'] },
          revised: { count: 1, titles: ['Порог'] }, attention: { count: 0, titles: [] } } });
      return 0;
    },
    openDiary: async day => { opened = day; return true; },
  };
  await window.showCommittedSummary(runs);
  assert.ok(items.includes('Новые знания · 2 — Условия испытания'));
  assert.ok(items.includes('Обновления · 1 — Порог'));
  await click();
  assert.equal(opened, '2026-12-19');
});

test('a compatible local ChatBridge is offered without changing source selection', async () => {
  const base = 'C:\\Local';
  const host = 'C:\\CommonVault';
  const home = 'AI Journal/AI Journal.md';
  const daily = 'AI Journal/Дневник/2026-12-19.md';
  const { plugin } = pluginFixture({}, { LOCALAPPDATA: base }, { realpath: file => file });
  plugin.app = {
    vault: { adapter: { getBasePath: () => host },
      getFileByPath: value => [home, daily].includes(value) ? { path: value } : null },
    workspace: { getLeaf: () => ({ openFile: file => opened.push(file.path) }) },
  };
  const opened = [];
  const previous = { vault: 'C:\\ExistingSource', project: 'existing' };
  plugin.settings.real = previous;
  let compatible = true;
  plugin.execute = async (action, emit, options) => {
    assert.equal(action, 'catalog-real');
    assert.equal(options.vault, host);
    emit({ type: 'catalog', accounts: [{ projects: [{ id: 'project' }],
      ...(!compatible ? { source_issue: 'raw_overlaps_journal' } : {}) }] });
    return 0;
  };
  assert.equal(plugin.hostVault(), host);
  assert.equal(await plugin.discoverChatBridge(host), true);
  assert.equal(plugin.settings.real, previous);
  compatible = false;
  assert.equal(await plugin.discoverChatBridge(host), false);
  assert.equal(plugin.matchesHome(win32.join(host, home), home, true), true);
  assert.equal(plugin.matchesHome(win32.join(host, 'AI Journal.md'), 'AI Journal.md', true), false);
  assert.equal(await plugin.openHome(), true);
  assert.equal(await plugin.openDiary('2026-12-19'), true);
  assert.equal(await plugin.openDiary('../outside'), false);
  assert.deepEqual(opened, [home, daily]);
});

test('real pilot uses a native folder picker and gives safe version and vault diagnostics', async () => {
  const base = 'C:\\Windows';
  const selected = 'C:\\Локальный Vault';
  const ctx = { module: { exports: {} }, process: { env: { SystemRoot: base } }, URL,
    require: name => {
      if (name === 'obsidian') return { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} };
      if (name === 'node:path') return win32;
      if (name === 'node:child_process') return { execFile: (exe, args, options, callback) => {
        assert.equal(exe, win32.join(base, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'));
        assert.ok(args.includes('-STA'));
        assert.match(args.at(-1), /FolderBrowserDialog/);
        assert.equal(options.encoding, 'utf8');
        callback(null, selected);
      } };
      return {};
    } };
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { pickWindowsFolder, trialFailure });', ctx);
  assert.equal(await ctx.pickWindowsFolder(), selected);
  assert.match(ctx.trialFailure({ issues: { unsupported_chatbridge_version: 1 },
    detected_version: '0.99.1', supported_versions: ['0.65.6', 'SYNTHETIC_SECRET'] }), /0\.99\.1.*0\.65\.6/u);
  assert.doesNotMatch(ctx.trialFailure({ issues: { unsupported_chatbridge_version: 1 },
    detected_version: 'SYNTHETIC_SECRET' }), /SYNTHETIC_SECRET/);
  assert.match(ctx.trialFailure({ issues: { chatbridge_not_installed: 1 } }), /корневую папку Vault/u);
});


test('one-request preview rejects a changed payload and permits exactly one matching request', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const passwordLikeMarker = 'SYNTHETIC_VISIBLE_FOR_REVIEW';
  const proposal = { instructions: 'Test instructions', schema: {}, context: JSON.stringify({
    snapshots: [{ snapshot_id: 'synthetic', messages: [{ author: 'user', locator: 0, content: passwordLikeMarker }] }],
    previous_chat_context: 'Synthetic context', knowledge: [],
  }) };
  for (const decision of ['cancel', 'changed', 'matched']) {
    let consent;
    let fakeChild;
    let calls = 0;
    const events = [];
    async function* fixture() {
      yield { type: 'batch_plan', planned_requests: 12, round_requests: 1, preview: proposal };
      if (decision !== 'cancel') yield { type: 'propose', ...proposal,
        ...(decision === 'changed' ? { instructions: 'Changed after review' } : {}) };
      yield { type: decision === 'matched' ? 'result' : 'failure', code: 'update_failed' };
      fakeChild.emit('close', 0);
    }
    await realTrial({ python, root, catalog: false, previewOne: true, repository: root, env: process.env,
      frames: fixture, control: { next: async () => {
        assert.equal(calls, 0);
        return { value: { id: consent.id, approved: decision !== 'cancel' } };
      } }, emit: event => {
        events.push(event);
        if (event.type === 'consent') consent = event;
      }, sendRequest: async () => { calls++; return '{}'; },
      spawnWorker: (_, args) => {
        assert.ok(args.includes('--preview-one'));
        fakeChild = Object.assign(new EventEmitter(),
          { stdin: new PassThrough(), stdout: new PassThrough(), exitCode: 0 });
        fakeChild.stdin.resume();
        return fakeChild;
      } }, {});
    assert.equal(consent.round_requests, 1);
    const request = JSON.parse(consent.preview.request);
    assert.equal(Buffer.byteLength(consent.preview.request), consent.preview.size);
    assert.deepEqual(request.tools, []);
    assert.equal(request.instructions, proposal.instructions);
    assert.deepEqual(request.text.format.schema, proposal.schema);
    assert.equal(request.input[0].content, 'DATA JSON\n' + proposal.context);
    assert.equal(JSON.parse(request.input[0].content.slice(10)).snapshots[0].messages[0].content, passwordLikeMarker);
    assert.equal(calls, decision === 'matched' ? 1 : 0);
    if (decision === 'changed') assert.equal(events.at(-1).code, 'preview_changed');
  }
});


test('worker reports a post-result exit separately from SDK or validation errors', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const events = [];
  let worker;
  async function* frames() {
    yield { type: 'batch_started', run_id: 'a'.repeat(32) };
    yield { type: 'batch_progress', completed: 1, remaining: 4 };
    yield { type: 'result', home: 'synthetic-local', changed: true, committed_batches: 1, remaining_batches: 4 };
    worker.emit('close', 7);
  }
  const code = await realTrial({ python, root, catalog: false, repository: root, env: process.env, frames,
    emit: event => events.push(event), sendRequest: () => assert.fail('Status replay must not send'),
    spawnWorker: () => {
      worker = Object.assign(new EventEmitter(),
        { stdin: new PassThrough(), stdout: new PassThrough(), exitCode: 7 });
      worker.stdin.resume();
      return worker;
    } }, {});
  assert.equal(code, 1);
  assert.deepEqual(events.at(-1), { type: 'failure', home: 'synthetic-local', changed: true,
    committed_batches: 1, remaining_batches: 4, code: 'worker_exit_after_result', exit_status: 7 });
});

test('renderer reports a verified commit and publication after losing the final event', async () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian'
    ? { Plugin: class {}, PluginSettingTab: class {}, Modal: class {}, Setting: class {} } : {} };
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { JournalWindow });', ctx);
  const lines = [];
  const id = 'a'.repeat(32);
  const receiver = {
    plugin: {
      execute: async (action, emit, options) => {
        assert.equal(action, 'inspect-real');
        assert.equal(options.run_id, id);
        emit({ type: 'inspection', run_id: id, committed: true, published: true, home: 'synthetic-local',
          metrics: { elapsed_ms: 123, usage: { input: 11, output: 3, total: 14 } } });
        return 0;
      },
      matchesHome: () => true,
      findHome: async () => true,
    },
    status: { setText: text => lines.push(text) }, progress: { createEl: (_, { text }) => lines.push(text) },
  };
  assert.equal(await ctx.JournalWindow.prototype.reconcile.call(receiver, id, 'Рабочий процесс потерял итог.'), true);
  assert.match(lines[0], /Порция зафиксирована.*Страница доступна/u);
  assert.match(lines[1], /123 мс.*вход 11.*выход 3.*всего 14/u);
});


test('desktop failure reports only the measured SSE size, limit and safe stage', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const { ResponseDiagnostic } = await import('../research/siwc_transport.mjs');
  let worker;
  let consent;
  const events = [];
  async function* wire() {
    yield { type: 'batch_plan', planned_requests: 1, round_requests: 1 };
    yield { type: 'propose', context: '{}', instructions: 'synthetic', schema: {} };
    yield { type: 'failure', code: 'proposal_invalid', committed_batches: 0 };
    worker.emit('close', 1);
  }
  const exit = await realTrial({ python, root, catalog: false, repository: root, env: process.env,
    frames: wire, emit: event => { events.push(event); if (event.type === 'consent') consent = event; },
    control: { next: async () => ({ value: { id: consent.id, approved: true } }) },
    sendRequest: async () => {
      throw new ResponseDiagnostic(JSON.stringify({ kind: 'sdk_sse_too_large', status: 200,
        size: { scope: 'sse_stream', observed_bytes: 4194400, limit_bytes: 4194304, complete: false },
        description: 'SYNTHETIC_SECRET' }));
    },
    spawnWorker: () => {
      worker = Object.assign(new EventEmitter(),
        { stdin: new PassThrough(), stdout: new PassThrough(), exitCode: 1 });
      worker.stdin.resume();
      return worker;
    } }, {});
  assert.equal(exit, 1);
  const last = events.at(-1);
  assert.equal(last.http_status, 200);
  assert.equal(last.model_kind, 'sdk_sse_too_large');
  assert.deepEqual(last.response_size, { scope: 'sse_stream', observed_bytes: 4194400,
    limit_bytes: 4194304, complete: false });
  assert.doesNotMatch(JSON.stringify(events), /SYNTHETIC_SECRET/);
});


test('real timeout diagnostic keeps the distinct deadline and event counters', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const { ResponseDiagnostic } = await import('../research/siwc_transport.mjs');
  let worker;
  let consent;
  const out = [];
  async function* wire() {
    yield { type: 'batch_plan', planned_requests: 1, round_requests: 1, project_name: 'Личка' };
    yield { type: 'propose', context: '{}', instructions: 'synthetic', schema: {} };
    yield { type: 'failure', code: 'proposal_invalid', committed_batches: 0 };
    worker.emit('close', 1);
  }
  await realTrial({ python, root, catalog: false, repository: root, env: process.env, frames: wire,
    emit: event => { out.push(event); if (event.type === 'consent') consent = event; },
    control: { next: async () => ({ value: { id: consent.id, approved: true } }) },
    sendRequest: async () => {
      throw new ResponseDiagnostic(JSON.stringify({ kind: 'sdk_timeout', status: 200,
        event_count: 12, sse_bytes: 8192, description: 'SYNTHETIC_SECRET',
        timeout: { scope: 'sse_idle', limit_ms: 120_000, elapsed_ms: 147_500, since_last_event_ms: 120_001 },
      }));
    },
    spawnWorker: () => {
      worker = Object.assign(new EventEmitter(),
        { stdin: new PassThrough(), stdout: new PassThrough(), exitCode: 1 });
      worker.stdin.resume();
      return worker;
    } }, {});
  assert.equal(consent.project_name, 'Личка');
  assert.deepEqual(out.at(-1).timeout, { scope: 'sse_idle', limit_ms: 120_000, elapsed_ms: 147_500,
    since_last_event_ms: 120_001, events: 12, sse_bytes: 8192 });
  assert.doesNotMatch(JSON.stringify(out), /SYNTHETIC_SECRET/);
});


test('real trial forwards bounded SSE failure metadata to Python and the interface', async () => {
  const { realTrial } = await import('./real_worker.mjs');
  const { ResponseDiagnostic } = await import('../research/siwc_transport.mjs');
  let worker;
  let consent;
  let inbound = '';
  const out = [];
  async function* wire() {
    yield { type: 'batch_plan', planned_requests: 2, round_requests: 2 };
    yield { type: 'propose', context: '{}', instructions: 'synthetic', schema: {} };
    yield { type: 'failure', committed_batches: 0, remaining_batches: 2 };
    worker.emit('close', 1);
  }
  const expected = { kind: 'sdk_transport_error', http_status: 200, stage: 'sse_stream', elapsed_ms: 7700,
    events: 3, sse_bytes: 812, network_code: 'UND_ERR_SOCKET', terminal_event: null,
    event_types: ['response.created', 'response.in_progress', 'unknown:012345abcdef'] };
  const code = await realTrial({ python, root, catalog: false, repository: root, env: process.env,
    frames: wire, emit: event => { out.push(event); if (event.type === 'consent') consent = event; },
    control: { next: async () => ({ value: { id: consent.id, approved: true } }) },
    sendRequest: async () => {
      throw new ResponseDiagnostic(JSON.stringify({ kind: expected.kind, status: 200,
        event_count: 3, sse_bytes: 812, event_types: [...expected.event_types, 'SYNTHETIC_SECRET'],
        connection: { stage: 'sse_stream', elapsed_ms: 7700, network_code: 'UND_ERR_SOCKET', terminal_event: null },
        description: 'SYNTHETIC_SECRET' }));
    },
    spawnWorker: () => {
      worker = Object.assign(new EventEmitter(),
        { stdin: new PassThrough(), stdout: new PassThrough(), exitCode: 1 });
      worker.stdin.on('data', chunk => { inbound += chunk.toString(); });
      return worker;
    } }, {});
  assert.equal(code, 1);
  assert.equal(out.at(-1).remaining_batches, 2);
  assert.deepEqual(out.at(-1).transport_failure, expected);
  assert.deepEqual(JSON.parse(inbound.trim().split('\n').at(-1)), { transport_failure: expected });
  assert.doesNotMatch(JSON.stringify(out) + inbound, /SYNTHETIC_SECRET/);
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian'
    ? { Plugin: class {}, PluginSettingTab: class {}, Modal: class {}, Setting: class {} } : {} };
  runInNewContext(pluginCode + '\nglobalThis.message = trialFailure;', ctx);
  assert.match(ctx.message(out.at(-1)), /HTTP 200.*7700 мс.*3 событий и 812 байт.*UND_ERR_SOCKET.*Терминальное событие не получено/u);
});

test('Obsidian shows a specific validation failure and safe positions', () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian'
    ? { Plugin: class {}, PluginSettingTab: class {}, Modal: class {}, Setting: class {} } : {} };
  runInNewContext(pluginCode + '\nglobalThis.message = trialFailure;', ctx);
  const text = ctx.message({ code: 'proposal_rejected', stage: 'validation',
    validation: { operation: 2, reference: 3, reason: 'quote_not_verbatim', message: 'SYNTHETIC_PRIVATE_QUOTE' } });
  assert.match(text, /Операция 2, ссылка 3.*Цитата не встречается дословно/u);
  assert.doesNotMatch(text, /SYNTHETIC_PRIVATE_QUOTE/);
  assert.match(ctx.message({ code: 'proposal_rejected',
    validation: { operation: 1, reason: 'version_mismatch' } }), /Версия записи не совпадает/u);
});


test('published note navigation accepts managed paths and rejects path traversal', async () => {
  const host = 'C:/Vault';
  const note = 'Проекты/Стенд/Испытания/Порог.md';
  const { plugin } = pluginFixture({}, {}, { realpath: value => value });
  const opened = [];
  plugin.app = {
    vault: { adapter: { getBasePath: () => host }, getFileByPath: value => ({ path: value }) },
    workspace: { getLeaf: () => ({ openFile: file => opened.push(file.path) }) },
  };
  assert.equal(await plugin.openJournalNote(note), true);
  assert.equal(await plugin.openJournalNote('Проекты/../private.md'), false);
  assert.equal(await plugin.openJournalNote('Other/Project/note.md'), false);
  assert.deepEqual(opened, ['AI Journal/' + note]);
});

test('chat picker searches names without changing selection and requires explicit whole-project mode', async () => {
  let changeScope;
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian' ? {
    Plugin: class {}, Modal: class {}, PluginSettingTab: class {},
    Setting: class {
      setName() { return this; }
      addDropdown(fn) {
        const dropdown = { addOption: () => dropdown, setValue: () => dropdown, onChange: fn => { changeScope = fn; } };
        fn(dropdown);
      }
    },
  } : {} };
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { JournalSettings, selectedChatIds });', ctx);
  const el = (tag, options = {}) => {
    const children = [];
    return {
      tag, options, children, value: '', handlers: {},
      createEl(tag, options) { const child = el(tag, options); children.push(child); return child; },
      createDiv() { return this.createEl('div'); },
      get childElementCount() { return children.length; },
      querySelectorAll(selector) {
        assert.equal(selector, 'input[type="checkbox"]');
        return children.flatMap(child => child.children).filter(child => child.options.attr?.type === 'checkbox');
      },
      empty() { children.length = 0; }, setText(value) { this.text = value; },
      addEventListener(name, fn) { this.handlers[name] = fn; },
    };
  };
  const real = { chat_ids: [] };
  let saves = 0;
  const plugin = { settings: { real }, saveData() { saves++; } };
  const settings = new ctx.JournalSettings({}, plugin);
  const panel = el('div');
  const a = '11111111-1111-4111-8111-111111111111';
  const b = '22222222-2222-4222-8222-222222222222';
  settings.renderChatPicker(panel, [{ id: a, title: 'Датчики' }, { id: b, title: 'Насос' }]);
  const [count, picker] = panel.children;
  const [search, list] = picker.children;
  assert.match(count.text, /0 из 2/);
  assert.equal(saves, 0);
  const tick = async checkbox => { checkbox.checked = true; await checkbox.handlers.change(); };
  await tick(list.children[0].children[0]);
  search.value = 'насос';
  search.handlers.input();
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].children[1].options.text, 'Насос');
  assert.deepEqual([...real.chat_ids], [a]);
  await tick(list.children[0].children[0]);
  assert.deepEqual([...real.chat_ids], [a, b]);
  assert.match(count.text, /2 из 2/);
  await changeScope('all');
  assert.equal(real.chat_ids, null);
  assert.equal(picker.hidden, true);
  await changeScope('selected');
  assert.deepEqual([...real.chat_ids], []);
  assert.deepEqual([...ctx.selectedChatIds(undefined)], []);
  assert.deepEqual([...ctx.selectedChatIds([a, a])], []);
});


test('preview labels a selected scope and sends nothing when the dialog is cancelled', () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian' ? {
    Plugin: class {}, PluginSettingTab: class {},
    Modal: class { setTitle() {} close() { this.onClose(); } },
    Setting: class {
      setName() { return this; }
      addToggle(fn) { fn({ onChange(callback) { updateApproval = callback; } }); return this; }
      addButton(fn) {
        const button = { setButtonText(value) { this.text = value; return this; },
          setWarning() { return this; }, setDisabled(value) { this.disabled = value; return this; },
          onClick(handler) { this.handler = handler; return this; } };
        fn(button); buttons.set(button.text, button); return this;
      }
    },
  } : {} };
  const buttons = new Map();
  let updateApproval;
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { TrialConsent });', ctx);
  const texts = [];
  const replies = [];
  const toggle = { open: false, createEl() {}, addEventListener(_, callback) { this.callback = callback; } };
  const window = new ctx.TrialConsent({}, { id: 'trial', chat_scope: 'selected', round_requests: 1,
    planned_requests: 5, approx_round_tokens: 10, approx_input_tokens: 50, preview: {} }, value => replies.push(value));
  window.contentEl = { addClass() {}, empty() {}, createEl(tag, options) {
    if (tag === 'details') return toggle;
    texts.push(options.text);
  } };
  window.renderPreview = () => {};
  window.onOpen();
  assert.ok(texts.some(text => text.includes('Оценка для выбранных переписок: 5')));
  assert.ok(texts.some(text => text.includes('один реальный запрос') && text.includes('сохранятся после проверки')));
  const send = buttons.get('Отправить в ChatGPT');
  assert.equal(send.disabled, true);
  updateApproval(true);
  send.handler();
  assert.equal(replies.length, 0);
  toggle.open = true;
  toggle.callback();
  assert.equal(send.disabled, false);
  buttons.get('Отмена').handler();
  assert.equal(replies.length, 1);
  assert.equal(replies[0].approved, false);
});

test('last committed result is restored locally after opening a new result window', async () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian' ? {
    Plugin: class {}, PluginSettingTab: class {}, Modal: class { setTitle(title) { this.title = title; } },
  } : {} };
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { JournalWindow });', ctx);
  const first = new ctx.module.exports();
  first.settings = {};
  let saved;
  first.saveData = async settings => { saved = JSON.parse(JSON.stringify(settings)); };
  const valid = 'a'.repeat(32);
  await first.rememberLastResult(new Set([valid, 'invalid']));
  await first.rememberLastResult(new Set());
  assert.deepEqual(saved.lastResultRuns, [valid]);
  const reopened = new ctx.module.exports();
  reopened.settings = saved;
  reopened.hostVault = () => 'C:/Synthetic';
  const rendered = [];
  let opened;
  reopened.openDiary = async day => { opened = day; return true; };
  const calls = [];
  reopened.execute = async (action, handler, input) => {
    calls.push(action);
    assert.deepEqual(JSON.parse(JSON.stringify(input)), { host_vault: 'C:/Synthetic', run_ids: [valid] });
    handler({ type: 'committed_summary', published: true, days: ['2026-12-20'],
      groups: { created: { count: 2, titles: ['Стенд'] }, revised: { count: 1, titles: ['Порог'] },
        attention: { count: 1, titles: ['Датчик'] } } });
    return 0;
  };
  const window = new ctx.JournalWindow(reopened, false, true);
  let click;
  window.contentEl = { addClass() {}, createDiv() {
    return { createEl(tag, { text }) {
      rendered.push(text);
      return { addEventListener(type, fn) { if (type === 'click') click = fn; } };
    } };
  } };
  window.close = () => {};
  const original = window.showCommittedSummary.bind(window);
  let completed;
  window.showCommittedSummary = ids => { completed = original(ids); return completed; };
  window.onOpen();
  assert.ok(completed);
  await completed;
  assert.deepEqual(calls, ['summarize-real']);
  assert.ok(rendered.includes('Новые знания · 2 — Стенд'));
  assert.ok(rendered.includes('Обновления · 1 — Порог'));
  assert.ok(rendered.includes('Требуют внимания · 1 — Датчик'));
  await click();
  assert.equal(opened, '2026-12-20');
});


test('attention window presents evidence, retains a deferred item, and confirms the selected current version', async () => {
  const ctx = { module: { exports: {} }, require: name => name === 'obsidian' ? {
    Plugin: class {}, PluginSettingTab: class {}, Modal: class { setTitle() {} },
  } : {} };
  runInNewContext(pluginCode + '\nObject.assign(globalThis, { ReviewWindow });', ctx);
  function element(options = {}) {
    return { text: options.text, children: [], handlers: {},
      createEl(tag, opts) { const child = element(opts); this.children.push(child); return child; },
      createDiv() { return this.createEl('div'); }, empty() { this.children.length = 0; },
      addClass() {}, setText(text) { this.text = text; },
      addEventListener(name, handler) { this.handlers[name] = handler; },
    };
  }
  const plugin = new ctx.module.exports();
  const rows = [{ id: 'proposal', title: 'Порог насоса', project: 'Стенд' }];
  const calls = [];
  plugin.hostVault = () => 'C:/Synthetic';
  plugin.isTestVault = () => false;
  const target = { type: 'review_target', id: 'candidate', title: 'Порог установки', version: 3,
    content: 'Старый порог 60 °C.', ticket: 'tv', sources: [] };
  const proposal = { type: 'review_detail', id: 'proposal', title: 'Порог насоса', ticket: 'pv',
    content: 'Порог 65 °C.', reason: 'Два похожих знания.',
    sources: [{ author: 'user', locator: 2, snapshot_id: 'synthetic', quote: 'Утверждаю 65 °C.' }] };
  plugin.execute = async (action, emit, request) => {
    assert.equal(action, 'review-local');
    assert.equal(request.host_vault, 'C:/Synthetic');
    calls.push(JSON.parse(JSON.stringify(request)));
    switch (request.action) {
      case 'list': emit({ type: 'review_page', total: rows.length, items: rows }); break;
      case 'detail': emit(proposal); break;
      case 'targets': emit({ type: 'review_page', total: 1,
        items: [{ id: target.id, title: target.title, version: target.version }] }); break;
      case 'target': emit(target); break;
      case 'decide': emit({ type: 'review_saved', published: false }); break;
      case 'publish': emit({ type: 'review_saved', published: true }); break;
      default: assert.fail('Unexpected request');
    }
    return 0;
  };
  const window = new ctx.ReviewWindow(plugin);
  window.contentEl = element();
  window.onOpen();
  await new Promise(setImmediate);
  const children = element => [element, ...element.children.flatMap(children)];
  const has = text => children(window.contentEl).some(item => item.text === text);
  const click = async text => {
    const button = children(window.contentEl).find(item => item.text === text && item.handlers.click);
    assert.ok(button, 'Missing button ' + text);
    await button.handlers.click();
  };
  await click('Порог насоса · Стенд');
  assert.ok(has('Два похожих знания.'));
  assert.ok(has('Утверждаю 65 °C.'));
  assert.ok(has('Принять как новое знание'));
  assert.ok(has('Отклонить предложение'));
  await click('Оставить на проверке');
  assert.deepEqual(calls.map(item => item.action), ['list', 'detail', 'list']);
  await click('Порог насоса · Стенд');
  await click('Обновить существующее знание');
  await click('Порог установки · версия 3');
  assert.ok(has('Старый порог 60 °C.'));
  assert.ok(has('Текущая версия 3. Она сохранится в истории.'));
  await click('Сохранить новую версию');
  assert.deepEqual(calls.at(-1), { scope: 'desktop', host_vault: 'C:/Synthetic', action: 'decide',
    id: 'proposal', ticket: 'pv', choice: 'revise', target: 'candidate', target_ticket: 'tv' });
  await click('Повторить публикацию');
  assert.ok(has('Решение сохранено. Страницы Obsidian обновлены.'));
});


test('first-run installation downloads only the missing component and immediately rechecks it', async () => {
  const ctx = { module: { exports: {} }, process: { env: { PATH: 'C:\\Existing', LOCALAPPDATA: 'C:\\Local' } },
    AbortController, require: name => {
      if (name === 'obsidian') return { Plugin: class {}, PluginSettingTab: class {}, Modal: class {} };
      if (name === 'node:path') return win32;
      if (name === 'node:fs') return {
        realpathSync: { native: value => value },
        statSync: file => ({ isFile: () => file === 'C:\\Existing\\python.exe' || file.includes('\\bundle\\') }),
      };
      if (name === 'node:child_process') return {
        execFile: (exe, args, opt, cb) => cb(null, exe.endsWith('python.exe') ? '3.13.3' : 'v26.15.1'),
      };
      if (name === 'electron') return {};
      throw new Error(name);
    } };
  runInNewContext(pluginCode, ctx);
  const plugin = new ctx.module.exports();
  plugin.app = { vault: { adapter: { getBasePath: () => 'C:\\Vault' } } };
  let installed;
  const fetched = [];
  plugin.setupModule = () => ({
    packageFor: kind => ({ kind }),
    findManaged: async kind => kind === 'node' ? installed : null,
    installRuntime: async spec => { fetched.push(spec.kind); installed = 'C:\\Local\\node.exe'; },
  });
  const before = await plugin.componentReport();
  assert.deepEqual([...before.missing], ['node']);
  assert.equal(before.python, 'C:\\Existing\\python.exe');
  await plugin.installComponents(before.missing).promise;
  const after = await plugin.runtime();
  assert.equal(after.node, 'C:\\Local\\node.exe');
  assert.equal(after.python, before.python);
  await plugin.installComponents([]).promise;
  assert.deepEqual(fetched, ['node']);
});
