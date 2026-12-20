// The browser sees a PKCE challenge and a one-time code. Only the main process
// can exchange it and store the rotating refresh credential.
import { createServer } from 'node:http'
import { deviceCredentials } from './device.mjs'
import { randomBytes, createHash } from 'node:crypto'
import { readFile, writeFile, rename, unlink } from 'node:fs/promises'
import { join } from 'node:path'

const nonce = () => randomBytes(32).toString('base64url')
const safeURL = raw => {
  const u = new URL(raw)
  if (u.protocol !== 'https:' || u.username || u.password || u.hash) throw Error('需要 HTTPS 登录地址')
  return u
}
export function challenge(verifier) {
  return createHash('sha256').update(verifier).digest('base64url')
}

async function authorize(settings, open) {
  const verifier = nonce()
  const state = nonce()
  let callback
  const received = new Promise((resolve, reject) => { callback = { resolve, reject } })
  let redirect
  const server = createServer((req, res) => {
    let url
    try { url = new URL(req.url, redirect) } catch { res.writeHead(400).end(); return }
    const ok = req.method === 'GET' && url.origin === new URL(redirect).origin &&
      url.pathname === '/callback' && req.headers.host === url.host &&
      url.searchParams.getAll('state').length === 1 && url.searchParams.get('state') === state &&
      url.searchParams.getAll('code').length === 1 && !!url.searchParams.get('code') && !url.searchParams.has('error')
    res.writeHead(ok ? 200 : 400, { 'Cache-Control': 'no-store', 'Content-Type': 'text/plain; charset=utf-8',
      'Content-Security-Policy': "default-src 'none'" })
    res.end(ok ? '已收到授权，可关闭此页返回 Personal Agent。' : '授权信息不匹配。')
    if (ok) callback.resolve(url.searchParams.get('code'))
  })
  await new Promise((resolve,reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve))
  const timeout = setTimeout(() => callback.reject(Error('登录超时')), 120000)
  try {
    redirect = 'http://127.0.0.1:' + server.address().port + '/callback'
    const url = safeURL(settings.authorize)
    for (const [key, value] of Object.entries({ response_type:'code', client_id:settings.clientId,
      redirect_uri:redirect, state, code_challenge_method:'S256', code_challenge:challenge(verifier),
      scope: settings.scope || 'openid offline_access' })) url.searchParams.set(key, value)
    const [,code] = await Promise.all([open(url.href),received])
    return { grant_type:'authorization_code', redirect_uri:redirect, code, code_verifier:verifier }
  } finally { clearTimeout(timeout); server.closeAllConnections(); server.close() }
}

export function credentials(config, { open, secure, profile }) {
  if (config.deviceLogin !== undefined) return deviceCredentials(config, {secure, profile})
  const settings = config.oidc
  // File credentials are permitted exclusively in private loopback fixtures.
  if (!settings) {
    if (new URL(config.url).hostname !== '127.0.0.1' || !config.testTokenFile) throw Error('需要登录配置')
    return async () => (await readFile(config.testTokenFile, 'utf8')).trim()
  }
  if (config.testTokenFile || !settings.clientId) throw Error('身份配置冲突')
  const endpoint = safeURL(settings.token)
  safeURL(settings.authorize)
  const canPersist = () => secure.isEncryptionAvailable() &&
    (!secure.getSelectedStorageBackend || secure.getSelectedStorageBackend() !== 'basic_text')
  const scope = createHash('sha256').update(JSON.stringify([config.url, settings])).digest('hex')
  const file = join(profile, 'platform-' + scope + '.bin')
  let cached, expires = 0, inflight, refresh
  async function obtain() {
    if (!refresh && canPersist()) {
      try { refresh = secure.decryptString(await readFile(file)) } catch {}
    }
    for (let pass = 0; pass < 2; pass++) {
      const grant = refresh ? { grant_type:'refresh_token', refresh_token:refresh } : await authorize(settings, open)
      const res = await fetch(endpoint, { method:'POST', redirect:'error', signal:AbortSignal.timeout(15000),
        body:new URLSearchParams({ ...grant, client_id:settings.clientId }) })
      const value = await res.json()
      if (!res.ok && refresh && value.error === 'invalid_grant') {
        refresh = undefined
        await unlink(file).catch(() => {})
        continue
      }
      if (!res.ok || value.token_type?.toLowerCase() !== 'bearer' || !value.access_token) throw Error('无法完成登录')
      if (value.refresh_token) {
        refresh = value.refresh_token
        if (canPersist()) {
          const tmp = file + '.' + nonce()
          await writeFile(tmp, secure.encryptString(refresh), { mode:0o600, flag:'wx' })
          await rename(tmp, file)
        }
      }
      expires = Date.now() + 1000 * Math.max(0, Math.min(Number(value.expires_in) || 120, 900) - 30)
      cached = value.access_token
      return cached
    }
    throw Error('需要重新登录')
  }
  return async function token(force = false) {
    if (!force && cached && expires > Date.now()) return cached
    return inflight ||= obtain().finally(() => { inflight = undefined })
  }
}
