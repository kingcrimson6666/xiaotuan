import assert from 'node:assert/strict'
import test from 'node:test'
import { createCloudTransport, productRoute, sshArgs, trustedPrimary, setCloudPrimary } from '../desktop/cloud-bootstrap.mjs'
import path from 'node:path'

const config = {sshHost:'owner@example.test',identity:path.resolve('test-key'),knownHosts:path.resolve('known_hosts')}
const endpoint = {gatewayPort:38219,productPort:18741,instance_id:'owner-a',profile_id:'/srv/hermes',
  runtime_protocol:1,capabilities:['session-authority-v1']}
const temporary = 'x'.repeat(43)

test('task files cannot address the executor or supply another account', () => {
  const url='pa-cloud://api/v1/tools/'
  assert.equal(productRoute(url+'upload','POST'),'/v1/tools/upload')
  assert.equal(productRoute(url+'outputs/c1','GET'),'/v1/tools/outputs/c1')
  const file='files/'+'b'.repeat(32)
  assert.equal(productRoute(url+file+'?offset=49152','GET'),'/v1/tools/'+file+'?offset=49152')
  assert.throws(()=>productRoute(url+'invoke','POST'))
  assert.throws(()=>productRoute(url+file+'?account=b','GET'))
})

test('descending cursors are limited to approval and activity lists', () => {
  for (const path of ['security/approvals?before=0','security/activity?before=100&limit=20']) {
    assert.equal(productRoute('pa-cloud://api/v1/'+path,'GET'),'/v1/'+path)
  }
  for (const path of ['security/approvals?before=-1','security/activity?before=abc',
    'conversations/a/timeline?before=1','security/approvals/a?before=1',
    'security/approvals?after=0&before=1','security/approvals?before=0&before=1']) {
    assert.throws(() => productRoute('pa-cloud://api/v1/'+path,'GET'))
  }
})

test('trusted product route is JSON-only and limited to named endpoints', () => {
  for (const [path,method] of [['native/bindings','GET'],['workspace/open','POST'],['workspace/pins','POST'],['conversations/abc/read','POST'],['conversations/abc','PATCH'],['conversations/search?q=alpha&offset=12&limit=5','GET'],['conversations/abc/timeline?limit=400&after=2','GET']]) {
    assert.equal(productRoute('pa-cloud://api/v1/'+path,method),'/v1/'+path)
  }
  for (const [url, method] of [['pa-cloud://api/v1/login','POST'],['pa-cloud://api/v1/native/bindings','PUT'],
    ['pa-cloud://user@api/v1/requests','POST'],['https://api/v1/requests','POST'],
    ['pa-cloud://api/v1/requests/a?after=/etc','GET'],['pa-cloud://api/v1/events','GET'],['pa-cloud://api/v1/workspace/pins','PATCH'],['pa-cloud://api/v1/conversations/abc/read?q=hello','POST']]) {
    assert.throws(() => productRoute(url,method))
  }
})

test('product calls are bound to the primary main frame and installed index', () => {
  const file = 'file:///app/dist/index.html'
  const frame = {url:file+'#/main'}
  const sender = {isDestroyed:()=>false,mainFrame:frame}
  setCloudPrimary(sender)
  assert.equal(trustedPrimary({sender,senderFrame:frame},file),true)
  assert.equal(trustedPrimary({sender:{...sender},senderFrame:frame},file),false)
  assert.equal(trustedPrimary({sender,senderFrame:{...frame}},file),false)
  frame.url = 'https://example.org'
  assert.equal(trustedPrimary({sender,senderFrame:frame},file),false)
})

test('control uses strict identity and known host checks and loopback-only forwards', () => {
  const args = sshArgs(config,[[25001,38219],[25002,18741]])
  assert.ok(args.includes('StrictHostKeyChecking=yes') && args.includes('IdentitiesOnly=yes'))
  assert.ok(args.includes('127.0.0.1:25001:127.0.0.1:38219'))
  assert.throws(() => sshArgs({...config,sshHost:'-o ProxyCommand=bad'},[]))
  assert.throws(() => sshArgs(config,[[1,0]]))
})

test('concurrent native/product callers share the SSH channel and reconnect to a new cloud listener', async () => {
  const calls = []
  let listenPort = 38219
  let opened
  const connect = (cfg,forwards,describe) => {
    const ready = {...endpoint,gatewayPort:listenPort}
    const channel = {closed:false,ready:Promise.resolve(describe ? ready : {...ready,cookie:temporary}),
      close(){this.closed=true}, async request(purpose,profile) {calls.push([purpose,profile]);return temporary}}
    calls.push(forwards)
    if (!describe) opened = channel
    return channel
  }
  const client = createCloudTransport({readConfig:async()=>config,allocatePorts:async()=>[30201,30202],open:connect})
  const [first,second] = await Promise.all([client.descriptor(),client.descriptor()])
  assert.equal(first,second)
  assert.equal(first.token,'')
  assert.ok(first.wsUrl.endsWith('native_dial=unminted'))
  assert.equal(JSON.stringify(first).includes(temporary),false)
  assert.equal(await client.ticket(first.gatewayEndpoint,'interactive'),temporary)
  assert.deepEqual(calls,[[],[[30201,38219],[30202,18741]],['interactive','default']])
  opened.close()
  listenPort++
  const again = await client.descriptor()
  assert.equal(again.baseUrl,first.baseUrl)
  assert.deepEqual(calls.at(-1),[[30201,38220],[30202,18741]])
  client.close()
  await assert.rejects(client.descriptor())
})

test('one transient SSH failure does not strand desktop startup', async () => {
  const attempts = []
  let first = true
  const client = createCloudTransport({readConfig:async()=>config,allocatePorts:async()=>[30201,30202],
    open(_cfg, forwards, describe) {
      const ready = first ? Promise.reject(new Error('temporary SSH failure')) :
        Promise.resolve(describe ? endpoint : {...endpoint,cookie:temporary})
      first = false
      attempts.push(forwards)
      return { ready, close() {} }
    }})
  const [main,secondary] = await Promise.all([client.descriptor(),client.descriptor()])
  assert.equal(main,secondary)
  assert.equal(main.gatewayEndpoint.instance_id,'owner-a')
  assert.deepEqual(attempts,[[],[],[[30201,38219],[30202,18741]]])
  client.close()
})
