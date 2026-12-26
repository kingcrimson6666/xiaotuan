import { test } from 'node:test'
import assert from 'node:assert/strict'
import { wave, speech, stopSpeech } from './native-speech.mjs'

const call=(name,body,fn,active=()=>true)=>speech({path:'/api/audio/'+name,method:'POST',body},active,fn)
test('fixed PCM format, no network or microphone routes',async()=>{
  const x=await call('speak',{text:'ok'},async(mode,data)=>{
    assert.equal(mode,'speak')
    assert.equal(data.toString(),'ok')
    return Buffer.from([1,0,2,0])
  })
  const wav=Buffer.from(x.data_url.split(',')[1],'base64')
  assert.equal(wav.toString('ascii',0,4),'RIFF')
  assert.equal(wav.readUInt32LE(24),16000)
  assert.equal(wav.readUInt32LE(40),4)
  assert.throws(()=>wave(Buffer.alloc(3)))
  const cfg=await speech({path:'/api/audio/voice-config'},()=>true)
  assert.equal(cfg.stt.streaming,false)
  assert.equal(cfg.tts.mode,'relay')
})
test('only PCM in the current user session, no paths or extra parameters',async()=>{
  const sample={language:'zh',data_url:'data:audio/pcm;base64,AQA='}
  const run=async(mode,data)=>{
    assert.equal(mode,'zh')
    assert.deepEqual([...data],[1,0])
    return Buffer.from('本机')
  }
  const value=await call('transcribe',sample,run)
  assert.equal(value.transcript,'本机')
  for(const req of [sample,{...sample,filename:'host'}, {...sample,language:'shell'}, {...sample,data_url:'https://example.org/'}]){
    if(req===sample)await assert.rejects(call('transcribe',req,run,()=>false))
    else await assert.rejects(call('transcribe',req,run))
  }
  await assert.rejects(call('transcribe',sample,run,(()=>{let n=0;return ()=>++n===1})()))
  await assert.rejects(call('voice-live/session',{},run))
  await assert.rejects(call('speak',{text:'x',output:'file'},run))
})
test('same input lease is idempotent and released at logout',async()=>{
  const lease='desktop:voice-input:abc4'
  for(let i=0;i<2;i++)assert.equal((await call('stt-lease',{lease,active:true})).leases,1)
  stopSpeech()
  assert.equal((await call('stt-lease',{lease,active:false})).leases,0)
})
