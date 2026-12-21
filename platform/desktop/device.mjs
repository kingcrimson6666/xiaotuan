// MVP-only private device enrollment. Private keys never leave Electron's main
// process in plaintext. Only a public key needs to be sent to the operator.
import { createPrivateKey, createPublicKey, generateKeyPairSync, X509Certificate } from 'node:crypto'
import { request } from 'node:https'
import { join } from 'node:path'
import { readFile, writeFile } from 'node:fs/promises'

const failed = () => Error('此设备暂时无法登录，请检查专用连接和设备授权')
const keyFile = 'mvp-device-v1.bin'
function protectedStore(secure) {
  if (!secure.isEncryptionAvailable() || secure.getSelectedStorageBackend?.() === 'basic_text') {
    throw Error('设备密钥需要系统加密存储')
  }
}
export async function enroll(profile, secure) {
  protectedStore(secure)
  const path = join(profile, keyFile)
  const stored = await readFile(path).catch(err => {
    if (err.code !== 'ENOENT') throw err
    return null
  })
  let key
  if (stored) key = createPrivateKey(secure.decryptString(stored))
  else {
    key = generateKeyPairSync('ec', { namedCurve:'prime256v1' }).privateKey
    const sealed = secure.encryptString(key.export({type:'pkcs8',format:'pem'}))
    await writeFile(path, sealed, {flag:'wx',mode:0o600})
  }
  const pub = createPublicKey(key).export({type:'spki', format:'pem'})
  await writeFile(join(profile, 'mvp-device-v1.pub'), pub, {mode:0o600})
}

export async function deviceIdentity(config, secure, profile) {
  protectedStore(secure)
  const [ca,cert,encrypted] = await Promise.all([readFile(config.loginCA),
    readFile(join(profile,'mvp-device-v1.crt')),readFile(join(profile,keyFile))])
  const key = secure.decryptString(encrypted)
  if (!new X509Certificate(cert).checkPrivateKey(createPrivateKey(key))) throw failed()
  return {ca,cert,key}
}

export function deviceCredentials(config, {secure, profile}, exchange = redeem) {
  const target = new URL(config.deviceLogin)
  const gateway = new URL(config.url)
  if (config.oidc || config.testTokenFile || !config.ca || !config.loginCA ||
    target.origin + '/v1/device/token' !== config.deviceLogin ||
    [target, gateway].some(u => u.protocol !== 'https:' || u.hostname !== '127.0.0.1') ||
    gateway.origin !== config.url || target.origin === gateway.origin) throw Error('设备登录配置无效')
  protectedStore(secure)
  let active, current, expires = 0
  async function obtain() {
    const started = Date.now()
    const value = await exchange(target, await deviceIdentity(config,secure,profile))
    if (value?.token_type !== 'Bearer' || !Number.isInteger(value.expires_in) ||
      value.expires_in < 60 || value.expires_in > 900 ||
      typeof value.access_token !== 'string' || !/^[A-Za-z0-9._-]{20,4096}$/.test(value.access_token)) throw failed()
    current = value.access_token
    expires = started + (value.expires_in - 30) * 1000
    return current
  }
  return async (force = false) => {
    if (active) return active
    if (!force && current && Date.now() < expires) return current
    active = obtain().catch(() => { throw failed() }).finally(() => {active = null})
    return active
  }
}

export function redeem(url, identity, session, denied) {
  return new Promise((resolve, reject) => {
    const req = request(url, { ...identity, method:'POST', agent:false, minVersion:'TLSv1.3',
      rejectUnauthorized:true, headers:{'Content-Length':0,...(session?{'X-Xiaotuan-Session':session}:{})}, signal:AbortSignal.timeout(12000) }, res => {
      if (session && (res.statusCode === 401 || res.statusCode === 403)) denied?.()
      if (res.statusCode !== 200 || res.headers['content-type'] !== 'application/json') {
        res.resume(); reject(failed()); return
      }
      const parts = []
      let n = 0
      res.on('error',reject)
      res.on('data',b => {
        n += b.length
        if (n > 8192) { req.destroy(failed()); return }
        parts.push(b)
      })
      res.on('end',() => {
        try { resolve(JSON.parse(Buffer.concat(parts).toString())) } catch { reject(failed()) }
      })
    })
    req.once('error',reject)
    req.end()
  })
}
