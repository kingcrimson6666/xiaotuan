// There is no network listener or general Python command API here. Only the
// trusted primary frame can ask for the exact native local-model endpoints.
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readdirSync, realpathSync, statSync } from 'node:fs'
import { isAbsolute, join, relative, sep, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const prefix='/api/local-models/'
const reads=new Set(['status','hardware','catalog','jobs','search','search/files'])
const post=new Map([
  ['runtime/install',['安装本机推理引擎','backend']],['quickstart',['在本机快速安装模型','model_id']],
  ['download',['下载模型到这台电脑','model_id']],['download/pause',['暂停下载','job_id']],
  ['download/resume',['继续下载','job_id']],['activate',['加载本机模型','model_id']],
  ['eject',['卸载运行中的本机模型','model_id']],['server',['更改本机模型服务','action']],
  ['download-browsed',['下载选中的模型文件','paths','repo']],['sideload',['导入此电脑上的模型','path']]
])
const invalid=()=>Error('请检查本机模型的名称、文件或操作。')
const unavailable=()=>Error('未能启动本机 Hermes 运行环境。云端连接未更改。')
const clean=value=>typeof value==='string' && value.length>0 && value.length<=560 && !/[\x00-\x1f\u202a-\u202e\u2066-\u2069]/u.test(value)
const idPattern=/^[a-zA-Z0-9_][a-zA-Z0-9._+-]{0,199}$/
const safeRepo=x=>clean(x)&&/^[\w-][\w.-]*\/[\w-][\w.-]*$/.test(x)&&!x.includes('..')

export function localOperation(req){
  if(typeof req?.path!=='string' || !req.path.startsWith(prefix)) return null
  const path=req.path
  const verb=String(req.method||'GET').toUpperCase()
  const body=req.body??null
  if(![undefined,null,'default','current',''].includes(req.profile) || req.upload ||
     path.length>4096 || /[#\\\x00-\x20]/.test(path)) throw invalid()
  const url=new URL(path,'http://localhost')
  if(url.pathname!==path.split('?')[0] || (verb!=='POST'&&body!==null)) throw invalid()
  const name=url.pathname.slice(prefix.length)
  const search=['search','search/files'].includes(name)
  if(url.search && !search)throw invalid()
  let title, detail=''
  if(verb==='GET' && (reads.has(name) || /^jobs\/[\w-]{1,128}$/.test(name))){
    if(search){
      const q=url.searchParams
      if([...q.keys()].some(k=>q.getAll(k).length!==1 || !(name==='search'?['q','limit']:['repo']).includes(k))) throw invalid()
      const target=q.get(name==='search'?'q':'repo')
      if(name==='search' ? !clean(target) || target.length>160 || !/^(?:[1-9]|[1-9]\d|100)$/.test(q.get('limit')||'20') : !safeRepo(target)) throw invalid()
      title='在 Hugging Face 查找模型'
      detail='以下内容将发给 Hugging Face。\n'+target
    }
  } else if(verb==='DELETE' && name.startsWith('models/') && idPattern.test(decodeURIComponent(name.slice(7)))){
    title='从这台电脑删除模型'
    detail=decodeURIComponent(name.slice(7))+'\n删除后需要重新下载。'
  } else if(verb==='POST' && name==='preview'){
    const messages=body?.messages
    if(!body || Object.keys(body).length!==2 || !clean(body.model) || !idPattern.test(body.model) ||
       !Array.isArray(messages) || !messages.length || messages.length>9 || messages.length%2!==1 ||
       messages.some((m,i)=>m?.role!==(i%2?'assistant':'user') || Object.keys(m).length!==2 ||
         typeof m.content!=='string' || !m.content.trim() || m.content.length>4096) ||
       JSON.stringify(messages).length>14000)throw invalid()
    title='试用本机模型'
    detail=body.model+'\n仅向当前本机模型发送本页最近 '+messages.length+' 条试用消息。首次加载会占用内存。'
  } else if(verb==='POST' && post.has(name)){
    const [label,...fields]=post.get(name)
    if(!body || typeof body!=='object' || Array.isArray(body) || Object.keys(body).some(k=>!fields.includes(k)))throw invalid()
    for(const field of fields){
      const x=body[field]
      if(x==null && ['runtime/install','quickstart'].includes(name)) continue
      if(field==='paths'){
        if(!Array.isArray(x)||!x.length||x.length>24||x.some(p=>!clean(p)||p.startsWith('/')||p.includes('..')||
          /[\\:?%#]/.test(p)||!/\.gguf$/i.test(p))) throw invalid()
      }else if(field==='path'){
        if(!clean(x)||!/^[a-z]:[\\/]/i.test(x)||!x.toLowerCase().endsWith('.gguf')||/[:*?"<>|]/.test(x.slice(2)))throw invalid()
      }else if(field==='repo'){
        if(!safeRepo(x))throw invalid()
      }else if(!clean(x)||!idPattern.test(x))throw invalid()
    }
    if(name==='server'&&!['start','stop'].includes(body.action)) throw invalid()
    title=label
    detail=JSON.stringify(body,null,2)
    if(['quickstart','runtime/install','download','download/resume','download-browsed'].includes(name))
      detail+='\n需要联网，模型可能占用数 GB 磁盘空间。'
  } else throw invalid()
  if(detail.length>1300)throw invalid()
  const dialog=title?{title,detail:detail+'\n仅用于这台电脑，不更改云端模型。',local:true}:null
  return {verb,path,body:structuredClone(body),dialog}
}

function directories(path){
  return existsSync(path)?readdirSync(path,{withFileTypes:true}).filter(d=>d.isDirectory()&&/^[a-f\d]{16,64}$/.test(d.name)).map(d=>join(path,d.name)):[]
}
function inside(root,file){
  const rel=relative(realpathSync(root),realpathSync(file))
  return rel!=='..'&&!rel.startsWith('..'+sep)&&!isAbsolute(rel)
}
export function localRuntime(base){
  const root=join(base,'hermes')
  const source=join(root,'hermes-agent')
  const candidates=directories(join(root,'installs')).flatMap(p=>directories(join(p,'environments')))
    .map(p=>join(p,'venv','Scripts','python.exe')).filter(p=>existsSync(p)&&inside(root,p))
    .sort((a,b)=>statSync(b).mtimeMs-statSync(a).mtimeMs)
  if(!candidates.length || !existsSync(join(source,'hermes_cli','web_routers','local_models.py'))||!inside(root,source)) throw unavailable()
  return {source,python:candidates[0]}
}
function spawnLocal(base,data){
  const {source,python}=localRuntime(base)
  const home=join(resolve(data),'hermes-local')
  mkdirSync(home,{recursive:true})
  if(!inside(data,home))throw unavailable()
  for(const dir of ['home','local','roaming','tmp']){
    mkdirSync(join(home,dir),{recursive:true})
    if(!inside(home,join(home,dir)))throw unavailable()
  }
  const env={}
  for(const name of ['WINDIR','SYSTEMROOT','SYSTEMDRIVE','PROGRAMFILES','PROGRAMDATA','PROGRAMFILES(X86)','COMSPEC','OS',
    'PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS']) if(process.env[name]) env[name]=process.env[name]
  Object.assign(env,{USERPROFILE:home,HOME:home,HERMES_HOME:join(home,'home'),APPDATA:join(home,'roaming'),LOCALAPPDATA:join(home,'local'),
    TEMP:join(home,'tmp'),TMP:join(home,'tmp'),HERMES_NO_TELEMETRY:'1',HERMES_DISABLE_LAZY_INSTALLS:'1',
    HERMES_AGENT_NO_AUTO_UPDATE:'1',PYTHONNOUSERSITE:'1',PATH:[join(env.SYSTEMROOT,'System32'),env.SYSTEMROOT,
    join(base,'hermes','bin')].join(';')})
  return spawn(python,['-I','-B','-X','utf8','-u',fileURLToPath(new URL('./native-local.py',import.meta.url)),source,join(home,'home')],
    {env,cwd:home,windowsHide:true,shell:false,stdio:['pipe','pipe','ignore']})
}

export function createLocalModels({base,data,isActive,confirm}){
  let child, seq=0, prompts=Promise.resolve(), closed=false
  const pending=new Map()
  const stop=()=>{
    const runner=child
    child=undefined
    runner?.stdin.end()
    for(const wait of pending.values()){clearTimeout(wait.timer);wait.reject(unavailable())}
    pending.clear()
  }
  function start(){
    let runner
    try {runner=spawnLocal(base,data)}catch{throw unavailable()}
    let buf=''
    const end=()=>{if(child===runner)stop()}
    runner.once('error',end)
    runner.once('close',end)
    runner.stdin.on('error',end)
    runner.stdout.setEncoding('utf8')
    runner.stdout.on('data',piece=>{
      if(child!==runner)return
      buf+=piece
      if(buf.length>3000000)return end()
      let idx
      while((idx=buf.indexOf('\n'))!==-1){
        const line=buf.slice(0,idx)
        buf=buf.slice(idx+1)
        let msg
        try{msg=JSON.parse(line)}catch{return end()}
        const item=pending.get(msg?.seq)
        if(!item)continue
        pending.delete(msg.seq)
        clearTimeout(item.timer)
        if(!isActive()||closed)item.reject(unavailable())
        else if(msg.status>=200&&msg.status<300)item.resolve(msg.value)
        else item.reject(Error(msg.status===404?'本机没有这个模型或下载任务。':'本机模型操作未完成，请检查引擎、磁盘空间和模型配置。'))
      }
    })
    return runner
  }
  return {
    async request(req){
      if(closed||!isActive())throw unavailable()
      const op=localOperation(req)
      if(!op)throw invalid()
      if(op.dialog){
        const ask=prompts.then(()=>!closed && isActive() && confirm(op.dialog))
        prompts=ask.catch(()=>false)
        if(await ask!==true) throw Error('已取消本机操作。')
      }
      if(closed||!isActive()||pending.size>=16) throw unavailable()
      child ||= start()
      const id=++seq
      const encoded=JSON.stringify({seq:id,verb:op.verb,path:op.path,body:op.body})+'\n'
      if(Buffer.byteLength(encoded)>64000)throw invalid()
      return new Promise((resolve,reject)=>{
        const timer=setTimeout(()=>{pending.delete(id);reject(Error('本机响应超时，请先核对当前任务状态。'))},op.path===prefix+'preview'?125000:48000)
        pending.set(id,{resolve,reject,timer})
        child.stdin.write(encoded)
      })
    },
    close(){closed=true;stop()}
  }
}
