// Node 24. The Windows client's actual product() and WebSocket implementation,
// with test-only mTLS and a local runner. No desktop account or deployed gateway.
import assert from 'node:assert/strict'
import {randomUUID} from 'node:crypto'
import {readFile} from 'node:fs/promises'
import {request} from 'node:https'
import {createRequire, registerHooks} from 'node:module'
import {resolve, dirname,join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {setTimeout as delay} from 'node:timers/promises'

const [folder,batch,manifest]=process.argv.slice(2)
assert.match(batch,/^[a-z0-9]{1,10}$/)
const read=name=>readFile(join(folder,name))
const fixture=JSON.parse(await read('fixture-profile.json'))
assert.equal(fixture.developmentOnly,true)
assert.equal(fixture.account,'xt-lab')
if(manifest){
  // A standalone source tree can reuse the desktop project's installed ws package.
  const ws=join(dirname(createRequire(resolve(manifest)).resolve("ws")),"wrapper.mjs")
  registerHooks({resolve(specifier,context,next){
    return specifier==='ws'?{shortCircuit:true,url:pathToFileURL(ws).href}:next(specifier,context)
  }})
}
const {createClient}=await import('../../platform/desktop/client.mjs')
const [ca,cert,key]=await Promise.all(['root.pem','desktop.pem','desktop.key'].map(read))
const login=()=>new Promise((yes,no)=>{
  const req=request('https://127.0.0.1:27146/v1/device/token',
    {ca,cert,key,method:'POST',rejectUnauthorized:true,signal:AbortSignal.timeout(12000)},res=>{
      const parts=[]
      res.on('data',b=>parts.push(b))
      res.on('error',no)
      res.on('end',()=>{
        if(res.statusCode!==200)return no(Error('Test certificate rejected'))
        try{yes(JSON.parse(Buffer.concat(parts).toString()).access_token)}catch(e){no(e)}
      })
    })
  req.on('error',no)
  req.end()
})
const token=await login()
let changes=0,online=false
const client=createClient({url:'https://127.0.0.1:27143',ca,token:async()=>token,
  onChange:event=>{online=event.online;if(online)changes++}})
const call=async(path,data)=>{
  const r=await client.product('/v1/'+path,data?'POST':'GET',data?JSON.stringify(data):undefined)
  assert.ok(r.status>=200&&r.status<=299,path.split('/')[0]+' status '+r.status)
  return r.body
}
async function wait(fn,why,ms=12000){
  const end=Date.now()+ms
  do {const result=await fn(); if(result)return result; await delay(22)}while(Date.now()<end)
  throw Error(why)
}
try{
  const identity=await call('gateway/me')
  assert.equal(identity.account,'xt-lab')
  assert.equal(identity.device,'lab-desktop')
  const list=async()=>(await call('workspace/open',{})).conversations
  const title='跨端同步 '+batch
  assert.ok(!(await list()).some(x=>x.title===title),'Use an unused batch')
  await wait(()=>online,'No events subscription')
  const {id}=await call('conversations',{title})
  const own=async()=>(await list()).find(t=>t.id===id)
  let seq=0
  console.log('Desktop ready',batch)
  for(let i=1;i<=20;i++){
    let pos=changes
    await call('requests',{entry_id:id,text:'电脑第 '+i+' 条',client_request_id:randomUUID(),timezone:'Asia/Shanghai'})
    const read=await wait(async()=>{
      if(pos===changes)return false
      pos=changes
      const item=await own()
      return item.latest_result_seq>seq && item.read_seq>=item.latest_result_seq && item.read_seq
    },'Windows did not observe read event '+i,i===1?60000:12000)
    seq=read
    await call('lab/observed',{side:'desktop',seq,id})
    await wait(async()=>(await call('lab/observed',{side:'mobile',seq:0,id})).seq===seq,'Phone did not confirm '+i)
    if(i%5===0)console.log('Observed in desktop client',i)
  }
  const history=await wait(async()=>{
    const {items}=await call('conversations/'+id+'/timeline?after=0&limit=100')
    return items.some(t=>t.dispatch?.status==='completed'&&t.dispatch?.result?.text?.includes('手机接着补充')) ||
      items.filter(t=>t.dispatch?.status==='completed').length===21?items:null
  },'No Android follow-up seen at the desktop')
  assert.deepEqual(history.filter(t=>t.role==='user').map(t=>t.text),
    Array.from({length:20},(_,i)=>'电脑第 '+(i+1)+' 条').concat('手机接着补充'))
  assert.equal(history.filter(t=>t.dispatch?.status==='completed').length,21)
  assert.ok(changes>=20)
  console.log('PASS 20 reads + 1 mobile follow-up. 21 distinct questions/answers. WSS updates',changes)
}finally{client.close()}
