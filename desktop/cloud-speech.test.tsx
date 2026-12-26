import { it, expect } from 'vitest'
import { pcmBase64, speechPayload } from './cloud-speech'

it('uses signed 16-bit little-endian samples for the Windows dictation engine',async()=>{
  const bytes=pcmBase64(new Float32Array([-1,0,1])).split(',')[1]
  expect([...atob(bytes)].map(x=>x.charCodeAt(0))).toEqual([0,128,0,0,255,127])
  expect(()=>pcmBase64(new Float32Array(16000*120+1))).toThrow()
  await expect(speechPayload('https://example.test/file.wav')).rejects.toThrow()
})
