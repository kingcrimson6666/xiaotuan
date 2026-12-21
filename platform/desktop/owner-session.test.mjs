import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtemp,rm,readFile,stat} from 'node:fs/promises'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {randomBytes} from 'node:crypto'
import {createOwnerSession} from './owner-session.mjs'
const config={url:'https://127.0.0.1:37143',ca:'ca',loginCA:'ca',deviceLogin:'https://127.0.0.1:37146/v1/device/token'}
async function setup(t){
  const profile=await mkdtemp(join(tmpdir(),'xt-account-'))
  t.after(()=>rm(profile,{recursive:true,force:true}))
  const cache=new Map()
  const secure={isEncryptionAvailable:()=>true,encryptString(s){
    const id=randomBytes(12).toString('hex');cache.set(id,s);return Buffer.from(id)
  },decryptString:id=>cache.get(id.toString())}
  let status=200
  const session=randomBytes(32).toString('base64url')
  const send=async(action,data)=>{
    if(status!==200)throw Object.assign(Error(),{status})
    if(action!=='login')assert.equal(data.session,session)
    return {session,until:Math.trunc(Date.now()/1000)+3600}
  }
  return {open:()=>createOwnerSession({profile,secure,config},send),change:n=>{status=n},session,file:join(profile,'xiaotuan-owner-v1.bin')}
}
test('remember only saves a sealed session and logout clears it',async t=>{
  const f=await setup(t),first=f.open()
  assert.equal(await first.resume(),false)
  assert.throws(()=>first.token())
  await first.login('owner@example.test','fixture',true)
  assert(!String(await readFile(f.file)).includes(f.session))
  const resumed=f.open()
  assert(await resumed.resume())
  await resumed.logout()
  assert(!resumed.active())
  await assert.rejects(stat(f.file))
})
test('network failure retains the encrypted handle but cannot grant access',async t=>{
  const f=await setup(t)
  await f.open().login('+12025550123','fixture',true)
  f.change(503)
  const next=f.open()
  await assert.rejects(next.resume())
  assert(!next.active())
  await stat(f.file)
  f.change(401)
  assert.equal(await next.resume(),false)
  await assert.rejects(stat(f.file))
})
test('password change clears handle, failed attempt does not, optional remembering',async t=>{
  const f=await setup(t),one=f.open()
  await one.login('+12025550123','fixture',true)
  await assert.rejects(one.password('fixture','short'))
  assert(one.active())
  await one.password('fixture','fixture2')
  assert(!one.active())
  await assert.rejects(stat(f.file))
  await one.login('+12025550123','fixture2',false)
  assert(one.active())
  assert(!await f.open().resume())
})
test('rejects another origin or no OS protection before accepting credentials',()=>{
  assert.throws(()=>createOwnerSession({config,secure:{isEncryptionAvailable:()=>false}}))
  assert.throws(()=>createOwnerSession({config:{...config,deviceLogin:'https://example.invalid/'}}))
})
test('refuses a plaintext storage backend',()=>{
  const secure={isEncryptionAvailable:()=>true,getSelectedStorageBackend:()=> 'basic_text'}
  assert.throws(()=>createOwnerSession({config,secure}))
})
