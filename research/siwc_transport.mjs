// Shared Sign in with ChatGPT and bounded Responses transport.
import { createHash, createPublicKey, randomBytes, randomUUID, timingSafeEqual, verify } from 'node:crypto';
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const issuer = 'https://auth.openai.com';
const resource = 'https://api.openai.com/v1';
const responsesUrl = resource + '/responses';
const discovery = issuer + '/.well-known/openid-configuration';
const tokenUrl = issuer + '/api/accounts/oauth/token';
const callbackPath = '/auth/callback';
const limit = 512 * 1024;
const standardRequestLimit = 64 * 1024;
const desktopRequestLimit = 128 * 1024;
const sdkStreamLimit = 4 * 1024 * 1024;
const sdkEventLimit = 32_768;
const defaultSdkTiming = Object.freeze({ headersMs: 120_000, idleMs: 120_000, totalMs: 120_000 });
const realSdkTiming = Object.freeze({ headersMs: 120_000, idleMs: 120_000, totalMs: 300_000 });
const modelCatalogLimit = 4 * 1024 * 1024;
const diagnosticBodyLimit = 16 * 1024;
const expectedProbeText = 'AI Journal SIWC OK';
const random = () => randomBytes(32).toString('base64url');

class TrialError extends Error {}
class ResponseDiagnostic extends TrialError {}

function check(condition, message) {
  if (!condition) throw new TrialError(message);
}

function pathAt(url, origin) {
  const value = new URL(url);
  check(value.origin === origin && !value.username && !value.password
    && !value.search && !value.hash, 'Unexpected provider URL');
  return value;
}

const providerCodes = new Map([
  ['access_denied', 'The authorization request was denied.'],
  ['invalid_client', 'The OAuth client was not accepted.'],
  ['invalid_grant', 'The OAuth grant was not accepted.'],
  ['invalid_request', 'The provider rejected the request parameters.'],
  ['invalid_scope', 'The requested OAuth scope was not accepted.'],
  ['unsupported_parameter', 'The Responses request used an unsupported parameter.'],
  ['unsupported_value', 'The Responses request used an unsupported value.'],
  ['invalid_value', 'The Responses request used an invalid value.'],
  ['invalid_json_schema', 'The Responses request used an invalid JSON Schema.'],
  ['model_not_found', 'The selected model was not found.'],
  ['context_length_exceeded', 'The response exceeded the model context limit.'],
  ['rate_limit_exceeded', 'The service rate limit was reached.'],
  ['insufficient_quota', 'The service reported insufficient quota.'],
  ['server_error', 'The service reported a server error.'],
  ['invalid_prompt', 'The service rejected the prompt.'],
  ['vector_store_timeout', 'The service reported a vector store timeout.'],
  ['invalid_image', 'The service rejected an image in the request.'],
  ['unsupported_country_region_territory', 'The provider reported a country or region restriction.'],
  ['subscription_sharing_user_not_eligible', 'Plan Usage is unavailable for this user, workspace or policy.'],
  ['subscription_sharing_usage_limit_exceeded', 'The applicable Plan Usage limit was reached.'],
  ['subscription_sharing_usage_unavailable', 'Plan Usage could not be checked.'],
  ['subscription_sharing_unsupported_capability', 'The request used an unsupported capability.'],
  ['subscription_sharing_route_not_supported', 'Plan Usage is unavailable on this route.'],
  ['subscription_sharing_invalid_user', 'The subscriber context was not accepted.'],
  ['subscription_sharing_user_unavailable', 'User or workspace information is unavailable.'],
  ['chatpass_v2_scope_not_authorized', 'The signed scope does not authorize this operation.'],
  ['chatpass_v2_invalid_authorization_context', 'The signed permission context was not accepted.'],
]);
const diagnosticPaths = new Set([
  '/.well-known/openid-configuration', '/.well-known/jwks.json',
  '/api/accounts/oauth/token', '/api/accounts/oauth/revoke', '/v1/models', '/v1/responses',
]);

function safeContentType(headers) {
  const [mediaType, ...parameters] = (headers.get('content-type') ?? '').toLowerCase().split(';');
  if (!mediaType) return null;
  if (!['application/json', 'application/problem+json', 'text/plain', 'text/html', 'text/event-stream']
    .includes(mediaType.trim())) return '(unrecognized media type)';
  const charset = parameters.map(parameter => parameter.trim())
    .find(parameter => ['charset=utf-8', 'charset=us-ascii'].includes(parameter));
  return mediaType.trim() + (charset ? '; ' + charset : '');
}

const apiErrorTypes = new Set([
  'invalid_request_error', 'authentication_error', 'permission_error', 'rate_limit_error',
  'server_error', 'api_error', 'insufficient_quota',
]);
const apiErrorParams = new Set([
  'model', 'input', 'input[0]', 'input[0].content', 'input[0].role', 'instructions',
  'stream', 'store', 'tools', 'tools[0]', 'tools[0].type', 'tool_choice', 'additional_tools',
  'text', 'text.format', 'text.format.type', 'text.format.schema', 'service_tier',
  'max_output_tokens', 'previous_response_id',
]);

function apiErrorFields(error) {
  const code = typeof error === 'string' ? error : error?.code;
  return { code: providerCodes.has(code) ? code : null,
    error_type: apiErrorTypes.has(error?.type) ? error.type : null,
    error_param: apiErrorParams.has(error?.param) ? error.param : null };
}

function framingHeader(headers, name, allowed) {
  const value = headers.get(name);
  if (value === null) return null;
  const tokens = value.toLowerCase().split(',').map(item => item.trim());
  return tokens.length <= 4 && tokens.every(item => allowed.includes(item)) ? tokens.join(', ') : '(unrecognized)';
}

function transportInfo(endpoint, response) {
  const length = response.headers.get('content-length');
  return {
    content_type_present: response.headers.has('content-type'),
    content_length: length === null ? null : /^\d{1,15}$/.test(length) ? Number(length) : '(unrecognized)',
    transfer_encoding: framingHeader(response.headers, 'transfer-encoding', ['chunked', 'identity', 'gzip', 'deflate']),
    content_encoding: framingHeader(response.headers, 'content-encoding', ['identity', 'gzip', 'br', 'deflate', 'zstd']),
    redirected: response.redirected,
    location_present: response.headers.has('location'),
    response_url: response.url ? (response.url === endpoint ? 'expected' : 'different') : 'unavailable',
    proxy_env_configured: ['HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'].some(name => Boolean(process.env[name])),
    node_env_proxy_enabled: process.execArgv.includes('--use-env-proxy') || process.env.NODE_USE_ENV_PROXY === '1',
  };
}

function classifyPrefix(prefix) {
  if (/^(?:data:|event:|id:|retry:|:)/.test(prefix)) return 'sse';
  if (/^(?:\{|\[)/.test(prefix)) return 'json';
  if (/^(?:<!doctype\s+html\b|<html\b|<head\b|<body\b)/i.test(prefix)) return 'html';
  return 'unknown';
}

async function inspectBody(body, { peek = false } = {}) {
  const sample = Buffer.alloc(diagnosticBodyLimit);
  let bytes = 0;
  let complete = !body;
  let interrupted = false;
  let readError;
  const reader = body?.getReader();
  if (reader) {
    try {
      while (bytes < diagnosticBodyLimit) {
        const { done, value } = await reader.read();
        if (done) {
          complete = true;
          break;
        }
        sample.set(value.subarray(0, diagnosticBodyLimit - bytes), bytes);
        bytes += value.byteLength;
        if (peek && classifyPrefix(sample.subarray(0, Math.min(bytes, diagnosticBodyLimit))
          .toString('utf8').trimStart()) !== 'unknown') break;
      }
    } catch (error) {
      interrupted = true;
      if (peek) readError = error;
    } finally {
      if (!complete) {
        const cancelled = reader.cancel().catch(() => {});
        // A tee branch cannot finish cancellation before its sibling is consumed.
        if (!peek) await cancelled;
      }
      reader.releaseLock();
    }
  }
  const prefix = sample.subarray(0, Math.min(bytes, diagnosticBodyLimit)).toString('utf8').trimStart();
  const classification = bytes === 0 && complete ? 'empty' : classifyPrefix(prefix);
  let parsedJson = null;
  if (classification === 'json' && complete) {
    try { parsedJson = JSON.parse(prefix); } catch { /* No raw body logging. */ }
  }
  return { summary: { stream_present: Boolean(body), bytes_observed: bytes, byte_count_complete: complete,
    inspection_limit_bytes: diagnosticBodyLimit, interrupted, classification }, parsedJson, readError };
}

function responseInfo(stage, method, endpoint, response) {
  const { origin, pathname } = new URL(endpoint);
  const requestId = ['x-request-id', 'request-id'].map(header => response.headers.get(header))
    .find(value => value && /^(?:req_[a-z0-9_-]{6,80}|[a-f0-9]{16,64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(value));
  const cloudflare = response.headers.get('server')?.toLowerCase() === 'cloudflare';
  const ray = response.headers.get('cf-ray');
  const edgeId = ray && /^[a-f0-9]{12,32}-[a-z]{3}$/i.test(ray) ? ray : null;
  return { stage, method, endpoint: origin + (diagnosticPaths.has(pathname) ? pathname : '/[path withheld]'),
    status: response.status, content_type: safeContentType(response.headers), request_id: requestId ?? null,
    ...(cloudflare ? { edge: 'Cloudflare', edge_id: edgeId } : {}),
    ...(endpoint === responsesUrl ? { transport: transportInfo(endpoint, response) } : {}) };
}

function responseError(info, kind, description, api = {}, extra = {}) {
  const fields = apiErrorFields(api);
  return new ResponseDiagnostic(JSON.stringify({
    ...info, kind, ...fields, description: providerCodes.get(fields.code) ?? description, ...extra,
  }));
}

async function providerError(stage, method, endpoint, response, body = response.body) {
  const info = responseInfo(stage, method, endpoint, response);
  const mediaType = info.content_type?.split(';')[0];
  const inspection = endpoint === responsesUrl ? await inspectBody(body) : null;
  if (inspection) info.body = inspection.summary;
  if ((response.status >= 300 && response.status < 400) || response.redirected
    || info.transport?.response_url === 'different') {
    if (!inspection) await response.body?.cancel().catch(() => {});
    return responseError(info, 'unexpected_redirect', 'Redirect or unexpected response URL rejected.');
  }
  if (mediaType === 'application/json' || mediaType === 'application/problem+json'
    || inspection?.summary.classification === 'json') {
    const payload = inspection ? inspection.parsedJson : await json(response, diagnosticBodyLimit).catch(() => null);
    const api = payload?.error ?? payload;
    if (payload?.error || payload?.code || typeof payload?.detail === 'string') {
      return responseError(info, 'api_json_error', 'JSON error without a recognized provider code; raw details withheld.', api);
    }
    return responseError(info, 'unexpected_json', 'Unexpected JSON response; no usable error object or completed SSE stream.', api);
  }
  if (!inspection) await response.body?.cancel().catch(() => {});
  if (mediaType === 'text/html' || inspection?.summary.classification === 'html') {
    const challenge = info.edge === 'Cloudflare' && response.headers.get('cf-mitigated')?.toLowerCase() === 'challenge';
    return responseError(info, 'html_response', challenge ? 'Cloudflare reported a challenge.'
      : 'Received HTML instead of an API response. The HTML origin or policy is unconfirmed.');
  }
  return responseError(info, 'unexpected_http_response', 'Unexpected HTTP status or media type.');
}

async function request(stage, url, { body, token } = {}) {
  const method = body ? 'POST' : 'GET';
  const headers = { accept: 'application/json' };
  if (token) headers.authorization = 'Bearer ' + token;
  if (body) headers['content-type'] = 'application/x-www-form-urlencoded';
  const response = await fetch(url, { method, headers, body, redirect: 'error', signal: AbortSignal.timeout(15_000) });
  if (!response.ok) throw await providerError(stage, method, url, response);
  return response;
}

async function json(response, maxBytes = limit, measurement) {
  check(response.body, 'Missing response body');
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let bytes = 0;
  let data = '';
  for await (const chunk of response.body) {
    bytes += chunk.byteLength;
    if (measurement) measurement.bytes = bytes;
    check(bytes <= maxBytes, (measurement?.label ?? 'Response') + ' exceeded the byte limit '
      + '(read at least ' + bytes + ' bytes; limit ' + maxBytes + ' bytes)');
    data += decoder.decode(chunk, { stream: true });
  }
  return JSON.parse(data + decoder.decode());
}

async function readModelCatalog(response) {
  const measurement = { label: 'GET /v1/models response', bytes: 0 };
  const catalog = await json(response, modelCatalogLimit, measurement);
  check(Array.isArray(catalog?.models), 'GET /v1/models did not return a model catalog');
  const slugs = catalog.models.filter(item => item?.visibility === 'list').map(item => item.slug)
    .filter(value => typeof value === 'string' && /^[a-z0-9][a-z0-9.-]{0,79}$/.test(value));
  return { slugs, bytes: measurement.bytes };
}

function verifyIdentity(jwt, keys, client, nonce, now = Date.now() / 1000) {
  const parts = jwt.split('.');
  check(parts.length === 3 && parts.every(value => /^[\w-]+$/.test(value)), 'Invalid ID token encoding');
  const [head, claims, signature] = parts;
  const header = JSON.parse(Buffer.from(head, 'base64url'));
  check(header.alg === 'RS256' && typeof header.kid === 'string' && !header.crit, 'Unexpected ID token algorithm');
  const candidates = keys.filter(key => key.kty === 'RSA' && key.kid === header.kid
    && (!key.use || key.use === 'sig') && (!key.alg || key.alg === 'RS256'));
  check(candidates.length === 1, 'Unknown ID token signing key');
  const key = createPublicKey({ key: candidates[0], format: 'jwk' });
  check(verify('RSA-SHA256', Buffer.from(head + '.' + claims), key,
    Buffer.from(signature, 'base64url')), 'Invalid ID token signature');
  const token = JSON.parse(Buffer.from(claims, 'base64url'));
  const audience = Array.isArray(token.aud) ? token.aud : [token.aud];
  check(token.iss === issuer && audience.includes(client)
    && (audience.length === 1 && token.azp === undefined || token.azp === client)
    && Number.isFinite(token.exp) && token.exp > now
    && Number.isFinite(token.iat) && token.iat <= now + 5
    && (token.nbf === undefined || Number.isFinite(token.nbf) && token.nbf <= now + 5)
    && (nonce === undefined || token.nonce === nonce) && typeof token.sub === 'string' && token.sub.length > 0,
  'Invalid ID token claims');
  return token.sub;
}

function isIssuedClient(value) {
  return typeof value === 'string' && /^[A-Za-z0-9_-]{1,200}$/.test(value)
    && value !== 'dynamic_agent_client';
}

function callbackValues(raw, redirectUri, state, issuedClient) {
  const url = new URL(raw, redirectUri);
  const values = url.searchParams.getAll('state');
  const valid = url.origin === new URL(redirectUri).origin && url.pathname === callbackPath
    && values.length === 1 && Buffer.byteLength(values[0]) === Buffer.byteLength(state)
    && timingSafeEqual(Buffer.from(values[0]), Buffer.from(state));
  if (!valid) return null;
  const returnedIssuers = url.searchParams.getAll('iss');
  check(!returnedIssuers.length || returnedIssuers.length === 1 && returnedIssuers[0] === issuer,
    'Incorrect authorization issuer');
  check(!url.searchParams.has('error'), 'Consent declined or sign-in rejected');
  const ids = url.searchParams.getAll('client_id');
  const codes = url.searchParams.getAll('code');
  check(codes.length === 1 && codes[0], 'Missing authorization code');
  if (issuedClient) {
    check(ids.length === 0 || ids.length === 1 && ids[0] === issuedClient, 'Unexpected registered client ID');
    return { client: issuedClient, code: codes[0] };
  }
  check(ids.length === 1 && isIssuedClient(ids[0]), 'Missing issued client ID');
  return { client: ids[0], code: codes[0] };
}

async function openBrowser(url) {
  const executable = join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'rundll32.exe');
  const child = spawn(executable, ['url.dll,FileProtocolHandler', url.href], { stdio: 'ignore' });
  await new Promise((resolve, reject) => {
    child.once('spawn', resolve);
    child.once('error', reject);
  });
}

function authorizationUrl(host, issuedClient, redirectUri, state, nonce, verifier) {
  const url = new URL(issuer + '/api/accounts/authorize');
  url.search = new URLSearchParams({
    client_id: issuedClient ?? 'dynamic_agent_client',
    ...(!issuedClient ? { agent_name_hint: 'AI Journal' } : {}),
    ext_agent_host_id: host, redirect_uri: redirectUri, resource,
    response_type: 'code', scope: 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct',
    state, nonce, code_challenge_method: 'S256',
    code_challenge: createHash('sha256').update(verifier).digest('base64url'),
  });
  return url;
}

async function authorize(host, issuedClient) {
  const state = random();
  const nonce = random();
  const verifier = random();
  let redirectUri;
  let timer;
  const server = createServer();
  let receive;
  let fail;
  const callback = new Promise((resolve, reject) => { receive = resolve; fail = reject; });
  callback.catch(() => {});
  server.on('request', (req, res) => {
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('Referrer-Policy', 'no-referrer');
    res.setHeader('Content-Type', 'text/plain; charset=utf-8');
    if (req.method !== 'GET' || req.headers.host !== new URL(redirectUri).host) {
      res.writeHead(404).end();
      return;
    }
    try {
      const result = callbackValues(req.url, redirectUri, state, issuedClient);
      if (!result) {
        res.writeHead(400).end('Invalid callback.');
        return;
      }
      res.end('Callback received. Return to the AI Journal console.');
      receive(result);
    } catch {
      res.writeHead(400).end('Authorization failed. Return to the console.');
      fail(new TrialError('Browser rejected authorization or returned an invalid callback'));
    }
  });
  try {
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', resolve);
    });
    redirectUri = 'http://127.0.0.1:' + server.address().port + callbackPath;
    const url = authorizationUrl(host, issuedClient, redirectUri, state, nonce, verifier);
    timer = setTimeout(() => fail(new TrialError('Browser authorization timed out')), 180_000);
    await openBrowser(url);
    return { ...await callback, nonce, verifier, redirectUri };
  } finally {
    clearTimeout(timer);
    server.close();
    server.closeAllConnections();
  }
}

async function hostId(directory) {
  const filename = join(directory, 'host-id.txt');
  await writeFile(filename, 'urn:uuid:' + randomUUID(), { flag: 'wx' }).catch(error => {
    if (error.code !== 'EEXIST') throw error;
  });
  const host = await readFile(filename, 'utf8');
  check(/^urn:uuid:[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/.test(host),
    'Invalid research host ID');
  return host;
}

const diagnosticEventTypes = new Set([
  'response.created', 'response.queued', 'response.in_progress', 'response.completed',
  'response.failed', 'response.incomplete', 'error',
  'response.output_item.added', 'response.output_item.done',
  'response.content_part.added', 'response.content_part.done',
  'response.output_text.delta', 'response.output_text.done', 'response.output_text.annotation.added',
  'response.reasoning_text.delta', 'response.reasoning_text.done',
  'response.reasoning_summary_part.added', 'response.reasoning_summary_part.done',
  'response.reasoning_summary_text.delta', 'response.reasoning_summary_text.done',
  'response.refusal.delta', 'response.refusal.done',
]);
const namedToolEvent = /^response\.(?:(?:function_call_arguments|custom_tool_call_input|mcp_call_arguments|code_interpreter_call_code|shell_call_output_content)\.(?:delta|done)|(?:file_search_call|web_search_call|image_generation_call|code_interpreter_call|mcp_call|mcp_list_tools)\.(?:in_progress|searching|generating|interpreting|partial_image|completed|failed)|shell_call_command\.(?:added|delta|done))$/;
const toolType = /(?:^|[._])(?:tool|function_call|custom_tool|web_search|file_search|mcp|shell_call|local_shell|computer_call|code_interpreter|image_generation|apply_patch)(?:[._]|$)/;

function safeEventType(type) {
  if (typeof type !== 'string') return 'invalid_event_type';
  if (diagnosticEventTypes.has(type) || namedToolEvent.test(type)) return type;
  return 'unknown:' + createHash('sha256').update(type).digest('hex').slice(0, 12);
}

function recordEvent(trace, event) {
  const type = safeEventType(event?.type);
  const sequence = event?.sequence_number;
  trace.current = { type, ordinal: ++trace.count,
    sequence_number: Number.isSafeInteger(sequence) && sequence >= 0 ? sequence : null };
  if (trace.first.length < 12) trace.first.push(type);
  else {
    trace.last.push(type);
    if (trace.last.length > 12) trace.last.shift();
  }
}

function traceFields(trace) {
  const omitted = trace.count - trace.first.length - trace.last.length;
  return { event_count: trace.count, event_types: [...trace.first, ...(omitted ? ['...'] : []), ...trace.last],
    omitted_events: omitted };
}

class StreamFailure extends TrialError {
  constructor(kind, api, reason, diagnostics = {}) {
    super(kind);
    this.api = api;
    this.reason = reason;
    this.diagnostics = diagnostics;
  }
}

function checkItem(item, finished = false) {
  check(item?.type === 'reasoning' || item?.type === 'message', 'Unexpected output item (tools are disabled)');
  if (item.type === 'message') {
    check(item.role === 'assistant' && Array.isArray(item.content)
      && (!finished || item.status === 'completed'), 'Invalid assistant output item');
    for (const part of item.content) {
      check(part?.type === 'output_text' && typeof part.text === 'string', 'Refusal or unexpected message content');
    }
  }
}

function sizeDiagnostic(scope, observedBytes, limitBytes, complete) {
  return { size: { scope, observed_bytes: observedBytes, limit_bytes: limitBytes, complete } };
}


function completedOutput(response) {
  check(response?.status === 'completed' && response.error == null && response.incomplete_details == null
    && Array.isArray(response.output), 'Invalid final response status or output');
  const parts = [];
  let outputBytes = 0;
  for (const item of response.output) {
    if (item.type !== 'message') continue;
    for (const part of item.content) {
      outputBytes += Buffer.byteLength(part.text);
      parts.push(part.text);
    }
  }
  if (outputBytes > limit) throw new StreamFailure('sdk_output_too_large', undefined, undefined,
    sizeDiagnostic('final_output', outputBytes, limit, true));
  const text = parts.join('');

  check(text.trim(), 'Missing final text');
  const usage = Object.fromEntries([
    ['input', response.usage?.input_tokens], ['output', response.usage?.output_tokens],
    ['total', response.usage?.total_tokens], ['reasoning', response.usage?.output_tokens_details?.reasoning_tokens],
    ['cached', response.usage?.input_tokens_details?.cached_tokens],
  ].filter(([, value]) => Number.isSafeInteger(value) && value >= 0));
  const model = typeof response.model === 'string' && /^[a-z0-9][a-z0-9._:-]{0,127}$/i.test(response.model)
    ? response.model : null;
  return { text, outputBytes, model, status: response.status, usage: Object.keys(usage).length ? usage : null };
}

function checkSdkEvent(event, result, trace) {
  recordEvent(trace, event);
  if (trace.count > sdkEventLimit) throw new StreamFailure('sdk_event_limit', undefined, undefined,
    { observed_events: trace.count, limit_events: sdkEventLimit });
  check(event && typeof event.type === 'string' && event.type.length > 0, 'Invalid SDK Responses event');
  const { type, response } = event;
  if (['response.completed', 'response.failed', 'response.incomplete', 'error'].includes(type)) {
    trace.terminal = type;
  }
  if (type === 'response.failed') throw new StreamFailure(type, response?.error);
  if (type === 'response.incomplete') {
    const reason = response?.incomplete_details?.reason;
    throw new StreamFailure(type, response?.error,
      reason === 'max_output_tokens' || reason === 'content_filter' ? reason : null);
  }
  if (type === 'error' || event.error != null || response?.error != null) {
    throw new StreamFailure('error', event.error ?? response?.error ?? event);
  }
  check(!result, 'Event after response.completed');
  check(!toolType.test(type) && !namedToolEvent.test(type)
    && !toolType.test(typeof event.part?.type === 'string' ? event.part.type : ''), 'Tool event rejected');
  check(!['response.refusal.delta', 'response.refusal.done'].includes(type)
    && event.part?.type !== 'refusal', 'Model refused the request');
  if (type === 'response.output_text.delta') {
    check(typeof event.delta === 'string', 'Invalid output text delta');
    trace.outputDeltaBytes += Buffer.byteLength(event.delta);
    if (trace.outputDeltaBytes > limit) throw new StreamFailure('sdk_output_too_large', undefined, undefined,
      sizeDiagnostic('output_text_delta', trace.outputDeltaBytes, limit, false));
  }
  const finished = type === 'response.completed';
  if (type === 'response.output_item.added' || type === 'response.output_item.done'
    || event.item !== undefined) checkItem(event.item, type === 'response.output_item.done');
  if (event.output_item !== undefined) checkItem(event.output_item);
  if (Array.isArray(event.output)) for (const item of event.output) checkItem(item);
  if (response?.tools != null) {
    check(Array.isArray(response.tools) && response.tools.length === 0, 'Tools declared in response');
  }
  if (Array.isArray(response?.output)) for (const item of response.output) checkItem(item, finished);
  return finished ? completedOutput(response) : result;
}

async function sdkResponse(response, stage, info, transform, signal) {
  const redirected = response.redirected || info.transport.response_url === 'different';
  let body = response.body?.pipeThrough(transform, { signal });
  let detected = false;
  if (response.status === 200 && body && response.url === responsesUrl && !redirected
    && !info.transport.content_type_present && !info.transport.location_present) {
    const [sample, playback] = body.tee();
    body = playback;
    const { summary, readError } = await inspectBody(sample, { peek: true });
    if (summary.interrupted) throw readError;
    detected = summary.classification === 'sse' && !summary.interrupted;
  }
  if (!response.ok || redirected || (!detected && info.content_type?.split(';')[0] !== 'text/event-stream')) {
    throw await providerError(stage, 'POST', responsesUrl, response, body);
  }
  check(body, 'Missing response body');
  return { body, detected };
}

const networkCodes = new Set([
  'ECONNRESET', 'ECONNREFUSED', 'ECONNABORTED', 'ETIMEDOUT', 'EPIPE', 'ENETUNREACH', 'EHOSTUNREACH',
  'ENOTFOUND', 'EAI_AGAIN', 'UND_ERR_SOCKET', 'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_HEADERS_TIMEOUT',
  'UND_ERR_BODY_TIMEOUT', 'UND_ERR_ABORTED', 'UND_ERR_RES_CONTENT_LENGTH_MISMATCH',
  'ERR_STREAM_PREMATURE_CLOSE', 'ERR_TLS_CERT_ALTNAME_INVALID', 'CERT_HAS_EXPIRED',
  'DEPTH_ZERO_SELF_SIGNED_CERT', 'SELF_SIGNED_CERT_IN_CHAIN', 'UNABLE_TO_VERIFY_LEAF_SIGNATURE',
]);

function safeNetworkCode(error) {
  for (let depth = 0; error && depth < 5; depth++, error = error.cause) {
    if (networkCodes.has(error.code)) return error.code;
  }
  return null;
}

function sdkError(OpenAI, info, error, trace, transport) {
  const extra = { ...transport, ...(trace.current ? { rejected_event: trace.current } : {}) };
  if (error instanceof StreamFailure) {
    if (error.reason) extra.incomplete_reason = error.reason;
    return responseError(info, error.message, error.message === 'stream_unfinished'
      ? 'The SDK stream ended without response.completed.' : error.diagnostics.size
        ? 'Model output exceeded the byte limit.' : 'The SDK stream reported a terminal failure.',
      error.api, { ...extra, ...error.diagnostics });
  }
  if (error instanceof TrialError) return responseError(info, 'sdk_rejected', error.message, undefined, extra);
  if (error instanceof SyntaxError) {
    return responseError(info, 'sdk_invalid_sse', 'The SDK could not parse the SSE event JSON.', undefined, extra);
  }
  if (OpenAI.APIError && error instanceof OpenAI.APIError && !Number.isInteger(error.status)
    && (error.error != null || error.code != null)) {
    return responseError(info, 'sdk_api_error', 'The SDK reported an API error in the stream.', error.error ?? error, extra);
  }
  if (error?.name === 'AbortError' || error?.name === 'TimeoutError' || error?.name === 'APIConnectionTimeoutError') {
    return responseError(info, 'sdk_timeout', 'The SDK request timed out or was cancelled.', undefined, extra);
  }
  return responseError(info, 'sdk_transport_error', 'The SDK request or stream failed; raw SDK diagnostics withheld.',
    undefined, extra);
}

function sdkRequest(model, input, { instructions, schema }) {
  const data = { model, input, store: false, stream: true };
  if (schema) Object.assign(data, { instructions, tools: [], tool_choice: 'none',
    text: { format: { type: 'json_schema', name: 'journal_batch', strict: true, schema } } });
  return data;
}

async function sdkProbe(OpenAI, token, model, input, { instructions, schema, fetchResponse = globalThis.fetch, onComplete = console.log, timing = defaultSdkTiming, requestLimitBytes = standardRequestLimit } = {}) {
  check(requestLimitBytes === standardRequestLimit || requestLimitBytes === desktopRequestLimit, 'Invalid request byte policy');
  check(typeof token === 'string' && token.length > 0, 'Explicit OAuth token is required');
  const stage = schema ? 'sdk_structured_extraction' : 'sdk_plain_text';
  const trace = { count: 0, first: [], last: [], current: null, terminal: null, outputDeltaBytes: 0 };
  const data = sdkRequest(model, input, { instructions, schema });
  const { headersMs, idleMs, totalMs } = timing;
  check([headersMs, idleMs, totalMs].every(value => Number.isSafeInteger(value) && value > 0),
    'Invalid SDK timing policy');
  const controller = new AbortController();
  const signal = controller.signal;
  let headerTimer;
  let idleTimer;
  let totalTimer;
  let timedOut;
  let lastEvent;
  function expire(scope, deadlineMs) {
    if (signal.aborted) return;
    timedOut = { scope, limit_ms: deadlineMs, elapsed_ms: Math.round(performance.now() - started),
      ...(lastEvent === undefined ? {} : { since_last_event_ms: Math.round(performance.now() - lastEvent) }) };
    controller.abort(new DOMException('SDK request deadline reached', 'TimeoutError'));
  }
  function waitForEvent() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => expire('sse_idle', idleMs), idleMs);
  }
  let calls = 0;
  let info = { stage, method: 'POST', endpoint: responsesUrl };
  let rejectedResponse;
  let bytes = 0;
  let detected = false;
  let transportStage = 'request_setup';
  const client = new OpenAI({
    apiKey: token, baseURL: resource, organization: null, project: null,
    maxRetries: 0, timeout: headersMs + idleMs + 1_000, logLevel: 'off',
    defaultHeaders: { Accept: 'text/event-stream' },
    fetch: async (url, options) => {
      try {
        check(++calls === 1 && String(url) === responsesUrl && options?.method === 'POST',
          'Only one POST to the official Responses endpoint is allowed');
        check(typeof options.body === 'string' && Buffer.byteLength(options.body) <= requestLimitBytes,
          'Request exceeded the ' + requestLimitBytes / 1024 + ' KiB byte limit or has an unexpected body');
        const signals = options.signal ? AbortSignal.any([options.signal, signal]) : signal;
        transportStage = 'http_headers';
        headerTimer = setTimeout(() => expire('http_headers', headersMs), headersMs);
        let response;
        try {
          response = await fetchResponse(url, { ...options, redirect: 'manual', signal: signals });
        } finally {
          clearTimeout(headerTimer);
        }
        info = responseInfo(stage, 'POST', responsesUrl, response);
        if (response.status === 200) waitForEvent();
        const transform = new TransformStream({
          transform(chunk, controller) {
            bytes += chunk.byteLength;
            if (bytes > sdkStreamLimit) {
              rejectedResponse = responseError(info, 'sdk_sse_too_large', 'SSE stream exceeded the byte limit.',
                undefined, { ...traceFields(trace), ...sizeDiagnostic('sse_stream', bytes, sdkStreamLimit, false) });
              throw rejectedResponse;
            }
            controller.enqueue(chunk);
          },
        });
        transportStage = 'response_headers';
        if (response.status === 200 && !info.transport.content_type_present) transportStage = 'sse_detection';
        const selected = await sdkResponse(response, stage, info, transform, signals);
        detected = selected.detected;
        transportStage = 'sse_stream';
        const headers = new Headers(response.headers);
        if (detected) headers.set('Content-Type', 'text/event-stream');
        return new Response(selected.body, { status: response.status, headers });
      } catch (error) {
        if (error instanceof TrialError) rejectedResponse = error;
        throw error;
      }
    },
  });
  const started = performance.now();
  totalTimer = setTimeout(() => expire('request_total', totalMs), totalMs);
  try {
    const stream = await client.responses.create(data, { signal });
    let result;
    for await (const event of stream) {
      signal.throwIfAborted();
      result = checkSdkEvent(event, result, trace);
      lastEvent = performance.now();
      waitForEvent();
    }
    trace.current = null;
    if (rejectedResponse) throw rejectedResponse;
    signal.throwIfAborted();
    if (!result) throw new StreamFailure('stream_unfinished');
    if (!schema) check(result.text.trim() === expectedProbeText, 'The simple synthetic response differed from expected text');
    onComplete(JSON.stringify({ ...info, kind: 'sdk_sse_completed',
      sse_detected_without_content_type: detected, requested_model: model, model: result.model,
      response_status: result.status, ...(!schema ? { output_text: result.text.trim() } : {}),
      elapsed_ms: Math.round(performance.now() - started), bytes, sse_bytes: bytes,
      output_bytes: result.outputBytes, usage: result.usage, ...traceFields(trace) }));
    return result.text;
  } catch (error) {
    if (rejectedResponse && rejectedResponse !== error) error = rejectedResponse;
    if (rejectedResponse instanceof ResponseDiagnostic) throw rejectedResponse;
    const transport = { ...traceFields(trace), sse_bytes: bytes, connection: {
      stage: transportStage, elapsed_ms: Math.round(performance.now() - started),
      network_code: safeNetworkCode(error), terminal_event: trace.terminal,
    } };
    if (timedOut) throw responseError(info, 'sdk_timeout', 'Configured request deadline reached.',
      undefined, { ...transport, timeout: timedOut });
    throw sdkError(OpenAI, info, error, trace, transport);
  } finally {
    clearTimeout(headerTimer);
    clearTimeout(idleTimer);
    clearTimeout(totalTimer);
    controller.abort();
  }
}

async function loadSdk() {
  try {
    const packageDir = new URL('./node_modules/openai/', import.meta.url);
    const entry = import.meta.resolve('openai');
    check(entry.startsWith(packageDir.href), 'Expected OpenAI SDK inside research/node_modules');
    const metadata = JSON.parse(await readFile(new URL('package.json', packageDir), 'utf8'));
    check(metadata.name === 'openai' && metadata.version === '7.76.0', 'Expected locked OpenAI SDK 7.76.0');
    return (await import(entry)).default;
  } catch (error) {
    if (error instanceof TrialError) throw error;
    throw new TrialError('Locked OpenAI SDK 7.76.0 is unavailable in research/node_modules.');
  }
}

async function discoverProvider() {
  check(process.env.NODE_TLS_REJECT_UNAUTHORIZED !== '0', 'TLS verification must be enabled');
  const metadata = await json(await request('oidc_discovery', discovery));
  check(metadata.issuer === issuer && metadata.token_endpoint === tokenUrl
    && metadata.authorization_endpoint === issuer + '/api/accounts/authorize', 'Unexpected OAuth metadata');
  return metadata;
}

export { TrialError, ResponseDiagnostic, check, pathAt, request, json, readModelCatalog, verifyIdentity, isIssuedClient, callbackValues, authorizationUrl, authorize, hostId, safeEventType, networkCodes, sdkProbe, sdkRequest, loadSdk, discoverProvider, providerError, issuer, resource, callbackPath, tokenUrl, responsesUrl, discovery, expectedProbeText, limit, sdkStreamLimit, modelCatalogLimit, realSdkTiming, desktopRequestLimit };
