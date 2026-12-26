import { createServer } from 'node:http'
import { request, Agent } from 'node:https'
import { createHash, randomBytes } from 'node:crypto'
import WebSocket, { WebSocketServer } from 'ws'
import { batchProtocol, splitBatch } from './batch.mjs'
import { setTimeout as pause } from 'node:timers/promises'

const protocol = 'hermes-gateway-v1'
const prefix = 'hermes-gateway-ticket.'
const allowed = new Set(['/api/profiles', '/api/profiles/active', '/api/profiles/sessions', '/api/status'])
const unavailable = () => Error('平台连接不可用，请重新连接')
const max = 4 * 1024 * 1024

export function createClient({ url, ca, token, pairingCode, batch = false, onChange = () => {}, controls }) {
  const endpoint = new URL(url)
  if (endpoint.protocol !== 'https:' || endpoint.origin !== url) throw Error('平台地址必须是 HTTPS 源')
  const https = new Agent({ keepAlive:true, ca, rejectUnauthorized:true, maxSockets:20, maxFreeSockets:5 })
  const active = new Set()
  const grants = new Map()
  const bridge = new WebSocketServer({ noServer:true, maxPayload:262144, perMessageDeflate:false,
    handleProtocols: offered => offered.has(protocol) && protocol })
  let server, opening, client, identity, closed = false
  let eventSocket, retry, cursor, delay = 400, changeTimer, eventsStarted = false
  let resetPending = false
  let lastToken, authorizing
  let onboardingUntil = 0
  const httpsCall = async (path, key, method = 'GET', body) => {
    if (closed || !path.startsWith('/') || path.startsWith('//')) throw unavailable()
    return new Promise((resolve,reject) => {
      const req = request(endpoint, { agent:https, path, method, headers:{ 'Content-Type':'application/json',
        Authorization:'Bearer ' + key }, signal:AbortSignal.timeout(33500) }, res => {
        let size = 0
        const parts = []
        res.on('error', reject)
        res.on('data', data => {
          if ((size += data.length) > max) { req.destroy(unavailable()); return }
          parts.push(data)
        })
        res.on('end', () => {
          try { resolve({ status:res.statusCode, body:JSON.parse(Buffer.concat(parts).toString()) }) }
          catch { reject(unavailable()) }
        })
      })
      req.on('error', reject)
      req.end(body)
    })
  }
  async function authenticated(force = false) {
    const key = await token(force)
    if (typeof key !== 'string' || !key || key.length > 4096 || closed) throw unavailable()
    if (lastToken === key) return key
    if (authorizing) {
      const previous = await authorizing
      if (previous !== key) return authenticated()
      return previous
    }
    authorizing = (async () => {
      let result = await httpsCall('/v1/gateway/me', key)
      if (result.status !== 200 || !result.body.account || !result.body.device) throw unavailable()
      if (!result.body.binding?.generation && pairingCode && !identity) {
        const code = await pairingCode()
        if (!/^[a-zA-Z0-9_-]{43}$/.test(code)) throw Error('配对码无效或已过期')
        const pair = await httpsCall('/v1/gateway/pair', key, 'POST', JSON.stringify({code}))
        // A concurrent client can complete pairing first. Only a verified
        // directory read, never the local pairing file, establishes the owner.
        if (![201,409].includes(pair.status)) throw Error('配对未完成')
        result = await httpsCall('/v1/gateway/me', key)
        onboardingUntil = Date.now()+23000
      }
      if (result.status !== 200 || !result.body.binding?.generation ||
          result.body.binding.account !== result.body.account) throw Error('请先为此账号绑定云电脑')
      const scope = createHash('sha256').update(JSON.stringify([result.body.account, result.body.device, result.body.binding.generation])).digest('hex')
      if (identity && identity !== scope) { close(); throw Error('身份已改变，请重新启动客户端') }
      identity = scope
      lastToken = key
      return key
    })().finally(() => { authorizing = undefined })
    return authorizing
  }
  async function api(path, method = 'GET', body) {
    const key = await authenticated()
    let value = await httpsCall(path, key, method, body)
    // A newly paired computer still has to register. Retry only explicit
    // pre-dispatch offline responses for reads or idempotent workspace open.
    if (method === 'GET' || path === '/v1/workspace/open') {
      let wait=250
      while (!closed && Date.now() < onboardingUntil && value.status === 503 &&
          value.body?.error === 'agent_offline') {
        await pause(wait)
        wait = Math.min(2000,wait*2)
        value = await httpsCall(path,key,method,body)
      }
      if (value.status === 200 && path !== '/v1/gateway/me') onboardingUntil = 0
    }
    if (value.status === 401 && value.body?.error === 'invalid_credentials') {
      return httpsCall(path, await authenticated(true), method, body)
    }
    return value
  }
  const notify = (reset = false) => {
    resetPending ||= reset
    if (!closed && !changeTimer) changeTimer = setTimeout(() => {
      changeTimer = null
      if (!closed) onChange({ online:eventSocket?.readyState === WebSocket.OPEN, reset:resetPending })
      resetPending = false
    }, 80)
  }
  function schedule() {
    if (retry || closed) return
    retry = setTimeout(() => { retry = null; void events() }, delay * (.6 + Math.random() * .4))
    delay = Math.min(15000, delay * 2)
  }
  async function events() {
    if (closed || eventSocket) return
    try {
      const key = await authenticated()
      if (closed) return
      const sock = new WebSocket('wss://' + endpoint.host + '/v1/events?after=' + cursor, 'pa-events-v1',
        { ca, rejectUnauthorized:true, handshakeTimeout:15000, maxPayload:max, headers:{ Authorization:'Bearer ' + key } })
      eventSocket = sock
      sock.on('error', () => sock.terminate())
      sock.on('open', () => { delay = 400; notify() })
      sock.on('message', data => {
        try {
          const packet = JSON.parse(data.toString())
          if (!Number.isSafeInteger(packet.cursor) || packet.cursor < 0) throw unavailable()
          if (!packet.reset && packet.cursor <= cursor) return
          cursor = packet.cursor
          notify(packet.reset === true)
        } catch { sock.terminate() }
      })
      sock.on('close', () => {
        if (eventSocket === sock) { eventSocket = null; notify(); schedule() }
      })
    } catch { schedule() }
  }
  function consume(key, kind) {
    const grant = grants.get(key)
    grants.delete(key)
    return !closed && grant && grant.kind === kind && grant.until > Date.now()
  }
  async function httpHandler(req, res) {
    try {
      if (req.headers.host !== server.address().address + ':' + server.address().port ||
          req.method !== 'GET' || !consume(req.headers['x-hermes-gateway-ticket'], 'native-http')) throw unavailable()
      const u = new URL(req.url, client.baseUrl)
      if (u.origin !== client.baseUrl) throw unavailable()
      // Hermes falls back to the allowed profile list only on an explicit "route missing".
      // This optional bulk endpoint is absent on the restricted runtime.
      if (u.pathname === '/api/profiles/sessions/sidebar') {
        res.writeHead(404, { 'content-type':'application/json', 'cache-control':'no-store' })
        res.end('{"error":"not_found"}')
        return
      }
      if (!allowed.has(u.pathname)) throw unavailable()
      // The restricted native relay only accepts the default profile.
      const qp = new URLSearchParams()
      for (const k of ['profile','offset','limit']) if (u.searchParams.has(k)) qp.set(k, u.searchParams.get(k))
      if (u.pathname === '/api/profiles/sessions' && (!qp.has('profile') || qp.get('profile') === 'all')) qp.set('profile','default')
      const value = await api(u.pathname + (qp.size ? '?' + qp : ''))
      res.writeHead(value.status, { 'content-type':'application/json', 'cache-control':'no-store' })
      res.end(JSON.stringify(value.body))
    } catch { res.writeHead(403).end('{}') }
  }
  async function controlSocket() {
    const key=await authenticated()
    if (closed) throw unavailable()
    return new Promise((resolve,reject)=>{
      const remote=new WebSocket('wss://' + endpoint.host + '/api/ws', [protocol], {
        ca, rejectUnauthorized:true, perMessageDeflate:false, handshakeTimeout:15000, maxPayload:max,
        headers:{ Authorization:'Bearer ' + key }
      })
      active.add(remote)
      remote.once('open',()=>{
        if(closure() || remote.protocol!==protocol){ remote.terminate();return }
        resolve(remote)
      })
      function closure(){return closed || remote.readyState!==WebSocket.OPEN}
      remote.once('close',()=>{active.delete(remote);reject(unavailable())})
      remote.on('error',()=>{remote.terminate();reject(unavailable())})
    })
  }
  async function upgrade(req, socket, head) {
    socket.on('error', () => socket.destroy())
    try {
      const u = new URL(req.url, client.baseUrl)
      const offered = (req.headers['sec-websocket-protocol'] || '').split(',').map(p => p.trim())
      const ticket = offered.find(p => p.startsWith(prefix))?.slice(prefix.length)
      if (req.headers.host !== new URL(client.baseUrl).host || req.headers.origin || u.pathname !== '/api/ws' ||
          u.origin !== client.baseUrl || !offered.includes(protocol) || !consume(ticket, 'interactive')) throw unavailable()
      const key = await authenticated()
      if (closed || socket.destroyed) throw unavailable()
      const remote = new WebSocket('wss://' + endpoint.host + '/api/ws', batch ? [batchProtocol,protocol] : [protocol], {
        ca, rejectUnauthorized:true, perMessageDeflate:false, handshakeTimeout:15000, maxPayload:max,
        headers:{ Authorization:'Bearer ' + key }
      })
      active.add(remote)
      socket.once('close', () => remote.terminate())
      remote.once('close', () => { active.delete(remote); socket.destroy() })
      remote.on('error', () => remote.terminate())
      remote.once('open', () => {
        if (socket.destroyed || closed) return remote.terminate()
        bridge.handleUpgrade(req, socket, head, local => {
          const forward = (to, data, binary) => {
            if (binary || to.readyState !== WebSocket.OPEN || to.bufferedAmount + data.length > max) return to.terminate()
            to.send(data, { binary:false }, err => { if (err) to.terminate() })
          }
          local.on('error', () => local.terminate())
          const owner=controls?.bind(remote)
          local.on('message', (data, binary) => {
            if (!binary && owner?.forward(data,local)) return
            forward(remote,data,binary)
          })
          remote.on('message', (data, binary) => {
            if (!binary && owner?.consume(data,local)) return
            if (!binary) return forward(local,data,false)
            if (remote.protocol !== batchProtocol) return remote.terminate()
            try {
              for (const frame of splitBatch(data)) if (!owner?.consume(frame,local)) forward(local,frame,false)
            } catch { remote.terminate() }
          })
          local.on('close', () => remote.terminate())
        })
      })
    } catch { socket.destroy() }
  }
  async function connect() {
    const response = await api('/v1/gateway/descriptor')
    if (response.status !== 200 || response.body.runtime_protocol !== 1 ||
        !response.body.capabilities?.includes('session-authority-v1')) throw unavailable()
    const { instance_id, profile_id, capabilities, runtime_protocol, authority_epoch } = response.body
    if (closed) throw unavailable()
    if (!server) {
      const local = createServer({ requestTimeout:20000, headersTimeout:5000 }, httpHandler)
      local.on('upgrade', upgrade)
      await new Promise((resolve,reject) => local.once('error', reject).listen(0,'127.0.0.1',resolve))
      if (closed) { local.close(); throw unavailable() }
      server = local
    }
    const baseUrl = 'http://127.0.0.1:' + server.address().port
    client = { baseUrl, mode:'remote', source:'env', authMode:'native', token:'',
      remoteHost:endpoint.host + '/' + identity, remoteKind:'url',
      gatewayEndpoint:{ instance_id,profile_id,capabilities,runtime_protocol,authority_epoch,
        api_origin:baseUrl,personalAgentCloud:true },
      wsUrl:baseUrl.replace('http:', 'ws:') + '/api/ws?native_dial=unminted' }
    return client
  }
  function close() {
    closed = true
    clearTimeout(retry); clearTimeout(changeTimer)
    grants.clear()
    eventSocket?.terminate()
    controls?.close()
    for (const conn of active) conn.terminate()
    bridge.close()
    server?.closeAllConnections();server?.close()
    https.destroy()
  }
  return {
    descriptor() { return opening ||= connect().finally(() => { opening = null }) },
    async nativeOwner(op) {
      if (closed || !controls) throw unavailable()
      return controls.request(op,controlSocket)
    },
    async ticket(target,kind) {
      if (closed || !client || !target?.personalAgentCloud || target.api_origin !== client.baseUrl ||
          target.instance_id !== client.gatewayEndpoint.instance_id || (target.cloudProfile || 'default') !== 'default' ||
          !['interactive','native-http'].includes(kind)) throw unavailable()
      for (const [key,g] of grants) if (g.until <= Date.now()) grants.delete(key)
      if (grants.size >= 128) throw unavailable()
      const key = randomBytes(32).toString('base64url')
      grants.set(key, { kind, until:Date.now()+15000 })
      return key
    },
    async product(path, method, body) {
      const result = await api(path,method,body)
      if (path === '/v1/workspace/open' && result.status === 200 && !eventsStarted) {
        cursor = Number.isSafeInteger(result.body.cursor) ? result.body.cursor : 0
        eventsStarted = true
        void events()
      }
      return result
    },
    close
  }
}
