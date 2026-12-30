import test from 'node:test'
import assert from 'node:assert/strict'
import { generateKeyPairSync, verify } from 'node:crypto'
import { operation, rpcOperation, describe, signer, createOwnerControls, changedSettings, configReader } from './native-owner.mjs'

test('keep status, session list, external profiles and login out of management',()=>{
  for(const path of ['/api/status','/api/profiles/sessions','/v1/desktop/login','/api/files/download','/api/updates/install'])
    assert.equal(operation({path}),null)
  assert.throws(()=>operation({path:'/api/../api/config'}))
  assert.throws(()=>operation({path:'/api/config',profile:'other'}))
  assert.throws(()=>operation({path:'/api/env/reveal'}))
  assert.equal(operation({path:'/api/skills'}).confirm,false)
  assert.equal(operation({path:'/api/cron/jobs/123/pause',method:'POST'}).confirm,true)
  assert.equal(rpcOperation({jsonrpc:'2.0',id:1,method:'config.set',params:{key:'profile'}}),null)
  assert.equal(rpcOperation({jsonrpc:'2.0',id:'s',method:'session.archive'}).confirm,true)
})
test('session controls carry the exact confirmed action and do not authorize the entire RPC',()=>{
  const control=(action,args={})=>rpcOperation({jsonrpc:'2.0',id:1,method:'session.control',
    params:{session_id:'fixture',action,args}})
  for(const action of ['heartbeat.pause','heartbeat.resume','heartbeat.clear','subgoal.clear']) {
    const op=control(action)
    assert.equal(op.confirm,true)
    assert.match(describe(op).detail,/fixture/)
  }
  assert.match(describe(control('subgoal.add',{text:'整理需求'})).detail,/整理需求/)
  assert.match(describe(control('subgoal.remove',{index:5})).detail,/第 5 个/)
  assert.throws(()=>describe(control('subgoal.add',{text:'two\nlines'})))
  assert.throws(()=>describe(control('subgoal.remove',{index:0})))
  assert.equal(control('loop.resume'),null)
  assert.equal(control('unlisted'),null)
})

test('the main menu can read the catalog but switching the cloud default needs a scoped confirmation',()=>{
  assert.equal(operation({path:'/api/model/options?explicit_only=1'}).confirm,false)
  const body={provider:'example',model:'shared-model',scope:'main'}
  const op=operation({path:'/api/model/set',method:'POST',body})
  assert.equal(op.confirm,true)
  assert.deepEqual(op.request.body,body)
  const detail=describe(op).detail
  assert.match(detail,/这台云电脑的默认模型/)
  assert.match(detail,/example/)
  assert.match(detail,/shared-model/)
})
test('native tool decisions display the exact operation, separate approve/reject and hide credentials',()=>{
  const op=verb=>operation({method:'POST',path:'/api/native/requests/id/'+verb,
    body:{digest:'0'.repeat(64),preview:'read /workspace/a.md'}})
  assert.equal(describe(op('reject')).accept,'确认拒绝')
  assert.equal(describe(op('approve')).detail,'read /workspace/a.md')
  const updated=op('approve')
  updated.request.body.preview='changed\u202e'
  assert.throws(()=>describe(updated))
  assert.throws(()=>describe(operation({method:'POST',path:'/api/terminal/run',body:{command:'echo sk-'+'x'.repeat(16)}})))
})
test('only chosen cloud directories travel with project session creation',()=>{
  assert.equal(operation({path:'/api/profiles/projects/tree?preview_limit=3'}).confirm,false)
  assert.equal(operation({path:'/api/profiles/projects/tree',method:'PUT',body:{}}),null)
  const rpc=(method,params)=>rpcOperation({jsonrpc:'2.0',id:1,method,params})
  for(const cwd of ['/etc','/workspace2','C:\\Docs',null,undefined]){
    assert.equal(rpc('session.create',{cwd}),null)
  }
  const msg=rpc('session.create',{cwd:'/workspace/报告',toolsets:['all'],unsafe:true,source:'ssh'})
  assert.equal(msg.request.params.cwd,'/workspace/报告')
  assert.equal(msg.request.params.source,'gui')
  assert.equal('toolsets' in msg.request.params,false)
  assert.equal('unsafe' in msg.request.params,false)
  assert.equal(rpc('projects.create',{name:'Project'}).confirm,true)
  assert.equal(rpc('projects.list',{}).confirm,false)
})
test('config readers share only overlapping requests and retry a transient 503 once',async()=>{
  let count=0,active=true
  const run=configReader(()=>active,async()=>{})
  const transient=Object.assign(Error('busy'),{status:503})
  const fetch=async()=>{ if(++count===1)throw transient;return {data:[1]} }
  const [a,b]=await Promise.all([run.read('/api/config',fetch),run.read('/api/config',fetch)])
  a.data.push(3)
  assert.deepEqual(b.data,[1])
  assert.equal(count,2)
  await run.read('/api/config',fetch)
  assert.equal(count,3)
  await assert.rejects(run.read('/api/config',async()=>{count++;throw transient}))
  assert.equal(count,5)
  await assert.rejects(run.read('/api/config',async()=>{count++;throw Object.assign(Error('denied'),{status:403})}))
  assert.equal(count,6)
  const stale=run.read('/api/config',fetch)
  run.invalidate()
  await assert.rejects(stale)
  const closing=run.read('/api/config',async()=>{count++;active=false;throw transient})
  await assert.rejects(closing)
  assert.equal(count,8)
})
test('expiration, sequence, channel and exact content are covered by the enrolled key',()=>{
  const {publicKey,privateKey}=generateKeyPairSync('ec',{namedCurve:'prime256v1'})
  const issue=signer('b'.repeat(43),privateKey,()=>1718000000000)
  const action=operation({path:'/api/env',method:'PUT',body:{key:'OPENAI_API_KEY',value:'sensitive-content'}})
  const {params}=issue(action)
  assert.ok(verify('sha256',Buffer.from(params.signed),publicKey,Buffer.from(params.signature,'base64')))
  assert.deepEqual(JSON.parse(params.signed),['xt/native/v1','b'.repeat(43),1,1718000000,true,'http',action.request])
  assert.equal(JSON.parse(issue(action).params.signed)[2],2)
  assert.throws(()=>signer('bad',privateKey))
  assert.equal(describe(action).detail.includes('sensitive-content'),false)
  assert.equal(describe(action).detail.includes('OPENAI_API_KEY'),true)
})
test('cancel or sign out before approval never dials or reads a key',async()=>{
  let dialed=0,asked=0,on=true
  const control=createOwnerControls({isActive:()=>on,confirm:()=>{asked++;return false}})
  const action=operation({method:'DELETE',path:'/api/cron/jobs/001'})
  await assert.rejects(control.request(action,()=>{dialed++}),/取消/)
  on=false
  await assert.rejects(control.request(action,()=>{dialed++}),/登录/)
  assert.equal(dialed,0)
  assert.equal(asked,1)
  control.close()
})
test('only one interactive approval is visible, approvals cannot race sign out',async()=>{
  const pending=[]
  let count=0
  const controls=createOwnerControls({isActive:()=>true,confirm:()=>new Promise(resolve=>pending.push(resolve))})
  const action=operation({path:'/api/env',method:'DELETE',body:{key:'OPENAI_API_KEY'}})
  const results=Promise.allSettled([1,2].map(()=>controls.request(action,()=>{count++})))
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(pending.length,1)
  controls.close()
  pending.shift()(true)
  assert.ok((await results).every(r=>r.status==='rejected'))
  assert.equal(pending.length,0)
  assert.equal(count,0)
})
test('a config save only sends a diff, cannot smuggle credentials or object prototype keys',()=>{
  const initial={display:{language:'zh'},model:'old',secret:'masked'}
  assert.deepEqual({...changedSettings(initial,{...initial,display:{language:'en'}})}, {'display.language':'en'})
  assert.deepEqual({...changedSettings(initial,{display:{language:'zh'}})}, {})
  assert.throws(()=>changedSettings(initial,{secret:'bad'}))
  assert.throws(()=>changedSettings(initial,JSON.parse('{"__proto__":{"x":true}}')))
})
