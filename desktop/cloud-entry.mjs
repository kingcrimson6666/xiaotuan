import { app, ipcMain, protocol, session } from 'electron'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { cloudTransport, productRoute, trustedPrimary } from './cloud-bootstrap.mjs'
import { jointClient } from './cloud-build.mjs'

if (jointClient) {
  const local = path.join(process.env.LOCALAPPDATA, 'PersonalAgent')
  process.env.HERMES_HOME = process.env.PA_JOINT_QA_HOME || path.join(local, 'JointHome')
  process.env.HERMES_DESKTOP_USER_DATA_DIR = process.env.PA_JOINT_QA_PROFILE || path.join(local, 'JointProfile')
  process.env.HERMES_DESKTOP_APP_NAME = 'Personal Agent · 云端联验版'
  process.env.HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION = '1'
  process.env.HERMES_NO_TELEMETRY = '1'
  process.env.HERMES_AGENT_NO_AUTO_UPDATE = '1'
} else {
  process.env.HERMES_HOME ||= path.join(process.env.LOCALAPPDATA, 'hermes')
  process.env.HERMES_DESKTOP_USER_DATA_DIR ||= path.join(process.env.LOCALAPPDATA, 'PersonalAgent', 'NativeSessionsProfile')
}
// The env route keeps the native runtime in remote mode even before SSH chooses its loopback port.
// Its descriptor and grants come directly from the authenticated SSH control channel.
process.env.HERMES_DESKTOP_REMOTE_URL = 'http://127.0.0.1:1'
process.env.HERMES_DESKTOP_REMOTE_TOKEN = 'ssh-managed-native-grants'

const indexUrl = new URL('./dist/index.html', import.meta.url).href
const grants = new Map()
app.whenReady().then(() => {
  protocol.handle('pa-cloud', async request => {
    const nonce = request.headers.get('x-pa-call')
    const grant = grants.get(nonce)
    if (!grant || grant.url !== request.url || grant.method !== request.method) return new Response(null, {status:403})
    grants.delete(nonce)
    try {
      const result = await cloudTransport.product(grant.url,grant.method,grant.body)
      return Response.json(result.body, {status:result.status})
    } catch { return Response.json({error:'无法连接云端服务'}, {status:503}) }
  })
  ipcMain.handle('pa-cloud:request', async (event, raw, options = {}) => {
    if (!trustedPrimary(event,indexUrl)) return {status:403,body:{error:'无权访问'}}
    const method = options.method || 'GET'
    const url = new URL(raw).href
    productRoute(url, method)
    if (options.body !== undefined && (!['POST','PATCH'].includes(method) || !options.body || Array.isArray(options.body) ||
        typeof options.body !== 'object')) throw new Error('请求体必须是 JSON 对象')
    const body = ['POST','PATCH'].includes(method) ? JSON.stringify(options.body || {}) : undefined
    if (body && Buffer.byteLength(body) > 131072) throw new Error('请求过大')
    const nonce = randomUUID()
    grants.set(nonce,{url,method,body})
    try {
      const result = await session.defaultSession.fetch(url,{method,headers:{'x-pa-call':nonce}})
      return {status:result.status,body:await result.json()}
    } finally { grants.delete(nonce) }
  })
})
app.on('before-quit', () => cloudTransport.close())
await import('./dist/electron-main.mjs')
