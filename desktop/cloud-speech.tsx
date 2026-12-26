import { useState } from 'react'

const preference='xt.device.speech-language'
export function localLanguage(): 'zh'|'en' {
  try { return localStorage.getItem(preference)==='en'?'en':'zh' } catch { return 'zh' }
}

export function SpeechSettings(){
  const [language,setLanguage]=useState(localLanguage)
  return <div className="flex flex-wrap items-center justify-between gap-3 border-b py-4">
    <div className="max-w-lg">
      <div className="text-sm font-medium">Windows 本机语音</div>
      <p className="mt-1 text-[0.8125rem] leading-5 text-muted-foreground">
        听写和朗读由这台电脑处理。录音最长两分钟，识别精度取决于 Windows 语音包。发送后的文字会进入云端会话。
      </p>
    </div>
    <label className="flex items-center gap-2 text-[0.8125rem]">
      听写语言
      <select className="rounded-lg border bg-background px-2 py-1" value={language} onChange={e=>{
        const value=e.currentTarget.value==='en'?'en':'zh'
        localStorage.setItem(preference,value)
        setLanguage(value)
      }}>
        <option value="zh">中文</option>
        <option value="en">English</option>
      </select>
    </label>
  </div>
}

export function pcmBase64(samples: Float32Array): string {
  if(!samples.length || samples.length>16000*120)throw Error('听写录音长度应在两分钟以内。')
  const bytes=new Uint8Array(samples.length*2)
  const output=new DataView(bytes.buffer)
  for(let i=0;i<samples.length;i++){
    const value=Math.max(-1,Math.min(1,samples[i]))
    output.setInt16(i*2,Math.round(value*(value<0?32768:32767)),true)
  }
  const parts=[]
  for(let offset=0;offset<bytes.length;offset+=8192) parts.push(String.fromCharCode(...bytes.subarray(offset,offset+8192)))
  return 'data:audio/pcm;base64,'+btoa(parts.join(''))
}

export async function speechPayload(url: string){
  if(!/^data:audio\/[\w+.-]+(?:;[^,]*)?;base64,/i.test(url) || url.length>32000000)
    throw Error('请录制两分钟以内的音频。')
  const input=Uint8Array.from(atob(url.slice(url.indexOf(',')+1)),x=>x.charCodeAt(0))
  const ctx=new OfflineAudioContext(1,1,16000)
  const audio=await ctx.decodeAudioData(input.buffer)
  return {language:localLanguage(), data_url:pcmBase64(audio.getChannelData(0))}
}
