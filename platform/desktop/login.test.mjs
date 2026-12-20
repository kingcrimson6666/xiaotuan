import {test} from 'node:test'
import assert from 'node:assert/strict'
import {mkdtemp,readFile,readdir,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {challenge,credentials} from './login.mjs'

const cfg={url:'https://gw.example.invalid',oidc:{clientId:'desktop',
  token:'https://login.example.invalid/token',authorize:'https://login.example.invalid/authorize'}}
test('PKCE S256 vector and rejection of unsafe settings', () => {
  assert.equal(challenge('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk'),'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM')
  for (const input of [{url:cfg.url,testTokenFile:'t'}, {...cfg,testTokenFile:'t'},
    {...cfg,oidc:{...cfg.oidc,token:'http://provider.invalid'}},
    {...cfg,oidc:{...cfg.oidc,authorize:'https://user:password@test.invalid'}}]) {
    assert.throws(()=>credentials(input,{profile:'unused'}))
  }
})
test('loopback callback, state, concurrent sign-in and rotating refresh token', async t => {
  const profile=await mkdtemp(join(tmpdir(),'pa-login-'))
  t.after(()=>rm(profile,{recursive:true,force:true}))
  const realFetch=globalThis.fetch
  let opens=0,exchanges=0,challengeSent=''
  const secure={isEncryptionAvailable:()=>true,encryptString:s=>Buffer.from(s).reverse(),
    decryptString:b=>Buffer.from(b).reverse().toString()}
  async function open(raw) {
    ++opens
    const auth=new URL(raw)
    assert.equal(auth.origin,'https://login.example.invalid')
    const q=auth.searchParams
    assert.equal(q.get('code_challenge_method'),'S256')
    challengeSent=q.get('code_challenge')
    const cb=new URL(q.get('redirect_uri'))
    assert.equal(cb.hostname,'127.0.0.1')
    cb.searchParams.set('state','incorrect')
    cb.searchParams.set('code','auth-code')
    assert.equal((await realFetch(cb)).status,400)
    cb.searchParams.set('state',q.get('state'))
    cb.searchParams.append('state',q.get('state'))
    assert.equal((await realFetch(cb)).status,400)
    cb.searchParams.set('state',q.get('state'))
    assert.equal((await realFetch(cb)).status,200)
  }
  t.mock.method(globalThis,'fetch',async (endpoint,options)=>{
    assert.equal(endpoint.href,cfg.oidc.token)
    assert.equal(options.redirect,'error')
    const q=options.body
    if (exchanges===0) {
      assert.equal(q.get('grant_type'),'authorization_code')
      assert.equal(q.get('code'),'auth-code')
      assert.equal(challenge(q.get('code_verifier')),challengeSent)
    } else {
      assert.equal(q.get('grant_type'),'refresh_token')
      assert.equal(q.get('refresh_token'),'refresh-'+exchanges)
    }
    ++exchanges
    return Response.json({access_token:'access-'+exchanges,token_type:'Bearer',expires_in:500,
      refresh_token:'refresh-'+exchanges})
  })
  const token=credentials(cfg,{open,secure,profile})
  assert.deepEqual(new Set(await Promise.all(Array.from({length:10},()=>token()))),new Set(['access-1']))
  assert.equal(await token(true),'access-2')
  const files=await readdir(profile)
  assert.equal(files.length,1)
  const persisted=await readFile(join(profile,files[0]))
  assert.equal(persisted.includes('access-'),false)
  assert.equal(persisted.includes('refresh-'),false)
  assert.equal(await credentials(cfg,{open,secure,profile})(),'access-3')
  assert.equal(opens,1)
})
