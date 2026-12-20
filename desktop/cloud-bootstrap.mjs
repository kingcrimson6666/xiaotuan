import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import net from 'node:net'
import path from 'node:path'
import { createInterface } from 'node:readline'
import { jointClient } from './cloud-build.mjs'

const local = '127.0.0.1'
const serviceCommand = jointClient
  ? 'exec runuser -u pa-stage3-product -- env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/personal-agent/stage3-candidate /opt/personal-agent/runtime/bin/python -u /opt/personal-agent/stage3-candidate/deploy/native_desktop_session.py --config /etc/personal-agent-stage3/product-boundary.json --device desk-a'
  : 'exec runuser -u personal-agent -- env HOME=/var/lib/personal-agent /opt/personal-agent/runtime/bin/python -u /opt/personal-agent/app/deploy/native_desktop_session.py'
const id = '[A-Za-z0-9_-]{1,200}'
const readPaths = new RegExp('^/v1/(?:assistant|native/bindings|conversations/search|conversations/'+id+'/timeline|requests/'+id+'|sources/'+id+'|security/(?:status|activity|approvals(?:/'+id+')?))$')
const writePaths = new RegExp('^/v1/(?:assistant/commands|workspace/(?:open|pins)|conversations|conversations/'+id+'/read|requests|requests/'+id+'/choice|dispatches/'+id+'/(?:retry|redirect)|security/(?:controls|proposals|approvals/'+id+'/decision))$')
const patchPath = new RegExp('^/v1/conversations/'+id+'$')
const unavailable = () => new Error('云端连接不可用，请重新连接')
const validSecret = value => typeof value === 'string' && /^[A-Za-z0-9._~-]{12,1024}$/.test(value)
const validPort = value => Number.isInteger(value) && value > 0 && value <= 65535

export function productRoute(raw, method) {
  const url = new URL(raw)
  const library = url.pathname === '/v1/tools/library' && (method === 'GET' || method === 'POST')
  if (library && url.searchParams.getAll('offset').length > 1) throw new Error('无效的工作区请求')
  const fileRoute = method === 'GET' && /^\/v1\/tools\/(?:files\/[0-9a-f]{32}|outputs\/[A-Za-z0-9_-]{1,200})$/.test(url.pathname)
  const upload = method === 'POST' && url.pathname === '/v1/tools/upload'
  const allowed = method === 'GET' ? readPaths : method === 'POST' ? writePaths : method === 'PATCH' ? patchPath : null
  if (url.protocol !== 'pa-cloud:' || url.host !== 'api' || url.username || url.password || url.hash ||
      !(library || fileRoute || upload || allowed?.test(url.pathname))) {
    throw new Error('无效的产品接口')
  }
  for (const [key, value] of url.searchParams) {
    const search = url.pathname === '/v1/conversations/search'
    if (method === 'GET' && search && key === 'q' && value.length <= 2048) continue
    const security = ['/v1/security/approvals','/v1/security/activity'].includes(url.pathname)
    const numeric = library || fileRoute && url.pathname.startsWith('/v1/tools/files/') ? ['offset'] :
      search ? ['offset','limit'] : security ? ['after','before','limit'] :
      url.pathname.endsWith('/timeline') ? ['after','limit'] : []
    if (key === 'before' && (url.searchParams.has('after') || url.searchParams.getAll(key).length !== 1))
      throw new Error('无效的查询参数')
    if (method !== 'GET' || !numeric.includes(key) || !/^\d{1,16}$/.test(value)) throw new Error('无效的查询参数')
  }
  return url.pathname + url.search
}

export function sshArgs(config, forwards, describe = false) {
  if (!/^[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$/.test(config.sshHost) ||
      !path.isAbsolute(config.identity) || !path.isAbsolute(config.knownHosts)) throw new Error('SSH 配置无效')
  const args = ['-F','none','-T','-o','BatchMode=yes','-o','IdentitiesOnly=yes',
    '-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile="' + config.knownHosts + '"',
    '-o','ExitOnForwardFailure=yes','-o','ConnectTimeout=10','-o','ServerAliveInterval=15',
    '-o','ServerAliveCountMax=2','-i',config.identity]
  for (const [from,to] of forwards) {
    if (!validPort(from) || !validPort(to)) throw new Error('SSH 转发端口无效')
    args.push('-L', local + ':' + from + ':' + local + ':' + to)
  }
  return [...args, config.sshHost, serviceCommand + (describe ? ' --describe' : '')]
}

async function allocatePorts() {
  const listeners = []
  try {
    for (let i = 0; i < 2; i++) {
      const socket = net.createServer()
      await new Promise((resolve,reject) => { socket.once('error',reject); socket.listen(0,local,resolve) })
      listeners.push(socket)
    }
    return listeners.map(socket => socket.address().port)
  } finally {
    await Promise.all(listeners.map(socket => new Promise(resolve => socket.close(resolve))))
  }
}

function controlChannel(config, forwards, describe = false) {
  const child = spawn(path.join(process.env.SystemRoot,'System32','OpenSSH','ssh.exe'), sshArgs(config, forwards, describe),
    {windowsHide:true, stdio:['pipe','pipe','ignore']})
  let serial = 0, closed = false
  const pending = new Map()
  function next(key) {
    return new Promise((resolve,reject) => {
      const timeout = setTimeout(() => { close(); reject(unavailable()) }, 25000)
      pending.set(key, {finish(value, failed) {
        clearTimeout(timeout)
        pending.delete(key)
        if (failed) reject(unavailable())
        else resolve(value)
      }})
    })
  }
  function close() {
    if (closed) return
    closed = true
    for (const wait of pending.values()) wait.finish(null,true)
    child.kill()
  }
  child.on('error', close)
  child.once('close', close)
  child.stdin.on('error', close)
  const ready = next(0)
  createInterface({input:child.stdout}).on('line', line => {
    try {
      if (line.length > 8192) throw unavailable()
      const packet = JSON.parse(line)
      const key = packet.id ?? 0
      if (!pending.has(key)) throw unavailable()
      if (packet.error === 'owner_changed') return close()
      pending.get(key).finish(key ? packet.value : packet, !!packet.error)
    } catch { close() }
  })
  return {ready, close, get closed() {return closed}, async request(purpose, profile = 'default') {
    if (closed) throw unavailable()
    const key = ++serial
    const result = next(key)
    child.stdin.write(JSON.stringify({id:key,purpose,profile})+'\n')
    const value = await result
    if (!validSecret(value)) { close(); throw unavailable() }
    return value
  }}
}

export function createCloudTransport(options = {}) {
  const readConfig = options.readConfig || (async () => JSON.parse(await readFile(new URL('./cloud-connection.json',import.meta.url),'utf8')))
  const open = options.open || controlChannel
  let ports, opening, active, closing = false, pendingChannel
  async function connect() {
    const config = await readConfig()
    ports ||= await (options.allocatePorts || allocatePorts)()
    if (closing) throw unavailable()
    const discovery = open(config, [], true)
    pendingChannel = discovery
    let endpoint
    try { endpoint = await discovery.ready } finally { discovery.close() }
    if (closing || !validPort(endpoint.gatewayPort) || !validPort(endpoint.productPort)) throw unavailable()
    const channel = open(config, [[ports[0], endpoint.gatewayPort],[ports[1],endpoint.productPort]])
    pendingChannel = channel
    try {
      const record = await channel.ready
      if (closing || record.instance_id !== endpoint.instance_id || record.gatewayPort !== endpoint.gatewayPort ||
          record.productPort !== endpoint.productPort || !validSecret(record.cookie) ||
          !record.capabilities?.includes('session-authority-v1') || record.runtime_protocol !== 1) throw unavailable()
      const {cookie, gatewayPort, productPort, ...gatewayEndpoint} = record
      const baseUrl = 'http://' + local + ':' + ports[0]
      Object.assign(gatewayEndpoint, {api_origin:baseUrl, personalAgentCloud:true})
      const descriptor = {baseUrl, mode:'remote', source:'env', authMode:'native', token:'',
        remoteHost:config.sshHost.split('@')[1],remoteKind:'url',gatewayEndpoint,
        wsUrl:baseUrl.replace('http:','ws:')+'/api/ws?native_dial=unminted'}
      active = {channel,descriptor,productOrigin:'http://'+local+':'+ports[1],cookie}
      return active
    } catch (error) { channel.close(); throw error }
  }
  async function connectWithRetry() {
    try {
      return await connect()
    } catch (error) {
      if (closing) throw error
      // A brief SSH failure during cold boot must not leave the native client
      // behind its connecting screen. Both attempts still verify the host.
      await new Promise(resolve => setTimeout(resolve,300))
      if (closing) throw unavailable()
      return connect()
    }
  }
  function ensure() {
    if (closing) return Promise.reject(unavailable())
    if (active && !active.channel.closed) return Promise.resolve(active)
    if (!opening) opening = connectWithRetry().finally(() => {opening = undefined})
    return opening
  }
  return {
    async descriptor() { return (await ensure()).descriptor },
    async ticket(endpoint,purpose) {
      const state = await ensure()
      if (!endpoint.personalAgentCloud || endpoint.api_origin !== state.descriptor.baseUrl) throw unavailable()
      return state.channel.request(purpose,endpoint.cloudProfile || 'default')
    },
    async product(raw, method, body) {
      const route = productRoute(raw,method)
      const state = await ensure()
      const send = () => fetch(state.productOrigin+route, {method,redirect:'error',signal:AbortSignal.timeout(30000),
        headers:{'Content-Type':'application/json','Cookie':'pa_session='+state.cookie},body})
      let response = await send()
      if (response.status === 401) {
        await response.body?.cancel()
        state.cookie = await state.channel.request('cookie')
        response = await send()
      }
      if (!response.headers.get('content-type')?.startsWith('application/json')) throw unavailable()
      return {status:response.status,body:await response.json()}
    },
    close() { closing = true; pendingChannel?.close(); active?.channel.close() }
  }
}

export const cloudTransport = createCloudTransport()
let primaryContents
export function setCloudPrimary(contents) { primaryContents = contents }
export function trustedPrimary(event, indexUrl) {
  if (!primaryContents || primaryContents.isDestroyed() || event.sender !== primaryContents ||
      !event.senderFrame || event.senderFrame !== primaryContents.mainFrame) return false
  const url = new URL(event.senderFrame.url)
  url.hash = ''
  return url.href === indexUrl
}
