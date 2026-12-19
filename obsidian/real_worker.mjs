import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { publicError, withAccess } from './auth.mjs';
import { check, loadSdk, ResponseDiagnostic, networkCodes, realSdkTiming, safeEventType, sdkProbe, sdkRequest, desktopRequestLimit } from '../research/siwc_transport.mjs';

const model = 'gpt-6.2-sol';
const phases = new Set(['configuration', 'recovery', 'checkpoint', 'sources', 'plans',
  'model', 'validation', 'staging', 'commit', 'presentation']);

const fingerprint = proposal => createHash('sha256').update(
  JSON.stringify([proposal.instructions, proposal.context, proposal.schema])).digest('hex');

function preview(proposal, requestLimitBytes) {
  check(typeof proposal?.instructions === 'string' && typeof proposal.context === 'string' && proposal.schema,
    'Missing preview payload');
  const input = [{ role: 'user', content: 'DATA JSON\n' + proposal.context }];
  const size = Buffer.byteLength(JSON.stringify(sdkRequest(model, input, proposal)));
  if (size > requestLimitBytes) return null;
  const data = JSON.parse(proposal.context);
  return { size, sources: data.snapshots.map(snapshot => ({
    source_id: snapshot.source_id, snapshot_id: snapshot.snapshot_id, messages: snapshot.messages.map(({ author, locator, content }) =>
      ({ author, locator, content })),
  })), tail: data.previous_chat_context, earlier_text_outside_tail: data.earlier_text_outside_tail,
  image_parts: data.unavailable_chat_image_parts,
  knowledge: data.knowledge.map(({ title, content, version }) => ({ title, content, version })) };
}

function modelFailure(error) {
  const known = publicError(error);
  const result = { code: known === 'request_failed' ? 'model_request_failed' : known, stage: 'model' };
  if (!(error instanceof ResponseDiagnostic)) return result;
  const diagnostic = JSON.parse(error.message);
  if (Number.isInteger(diagnostic.status) && diagnostic.status >= 100 && diagnostic.status <= 599) {
    result.http_status = diagnostic.status;
  }
  const kinds = new Set(['sdk_timeout', 'sdk_transport_error', 'sdk_response_too_large', 'sdk_sse_too_large', 'sdk_output_too_large', 'sdk_event_limit', 'sdk_invalid_sse',
    'sdk_api_error', 'stream_unfinished', 'sdk_rejected', 'unexpected_http_response', 'html_response',
    'unexpected_redirect', 'api_json_error', 'unexpected_json']);
  if (kinds.has(diagnostic.kind)) result.model_kind = diagnostic.kind;
  const connection = diagnostic.connection;
  if (['sdk_transport_error', 'stream_unfinished', 'sdk_timeout'].includes(result.model_kind)
      && ['request_setup', 'http_headers', 'response_headers', 'sse_detection', 'sse_stream'].includes(connection?.stage)
      && [connection.elapsed_ms, diagnostic.event_count, diagnostic.sse_bytes]
        .every(value => Number.isSafeInteger(value) && value >= 0)) {
    const eventTypes = Array.isArray(diagnostic.event_types) ? diagnostic.event_types.slice(0, 25)
      .filter(value => typeof value === 'string' && (safeEventType(value) === value
        || /^(?:unknown:[a-f0-9]{12}|invalid_event_type|\.\.\.)$/.test(value))) : [];
    result.transport_failure = { kind: result.model_kind, stage: connection.stage,
      elapsed_ms: connection.elapsed_ms, events: diagnostic.event_count, sse_bytes: diagnostic.sse_bytes,
      event_types: eventTypes,
      network_code: networkCodes.has(connection.network_code) ? connection.network_code : null,
      terminal_event: ['response.completed', 'response.failed', 'response.incomplete', 'error'].includes(connection.terminal_event)
        ? connection.terminal_event : null,
      ...(result.http_status ? { http_status: result.http_status } : {}),
    };
  }
  const timeout = diagnostic.timeout;
  if (['http_headers', 'sse_idle', 'request_total'].includes(timeout?.scope)
      && Number.isSafeInteger(timeout.limit_ms) && Number.isSafeInteger(timeout.elapsed_ms)) {
    result.timeout = { scope: timeout.scope, limit_ms: timeout.limit_ms, elapsed_ms: timeout.elapsed_ms,
      ...(Number.isSafeInteger(timeout.since_last_event_ms) ? { since_last_event_ms: timeout.since_last_event_ms } : {}),
      ...(Number.isSafeInteger(diagnostic.event_count) ? { events: diagnostic.event_count } : {}),
      ...(Number.isSafeInteger(diagnostic.sse_bytes) ? { sse_bytes: diagnostic.sse_bytes } : {}) };
  }
  const size = diagnostic.size;
  if (['sse_stream', 'final_output', 'output_text_delta'].includes(size?.scope)
      && Number.isSafeInteger(size.observed_bytes) && Number.isSafeInteger(size.limit_bytes)
      && size.observed_bytes > size.limit_bytes && size.limit_bytes > 0) {
    result.response_size = { scope: size.scope, observed_bytes: size.observed_bytes,
      limit_bytes: size.limit_bytes, complete: size.complete === true };
  }
  if (diagnostic.kind === 'sdk_event_limit' && Number.isSafeInteger(diagnostic.observed_events)
      && Number.isSafeInteger(diagnostic.limit_events) && diagnostic.observed_events > diagnostic.limit_events
      && diagnostic.limit_events > 0) {
    result.event_limit = { observed: diagnostic.observed_events, limit: diagnostic.limit_events };
  }
  if (typeof diagnostic.request_id === 'string'
      && /^(?:req_[a-z0-9_-]{6,80}|[a-f0-9]{16,64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(diagnostic.request_id)) {
    result.request_id = diagnostic.request_id;
  }
  return result;
}


const pauseMs = 30 * 60_000;

class SeriesControl {
  constructor(id, control) {
    this.id = id;
    this.state = 'running';
    this.read(control);
  }

  async read(control) {
    try {
      while (this.state !== 'stopped') {
        const item = await control.next();
        if (item.done) break;
        const value = item.value;
        if (value?.id !== this.id) continue;
        const previous = this.state;
        if (value.command === 'pause' && this.state === 'running') this.state = 'paused';
        if (value.command === 'resume' && this.state === 'paused') this.state = 'running';
        if (value.command === 'stop') this.state = 'stopped';
        if (previous !== this.state) this.wake?.();
      }
    } catch { /* The controlling process disconnected. */ }
    this.state = 'stopped';
    this.wake?.();
  }

  async permit(emit, watchdog) {
    if (this.state === 'paused') {
      let timer;
      try {
        const expired = new Promise(resolve => {
          timer = setTimeout(() => { this.state = 'stopped'; resolve(); }, pauseMs);
        });
        watchdog(pauseMs + 60_000);
        const first = new Promise(resolve => { this.wake = resolve; });
        emit({ type: 'series_paused' });
        await Promise.race([first, expired]);
        while (this.state === 'paused') {
          const changed = new Promise(resolve => { this.wake = resolve; });
          await Promise.race([changed, expired]);
        }
      } finally {
        clearTimeout(timer);
        this.wake = null;
      }
      watchdog();
      if (this.state === 'running') emit({ type: 'series_resumed' });
    }
    return this.state === 'running';
  }
}

export async function realTrial({ python, root, catalog, inspectRun = false, previewOne = false, series = false, requestLimit = null, repository, env, frames, control,
  emit, sendRequest, spawnWorker = spawn }, options) {
  check(!series || (!catalog && !inspectRun && !previewOne
    && (requestLimit === null || Number.isSafeInteger(requestLimit) && requestLimit > 0)), 'Invalid series limit');
  const requestLimitBytes = desktopRequestLimit;
  const child = spawnWorker(python, ['-E', '-s', '-B', '-m', 'ai_journal.desktop_real', '--root', root,
    ...(catalog ? ['--catalog'] : []), ...(inspectRun ? ['--inspect-run'] : []), ...(previewOne ? ['--preview-one'] : []),
    ...(series ? ['--series-limit', requestLimit === null ? 'all' : String(requestLimit)] : [])], {
    cwd: repository, env, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
  });
  child.stdin.on('error', () => {});
  const closed = new Promise(resolve => {
    child.once('error', () => resolve(1));
    child.once('close', code => resolve(code ?? 1));
  });
  let timer;
  function watchdog(ms = 600_000) {
    clearTimeout(timer);
    timer = setTimeout(() => child.kill(), ms);
  }
  watchdog(series ? undefined : previewOne ? 720_000 : 1_500_000);
  let commands;
  let gated = 0;
  let allowed = 0;
  let attempted = 0;
  let planned = false;
  let reviewed;
  let outcome;
  let failed;
  try {
    child.stdin.write(JSON.stringify(options) + '\n');
    if (catalog || inspectRun) child.stdin.end();
    for await (const event of frames(child.stdout)) {
      if (series) watchdog();
      if (event.type === 'batch_plan') {
        check(!catalog && !inspectRun && !planned && Number.isSafeInteger(event.round_requests)
          && event.round_requests >= 1 && Number.isSafeInteger(event.planned_requests)
          && event.planned_requests >= event.round_requests
          && (series ? event.round_requests === Math.min(event.planned_requests, requestLimit ?? event.planned_requests)
            : event.round_requests <= (previewOne ? 1 : 4)),
          'Unexpected trial plan');
        planned = true;
        let sources;
        if (previewOne) {
          sources = preview(event.preview, requestLimitBytes);
          if (!sources) {
            failed = { type: 'failure', code: 'request_too_large' };
            child.stdin.end('{"continue":false}\n');
            continue;
          }
          reviewed = fingerprint(event.preview);
        }
        const id = randomUUID();
        emit({ type: 'consent', id, model, project: options.project,
          project_name: event.project_name,
          verified_chats: event.verified_chats, changed_chats: event.changed_chats,
          export_bytes: event.export_bytes, planned_requests: event.planned_requests,
          round_requests: event.round_requests, approx_input_tokens: event.approx_input_tokens, series,
          approx_round_tokens: event.approx_round_tokens, image_parts: event.image_parts,
          ...(sources ? { preview: sources } : {}) });
        let consentTimer;
        let answer;
        try {
          const expiry = new Promise(resolve => { consentTimer = setTimeout(resolve, previewOne ? 300_000 : 90_000); });
          answer = (await Promise.race([control.next(), expiry]))?.value;
        } finally {
          clearTimeout(consentTimer);
        }
        if (answer?.id !== id || answer?.approved !== true) {
          failed = { type: 'failure', code: 'cancelled' };
          child.stdin.end('{"continue":false}\n');
        } else {
          allowed = event.round_requests;
          if (series) commands = new SeriesControl(id, control);
          child.stdin.write('{"continue":true}\n');
        }
      } else if (event.type === 'batch_ready') {
        check(series && commands && !failed && event.number === attempted + 1
          && gated === attempted && event.number <= allowed, 'Unexpected trial series boundary');
        if (await commands.permit(emit, watchdog)) {
          gated = event.number;
          child.stdin.write('{"continue":true}\n');
        } else {
          child.stdin.end('{"continue":false}\n');
        }
      } else if (event.type === 'propose') {
        check(!catalog && !inspectRun && planned && !failed && ++attempted <= allowed
          && (!series || gated === attempted), 'Unexpected trial proposal');
        if (previewOne && fingerprint(event) !== reviewed) {
          failed = { type: 'failure', code: 'preview_changed' };
          child.stdin.end('{}\n');
          continue;
        }
        const input = [{ role: 'user', content: 'DATA JSON\n' + event.context }];
        const config = { instructions: event.instructions, schema: event.schema };
        const requestBytes = Buffer.byteLength(JSON.stringify(sdkRequest(model, input, config)));
        if (requestBytes > requestLimitBytes) {
          failed = { type: 'failure', code: 'request_too_large' };
          child.stdin.end('{}\n');
          continue;
        }
        try {
          let metrics;
          const text = sendRequest
            ? await sendRequest(input, config)
            : await withAccess(join(root, 'credentials'), async token => sdkProbe(await loadSdk(), token, model,
              input, { ...config, timing: realSdkTiming, requestLimitBytes, onComplete: line => {
                const data = JSON.parse(line);
                metrics = { elapsed_ms: data.elapsed_ms, usage: data.usage, model: data.model,
                  sse_bytes: data.sse_bytes, output_bytes: data.output_bytes };
                emit({ type: 'usage', ...metrics, simulated: false });
              } }));
          child.stdin.write(JSON.stringify({ text, metrics }) + '\n');
        } catch (error) {
          failed = { type: 'failure', ...modelFailure(error) };
          child.stdin.end(JSON.stringify(failed.transport_failure
            ? { transport_failure: failed.transport_failure } : {}) + '\n');
        }
      } else if ((event.type === 'progress' && phases.has(event.stage))
                 || (!catalog && !inspectRun && ['batch_progress', 'batch_started'].includes(event.type))) {
        emit(event);
      } else {
        check(['failure', catalog ? 'catalog' : inspectRun ? 'inspection' : 'result'].includes(event.type), 'Unexpected trial result');
        outcome = event;
      }
    }
    const code = await closed;
    if (failed || code || !outcome) {
      const fallback = outcome?.type === 'failure' ? outcome : {
        ...outcome, type: 'failure', code: outcome?.type === 'result' ? 'worker_exit_after_result' : 'worker_result_missing',
        ...(code ? { exit_status: code } : {}),
      };
      emit(failed ? { ...outcome, ...failed } : fallback);
      return 1;
    }
    emit(outcome);
    return 0;

  } finally {
    clearTimeout(timer);
    child.stdin.destroy();
    if (child.exitCode === null && child.signalCode === null) child.kill();
  }
}

