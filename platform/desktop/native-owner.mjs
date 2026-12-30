// Owner controls only run in the main process of the signed-in Windows client.
// The renderer never receives the device key, the challenge or a general signing API.
import { createPrivateKey, randomUUID, sign } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { deviceIdentity } from './device.mjs'

const bundled = new URL('./native_actions.json', import.meta.url)
const catalog = JSON.parse(readFileSync(existsSync(bundled) ? bundled :
  new URL('../../security/native_actions.json', import.meta.url), 'utf8'))
const core = new Set(['/api/profiles','/api/profiles/active','/api/profiles/sessions','/api/profiles/sessions/sidebar','/api/status'])
const fail = (msg = '无法完成云端操作，请检查连接后再试。') => Error(msg)
const uid = () => 'xt-' + randomUUID()
const opaque = /(key|secret|token|password|credential|oauth|authorization|cookie|private|^env$)/i
const labels = {
  'plugins':'更改个人看板',
  'projects':'更改云端项目',
  'model':'更改云端模型','providers':'管理模型服务商','env':'更新云端凭据','skills':'修改云端技能',
  'mcp':'管理 MCP 服务','cron':'更改定时任务','tools':'修改工具权限','memory':'更改记忆配置',
  'fs':'修改云端文件','files':'修改云端文件','git':'修改 Git 工作区','logs':'读取云端日志',
  'sessions':'管理会话','session':'操作当前会话','messaging':'更改消息渠道','config':'保存云端设置',
  'learning':'修改学习记录','webhooks':'修改 Webhook','pairing':'更改设备配对','profiles':'修改用户配置',
  'ops':'执行工作区维护','terminal':'在云端执行命令','subagent':'操作子任务','workspace':'管理云端工作区'
}
const redact = (k,v) => opaque.test(k) || k==='value' ? '••••••••' :
  typeof v==='string' ? v.replace(/\b(?:sk-|ghp_|xox[bp]-|Bearer\s+)[A-Za-z0-9_./+=-]{6,}/ig,'••••••••') : v

function matches(pattern,path){
  const p=pattern.split('/'), q=path.split('/')
  return p.length===q.length && p.every((part,i)=>part===q[i] || (part===':id' && /^[\w@.+:-]{1,190}$/.test(q[i])))
}
import { consumeTransfer } from './native-transfer.mjs'

export function operation(request) {
  const raw=request?.path, verb=String(request?.method || 'GET').toUpperCase()
  if(typeof raw!=='string' || !raw.startsWith('/api/')) return null
  const path=raw.split('?')[0]
  if(path==='/api/fs/transfer') throw fail('请使用文件选择窗口传输文件。')
  if (verb==='GET' && core.has(path)) return null
  if (raw.includes('#') || /[\u0000-\u0020\\]/.test(raw) || new URL(raw,'https://local.invalid').pathname!==path ||
      ![null,undefined,'current','default',''].includes(request.profile)) throw fail('请在当前云端工作区中操作。')
  if (path==='/api/env/reveal') throw fail('云端凭据只允许替换或移除，不能显示原文。')
  const route=path.slice(5)
  const confirm=catalog.confirm[verb]?.some(k=>matches(k,route))===true
  if (!confirm && !(verb==='GET' && catalog.reads.some(k=>matches(k,route)))) return null
  const body=request.body ?? null
  if(request.upload || (body!==null && (verb==='GET' || typeof body!=='object' || Array.isArray(body)))) throw fail('不支持的参数格式。')
  return {kind:'http',request:{verb,path:raw,body},confirm}
}

export function rpcOperation(frame) {
  const method=frame?.method
  if(method==='session.control' && !Object.hasOwn(catalog.session_controls,frame.params?.action)) return null
  if(method==='session.create' && frame.jsonrpc==='2.0' && ['string','number'].includes(typeof frame.id) &&
     typeof frame.params?.cwd==='string' && /^\/workspace(?:\/|$)/.test(frame.params.cwd)){
    const {cwd,title,request_id,profile}=frame.params
    return {kind:'rpc',confirm:false,request:{method,id:frame.id,params:{cwd,title,request_id,profile,source:'gui',cwd_explicit:true}}}
  }
  const confirm=catalog.rpc_confirm.includes(method)
  if(!confirm && !catalog.rpc_read.includes(method)) return null
  if(frame.jsonrpc!=='2.0' || !['string','number'].includes(typeof frame.id)) return null
  return {kind:'rpc',request:{id:frame.id,method,params:frame.params??{}},confirm}
}

export function describe(op){
  const req=op.request
  const path=op.kind==='rpc' ? req.method : req.path.split('?')[0].slice(5)
  const group=path.split(/[./]/)[0]
  const data=op.kind==='rpc'?req.params:req.body
  if(path==='session.control'){
    if(!Object.hasOwn(catalog.session_controls,data?.action)||!/^[\w@.+:-]{1,190}$/.test(data.session_id||''))
      throw fail('请先打开需要操作的会话。')
    const args=data.args
    if(!args||typeof args!=='object'||Array.isArray(args))throw fail('无效的会话操作。')
    let info=''
    if(data.action==='subgoal.add'){
      const text=args.text
      if(typeof text!=='string'||!text.trim()||[...text].length>500||Object.keys(args).length!==1||
         redact('text',text)!==text||/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/u.test(text))
        throw fail('请使用不含凭据或控制字符的子目标，最多 500 字。')
      info='子目标  '+text
    } else if(data.action==='subgoal.remove'){
      if(!Number.isSafeInteger(args.index)||args.index<1||args.index>=2**31||Object.keys(args).length!==1)
        throw fail('子目标序号无效。')
      info='第 '+args.index+' 个子目标'
    } else if(Object.keys(args).length)throw fail('无效的会话操作。')
    return {title:catalog.session_controls[data.action],detail:['会话  '+data.session_id,info,
      '此次授权只对本次操作有效。'].filter(Boolean).join('\n\n')}
  }
  if (path.startsWith('native/requests/')){
    const reject=path.endsWith('/reject')
    if(typeof data?.preview!=='string'||!data.preview||data.preview.length>2000||
      !/^[a-f0-9]{64}$/.test(data.digest) || /[\u202a-\u202e\u2066-\u2069]/u.test(data.preview))
      throw fail('无效的工具审批信息。')
    return {title:reject?'拒绝这项云端操作？':'只允许这次云端操作？',
      detail:data.preview,accept:reject?'确认拒绝':'仅允许这一次'}
  }
  let detail=data && Object.keys(data).length ? JSON.stringify(data,redact,2) : ''
  if(group==='env') detail='凭据名称  '+String(data?.key || '').slice(0,100)
  if(group==='config') detail=JSON.stringify(data?.changes??{},redact,2)
  if(path==='model/set' || data?.make_default===true) detail='将切换这台云电脑的默认模型，影响后续请求。\n'+detail
  if(group==='mcp' && path.endsWith('/test')) detail='将在离线工作区启动一次该服务并读取工具列表。'
  if(group==='providers' && path.endsWith('/validate') && data?.key)
    detail='验证服务商凭据  '+String(data.key).slice(0,100)+'\n只会向该服务商请求模型列表。'
  if(group==='terminal' && data?.command) {
    if(redact('command',data.command)!==data.command || /[\u202a-\u202e\u2066-\u2069]/u.test(data.command))
      throw fail('命令中不要包含凭据或隐藏的方向控制字符。')
    detail='工作目录  '+(data.path||'/workspace')+'\n\n'+data.command
  }
  const title=labels[group] || '确认云端操作'
  if(['terminal','mcp'].includes(group) && detail.length>1050) throw fail('请缩短命令或参数，以便完整核对。')
  const query = req.path?.split('?')[1]
  const target = group==='plugins' ? '看板  '+(new URLSearchParams(query).get('board') || '默认看板') :
    query ? redact('query', new URLSearchParams(query).get('path') || '') : ''
  return {title,detail:[(req.verb||'RPC')+'  '+path,target,detail.length>1100?detail.slice(0,1080)+'…':detail,
    '此次授权只对本次操作有效。'].filter(Boolean).join('\n\n')}
}

export function signer(challenge, privateKey, clock=()=>Date.now()) {
  let seq=0
  if(!/^[A-Za-z0-9_-]{43}$/.test(challenge)) throw fail()
  return op=>{
    const signed=JSON.stringify(['xt/native/v1',challenge,++seq,Math.floor(clock()/1000),op.confirm,op.kind,op.request])
    if(Buffer.byteLength(signed)>200000) throw fail('请求内容过大，请缩小范围。')
    const signature=sign('sha256',Buffer.from(signed),privateKey).toString('base64')
    return {id:uid(),jsonrpc:'2.0',method:'xt.owner.invoke',params:{signed,signature}}
  }
}

// Hermes writes both whole config snapshots and one-section patches. Transmit
// only explicit leaf changes so a settings form cannot replay hidden defaults.
export function changedSettings(current, incoming) {
  if(!current || !incoming || typeof incoming!=='object' || Array.isArray(incoming))
    throw fail('请刷新设置后重试。')
  const changes=Object.create(null)
  function visit(before,next,prefix) {
    if(Object.is(before,next) || JSON.stringify(before)===JSON.stringify(next)) return
    if(next && typeof next==='object' && !Array.isArray(next)){
      for(const [name,val] of Object.entries(next)){
        if(['constructor','prototype','__proto__'].includes(name) || name.includes('.')) throw fail('配置项无效。')
        visit(before?.[name],val,prefix?prefix+'.'+name:name)
      }
    }else{
      if(!prefix || /secret|credential|token|auth|password|key|cookie/i.test(prefix) || Array.isArray(next))
        throw fail('请在对应的凭据或工具页面单独修改此设置。')
      changes[prefix]=next
    }
  }
  visit(current,incoming,'')
  if(Object.keys(changes).length>30) throw fail('配置变化较多，请刷新后分批保存。')
  return changes
}

// The sidebar, settings and model picker ask for the same snapshot on startup.
// Scope pending reads to this device connection. Never store results across
// requests, share mutable objects, replay a write or refresh after logout.
export function configReader(active, pause=()=>new Promise(resolve=>setTimeout(resolve,240))) {
  const running=new Map()
  let version=0
  return {
    invalidate(){ version++; running.clear() },
    async read(path,invoke) {
      if(!active()) throw fail('当前账号已退出。')
      const epoch=version
      const current=()=>active() && version===epoch
      let pending=running.get(path)
      if(!pending){
        pending=(async()=>{
          try { return await invoke() }
          catch(err) {
            if(err?.status!==503 || !current()) throw err
            await pause()
            if(!current()) throw err
            return invoke()
          }
        })()
        running.set(path,pending)
      }
      try {
        const result=await pending
        if(!current()) throw fail('配置已经变化，请重新打开设置。')
        return structuredClone(result)
      } finally {
        if(running.get(path)===pending) running.delete(path)
      }
    }
  }
}

export function createOwnerControls({config,secure,profile,confirm,isActive}) {
  let privateKey,connection,opening,settings,stopped=false,queue=Promise.resolve()
  const snapshot=configReader(()=>!stopped && isActive())
  const scope=async op=>{
    if(stopped || !isActive()) throw fail('请先登录小团。')
    if(op.confirm) {
      const ask=queue.then(()=>!stopped && isActive() && confirm(describe(op)))
      queue=ask.catch(()=>false)
      if(await ask!==true) throw fail('已取消，未执行这次操作。')
      if(stopped || !isActive()) throw fail('当前账号已退出。')
    }
  }
  async function key(){
    if(!privateKey) {
      const identity=await deviceIdentity(config, secure, profile)
      if(stopped) throw fail()
      privateKey=createPrivateKey(identity.key)
    }
    return privateKey
  }
  function bind(remote) {
    const pending=new Map()
    let ready,ended=false
    const rpcIds=new Map()
    function exchange(frame,timeout=32000){
      return new Promise((resolve,reject)=>{
        if(ended || stopped || pending.size>=18 || remote.readyState!==1) return reject(fail())
        const timer=setTimeout(()=>{pending.delete(frame.id);reject(fail('云端尚未返回，请刷新核对执行结果。'))},timeout)
        pending.set(frame.id, {resolve,reject,timer})
        remote.send(JSON.stringify(frame),{binary:false},err=>{if(err) remote.terminate()})
      })
    }
    const initialize=()=>ready ||= Promise.all([
      exchange({id:uid(),jsonrpc:'2.0',method:'xt.owner.hello',params:{}},12000),key()
    ]).then(([auth,identity])=>{
      const start=performance.now()
      if(!Number.isSafeInteger(auth.time)) throw fail()
      return signer(auth.challenge, identity, ()=>auth.time*1000+performance.now()-start)
    })
    function consume(bytes,local) {
      let packet
      if(!pending.size && !rpcIds.size) return false
      try {packet=JSON.parse(bytes.toString())} catch {return false}
      const op=pending.get(packet?.id)
      if(op){
        pending.delete(packet.id);clearTimeout(op.timer)
        if(packet.error || !packet.result) op.reject(fail(
          [-32003,-32008].includes(packet.error?.code) ? String(packet.error.message).slice(0,96) :
          '管理连接暂不可用，请稍后重试。'))
        else op.resolve(packet.result)
        return true
      }
      if(rpcIds.has(packet?.id)){
        const associated=rpcIds.get(packet.id)
        rpcIds.delete(packet.id);clearTimeout(associated.timer)
        if(local?.readyState===1) local.send(JSON.stringify({...packet,id:associated.id}))
        return true
      }
      return false
    }
    remote.once('close',()=>{
      ended=true
      for (const {reject,timer} of pending.values()){clearTimeout(timer);reject(fail('连接已中断，请先核对操作结果。'))}
      for(const {timer} of rpcIds.values()) clearTimeout(timer)
      rpcIds.clear();pending.clear()
    })
    return {
      consume,
      async invoke(op) {
        const issue=await initialize()
        if(stopped || !isActive())throw fail()
        const value=await exchange(issue(op))
        if(!Number.isInteger(value.status) || value.status<200 || value.status>=300)
          throw Object.assign(fail(String(value.status || 502)+' '+(value.body?.detail || '操作未完成，请核对云端状态。')),{status:value.status})
        return value.body
      },
      forward(bytes,local) {
        let frame
        try {frame=JSON.parse(bytes.toString())} catch {return false}
        if(typeof frame?.method!=='string') return false
        if(frame.method.startsWith('xt.owner.')) return true
        const op=rpcOperation(frame)
        if(!op) return false
        void (async()=>{
          try {
            await scope(op)
            const issue=await initialize()
            if(ended || stopped || !isActive() || rpcIds.size>=256) throw fail()
            const message=issue(op)
            rpcIds.set(message.id,{id:frame.id,timer:setTimeout(()=>{
              if(rpcIds.delete(message.id) && local.readyState===1) local.send(JSON.stringify({
                jsonrpc:'2.0',id:frame.id,error:{code:-32008,message:'云端尚未返回，请刷新核对结果。'}
              }))
            },60000)})
            remote.send(JSON.stringify(message),{binary:false},err=>{if(err)remote.terminate()})
          }catch{
            if(local.readyState===1) local.send(JSON.stringify({jsonrpc:'2.0',id:frame.id,error:{code:-32003,message:'云端未授权或操作已取消'}}))
          }
        })()
        return true
      }
    }
  }
  async function acquire(dial){
    const ws=await dial()
    if(stopped) {ws.terminate();throw fail()}
    const route=bind(ws)
    ws.on('message',(bytes,bin)=>{if(!bin)route.consume(bytes)})
    ws.once('close',()=>{if(connection?.ws===ws){connection=null;snapshot.invalidate()}})
    if(ws.readyState!==1) throw fail()
    return connection={ws,route}
  }
  return {
    bind,
    async request(op,dial){
      const approvedTransfer=consumeTransfer(op)
      op=structuredClone(op)
      if(stopped || !isActive()) throw fail('请先登录小团。')
      const configOp=op.kind==='http' && op.request.path.split('?')[0]==='/api/config'
      let update
      if(configOp && op.request.verb==='PUT'){
        update=op.request.body?.config
        const changes=changedSettings(settings,update)
        if(!Object.keys(changes).length) return {ok:true}
        op.request.body={changes}
      }
      if(!approvedTransfer) await scope(op)
      const channel=connection || await (opening ||= acquire(dial).finally(()=>{opening=null}))
      if(stopped || !isActive()) throw fail()
      const reading=configOp && !op.confirm && op.request.verb==='GET'
      const result=reading ? await snapshot.read(op.request.path,()=>channel.route.invoke(op)) : await channel.route.invoke(op)
      if(stopped || !isActive()) throw fail('当前账号已退出。')
      if(reading) settings=structuredClone(result)
      if(op.confirm && ['config','tools','env','model','providers','mcp','skills'].includes(op.request.path?.split('/')[2]?.split('?')[0])) snapshot.invalidate()
      if(configOp && update && result?.ok && settings){
        for(const [name,value] of Object.entries(op.request.body.changes)){
          const parts=name.split('.')
          const leaf=parts.pop()
          let row=settings
          for(const part of parts) row=row[part]??={}
          row[leaf]=value
        }
      }
      return result
    },
    close(){stopped=true;snapshot.invalidate();connection?.ws.terminate();connection=null;privateKey=null;settings=null}
  }
}
