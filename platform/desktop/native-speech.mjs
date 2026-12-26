// Speech runs only in a trusted, logged-in Windows primary window. No
// microphone access here: the recorder supplies samples over the normal IPC.
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const program=fileURLToPath(new URL('./native-speech.exe',import.meta.url))
const error=()=>Error('暂时无法使用 Windows 语音，请检查本机语言和语音组件。')
const invalid=()=>Error('不支持这段语音或请求参数。')
const prefix='/api/audio/'
const loops=new Set()
const holders={tts:new Set(),stt:new Set()}

function processAudio(mode,bytes){
  if(loops.size>=3) throw Error('本机语音繁忙，请稍后重试。')
  return new Promise((resolve,reject)=>{
    const child=spawn(program,[mode],{stdio:['pipe','pipe','ignore'],shell:false,windowsHide:true})
    const pieces=[]
    let size=0
    loops.add(child)
    function stop(){
      if(loops.has(child))child.kill()
      reject(error())
    }
    const timer=setTimeout(stop,60000)
    child.once('error',stop)
    child.stdin.once('error',stop)
    child.stdout.on('data',chunk=>{
      size+=chunk.length
      if(size>(mode==='speak'?28800000:60000))return stop()
      pieces.push(chunk)
    })
    child.once('close',code=>{
      clearTimeout(timer)
      loops.delete(child)
      if(code===0) resolve(Buffer.concat(pieces))
      else reject(code===4?Error('本机没有安装对应的 Windows 听写语言包。'):error())
    })
    child.stdin.end(bytes)
  })
}

export function stopSpeech(){
  holders.tts.clear()
  holders.stt.clear()
  for(const child of loops) child.kill()
}

export function wave(pcm) {
  if(!pcm.length || pcm.length%2 || pcm.length>28800000) throw invalid()
  const header=Buffer.alloc(44)
  header.write('RIFF',0)
  header.writeUInt32LE(36+pcm.length,4)
  header.write('WAVEfmt ',8)
  header.writeUInt32LE(16,16)
  header.writeUInt16LE(1,20)
  header.writeUInt16LE(1,22)
  header.writeUInt32LE(16000,24)
  header.writeUInt32LE(32000,28)
  header.writeUInt16LE(2,32)
  header.writeUInt16LE(16,34)
  header.write('data',36)
  header.writeUInt32LE(pcm.length,40)
  return 'data:audio/wav;base64,' + Buffer.concat([header,pcm]).toString('base64')
}

export async function speech(req,active,execute=processAudio){
  if(!active() || ![undefined,null,'default','current',''].includes(req?.profile) || req?.upload ||
     typeof req?.path!=='string' || !req.path.startsWith(prefix)) throw invalid()
  const verb=String(req.method||'GET').toUpperCase()
  const name=req.path.slice(prefix.length)
  const b=req.body
  if(verb==='GET'&&b==null){
    if(name==='voice-config')return {ok:true,stt:{mode:'relay',streaming:false},tts:{mode:'relay'}}
    if(name==='voice-live/status')return {ok:true,available:false,mode:'chained',model:'windows',voice:'system',reason:'本机使用分步语音。'}
    if(name==='elevenlabs/voices')return {available:false,voices:[]}
  }
  if(verb!=='POST'|| !b || Array.isArray(b) || typeof b!=='object') throw invalid()
  if(name==='tts-lease'||name==='stt-lease'){
    const {active:on,lease}=b
    const set=holders[name.slice(0,3)]
    if(typeof on!=='boolean' || typeof lease!=='string'|| !/^[a-zA-Z0-9._:-]{1,160}$/.test(lease)
      || Object.keys(b).length!==2 || (on&&!set.has(lease)&&set.size>=48))throw invalid()
    if(on) set.add(lease)
    else set.delete(lease)
    return {ok:true,active:on,lease,leases:set.size,action:'noop',warmed:false,provider:'windows'}
  }
  if(name==='speak'){
    if(Object.keys(b).length!==1||typeof b.text!=='string'||!b.text.trim()) throw invalid()
    if(b.text.length>4800)throw Error('内容过长，请分段朗读。')
    const pcm=await execute('speak',Buffer.from(b.text,'utf8'))
    if(!active()) throw invalid()
    return {ok:true,data_url:wave(pcm),mime_type:'audio/wav',provider:'windows'}
  }
  if(name==='transcribe'){
    const {data_url:raw,language}=b
    if(typeof raw!=='string'||raw.length>5120040||raw.length<26||Object.keys(b).length!==2||
        !['zh','en'].includes(language) || !/^data:audio\/pcm;base64,[a-zA-Z0-9+/]+={0,2}$/.test(raw))throw invalid()
    const bytes=Buffer.from(raw.slice(raw.indexOf(',')+1),'base64')
    if(!bytes.length||bytes.length%2||bytes.length>3840000||!raw.endsWith(','+bytes.toString('base64')))throw invalid()
    const transcript=(await execute(language,bytes)).toString('utf8').trim()
    if(!active()) throw invalid()
    return {ok:true,transcript,provider:'windows'}
  }
  throw invalid()
}
