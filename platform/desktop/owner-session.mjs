import { request } from 'node:https'
import { randomUUID } from 'node:crypto'
import { readFile, writeFile, rename, rm } from 'node:fs/promises'
import { join } from 'node:path'
import { deviceIdentity, deviceCredentials, redeem } from './device.mjs'

const valid = value => typeof value==='string' && /^[A-Za-z0-9_-]{43}$/.test(value)
const rejected = status => Object.assign(new Error('账号请求未完成'),{status})
function post(target,identity,body) {
  return new Promise((resolve,reject)=>{
    const bytes=Buffer.from(JSON.stringify(body))
    const req=request(target,{...identity,method:'POST',agent:false,rejectUnauthorized:true,
      minVersion:'TLSv1.3',signal:AbortSignal.timeout(13000),headers:{
        'Content-Type':'application/json','Content-Length':bytes.length}},res=>{
      if(res.statusCode!==200||res.headers['content-type']!=='application/json') {
        res.resume(); reject(rejected(res.statusCode));return
      }
      const chunks=[]
      let size=0
      res.on('error',reject)
      res.on('data',part=>{
        if((size+=part.length)>2048){res.destroy(rejected(503));return}
        chunks.push(part)
      })
      res.on('end',()=>{
        try{resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')))}catch{reject(rejected(503))}
      })
    })
    req.once('error',reject)
    req.end(bytes,()=>bytes.fill(0))
  })
}

// This client is deliberately limited to the one trusted Windows tunnel.
export function createOwnerSession({profile,secure,config,expired},send) {
  if (config.deviceLogin!=='https://127.0.0.1:37146/v1/device/token' ||
      config.url!=='https://127.0.0.1:37143' || !config.loginCA || !config.ca ||
      !secure.isEncryptionAvailable()||secure.getSelectedStorageBackend?.()==='basic_text')throw rejected(503)
  const file=join(profile,'xiaotuan-owner-v1.bin')
  let current='',until=0
  const invoke=send|| (async(action,data)=>post(new URL('/v1/desktop/'+action,config.deviceLogin),
    await deviceIdentity(config,secure,profile),data))
  const forget=async()=>{
    current='';until=0
    await rm(file,{force:true})
  }
  const validateEnd=info=>{
    if(!Number.isSafeInteger(info.until)||info.until<=Date.now()/1000)throw rejected(401)
    until=info.until
  }
  return {
    token(){
      if(!current)throw rejected(401)
      return deviceCredentials(config,{secure,profile},(url,id)=>{
        if(!current)throw rejected(401)
        return redeem(url,id,current,expired)
      })
    },
    async resume(){
      let raw
      try {raw=await readFile(file)}catch(e){if(e.code==='ENOENT')return false;throw e}
      let session
      try{session=secure.decryptString(raw)}catch{await forget();return false}
      if(!valid(session)){await forget();return false}
      try{
        const info=await invoke('resume',{session})
        validateEnd(info);current=session;return true
      }catch(e){
        if(e.status===401||e.status===403){await forget();return false}
        throw e
      }
    },
    async login(login,password,remember){
      if(typeof login!=='string'||!login.trim()||login.length>254||typeof password!=='string'||
        !password||password.length>256)throw rejected(400)
      const result=await invoke('login',{login:login.trim(),password})
      if(!valid(result.session))throw rejected(503)
      validateEnd(result)
      if(remember===true){
        const tmp=file+'.'+randomUUID()
        try{
          await writeFile(tmp,secure.encryptString(result.session),{flag:'wx',mode:0o600})
          await rename(tmp,file)
        }finally{await rm(tmp,{force:true})}
      }else await rm(file,{force:true})
      current=result.session
    },
    async password(old,next){
      if(!current||typeof old!=='string'||!old||typeof next!=='string'||[...next.normalize()].length<6||
          [...next.normalize()].length>128||!next.trim())throw rejected(400)
      await invoke('password',{old,next,session:current})
      await forget()
    },
    async logout(){
      const session=current
      await forget()
      if(session)await invoke('logout',{session}).catch(()=>{})
    },
    forget,
    active:()=>Boolean(current)&&until>Date.now()/1000
  }
}
