// A pick/confirm pair in the main process fixes the file, directory and digest
// before the first signed chunk. No renderer-supplied Windows path or bytes.
import { createHash,randomBytes } from 'node:crypto'
import { lstat, open, unlink } from 'node:fs/promises'
import { basename, extname, isAbsolute, join } from 'node:path'

export const maxFile=8*1024*1024
const piece=65536
const ticketed=new WeakSet()
const paused=()=>Error('传输中断，请检查云端文件后重试。')
const invalid=()=>Error('请选择工作区内的普通文件，单个文件最大 8 MiB。')
const safe=/^[^\\\/\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069:*?"<>|]{1,180}$/u
const validName=n=>safe.test(n)&&n!=='.'&&n!=='..'&&n.toLowerCase()!=='.git'&&
  !n.endsWith(' ')&&!n.endsWith('.')&&Buffer.byteLength(n)<=245
const cleanPath=p=>typeof p==='string' && /^\/workspace(\/|$)/.test(p) && p.length<=1900 &&
  p.split('/').slice(2).every(validName)
const drive=p=>isAbsolute(p)&&(!p.startsWith('\\'))&&!p.startsWith('//')&&
  !p.slice(2).includes(':')
const nonRunning=n=>/^\.(?:pdf|txt|md|log|json|csv|tsv|yaml|yml|toml|xml|png|jpg|jpeg|gif|webp|mp3|wav|ogg|m4a|mp4|webm|mov|xlsx|docx|pptx|odt|ods|odp|zip|tar|gz|7z)$/i.test(extname(n))
const canceled=()=>({saved:false,canceled:true})

export function consumeTransfer(op) {
  if(!ticketed.has(op))return false
  ticketed.delete(op)
  return true
}

function chunk(body){
  const op={kind:'http',confirm:true,request:{verb:'POST',path:'/api/fs/transfer',body}}
  ticketed.add(op)
  return op
}

export function createTransfers({dialog,parent,owner,active,confirm,documents}){
  let working=false
  function check(){
    if(!active())throw paused()
  }
  async function send(body){
    check()
    const reply=await owner(chunk(body))
    check()
    const offset=Math.min(body.offset+piece,body.size)
    if(reply?.offset!==offset || reply.done!==(body.size===offset))throw paused()
    return reply
  }
  async function upload(target){
    const win=parent()
    const pick=await dialog.showOpenDialog(win,{title:'选择要上传到小团云端工作区的文件',properties:['openFile']})
    if(pick.canceled || !pick.filePaths?.length)return canceled()
    check()
    const src=pick.filePaths[0], name=basename(src)
    if(!drive(src)||!validName(name)||name.startsWith('.')||/^(?:id_(?:rsa|ed25519|ecdsa)|credentials(?:\.json)?|.*\.(?:pem|key|pfx|p12|ppk))$/i.test(name))throw invalid()
    const st=await lstat(src)
    if(!st.isFile()||st.isSymbolicLink()||st.size>maxFile)throw invalid()
    const file=await open(src,'r')
    let data
    try{
      const info=await file.stat()
      if(st.dev!==info.dev||st.ino!==info.ino||st.size!==info.size||!info.isFile())throw paused()
      data=Buffer.alloc(st.size)
      let pos=0
      while(pos<data.length){
        const read=await file.read(data,pos,data.length-pos,pos)
        if(!read.bytesRead)throw paused()
        pos+=read.bytesRead
      }
      const after=await file.stat()
      if(after.mtimeMs!==info.mtimeMs||after.size!==info.size)throw paused()
    }finally{await file.close()}
    const path=target+'/'+name
    const size=data.length
    const sha256=createHash('sha256').update(data).digest('hex')
    if(await confirm({title:'上传到云端工作区？',detail:src+'\n→ '+path+'\n'+size+' 字节 · '+sha256.slice(0,12)+
      '\n只保存到你的云端工作区，不会自动发送给模型，也不会覆盖同名文件。',accept:'上传此文件'})!==true)return canceled()
    const id=randomBytes(16).toString('hex')
    for(let offset=0;offset<size||!offset;offset+=piece){
      const result=await send({action:'import',id,path,size,offset,sha256,data:data.subarray(offset,offset+piece).toString('base64')})
      if(result.path!==path)throw paused()
    }
    return {saved:true,path}
  }
  async function download(path){
    const source=path.split('/').at(-1)
    if(path==='/workspace') throw invalid()
    const safeName=source.replace(/^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)/i,'file.')
    const suggested=nonRunning(safeName)?safeName:safeName+'.txt'
    const win=parent()
    const pick=await dialog.showSaveDialog(win,{title:'将云端文件保存到电脑',defaultPath:join(documents,suggested)})
    if(pick.canceled||!pick.filePath)return canceled()
    const dest=pick.filePath
    if(!drive(dest)||!validName(basename(dest))||!nonRunning(dest))throw Error('请使用文档、媒体、压缩包或 .txt 格式另存。')
    check()
    const info=await owner({kind:'http',confirm:false,request:{
      verb:'GET',path:'/api/fs/stat?path='+encodeURIComponent(path),body:null}})
    const {stamp,size}=info
    if(info.path!==path || !Number.isSafeInteger(size)||size<0||size>maxFile||!/^[a-f0-9]{64}$/.test(stamp))throw invalid()
    if(await confirm({title:'保存一份云端文件？',detail:path+'\n→ '+dest+'\n'+size+
        ' 字节。仅保存文件，不会执行或打开。请使用新文件名。',accept:'保存此文件'})!==true)return canceled()
    const pieces=[]
    for(let offset=0;offset<size||!offset;offset+=piece){
      const result=await send({action:'export',path,stamp,offset,size})
      const buf=Buffer.from(result.data,'base64')
      if(buf.length!==result.offset-offset||buf.toString('base64')!==result.data)throw paused()
      pieces.push(buf)
    }
    check()
    let out
    try {
      out=await open(dest,'wx',0o600)
      await out.writeFile(Buffer.concat(pieces))
      await out.sync()
    } catch (e) {
      if(out){
        await out.close().catch(()=>{})
        out=null
        await unlink(dest).catch(()=>{})
      }
      if(e.code==='EEXIST')throw Error('已有同名文件，请使用新名称。')
      throw paused()
    } finally {await out?.close()}
    return {saved:true,path:dest}
  }
  return async function(action,path){
    if(working)throw Error('另一个文件正在传输。')
    check()
    if(!cleanPath(path)||!['upload','download'].includes(action))throw invalid()
    working=true
    try {return await (action==='upload'?upload(path):download(path))}
    finally {working=false}
  }
}
