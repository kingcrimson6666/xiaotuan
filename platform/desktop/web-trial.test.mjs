import test from 'node:test'
import assert from 'node:assert/strict'
import {fileURLToPath} from 'node:url'
import {startTrialWeb} from './web-trial.mjs'

test('one-time loopback login gates allowed paths, origins, event hints, logout and client secrets',async t=>{
  const calls=[]
  let update,closed=false
  const web=await startTrialWeb({staticRoot:fileURLToPath(new URL('../../static',import.meta.url)),makeClient:fn=>{
    update=fn
    return {product:async(...args)=>{calls.push(args); return {status:200,body:{main_id:'main'}}},
      close(){closed=true}}
  }})
  t.after(()=>web.close())
  assert.match(web.origin,/^http:\/\/127\.0\.0\.1:[0-9]+$/)
  assert.ok(Number(new URL(web.origin).port)>=49152)
  const get=(name,cookie='')=>fetch(web.origin+name,{headers:{cookie}})
  const login=(token,origin=web.origin)=>fetch(web.origin+'/v1/login',{method:'POST',
    headers:{origin,'content-type':'application/json'},body:JSON.stringify({token})})
  assert.equal((await get('/v1/security/status')).status,401)
  assert.equal((await login('wrong')).status,403)
  assert.equal((await login(web.loginCode,'https://foreign.invalid')).status,403)
  assert.equal(calls.length,0)
  const signed=await login(web.loginCode)
  assert.equal(signed.status,200)
  const set=signed.headers.get('set-cookie')
  assert.match(set,/HttpOnly; SameSite=Strict/)
  assert.equal((await login(web.loginCode)).status,403)
  const cookie=set.split(';')[0]
  assert.equal((await get('/v1/gateway/me',cookie)).status,403)
  assert.equal((await get('/static/secret.json',cookie)).status,403)
  assert.equal((await get('/v1/tools/outputs/test',cookie)).status,200)
  const send=(origin,value)=>fetch(web.origin+'/v1/tools/upload',{method:'POST',
    headers:{origin,cookie,'content-type':'application/json'},body:JSON.stringify({value})})
  assert.equal((await send('https://foreign.invalid','sample')).status,403)
  assert.equal((await send(web.origin,'a'.repeat(132000))).status,413)
  assert.equal((await send(web.origin,'file')).status,200)
  assert.equal(calls.length,3)
  assert.equal((await get('/v1/events?after=0')).status,401)
  const stream=await get('/v1/events?after=0',cookie)
  const reader=stream.body.getReader()
  assert.match(new TextDecoder().decode((await reader.read()).value),/event: reset/)
  update({online:true})
  assert.match(new TextDecoder().decode((await reader.read()).value),/event: change/)
  const logout=await fetch(web.origin+'/v1/logout',{method:'POST',headers:{cookie,origin:web.origin,
                           'content-type':'application/json'},body:'{}'})
  assert.equal(logout.status,200)
  assert.equal(closed,true)
  assert.equal((await get('/v1/security/status',cookie)).status,401)
  assert.ok((await reader.read()).done)
})

test('manual pairing is short, single-use, attempt-limited and has no key in its URL',async t=>{
  let calls=0
  const web=await startTrialWeb({staticRoot:fileURLToPath(new URL('../../static',import.meta.url)),
    pairing:true,makeClient:()=>({product:async()=>{calls++;return {status:200,body:{}}},close(){}})})
  t.after(()=>web.close())
  assert.match(web.loginCode,/^[0-9]{8}$/)
  assert.equal(web.origin.includes(web.loginCode),false)
  const markup=await (await fetch(web.origin)).text()
  assert.match(markup,/本机一次性登录码/)
  assert.doesNotMatch(markup,/current-password/)
  const login=token=>fetch(web.origin+'/v1/login',{method:'POST',
    headers:{origin:web.origin,'content-type':'application/json'},body:JSON.stringify({token})})
  for(let n=0;n<5;n++)assert.equal((await login('bad')).status,403)
  assert.equal((await login(web.loginCode)).status,403)
  assert.equal(calls,0)
  web.close()
})

test('cold workspace retries the read only once available, without a second browser login', async t=>{
  let calls=0, start
  const begun=new Promise(resolve=>{start=resolve})
  const web=await startTrialWeb({staticRoot:fileURLToPath(new URL('../../static',import.meta.url)),
    makeClient:()=>({product:async(path,method,payload)=>{
      assert.deepEqual([path,method,payload],['/v1/workspace/open','POST','{}'])
      calls++
      start()
      return calls===1?{status:502}:{status:200,body:{main_id:'main'}}
    },close(){}})})
  t.after(()=>web.close())
  const login=()=>fetch(web.origin+'/v1/login',{method:'POST',
    headers:{origin:web.origin,'content-type':'application/json'},body:JSON.stringify({token:web.loginCode})})
  const pending=login()
  await begun
  assert.equal((await login()).status,403)
  const accepted=await pending
  assert.equal(accepted.status,200)
  assert.ok(accepted.headers.get('set-cookie'))
  assert.equal((await login()).status,403)
  assert.equal(calls,2)
})

test('an outage consumes no successful session and authorization refusal cannot be retried', async t=>{
  let calls=0
  const web=await startTrialWeb({staticRoot:fileURLToPath(new URL('../../static',import.meta.url)),
    makeClient:()=>({product:async()=>({status:++calls<=3?503:403}),close(){}})})
  t.after(()=>web.close())
  const login=()=>fetch(web.origin+'/v1/login',{method:'POST',
    headers:{origin:web.origin,'content-type':'application/json'},body:JSON.stringify({token:web.loginCode})})
  const down=await login()
  assert.equal(down.status,503)
  assert.equal(down.headers.get('set-cookie'),null)
  assert.equal((await login()).status,403)
  assert.equal((await login()).status,403)
  assert.equal(calls,4)
})
