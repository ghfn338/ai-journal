import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { lstat, mkdir, open, rename, unlink } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import {
  authorize, check, discoverProvider, ResponseDiagnostic, hostId, isIssuedClient, issuer, json,
  pathAt, request, resource, tokenUrl, verifyIdentity,
} from '../research/siwc_transport.mjs';

const defaults = { request, authorize, discoverProvider };
const maxProfile = 128 * 1024;
const permissions = ['resource.invoke', 'chatgpt.tokens.use.direct'];
const terminalRefreshErrors = new Set([
  'invalid_grant', 'invalid_refresh_token', 'token_expired', 'refresh_token_expired',
  'refresh_token_invalidated', 'refresh_token_reused',
]);

class SessionError extends Error {
  constructor(code) { super(code); this.code = code; }
}

export function publicError(error) {
  try {
    const item = JSON.parse(error.message);
    if (item.status === 429 || item.code === 'subscription_sharing_usage_limit_exceeded') return 'usage_limit';
    if (item.code === 'subscription_sharing_usage_unavailable') return 'usage_unavailable';
    if (item.status === 401 || terminalRefreshErrors.has(item.code)) return 'reauthorize';
  } catch { /* Local exceptions use fixed messages. */ }
  return error instanceof SessionError ? error.code : 'request_failed';
}

class AuthError extends Error {
  constructor(stage, cause) {
    super(stage, { cause });
    this.stage = stage;
  }
}

const oauthCodes = new Set([
  'access_denied', 'invalid_client', 'invalid_grant', 'invalid_request', 'invalid_scope',
  'server_error', 'rate_limit_exceeded', 'unsupported_country_region_territory',
  'subscription_sharing_user_not_eligible', 'subscription_sharing_usage_limit_exceeded',
  'subscription_sharing_usage_unavailable',
]);
const httpKinds = new Set([
  'api_json_error', 'unexpected_json', 'html_response', 'unexpected_http_response', 'unexpected_redirect',
]);
const networkCodes = new Set([
  'ENOTFOUND', 'EAI_AGAIN', 'ECONNREFUSED', 'ECONNRESET', 'EHOSTUNREACH', 'ENETUNREACH', 'ETIMEDOUT',
  'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_SOCKET', 'ERR_PROXY_TUNNEL', 'ERR_TLS_CERT_ALTNAME_INVALID',
  'CERT_HAS_EXPIRED', 'DEPTH_ZERO_SELF_SIGNED_CERT', 'SELF_SIGNED_CERT_IN_CHAIN',
  'UNABLE_TO_VERIFY_LEAF_SIGNATURE', 'UNABLE_TO_GET_ISSUER_CERT_LOCALLY',
]);

export function authFailure(error) {
  const stage = error instanceof AuthError ? error.stage : 'auth_profile';
  const cause = error instanceof AuthError ? error.cause : error;
  const info = { stage, kind: 'local_or_invalid_response' };
  if (cause instanceof ResponseDiagnostic) {
    const item = JSON.parse(cause.message);
    if (httpKinds.has(item.kind)) info.kind = item.kind;
    if (Number.isInteger(item.status) && item.status >= 100 && item.status <= 599) info.status = item.status;
    if (oauthCodes.has(item.code)) info.provider_code = item.code;
    if (typeof item.request_id === 'string'
        && /^(?:req_[a-z0-9_-]{6,80}|[a-f0-9]{16,64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(item.request_id)) {
      info.request_id = item.request_id;
    }
  } else if (cause?.name === 'TimeoutError') {
    info.kind = 'timeout';
  } else if (stage === 'browser') {
    if (cause?.message === 'Browser authorization timed out') info.kind = 'browser_timeout';
    else if (cause?.message === 'Browser rejected authorization or returned an invalid callback') {
      info.kind = 'browser_callback';
    } else info.kind = 'browser_launch';
  } else if (cause?.message === 'fetch failed') {
    info.kind = 'network';
    if (networkCodes.has(cause.cause?.code)) info.network_code = cause.cause.code;
  }
  return { code: publicError(cause), auth: info };
}

async function atStage(stage, work) {
  try {
    return await work();
  } catch (error) {
    throw new AuthError(stage, error);
  }
}

function dpapi(operation, data) {
  check(process.platform === 'win32', 'Windows DPAPI is required');
  const system = process.env.SystemRoot;
  check(system && isAbsolute(system), 'Windows directory is unavailable');
  const command = "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Security; "
    + '$bytes=[Convert]::FromBase64String([Console]::In.ReadToEnd()); '
    + '[Console]::Write([Convert]::ToBase64String([Security.Cryptography.ProtectedData]::'
    + operation + '($bytes,$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)))';
  const result = spawnSync(join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
    ['-NoProfile', '-NonInteractive', '-Command', command],
    { input: data.toString('base64'), encoding: 'ascii', stdio: ['pipe', 'pipe', 'ignore'],
      timeout: 15_000, maxBuffer: maxProfile * 2, windowsHide: true });
  if (result.status !== 0 || !result.stdout || !/^[A-Za-z0-9+/]+={0,2}$/.test(result.stdout)) {
    throw new SessionError('credential_storage');
  }
  return Buffer.from(result.stdout, 'base64');
}

export async function prepareProfile(root) {
  check(isAbsolute(root), 'Profile path must be absolute');
  await mkdir(root, { recursive: true });
  const info = await lstat(root);
  check(info.isDirectory() && !info.isSymbolicLink(), 'Profile directory is linked or invalid');
}

async function readProfile(root) {
  const path = join(root, 'session.dpapi');
  const info = await lstat(path).catch(error => {
    if (error.code === 'ENOENT') return null;
    throw error;
  });
  if (!info) return null;
  if (!info.isFile() || info.isSymbolicLink() || info.size > maxProfile) throw new SessionError('credential_storage');
  const file = await open(path, 'r');
  try {
    const opened = await file.stat();
    if (!opened.isFile() || opened.ino !== info.ino || opened.dev !== info.dev || opened.size !== info.size) {
      throw new SessionError('credential_storage');
    }
    const buffer = Buffer.alloc(maxProfile + 1);
    const { bytesRead } = await file.read(buffer);
    if (bytesRead !== info.size) throw new SessionError('credential_storage');
    const saved = JSON.parse(dpapi('Unprotect', buffer.subarray(0, bytesRead)).toString('utf8'));
    if (!isIssuedClient(saved?.client) || typeof saved.subject !== 'string' || !saved.subject) {
      throw new SessionError('credential_storage');
    }
    return saved;
  } finally {
    await file.close();
  }
}

async function writeProfile(root, record) {
  const raw = Buffer.from(JSON.stringify(record));
  if (raw.length > 64 * 1024) throw new SessionError('credential_storage');
  const encrypted = dpapi('Protect', raw);
  const temp = join(root, randomUUID() + '.dpapi.tmp');
  const file = await open(temp, 'wx', 0o600);
  try {
    try {
      await file.writeFile(encrypted);
      await file.sync();
    } finally {
      await file.close();
    }
    await rename(temp, join(root, 'session.dpapi'));
  } finally {
    await unlink(temp).catch(error => { if (error.code !== 'ENOENT') throw error; });
  }
}

async function locked(root, work) {
  await prepareProfile(root);
  const path = join(root, 'session.lock');
  const file = await open(path, 'wx', 0o600).catch(error => {
    if (error.code === 'EEXIST') throw new SessionError('session_busy');
    throw error;
  });
  try {
    return await work(await readProfile(root));
  } finally {
    await file.close();
    await unlink(path);
  }
}

function sessionFields(data, previous) {
  const scopes = typeof data.scope === 'string' ? data.scope.split(/\s+/) : previous?.scopes;
  const expires = Date.now() + data.expires_in * 1000;
  if (!permissions.every(scope => scopes?.includes(scope))
    || data.token_type?.toLowerCase() !== 'bearer'
    || typeof data.access_token !== 'string' || !data.access_token
    || typeof data.refresh_token !== 'string' || !data.refresh_token
    || !Number.isFinite(data.expires_in) || !Number.isFinite(expires) || expires <= Date.now()) {
    throw new SessionError('reauthorize');
  }
  return { access: data.access_token, refresh: data.refresh_token, expires, scopes };
}

async function grant(services, stage, data) {
  return json(await services.request(stage, tokenUrl, { body: new URLSearchParams(data) }));
}

async function revokeRefresh(services, metadata, client, refresh) {
  const response = await services.request('oauth_revoke', pathAt(metadata.revocation_endpoint, issuer),
    { body: new URLSearchParams({ token: refresh, token_type_hint: 'refresh_token', client_id: client }) });
  await response.body?.cancel();
  return response.status === 200;
}

export async function authStatus(root) {
  await prepareProfile(root);
  const saved = await readProfile(root);
  return { connected: Boolean(saved?.session && !saved.session.disabled), registered: Boolean(saved) };
}

export async function signIn(root, services = defaults, onStage = () => {}) {
  return locked(root, async saved => {
    if (saved?.session?.disabled) throw new SessionError('logout_required');
    if (saved?.session) return { connected: true, registered: true };
    const metadata = await atStage('oidc_discovery', () => services.discoverProvider());
    const host = await atStage('auth_profile', () => hostId(root));
    onStage('browser');
    const login = await atStage('browser', () => services.authorize(host, saved?.client));
    const tokens = await atStage('oauth_code_exchange', () => grant(services, 'oauth_code_exchange', {
      grant_type: 'authorization_code', client_id: login.client, code: login.code,
      code_verifier: login.verifier, redirect_uri: login.redirectUri, resource,
    }));
    try {
      const keys = await atStage('oidc_jwks', async () => json(
        await services.request('oidc_jwks', pathAt(metadata.jwks_uri, issuer))));
      const record = await atStage('oidc_identity', () => {
        const subject = verifyIdentity(tokens.id_token, keys.keys, login.client, login.nonce);
        if (saved && (saved.subject !== subject || saved.client !== login.client)) {
          throw new SessionError('account_mismatch');
        }
        return { client: login.client, subject, session: sessionFields(tokens) };
      });
      await atStage('credentials', () => writeProfile(root, record));
    } catch (error) {
      if (typeof tokens.refresh_token === 'string' && tokens.refresh_token) {
        await revokeRefresh(services, metadata, login.client, tokens.refresh_token).catch(() => {});
      }
      throw error;
    }
    return { connected: true, registered: true };
  });
}

export async function withAccess(root, use, services = defaults) {
  return locked(root, async saved => {
    let session = saved?.session;
    if (!session || session.disabled || !Number.isFinite(session.expires)
      || typeof session.access !== 'string' || !session.access
      || typeof session.refresh !== 'string' || !session.refresh
      || !Array.isArray(session.scopes) || !permissions.every(scope => session.scopes.includes(scope))) {
      throw new SessionError('reauthorize');
    }
    if (session.expires <= Date.now() + 60_000) {
      let tokens;
      try {
        tokens = await grant(services, 'oauth_refresh', {
          grant_type: 'refresh_token', client_id: saved.client, refresh_token: session.refresh, resource,
        });
        if (tokens.id_token !== undefined) {
          const metadata = await services.discoverProvider();
          const keys = await json(await services.request('oidc_jwks', pathAt(metadata.jwks_uri, issuer)));
          if (verifyIdentity(tokens.id_token, keys.keys, saved.client) !== saved.subject) {
            throw new SessionError('account_mismatch');
          }
        }
        session = sessionFields(tokens, session);
        await writeProfile(root, { ...saved, session });
      } catch (error) {
        if (tokens || publicError(error) === 'reauthorize') {
          await writeProfile(root, { client: saved.client, subject: saved.subject });
        }
        throw error;
      }
    }
    try {
      return await use(session.access);
    } catch (error) {
      if (publicError(error) === 'reauthorize') {
        await writeProfile(root, { ...saved, session: { ...session, disabled: true } });
      }
      throw error;
    }
  });
}

export async function signOut(root, services = defaults) {
  return locked(root, async saved => {
    if (!saved?.session) return { connected: false, remoteRevoked: true };
    let remoteRevoked = false;
    try {
      remoteRevoked = await revokeRefresh(services, await services.discoverProvider(), saved.client, saved.session.refresh);
    } catch { /* Local sign-out remains effective if the provider is unreachable. */ }
    await writeProfile(root, { client: saved.client, subject: saved.subject });
    return { connected: false, remoteRevoked };
  });
}

export async function checkProtection(root) {
  await prepareProfile(root);
  const marker = Buffer.from('synthetic-dpapi-check');
  const encrypted = dpapi('Protect', marker);
  check(!encrypted.includes(marker) && dpapi('Unprotect', encrypted).equals(marker), 'DPAPI round trip failed');
}

