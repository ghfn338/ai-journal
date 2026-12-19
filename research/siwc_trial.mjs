// Synthetic, standalone Windows experiment. No product transport is registered.
import { createHash, generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { link, mkdir, mkdtemp, open, readFile, rmdir, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { createInterface } from 'node:readline/promises';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

import { TrialError, ResponseDiagnostic, check, pathAt, request, json, readModelCatalog, verifyIdentity, isIssuedClient, callbackValues, authorizationUrl, authorize, hostId, safeEventType, sdkProbe, loadSdk, discoverProvider, providerError, issuer, resource, callbackPath, tokenUrl, responsesUrl, discovery, expectedProbeText, limit, sdkStreamLimit, modelCatalogLimit } from './siwc_transport.mjs';

const helper = fileURLToPath(new URL('./siwc_fixture.py', import.meta.url));

async function researchDirectory() {
  const base = process.env.LOCALAPPDATA;
  check(base && isAbsolute(base), 'LOCALAPPDATA must be an absolute path');
  const directory = join(base, 'AIJournal-SIWC-Research');
  await mkdir(directory, { recursive: true });
  return directory;
}

async function readRegistration(directory) {
  const file = await open(join(directory, 'registration.json'), 'r').catch(error => {
    if (error.code === 'ENOENT') return null;
    throw error;
  });
  if (!file) return null;
  try {
    const stat = await file.stat();
    const data = Buffer.alloc(1025);
    check(stat.isFile() && stat.size <= 1024, 'Invalid local OAuth registration metadata');
    const { bytesRead } = await file.read(data);
    check(bytesRead === stat.size, 'Local OAuth registration metadata changed');
    const record = JSON.parse(data.subarray(0, bytesRead).toString('utf8'));
    check(record && Object.keys(record).length === 2 && isIssuedClient(record.client)
      && typeof record.account === 'string' && /^[a-f0-9]{64}$/.test(record.account),
    'Invalid local OAuth registration metadata');
    return record;
  } finally {
    await file.close();
  }
}

async function bindRegistration(directory, existing, host, client, subject) {
  const account = createHash('sha256').update(JSON.stringify([issuer, host, subject])).digest('hex');
  if (existing) {
    check(existing.client === client && existing.account === account, 'Saved OAuth registration belongs to another account');
    return;
  }
  const pending = join(directory, 'registration-' + randomUUID() + '.tmp');
  await writeFile(pending, JSON.stringify({ client, account }), { flag: 'wx' });
  try {
    await link(pending, join(directory, 'registration.json')).catch(async error => {
      if (error.code !== 'EEXIST') throw error;
      const saved = await readRegistration(directory);
      check(saved?.client === client && saved.account === account, 'Another OAuth registration was saved concurrently');
    });
  } finally {
    await unlink(pending);
  }
}

function python(action, input) {
  const result = spawnSync('python', ['-B', helper, action], {
    input, encoding: 'utf8', timeout: 15_000, maxBuffer: limit, windowsHide: true,
    env: { SystemRoot: process.env.SystemRoot, PATH: process.env.PATH,
      TEMP: process.env.TEMP, TMP: process.env.TMP, PYTHONUTF8: '1' },
  });
  check(result.status === 0, 'Python fixture or validation failed');
  return result.stdout;
}

async function structuredTrial(OpenAI, token, model, fixture, fetchResponse) {
  const answer = await sdkProbe(OpenAI, token, model,
    [{ role: 'user', content: 'DATA JSON\n' + fixture.context }],
    { instructions: fixture.instructions, schema: fixture.schema, fetchResponse });
  return python('validate', answer).trim();
}

async function live({ authOnly = false, modelsOnly = false, probeOnly = false,
  sdkOnly = false, schemaOnly = false } = {}) {
  check(process.platform === 'win32' && process.stdin.isTTY, 'Run interactively on Windows');
  const OpenAI = authOnly || modelsOnly ? null : await loadSdk();
  const metadata = await discoverProvider();
  const fixture = authOnly || modelsOnly || probeOnly || sdkOnly ? null : JSON.parse(python('prepare'));
  const jwks = pathAt(metadata.jwks_uri, issuer);
  const revoke = pathAt(metadata.revocation_endpoint, issuer);
  const directory = await researchDirectory();
  const host = await hostId(directory);
  const registration = await readRegistration(directory);
  if (registration) console.log('Reusing the saved OAuth client registration.');
  const login = await authorize(host, registration?.client);
  const tokens = await json(await request('oauth_code_exchange', tokenUrl, { body: new URLSearchParams({
    grant_type: 'authorization_code', client_id: login.client, code: login.code,
    code_verifier: login.verifier, redirect_uri: login.redirectUri, resource,
  }) }));
  const expiry = Number.isFinite(tokens.expires_in) ? Date.now() + tokens.expires_in * 1000 : 0;
  const readline = authOnly ? null : createInterface({ input: process.stdin, output: process.stdout });
  try {
    const keys = await json(await request('oidc_jwks', jwks));
    const subject = verifyIdentity(tokens.id_token, keys.keys, login.client, login.nonce);
    const scopes = tokens.scope?.split(/\s+/) ?? [];
    check(scopes.includes('chatgpt.tokens.use.direct') && scopes.includes('resource.invoke')
      && tokens.token_type?.toLowerCase() === 'bearer' && typeof tokens.access_token === 'string'
      && tokens.access_token && Number.isFinite(expiry) && expiry > Date.now(),
    'Signed in, but ChatGPT Plan Usage was not granted or the token is unusable');
    await bindRegistration(directory, registration, host, login.client, subject);
    console.log('Identity verified. ChatGPT Plan Usage permission granted.');
    if (authOnly) return;
    if (await readline.question('Authorize model discovery? Type LIST: ') !== 'LIST') return;
    check(expiry > Date.now(), 'Access token expired. Restart and sign in again');
    const response = await request('model_catalog', resource + '/models', { token: tokens.access_token });
    const { slugs, bytes } = await readModelCatalog(response);
    console.log('GET /v1/models response: %d bytes read; limit %d bytes.', bytes, modelCatalogLimit);
    check(slugs.length > 0, 'No eligible models returned by the account catalog');
    console.log('Eligible model slugs:', slugs.join(', '));
    if (modelsOnly) return;
    const model = sdkOnly || schemaOnly ? 'gpt-6.2-sol' : await readline.question('Select a listed model slug (blank cancels): ');
    if (!model) return;
    check(slugs.includes(model), 'Model is absent from the account catalog');
    console.log('Check ChatGPT Usage: included allowance available, app credit use and auto-recharge off.');
    const count = probeOnly || sdkOnly || schemaOnly ? 'one synthetic call' : 'two synthetic calls';
    if (await readline.question('Authorize exactly ' + count + ' with those settings? Type PLAN ONLY: ')
        !== 'PLAN ONLY') return;
    check(expiry > Date.now(), 'Access token expired. Restart and sign in again');
    if (!schemaOnly) {
      await sdkProbe(OpenAI, tokens.access_token, model, [{ role: 'user', content: 'Say exactly: ' + expectedProbeText }]);
      if (probeOnly || sdkOnly) return;
      check(expiry > Date.now(), 'Access token expired before extraction');
    }
    console.log(await structuredTrial(OpenAI, tokens.access_token, model, fixture));
  } finally {
    readline?.close();
    if (typeof tokens.refresh_token === 'string' && tokens.refresh_token) {
      try {
        const response = await request('oauth_revoke', revoke, { body: new URLSearchParams({
          token: tokens.refresh_token, token_type_hint: 'refresh_token', client_id: login.client,
        }) });
        check(response.status === 200, 'Revocation unconfirmed');
        await response.body?.cancel();
      } catch (error) {
        if (error instanceof TrialError) console.error(error.message);
        console.error('Remote sign-out unconfirmed. Use ChatGPT Security and login to disconnect AI Journal.');
      }
    }
  }
}

async function testOfficialSdk() {
  const OpenAI = await loadSdk();
  const model = 'gpt-6.2-sol';
  const input = [{ role: 'user', content: 'Say exactly: ' + expectedProbeText }];
  const token = 'SYNTHETIC_TEST_TOKEN';
  const initial = { status: 'in_progress', model, output: [], tools: [] };
  const completed = { type: 'response.completed', sequence_number: 7, response: {
    ...initial, status: 'completed', output: [
      { type: 'reasoning', summary: [{ type: 'summary_text', text: 'SYNTHETIC_SECRET' }] },
      { type: 'message', role: 'assistant', status: 'completed', content: [
        { type: 'output_text', text: 'AI Journal ' }, { type: 'output_text', text: 'SIWC OK' },
      ] },
    ], usage: { input_tokens: 10, output_tokens: 4, total_tokens: 14,
      output_tokens_details: { reasoning_tokens: 2 } },
  } };
  const passive = { type: 'response.synthetic_service_notice', sequence_number: 2, detail: 'SYNTHETIC_SECRET' };
  const events = [
    { type: 'response.created', sequence_number: 0, response: initial },
    { type: 'response.in_progress', sequence_number: 1, response: initial },
    passive,
    { type: 'response.reasoning_text.delta', sequence_number: 3, delta: 'SYNTHETIC_SECRET_\u0416' },
    completed,
  ];
  const frame = event => 'event: ' + event.type + '\r\ndata: ' + JSON.stringify(event) + '\r\n\r\n';
  const complete = ': synthetic keepalive\r\n\r\n' + events.map(frame).join('') + 'data: [DONE]\r\n\r\n';
  function response(wire, { contentType, status = 200, url = responsesUrl, redirected = false, chunkSize = 7 } = {}) {
    const bytes = Buffer.from(wire);
    async function* blocks() {
      for (let i = 0; i < bytes.length; i += chunkSize) yield bytes.subarray(i, i + chunkSize);
    }
    const reply = new Response(ReadableStream.from(blocks()), { status, headers: {
      ...(contentType ? { 'Content-Type': contentType } : {}), 'x-request-id': 'req_12345678',
    } });
    Object.defineProperties(reply, { url: { value: url }, redirected: { value: redirected } });
    return reply;
  }

  async function run(factory, expectedCalls = 1, probeInput = input) {
    let requests = 0;
    try {
      return await sdkProbe(OpenAI, token, model, probeInput, { fetchResponse: async (url, options) => {
        requests += 1;
        assert.equal(String(url), responsesUrl);
        assert.equal(options.method, 'POST');
        assert.equal(options.redirect, 'manual');
        assert.ok(options.signal instanceof AbortSignal);
        const headers = new Headers(options.headers);
        assert.equal(headers.get('authorization'), 'Bearer ' + token);
        assert.equal(headers.get('content-type'), 'application/json');
        assert.equal(headers.get('accept'), 'text/event-stream');
        assert.deepEqual(JSON.parse(options.body), { model, input, store: false, stream: true });
        return factory();
      } });
    } finally {
      assert.equal(requests, expectedCalls);
    }
  }

  async function rejects(factory, kind, verify = () => {}, expectedCalls = 1, probeInput = input) {
    await assert.rejects(run(factory, expectedCalls, probeInput), error => {
      const diagnostic = JSON.parse(error.message);
      assert.equal(diagnostic.kind, kind);
      assert.doesNotMatch(error.message, /SYNTHETIC_SECRET|SYNTHETIC_TEST_TOKEN/);
      verify(diagnostic);
      return true;
    });
  }

  for (const contentType of ['text/event-stream; charset=utf-8', undefined]) {
    const output = [];
    const log = console.log;
    try {
      console.log = line => output.push(JSON.parse(line));
      assert.equal(await run(() => response(complete, { contentType })), expectedProbeText);
    } finally {
      console.log = log;
    }
    assert.equal(output.length, 1);
    assert.equal(output[0].output_text, expectedProbeText);
    assert.equal(output[0].model, model);
    assert.equal(output[0].response_status, 'completed');
    assert.equal(output[0].output_bytes, Buffer.byteLength(expectedProbeText));
    assert.ok(output[0].sse_bytes > output[0].output_bytes && output[0].sse_bytes <= Buffer.byteLength(complete));
    assert.equal(output[0].sse_detected_without_content_type, !contentType);
    assert.deepEqual(output[0].event_types, events.map(event => safeEventType(event.type)));
    assert.deepEqual(output[0].usage, { input: 10, output: 4, total: 14, reasoning: 2 });
    assert.doesNotMatch(JSON.stringify(output), /SYNTHETIC_SECRET|SYNTHETIC_TEST_TOKEN/);
  }

  await rejects(() => response(frame(passive) + 'data: [DONE]\n\n'), 'stream_unfinished');
  await rejects(() => response(frame({ type: 'response.failed', response: {
    error: { code: 'subscription_sharing_usage_limit_exceeded', message: 'SYNTHETIC_SECRET' },
  } })), 'response.failed', error => assert.equal(error.code, 'subscription_sharing_usage_limit_exceeded'));
  await rejects(() => response(frame({ type: 'response.incomplete', response: {
    incomplete_details: { reason: 'content_filter' },
  } })), 'response.incomplete');
  await rejects(() => response(frame({ type: 'error', code: 'server_error', message: 'SYNTHETIC_SECRET' })),
    'sdk_api_error', error => assert.equal(error.code, 'server_error'));
  await rejects(() => response('data: {broken}\n\n'), 'sdk_invalid_sse');
  await rejects(() => response(frame({ ...completed, response: { ...completed.response, status: 'incomplete' } })),
    'sdk_rejected');
  await rejects(() => response(frame({ ...completed, response: { ...completed.response, output: [{
    type: 'message', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text: 'SYNTHETIC_SECRET' }],
  }] } })), 'sdk_rejected', error => assert.match(error.description, /differed from expected text/));
  for (const event of [
    { type: 'response.function_call_arguments.delta', sequence_number: 2, delta: 'SYNTHETIC_SECRET' },
    { ...passive, item: { type: 'function_call' } },
    { ...completed, response: { ...completed.response, output: [{ type: 'web_search_call' }] } },
    { ...completed, response: { ...completed.response, tools: [{ type: 'web_search' }] } },
    { type: 'response.refusal.delta', delta: 'SYNTHETIC_SECRET' },
  ]) {
    await rejects(() => response(frame(event) + frame(completed)), 'sdk_rejected',
      error => assert.equal(error.rejected_event.ordinal, 1));
  }

  const streamType = { contentType: 'text/event-stream', chunkSize: 32 * 1024 };
  const serviceEvent = frame({ type: 'response.reasoning_text.delta',
    delta: 'SYNTHETIC_SECRET_' + 'x'.repeat(60 * 1024) });
  await rejects(() => response(serviceEvent.repeat(Math.ceil(sdkStreamLimit / Buffer.byteLength(serviceEvent))) +
    frame(completed), streamType), 'sdk_sse_too_large', error => {
    assert.equal(error.status, 200);
    assert.equal(error.size.scope, 'sse_stream');
    assert.equal(error.size.limit_bytes, sdkStreamLimit);
    assert.ok(error.size.observed_bytes > sdkStreamLimit);
    assert.equal(error.size.complete, false);
  });
  await rejects(() => response(frame({ ...completed, response: { ...completed.response, output: [{
    type: 'message', role: 'assistant', status: 'completed',
    content: [{ type: 'output_text', text: 'x'.repeat(limit + 1) }],
  }] } }), streamType), 'sdk_output_too_large', error => {
    assert.deepEqual(error.size, { scope: 'final_output', observed_bytes: limit + 1,
      limit_bytes: limit, complete: true });
  });
  const delta = frame({ type: 'response.output_text.delta', delta: 'x'.repeat(limit / 2) });
  await rejects(() => response(delta + delta + frame({ type: 'response.output_text.delta', delta: 'x' }) +
    frame(completed), streamType), 'sdk_output_too_large', error => {
    assert.deepEqual(error.size, { scope: 'output_text_delta', observed_bytes: limit + 1,
      limit_bytes: limit, complete: false });
  });
  const excessiveEvents = frame({ type: 'response.in_progress' }).repeat(32_769);
  await rejects(() => response(excessiveEvents + frame(completed), streamType), 'sdk_event_limit', error => {
    assert.equal(error.observed_events, 32_769);
    assert.equal(error.limit_events, 32_768);
  });

  await rejects(() => response('<html>SYNTHETIC_SECRET</html>'), 'html_response');
  await rejects(() => response(complete, { status: 201 }), 'unexpected_http_response');
  await rejects(() => response(complete, { url: 'https://example.invalid/v1/responses' }), 'unexpected_redirect');
  await rejects(() => response(complete, { redirected: true }), 'unexpected_redirect');
  await rejects(() => response('{"detail":"SYNTHETIC_SECRET"}', {
    contentType: 'application/json', status: 503,
  }), 'api_json_error');
  await rejects(() => assert.fail('oversized request reached fetch'), 'sdk_rejected',
    error => assert.match(error.description, /64 KiB/), 0, [{ role: 'user', content: 'x'.repeat(64 * 1024) }]);

  function paced(factory, timing, onComplete = () => {}) {
    return sdkProbe(OpenAI, token, model, input, { timing, onComplete,
      fetchResponse: (_url, options) => factory(options.signal) });
  }

  function pacedStream(events, step, closeAfter = false) {
    let timer;
    const body = new ReadableStream({
      start(controller) {
        let index = 0;
        const send = () => {
          controller.enqueue(Buffer.from(frame(events[index++])));
          if (index < events.length) timer = setTimeout(send, step);
          else if (closeAfter) controller.close();
        };
        send();
      },
      cancel() { clearTimeout(timer); },
    });
    return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
  }

  const timeout = (scope, limitMs, status, minimumEvents) => error => {
    const diagnostic = JSON.parse(error.message);
    assert.equal(diagnostic.kind, 'sdk_timeout');
    assert.equal(diagnostic.timeout.scope, scope);
    assert.equal(diagnostic.timeout.limit_ms, limitMs);
    assert.equal(diagnostic.status, status);
    assert.ok(diagnostic.event_count >= minimumEvents);
    return true;
  };
  const waitOnHeaders = signal => new Promise((_, reject) => {
    if (signal.aborted) reject(signal.reason);
    else signal.addEventListener('abort', () => reject(signal.reason), { once: true });
  });
  await assert.rejects(paced(waitOnHeaders, { headersMs: 40, idleMs: 300, totalMs: 800 }),
    timeout('http_headers', 40, undefined, 0));
  await assert.rejects(paced(() => pacedStream([events[0]], 0),
    { headersMs: 300, idleMs: 55, totalMs: 800 }), timeout('sse_idle', 55, 200, 1));
  await assert.rejects(paced(() => pacedStream(Array(30).fill(events[0]), 30),
    { headersMs: 300, idleMs: 350, totalMs: 180 }), timeout('request_total', 180, 200, 2));
  let longResult;
  assert.equal(await paced(() => pacedStream([...events.slice(0, 2), completed], 60, true),
    { headersMs: 60, idleMs: 350, totalMs: 800 }, line => { longResult = JSON.parse(line); }), expectedProbeText);
  assert.ok(longResult.elapsed_ms >= 100);

  const interruption = (terminal, contentType = 'text/event-stream') => {
    const wire = frame(terminal ? completed : events[0]);
    let sent = false;
    let calls = 0;
    let signal;
    const failure = new TypeError('PRIVATE_SYNTHETIC_TEXT', {
      cause: Object.assign(new Error('PRIVATE_SYNTHETIC_ADDRESS'), { code: 'UND_ERR_SOCKET' }),
    });
    return { wire, async verify() {
      await assert.rejects(paced(requestSignal => {
        calls++;
        signal = requestSignal;
        const reply = new Response(new ReadableStream({
          pull(controller) {
            if (!sent) {
              sent = true;
              controller.enqueue(Buffer.from(wire));
            } else {
              return new Promise(resolve => setTimeout(() => {
                controller.error(failure);
                resolve();
              }, 20));
            }
          },
        }), { headers: contentType ? { 'Content-Type': contentType } : {} });
        Object.defineProperty(reply, 'url', { value: responsesUrl });
        return reply;
      }, { headersMs: 300, idleMs: 300, totalMs: 800 }, () => assert.fail('Interrupted response accepted')), error => {
        assert.doesNotMatch(error.message, /PRIVATE_SYNTHETIC/);
        const data = JSON.parse(error.message);
        assert.equal(data.status, 200);
        assert.equal(data.kind, 'sdk_transport_error');
        assert.equal(data.connection.stage, 'sse_stream');
        assert.equal(data.connection.network_code, 'UND_ERR_SOCKET');
        assert.equal(data.connection.terminal_event, terminal ? 'response.completed' : null);
        assert.ok(data.connection.elapsed_ms >= 0);
        assert.equal(data.sse_bytes, Buffer.byteLength(wire));
        assert.equal(data.event_count, 1);
        assert.deepEqual(data.event_types, [terminal ? 'response.completed' : 'response.created']);
        return true;
      });
      assert.equal(calls, 1);
      assert.equal(signal.aborted, true);
    } };
  };
  await interruption(false).verify();
  await interruption(true).verify();
  await interruption(false, '').verify();
  let cancelled = 0;
  await assert.rejects(paced(() => new Response(new ReadableStream({
    start(controller) { controller.enqueue(Buffer.from(frame({ type: 'response.function_call_arguments.delta' }))); },
    cancel() { cancelled++; },
  }), { headers: { 'Content-Type': 'text/event-stream' } }), { headersMs: 300, idleMs: 300, totalMs: 800 }),
  error => JSON.parse(error.message).kind === 'sdk_rejected');
  assert.equal(cancelled, 1);

  console.log('Official SDK 7.76.0 offline checks passed.');
}

async function testRegistration() {
  const root = await mkdtemp(join(tmpdir(), 'ai-journal-oauth-test-'));
  const uri = 'http://127.0.0.1:1455/auth/callback';
  const host = 'urn:uuid:80b5b3d2-aea5-4ba1-a812-48b742a4bb53';
  const client = 'oaiapp_fixture';
  try {
    assert.equal(await readRegistration(root), null);
    const first = authorizationUrl(host, undefined, uri, 'first', 'nonce1', 'pkce1').searchParams;
    assert.equal(first.get('client_id'), 'dynamic_agent_client');
    assert.equal(first.get('agent_name_hint'), 'AI Journal');
    await bindRegistration(root, null, host, client, 'subject-fixture');
    const saved = await readRegistration(root);
    const second = authorizationUrl(host, saved.client, uri, 'second', 'nonce2', 'pkce2').searchParams;
    assert.equal(second.get('client_id'), client);
    assert.equal(second.get('ext_agent_host_id'), first.get('ext_agent_host_id'));
    assert.equal(second.get('agent_name_hint'), null);
    assert.equal(second.get('id_token_hint'), null);
    assert.equal(second.get('login_hint'), null);
    assert.notEqual(second.get('code_challenge'), first.get('code_challenge'));
    assert.deepEqual(callbackValues(callbackPath + '?state=second&code=fixture', uri, 'second', client),
      { client, code: 'fixture' });
    assert.throws(() => callbackValues(callbackPath + '?state=second&code=fixture', uri, 'second'),
      /Missing issued client ID/);
    assert.throws(() => callbackValues(callbackPath + '?state=second&code=fixture&client_id=oaiapp_other',
      uri, 'second', client), /Unexpected registered client ID/);
    await bindRegistration(root, saved, host, client, 'subject-fixture');
    await assert.rejects(bindRegistration(root, saved, host, client, 'different-subject'), /another account/);
    await assert.rejects(bindRegistration(root, null, host, 'oaiapp_other', 'different-subject'), /concurrently/);
    const persisted = await readFile(join(root, 'registration.json'), 'utf8');
    assert.deepEqual(Object.keys(JSON.parse(persisted)).sort(), ['account', 'client']);
    assert.doesNotMatch(persisted, /subject-fixture|token|pkce|nonce/);
    await writeFile(join(root, 'registration.json'), Buffer.alloc(1025));
    await assert.rejects(readRegistration(root), /Invalid local OAuth registration metadata/);
  } finally {
    await unlink(join(root, 'registration.json')).catch(error => {
      if (error.code !== 'ENOENT') throw error;
    });
    await rmdir(root);
  }
}

async function testStructuredSdk(OpenAI, fixture, proposal) {
  const model = 'gpt-6.2-sol';
  const expected = {
    model, input: [{ role: 'user', content: 'DATA JSON\n' + fixture.context }],
    instructions: fixture.instructions, store: false, stream: true, tools: [], tool_choice: 'none',
    text: { format: { type: 'json_schema', name: 'journal_batch', strict: true, schema: fixture.schema } },
  };
  const syntheticResponse = (batch, prefix = '') => {
    const event = { type: 'response.completed', response: {
      status: 'completed', model, output: [{ type: 'message', role: 'assistant', status: 'completed',
        content: [{ type: 'output_text', text: JSON.stringify(batch) }] }],
    } };
    return new Response(prefix + 'data: ' + JSON.stringify(event) + '\n\n',
      { headers: { 'Content-Type': 'text/event-stream' } });
  };
  async function run(reply) {
    let posts = 0;
    const log = console.log;
    try {
      console.log = () => {};
      return await structuredTrial(OpenAI, 'SYNTHETIC_TEST_TOKEN', model, fixture, async (url, options) => {
        posts += 1;
        assert.equal(String(url), responsesUrl);
        assert.equal(options.method, 'POST');
        assert.equal(new Headers(options.headers).get('authorization'), 'Bearer SYNTHETIC_TEST_TOKEN');
        assert.deepEqual(JSON.parse(options.body), expected);
        return reply;
      });
    } finally {
      console.log = log;
      assert.equal(posts, 1);
    }
  }
  assert.match(await run(syntheticResponse(proposal)), /one ALPHA decision with a verified user citation/);
  const sse = event => 'data: ' + JSON.stringify(event) + '\n\n';
  const lifecycle = type => sse({ type, response: { status: 'in_progress', tools: [],
    instructions: 'x'.repeat(60 * 1024) } });
  const reasoning = sse({ type: 'response.reasoning_text.delta', delta: 'y'.repeat(60 * 1024) });
  const prefix = lifecycle('response.created') + lifecycle('response.in_progress') + reasoning.repeat(8);
  assert.ok(Buffer.byteLength(prefix) > limit);
  assert.match(await run(syntheticResponse(proposal, prefix)), /one ALPHA decision with a verified user citation/);
  const falseQuote = structuredClone(proposal);
  falseQuote.operations[0].source_refs[0].quote = 'A fabricated quote';
  const wrongAuthor = structuredClone(proposal);
  wrongAuthor.operations[0].source_refs[0].author = 'assistant';
  const legacy = structuredClone(proposal);
  for (const field of ['title', 'category', 'placement']) delete legacy.operations[0][field];
  for (const invalid of [falseQuote, wrongAuthor, legacy]) {
    await assert.rejects(run(syntheticResponse(invalid)), /Python fixture or validation failed/);
  }
  await assert.rejects(run(Response.json({ error: {
    type: 'invalid_request_error', code: 'invalid_json_schema', param: 'text.format.schema',
  } }, { status: 400 })), error => {
    const details = JSON.parse(error.message);
    return details.stage === 'sdk_structured_extraction' && details.code === 'invalid_json_schema'
      && details.error_param === 'text.format.schema';
  });
  console.log('Full OUTPUT_SCHEMA transport and Python validation checks passed.');
}

async function selfTest() {
  await testRegistration();
  await testOfficialSdk();
  const makeCatalog = padding => JSON.stringify({ models: [
    { visibility: 'list', slug: 'gpt-6.2-sol', metadata: padding },
    { visibility: 'hidden', slug: 'not-listed' },
  ] });
  const catalog = makeCatalog('\u0416'.repeat(limit / 2));
  assert.ok(Buffer.byteLength(catalog) > limit);
  assert.deepEqual(await readModelCatalog(new Response(catalog)),
    { slugs: ['gpt-6.2-sol'], bytes: Buffer.byteLength(catalog) });
  await assert.rejects(json(new Response(catalog)), /exceeded the byte limit/);
  const atLimit = makeCatalog('x'.repeat(modelCatalogLimit - Buffer.byteLength(makeCatalog(''))));
  assert.equal((await readModelCatalog(new Response(atLimit))).bytes, modelCatalogLimit);
  await assert.rejects(readModelCatalog(new Response(atLimit + ' ')), /4194305 bytes; limit 4194304 bytes/);
  const oidc = await providerError('oidc_discovery', 'GET', discovery + '?code=SECRET',
    new Response('<html>SECRET</html>', { status: 403, headers: { 'Content-Type': 'text/html' } }));
  assert.equal(JSON.parse(oidc.message).endpoint, discovery);
  assert.equal(JSON.parse(oidc.message).kind, 'html_response');
  assert.doesNotMatch(oidc.message, /SECRET/);

  const fixture = JSON.parse(python('prepare'));
  const snapshot = JSON.parse(fixture.context).snapshots[0];
  const ref = { source_id: snapshot.source_id, snapshot_id: snapshot.snapshot_id,
    author: 'user', locator: 1, quote: snapshot.messages[1].content };
  const operation = { action: 'create', knowledge_id: null, expected_version: null, kind: 'decision',
    status: 'user_decision', review_status: 'unreviewed', content: 'Use channel ALPHA.',
    source_refs: [ref], title: 'Bench channel', category: 'Bench', placement: 'assigned' };
  const proposal = { operations: [operation], summary: 'One decision' };
  await testStructuredSdk(await loadSdk(), fixture, proposal);
  assert.match(python('validate', JSON.stringify(proposal)), /Python validation passed/);
  ref.quote = 'A fabricated quote';
  assert.throws(() => python('validate', JSON.stringify(proposal)), /Python fixture or validation failed/);
  const uri = 'http://127.0.0.1:1455/auth/callback';
  assert.equal(callbackValues(callbackPath + '?state=bad&code=x&client_id=oaiapp_fixture', uri, 'correct'), null);
  assert.deepEqual(callbackValues(callbackPath + '?state=correct&code=x&client_id=oaiapp_fixture',
    uri, 'correct'), { client: 'oaiapp_fixture', code: 'x' });
  const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const key = { ...publicKey.export({ format: 'jwk' }), kid: 'fixture' };
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  const unsigned = encode({ alg: 'RS256', kid: 'fixture' }) + '.' + encode({
    iss: issuer, aud: 'client', iat: 1000, exp: 1100, sub: 'fixture', nonce: 'nonce',
  });
  const jwt = unsigned + '.' + sign('RSA-SHA256', Buffer.from(unsigned), privateKey).toString('base64url');
  verifyIdentity(jwt, [key], 'client', 'nonce', 1050);
  assert.throws(() => verifyIdentity(jwt, [key], 'client', 'wrong', 1050), /claims/);
  assert.throws(() => verifyIdentity(jwt, [key], 'client', 'nonce', 1100), /claims/);
  console.log('Offline OAuth, HTTP boundaries and Python validation checks passed.');
}

try {
  const [mode, option, ...extra] = process.argv.slice(2);
  if (mode === '--self-test' && option === undefined) await selfTest();
  else if (mode === '--check-oidc' && option === undefined) {
    await discoverProvider();
    console.log('OIDC discovery passed. No browser, credentials or model calls.');
  } else if (mode === '--live' && !extra.length
    && [undefined, '--auth-only', '--models-only', '--probe-only', '--sdk-probe', '--sdk-schema'].includes(option)) {
    await live({ authOnly: option === '--auth-only', modelsOnly: option === '--models-only',
      probeOnly: option === '--probe-only', sdkOnly: option === '--sdk-probe', schemaOnly: option === '--sdk-schema' });
  } else throw new TrialError('Use --self-test, --check-oidc or --live [--auth-only | --models-only | --probe-only | --sdk-probe | --sdk-schema]');
} catch (error) {
  const message = error instanceof SyntaxError ? 'Invalid JSON from provider or fixture'
    : error instanceof TypeError ? 'Network failure or unexpected provider response shape'
    : error?.name === 'TimeoutError' ? 'Provider request timed out'
    : error?.name === 'AssertionError' ? 'Offline assertion failed'
    : error instanceof TrialError ? error.message : 'Unexpected local trial failure';
  console.error(message);
  process.exitCode = 1;
}

