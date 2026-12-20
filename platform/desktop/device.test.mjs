import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtemp,readFile,writeFile,rm,readdir} from 'node:fs/promises'
import {join} from 'node:path'
import {tmpdir} from 'node:os'
import {execFileSync} from 'node:child_process'
import {randomBytes,createPublicKey,createPrivateKey} from 'node:crypto'
import {deviceCredentials,enroll} from './device.mjs'

const base={url:'https://127.0.0.1:37143',deviceLogin:'https://127.0.0.1:37146/v1/device/token',
  ca:'gateway-ca.crt',loginCA:'device-ca.crt'}
const ready={isEncryptionAvailable:()=>true}
test('restricted login does not accept external endpoints or credentials from another flow',()=>{
  for(const override of [
    {url:'http://127.0.0.1:37143'}, {url:'https://evil.invalid'}, {url:base.url+'/?secret'},
    {url:'https://user@127.0.0.1:37143'}, {deviceLogin:base.deviceLogin+'/other'},
    {deviceLogin:base.url+'/v1/device/token'}, {deviceLogin:'https://other.invalid/v1/device/token'},
    {deviceLogin:base.deviceLogin+'?token=abc'}, {loginCA:''},{ca:''},{testTokenFile:'anyfile'},{oidc:{}}
  ])assert.throws(()=>deviceCredentials({...base,...override},{secure:ready,profile:'unused'}),/配置无效/)
})
test('refuses plaintext secret storage before any enrollment or login',async()=>{
  for(const secure of [{isEncryptionAvailable:()=>false},{...ready,getSelectedStorageBackend:()=>'basic_text'}]){
    await assert.rejects(enroll('unused',secure),/系统加密存储/)
    assert.throws(()=>deviceCredentials(base,{secure,profile:'unused'}),/系统加密存储/)
  }
})

async function fixture(t) {
  const profile=await mkdtemp(join(tmpdir(),'pa-device-'))
  t.after(()=>rm(profile,{recursive:true,force:true}))
  // Test double for OS storage. Key material remains in memory, indexed by random handles.
  const secrets=new Map()
  const secure={...ready,encryptString(value) {
    const handle=randomBytes(32)
    secrets.set(handle.toString('hex'),value)
    return handle
  },decryptString(buffer) {
    const value=secrets.get(buffer.toString('hex'))
    if(!value)throw Error('wrong local user')
    return value
  }}
  await enroll(profile,secure)
  const sealed=join(profile,'mvp-device-v1.bin')
  const pub=join(profile,'mvp-device-v1.pub')
  const raw=secure.decryptString(await readFile(sealed))
  return {profile,secure,sealed,pub,raw}
}

test('enrollment is stable across restarts and does not replace an unreadable device key',async t=>{
  const {profile,secure,sealed,pub,raw}=await fixture(t)
  const previous=await readFile(sealed)
  assert.equal(previous.length,32)
  assert.equal(createPublicKey(raw).export({format:'pem',type:'spki'}),await readFile(pub,'utf8'))
  await enroll(profile,secure)
  assert.deepEqual(await readFile(sealed),previous)
  assert.equal((await readdir(profile)).length,2)
  await writeFile(sealed,'invalid')
  await assert.rejects(enroll(profile,secure),/wrong local user/)
  assert.equal(await readFile(sealed,'utf8'),'invalid')
})

test('only one exchange is in flight, refresh occurs early and failures reveal no secret',async t=>{
  const {profile,secure,raw,sealed}=await fixture(t)
  const fixtureKey=join(profile,'encrypted-fixture.pem')
  const passphrase=randomBytes(24).toString('hex')
  await writeFile(fixtureKey,createPrivateKey(raw).export({type:'pkcs8',format:'pem',cipher:'aes-256-cbc',passphrase}),
    {flag:'wx',mode:0o600})
  const cert=execFileSync(process.env.OPENSSL_BIN||'openssl',
    ['req','-x509','-new','-key',fixtureKey,'-passin','stdin','-days','1','-subj','/CN=mock'],
    {input:passphrase+'\n',windowsHide:true})
  await rm(fixtureKey)
  const loginCA=join(profile,'mvp-device-v1.crt')
  await writeFile(loginCA,cert)
  const cfg={...base,loginCA}
  let calls=0
  const token=deviceCredentials(cfg,{profile,secure},async (target,opts)=>{
    assert.equal(target.href,base.deviceLogin)
    assert.equal(opts.key,raw)
    await new Promise(resolve=>setImmediate(resolve))
    return {expires_in:600,token_type:'Bearer',access_token:'private-test-only-credential-'+(++calls)}
  })
  const start=Date.now()
  t.mock.method(Date,'now',()=>start)
  const first=await Promise.all(Array.from({length:12},()=>token()))
  assert.equal(new Set(first).size,1)
  assert.equal(calls,1)
  Date.now.mock.mockImplementation(()=>start+569000)
  assert.equal(await token(),first[0])
  Date.now.mock.mockImplementation(()=>start+570000)
  assert.notEqual(await token(),first[0])
  assert.equal(calls,2)
  await token(true)
  assert.equal(calls,3)
  for (const invalid of [{expires_in:901},{expires_in:59},{token_type:'Basic'},{access_token:'too short'}]){
    const bad=deviceCredentials(cfg,{profile,secure},async()=>({
      expires_in:600,access_token:'private-test-only-credential',token_type:'Bearer',...invalid
    }))
    await assert.rejects(bad(),/^Error: 此设备暂时无法登录/)
  }
  const failed=deviceCredentials(cfg,{profile,secure},async()=>{throw Error('sensitive')})
  await assert.rejects(failed(),e=>e.message.includes('无法登录')&&!e.message.includes('sensitive'))
  const other=await fixture(t)
  await writeFile(sealed,secure.encryptString(other.raw))
  await assert.rejects(token(true),/无法登录/)
  assert.equal(calls,3)
  assert.equal((await readdir(profile)).length,3)
})
