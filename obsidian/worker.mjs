import { execFile, spawn, spawnSync } from 'node:child_process';
import { lstat, realpath } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { realTrial } from './real_worker.mjs';
import { moduleArgs } from './python_runtime.mjs';
import { authFailure, authStatus, checkProtection, prepareProfile, publicError, signIn, signOut, withAccess } from './auth.mjs';
import { check, loadSdk, responsesUrl, sdkProbe } from '../research/siwc_transport.mjs';

const repository = fileURLToPath(new URL('../', import.meta.url));
const projects = new Set(['sensor-bench', 'workshop', 'coolant-pump-trial']);
const phases = new Set(['configuration', 'recovery', 'checkpoint', 'sources', 'plans',
  'model', 'validation', 'staging', 'commit', 'presentation']);
const frameLimit = 1024 * 1024;
const model = 'gpt-6.2-sol';

export async function* frames(stream) {
  let pending = Buffer.alloc(0);
  for await (const part of stream) {
    let start = 0;
    for (let end = part.indexOf(0x0a); end >= 0; end = part.indexOf(0x0a, start)) {
      check(pending.length + end - start <= frameLimit, 'Desktop frame too large');
      const line = Buffer.concat([pending, part.subarray(start, end)]);
      yield JSON.parse(line.toString('utf8'));
      pending = Buffer.alloc(0);
      start = end + 1;
    }
    check(pending.length + part.length - start <= frameLimit, 'Desktop frame too large');
    pending = Buffer.concat([pending, part.subarray(start)]);
  }
  check(!pending.length, 'Truncated desktop frame');
}

function childEnv() {
  return Object.fromEntries(['SystemRoot', 'PATH', 'TEMP', 'TMP']
    .filter(key => Object.hasOwn(process.env, key)).map(key => [key, process.env[key]]));
}

function previewLabels(python, selection, ids) {
  const { vault, computer, raw_root, account, project, chat_ids } = selection;
  return new Promise(resolve => {
    const child = execFile(python, moduleArgs(repository, 'obsidian.preview'), {
      cwd: repository, env: childEnv(), encoding: 'utf8', windowsHide: true,
      timeout: 15_000, maxBuffer: 160 * 1024,
    }, (error, output) => {
      if (error) { resolve({}); return; }
      try { resolve(JSON.parse(output)); } catch { resolve({}); }
    });
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify({ vault, computer, raw_root, account, project, chat_ids, ids }) + '\n');
  });
}

function localResponse(url, options) {
  check(String(url) === responsesUrl && options.method === 'POST', 'Unexpected offline request');
  const data = JSON.parse(options.body);
  const [snapshot] = JSON.parse(data.input[0].content.slice('DATA JSON\n'.length)).snapshots;
  const message = snapshot.messages[0];
  const text = JSON.stringify({ operations: [{
    action: 'create', knowledge_id: null, expected_version: null, kind: 'decision',
    status: 'user_decision', review_status: 'unreviewed', content: message.content,
    title: snapshot.project, category: 'Принятые решения', placement: 'assigned',
    source_refs: [{ source_id: snapshot.source_id, snapshot_id: snapshot.snapshot_id,
      author: message.author, locator: message.locator, quote: message.content }],
  }], summary: 'Синтетическое решение' });
  const completed = { type: 'response.completed', response: {
    status: 'completed', model, tools: [], output: [{
      type: 'message', role: 'assistant', status: 'completed', content: [{ type: 'output_text', text }],
    }],
  } };
  return new Response('data: ' + JSON.stringify(completed) + '\n\n',
    { headers: { 'Content-Type': 'text/event-stream' } });
}

export async function updateDesktop({ python, root, selected, cloud = false, fetchResponse }, emit) {
  check(isAbsolute(python) && isAbsolute(root), 'Desktop paths must be absolute');
  check(selected.length > 0 && new Set(selected).size === selected.length
    && selected.every(project => projects.has(project)), 'Select approved synthetic projects');
  check(!selected.includes('coolant-pump-trial') || selected.length === 1,
    'Select the pump trial by itself');
  const OpenAI = await loadSdk();
  const args = moduleArgs(repository, 'ai_journal.desktop', '--root', root,
    ...(cloud ? ['--cloud'] : []), ...selected);
  const child = spawn(python, args, { cwd: repository, env: childEnv(), windowsHide: true,
    stdio: ['pipe', 'pipe', 'ignore'] });
  child.stdin.on('error', () => {});
  const closed = new Promise(resolve => {
    child.once('error', () => resolve(1));
    child.once('close', code => resolve(code ?? 1));
  });
  const kill = setTimeout(() => child.kill(), 300_000);
  let result;
  let failure;
  let modelFailure;
  let attempts = 0;
  try {
    for await (const event of frames(child.stdout)) {
      if (event.type === 'progress' && phases.has(event.stage)) emit(event);
      else if (event.type === 'failure') failure = event;
      else if (event.type === 'result') result = event;
      else if (event.type === 'propose') {
        try {
          check(++attempts <= 2, 'Synthetic model call limit reached');
          const send = token => sdkProbe(OpenAI, token, model, [
            { role: 'user', content: 'DATA JSON\n' + event.context },
          ], { instructions: event.instructions, schema: event.schema,
            fetchResponse: cloud ? undefined : (fetchResponse ?? localResponse),
            onComplete: line => {
              const data = JSON.parse(line);
              emit({ type: 'usage', usage: data.usage, elapsed_ms: data.elapsed_ms, simulated: !cloud });
            } });
          const text = cloud ? await withAccess(join(root, 'credentials'), send) : await send('SYNTHETIC_OFFLINE');
          child.stdin.write(JSON.stringify({ text }) + '\n');
        } catch (error) {
          modelFailure = publicError(error);
          child.stdin.write('{}\n');
        }
      } else {
        throw new Error('Unexpected Python worker event');
      }
    }
    const status = await closed;
    if (status !== 0 || failure || !result) {
      const event = failure ?? { type: 'failure', code: 'update_failed' };
      emit({ ...event, ...(modelFailure ? { code: modelFailure } : {}) });
      return 1;
    }
    emit(result);
    return 0;
  } finally {
    clearTimeout(kill);
    child.stdin.end();
    if (child.exitCode === null && child.signalCode === null) child.kill();
  }
}

async function main() {
  const [action, python, ...selected] = process.argv.slice(2);
  const emit = event => console.log(JSON.stringify(event));
  try {
    check(process.platform === 'win32', 'Windows desktop only');
    check(process.env.NODE_TLS_REJECT_UNAUTHORIZED !== '0', 'TLS verification is required');
    const base = process.env.LOCALAPPDATA;
    check(base && isAbsolute(base), 'Local application directory is unavailable');
    const root = join(await realpath(base), 'AIJournal-Desktop');
    await prepareProfile(root);
    const profile = join(root, 'credentials');
    if (['check', 'run-offline', 'run-cloud', 'catalog-real', 'run-real', 'run-real-series', 'run-real-one', 'run-real-one-128', 'inspect-real', 'summarize-real', 'review-local'].includes(action)) {
      check(typeof python === 'string' && isAbsolute(python), 'Configure an absolute Python executable');
      const stat = await lstat(python);
      check(stat.isFile() && !stat.isSymbolicLink() && /\.(?:exe)$/i.test(python), 'Invalid Python executable');
    }
    switch (action) {
      case 'check': {
        const result = spawnSync(python, ['-E', '-s', '-c', 'import sys; raise SystemExit(sys.version_info < (3, 13))'],
          { env: childEnv(), stdio: 'ignore', timeout: 10_000, windowsHide: true });
        check(result.status === 0, 'Python 3.13 or newer is required');
        await loadSdk();
        await checkProtection(profile);
        emit({ type: 'dependencies', ready: true });
        return 0;
      }
      case 'status': emit({ type: 'auth', ...await authStatus(profile) }); return 0;
      case 'login':
        emit({ type: 'auth', ...await signIn(profile, undefined, stage => emit({ type: 'auth_progress', stage })) });
        return 0;
      case 'logout': emit({ type: 'auth', ...await signOut(profile) }); return 0;
      case 'review-local':
      case 'summarize-real': {
        const control = frames(process.stdin);
        try {
          const input = (await control.next()).value;
          const review = action === 'review-local';
          const module = review ? 'ai_journal.desktop_review' : 'obsidian.summary';
          const result = spawnSync(python, moduleArgs(repository, module, root), {
            input: JSON.stringify(input) + '\n', cwd: repository, env: childEnv(), windowsHide: true,
            encoding: 'utf8', timeout: 30_000, maxBuffer: review ? 512 * 1024 + 1 : 64 * 1024,
          });
          check(result.status === 0 || review && result.status === 1 && result.stdout,
            'Local data unavailable');
          const event = JSON.parse(result.stdout);
          check(!review || (result.status === 1) === (event.type === 'failure'),
            'Unexpected local review response');
          emit(event);
          if (review) return result.status;
          return 0;
        } finally {
          process.stdin.destroy();
          await control.return().catch(() => {});
        }
      }
      case 'catalog-real':
      case 'run-real':
      case 'run-real-series':
      case 'run-real-one':
      case 'run-real-one-128':
      case 'inspect-real': {
        const control = frames(process.stdin);
        try {
          const input = (await control.next()).value;
          const series = action === 'run-real-series';
          const selection = series ? input?.selection : input;
          if (action !== 'catalog-real' && action !== 'inspect-real' &&
              (!selection || !Object.hasOwn(selection, 'chat_ids'))) {
            emit({ type: 'failure', code: 'source_check_failed', issues: { invalid_chat_selection: 1 } });
            return 1;
          }
          return await realTrial({ python, root, catalog: action === 'catalog-real',
            previewOne: action === 'run-real-one' || action === 'run-real-one-128',
            inspectRun: action === 'inspect-real', series,
            requestLimit: series ? input.request_limit : null, repository,
            env: childEnv(), frames, control, emit,
            decoratePreview: (selection, ids) => previewLabels(python, selection, ids) },
          selection);
        } finally {
          process.stdin.destroy();
          await control.return().catch(() => {});
        }
      }
      case 'run-offline':
      case 'run-cloud': return await updateDesktop({ python, root, selected, cloud: action === 'run-cloud' }, emit);
      default: throw new Error('Unexpected desktop action');
    }
  } catch (error) {
    emit({ type: 'failure', ...(action === 'login' ? authFailure(error) : { code: publicError(error) }) });
    return 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await main();
}

