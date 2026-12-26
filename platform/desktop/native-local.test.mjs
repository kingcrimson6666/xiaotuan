import test from 'node:test'
import assert from 'node:assert/strict'
import { createLocalModels, localOperation } from './native-local.mjs'

const post=(name,body)=>({method:'POST',path:'/api/local-models/'+name,body})
const get=name=>({path:'/api/local-models/'+name})
const trial=(messages=[{role:'user',content:'test'}])=>post('preview',{model:'Qwen-3_Q8',messages})
test('local model reads use an exact scope',()=>{
  assert.equal(localOperation({path:'/api/config'}),null)
  for(const path of ['jobs','status','catalog','hardware','jobs/example-1'])assert.equal(localOperation(get(path)).dialog,null)
  for(const path of ['../status','status?extra=1','status#','status%2f','jobs/a.b','models/abc','search?q=X&url=foo','search/files?repo=..%2Fm','jobs/evil/path']){
    assert.throws(()=>localOperation(get(path)))
  }
  assert.throws(()=>localOperation({...get('status'),profile:'other'}))
  assert.throws(()=>localOperation({...get('status'),body:{}}))
  assert.throws(()=>localOperation({...get('status'),upload:{}}))
})
test('installer, downloads, local inference, removal and outbound requests require a Windows prompt',()=>{
  for(const req of [
    get('search?q=qwen&limit=20'),get('search/files?repo=org%2Fmodel'),
    post('runtime/install',{backend:null}),post('quickstart',{model_id:null}),
    post('download',{model_id:'my-id'}),post('activate',{model_id:'Qwen-3.6'}),
    post('eject',{model_id:'Qwen-3.6'}),post('download/pause',{job_id:'42'}),
    post('download/resume',{job_id:'42'}),post('server',{action:'start'}),
    post('sideload',{path:'C:\\Models\\valid.gguf'}),
    post('download-browsed',{repo:'a/b',paths:['Q4/abc.gguf']}),trial(),
    {method:'DELETE',...get('models/qwen-3.5')}
  ]){
    const op=localOperation(req)
    assert.equal(op.dialog.local,true)
    assert.ok(op.dialog.title && op.dialog.detail)
  }
  const req=post('server',{action:'stop'})
  const op=localOperation(req)
  req.body.action='start'
  assert.equal(op.body.action,'stop')
})
test('arbitrary programs, network targets, file paths and tools cannot be supplied',()=>{
  for (const req of [
    post('runtime/install',{url:'https://example.test'}),post('download',{model_id:'../x'}),
    post('server',{action:'reboot'}),post('download-browsed',{repo:'a/b',paths:['x/../../x.gguf']}),
    post('download-browsed',{repo:'a/b',paths:['a.exe']}),post('sideload',{path:'\\\\other\\share\\m.gguf'}),
    post('sideload',{path:'C:\\models\\m.gguf:foo.gguf'}),post('sideload',{path:'C:\\m.exe'}),
    post('download',{model_id:'a\r\nb'}),post('chat',{}),
    trial([{role:'system',content:'foo'}]),trial([{role:'user',content:'ok',tool:'shell'}]),
    trial([{role:'user',content:'x'.repeat(4097)}]),trial([]),
    post('preview',{...trial().body,base_url:'http://example.test/'}),
    {method:'DELETE',...get('models/foo%2Fbar')},{method:'DELETE',...get('models/%2e%2e')}
  ])assert.throws(()=>localOperation(req))
})
test('no worker is opened after refusal, logout, or approval during logout',async()=>{
  let active=true, count=0
  const runtime=createLocalModels({base:'unavailable',data:'unavailable',isActive:()=>active,confirm:async()=>{
    count++
    if(count===1)return false
    active=false
    return true
  }})
  await assert.rejects(runtime.request(trial()),/已取消/)
  await assert.rejects(runtime.request(trial()),/未能启动/)
  await assert.rejects(runtime.request(get('status')),/未能启动/)
  assert.equal(count,2)
  active=true;runtime.close()
  await assert.rejects(runtime.request(trial()),/未能启动/)
})
