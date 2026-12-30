import { useEffect, useRef, useState } from 'react'
import { ChevronDown, FolderClosed, Globe2, Paperclip, Plus, X } from 'lucide-react'
import { useStore } from '@nanostores/react'
import { Tip } from '@/components/ui/tooltip'
import { textPart } from '@/lib/chat-messages'
import { sessionTileDelegate } from '@/store/session-states'
import { api, type Artifact, type Reference, type Citation, type WorkChoice } from './cloud-api'
import { $directory, refreshDirectory } from './cloud-inbox'
import { useSearchTarget } from './cloud-search-state'
import { notifyError } from '@/store/notifications'
import './cloud-transfer.js'

declare global {
  interface Window {
    paTransfer: {
      choose: (fn:typeof api, signal:AbortSignal)=>Promise<Artifact|null>
      validPage: (source:Reference,url:string)=>boolean
      delivery: (id?:string)=>{id:string;label:string;hint:string;confirm:string}|null
      loginLink: (url:string)=>string
      upload: (fn:typeof api, file: File, progress: (fraction:number)=>void) => Promise<string>
      download: (fn:typeof api, file: Artifact) => Promise<void>
    }
  }
}

export function ReportFile({file, allowedChannels}:{file:Artifact;allowedChannels?:readonly string[]}) {
  const [busy,setBusy] = useState(false)
  const directory=useStore($directory)
  const options=(directory?.workspace.work_capabilities?.deliveries || []).filter(opt=>!allowedChannels || allowedChannels.includes(opt.id))
  const [notice,setNotice]=useState('')
  const operation=useRef(new Map<string,string>())
  const propose = async (connector:string) => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const key=file.id+'/'+connector
      if (!operation.current.has(key)) operation.current.set(key,crypto.randomUUID())
      await api('security/proposals',{connector,report_id:file.id,operation_id:operation.current.get(key)!})
      setNotice('已加入「审批与活动」，等待确认。')
      refreshDirectory()
    } catch(e) { setError(e instanceof Error?e.message:'无法提交审批，请稍后再试。') }
    finally { setBusy(false) }
  }
  const [error,setError] = useState('')
  const save = async () => {
    setBusy(true)
    setError('')
    try { await window.paTransfer.download(api,file) }
    catch(e) { setError(e instanceof Error ? e.message : '文件下载失败，请重新下载。') }
    finally { setBusy(false) }
  }
  return <div className="pa-output">
    <Tip label={'下载 '+file.name}>
      <button type="button" disabled={busy} onClick={()=>void save()} aria-label={'下载 '+file.name}>
        <svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"
          strokeLinejoin="round" fill="none" aria-hidden="true"><path d="M12 3v12m-4-4 4 4 4-4M4 16v3q0 2 2 2h12q2 0 2-2v-3"/></svg>
        <span>{file.name}</span><small>{busy ? '校验中' : Math.ceil(file.size/1024)+' KB'}</small>
      </button>
    </Tip>
    {options.length>0 && !notice && <details className="pa-propose">
      <summary>准备送审</summary>
      {options.map(opt=><button key={opt.id} type="button" disabled={busy}
        onClick={()=>void propose(opt.id)}>{opt.label}</button>)}
    </details>}
    {notice && <small role="status">{notice}</small>}
    {error && <span role="alert">{error}</span>}
  </div>
}

export function SourceNote({source}:{source:Citation}) {
  return <small className="pa-source-note" title={'SHA-256 · '+source.sha256}>
    核对资料 · {source.label} <span>{source.url}</span>
  </small>
}

type Selection = {key:string;file:File;id?:string;sha256?:string;progress?:number;error?:string}
export function useWorkFile(key:string, enabled:boolean, sources:Reference[]=[], library=false, native=false) {
  const picker=useRef<AbortController|null>(null)
  useEffect(()=>()=>picker.current?.abort(),[key,enabled,library])
  async function reuse() {
    picker.current?.abort()
    const controller=new AbortController()
    picker.current=controller
    const asset=await window.paTransfer.choose(api,controller.signal)
    if(asset && !controller.signal.aborted)
      set({key,file:new File([],asset.name),id:asset.id,sha256:asset.sha256})
  }
  const [pin,select]=useState<{key:string;digest:string;page?:string}|null>(null)
  const activePin=enabled && pin?.key===key ? pin : null
  const source=activePin && sources.find(s=>s.digest===activePin.digest)
  const [choice,set] = useState<Selection|null>(null)
  const ref = useRef<HTMLInputElement>(null)
  const current = enabled && choice?.key===key ? choice : null
  useSearchTarget(enabled && library && !native ? 'files' : null, ({owner,target})=>{
    if (target.type !== 'files' || owner !== key) return
    if (current) {
      notifyError(new Error('请先移除输入框里已有的文件。'), '添加文件')
      return
    }
    const asset = target.file
    set({key,file:new File([],asset.name),id:asset.id,sha256:asset.sha256})
  })
  function setFor(file:File, update:Partial<Selection>) {
    set(old=>old && old.key===key && old.file===file ? {...old,...update}:old)
  }
  async function upload(file:File) {
    setFor(file,{progress:0,error:undefined})
    try {
      const id = await window.paTransfer.upload(api,file, progress=>setFor(file,{progress}))
      setFor(file,{id,progress:undefined})
    } catch (e) {
      setFor(file,{progress:undefined,error:e instanceof Error ? e.message : '上传失败，请重试。'})
    }
  }
  const remove = () => set(prev=>prev === current ? null : prev)
  const clear = () => { remove(); select(prev=>prev===activePin ? null : prev) }
  const page=activePin?.page?.trim() || ''
  const error = source && page && !window.paTransfer.validPage(source,page) ?
    '请使用已选站点目录内的公开页面，不带查询参数。' : current && !current.id ? '请先确认上传，或移除文件。' :
    activePin && !source ? '资料地址发生变化，请重新选择。' : ''
  const work:WorkChoice|undefined=current || source ? {
    ...(current?.id && {file_id:current.id}), ...(current?.sha256 && {file_sha256:current.sha256}),
    ...(source && {source_id:source.id,source_digest:source.digest}), ...(page && {source_url:page})
  } : undefined
  const controls = enabled ? <div className="pa-work-file" key={key}>
    <input ref={ref} type="file" hidden accept=".txt,.csv,.md" onChange={e=>{
      const file=e.currentTarget.files?.[0]
      e.currentTarget.value=''
      if (file) set({key,file})
    }} />
    {current ? <div className="pa-file-confirm">
      <span title={current.file.name}>{current.file.name}</span>
      {!current.id && current.progress===undefined && <button type="button" onClick={()=>void upload(current.file)}>同意并上传</button>}
      {current.progress!==undefined ? <small role="status">{current.progress}%</small> :
        <button type="button" onClick={remove} aria-label="移除文件"><X size={14} /></button>}
      {!current.id && <small className="pa-work-hint" role="status">{current.error ||
        '本次任务需要的内容将传给云端模型。支持 UTF-8 文本、Markdown 或 CSV，最大 1 MiB。'}</small>}
    </div> : <Tip label="添加文件 · TXT、Markdown、CSV">
      <button type="button" aria-label="添加任务文件" aria-description="支持 TXT、Markdown、CSV" onClick={()=>ref.current?.click()}>
        {native ? <><Paperclip size={16} strokeWidth={1.7} aria-hidden="true" />任务文件</> :
          <Plus size={19} strokeWidth={1.75} aria-hidden="true" />}
      </button>
    </Tip>}
    {!current && library && <Tip label="使用之前的文件或报告">
      <button type="button" onClick={()=>void reuse()} aria-haspopup="dialog" aria-description="使用之前的文件或报告">
        <FolderClosed size={16} strokeWidth={1.7} aria-hidden="true" />工作区
      </button>
    </Tip>}
    {(sources.length>0 || activePin) && <label className="pa-target-choice pa-source-picker">
      <Globe2 size={15} strokeWidth={1.7} aria-hidden="true" />
      <span aria-hidden="true">{source?.label || (activePin ? '重新选择资料' : '公开资料')}</span>
      <ChevronDown size={13} aria-hidden="true" />
      <select aria-label="本次核对的公开资料"
        title={source?.url || '仅访问指定公开资料，不附带你的文件或提问'}
        value={activePin?.digest||''}
        onChange={e=>select(e.target.value ? {key,digest:e.target.value} : null)}>
        <option value="">公开资料</option>
        {activePin && !source && <option value={activePin.digest} disabled>重新选择资料</option>}
        {sources.map(s=><option key={s.id} value={s.digest}>{s.label}</option>)}
      </select>
    </label>}
    {source?.prefix && <input aria-label="指定公开页面" className="pa-page-url" maxLength={320}
      placeholder={source.url} title={'仅限 '+new URL(source.url).origin+source.prefix+' 下的资料页，留空使用默认页'}
      value={activePin?.page||''} spellCheck={false}
      onKeyDown={e=>{e.stopPropagation();if(e.key==='Enter') e.preventDefault()}}
      onChange={e=>select({key,digest:source.digest,page:e.target.value})}/>}
  </div> : null
  return {work,error,controls,clear}
}

// Work submissions travel through the authorized product queue. Its submit
// path does not run the ordinary Hermes optimistic insert. Publish only the
// user bubble to the same native session cache, never a second prompt.
function reflectInput(stored:string,runtime:string,id:string,text:string,remove=false) {
  sessionTileDelegate()?.updateSession(runtime,state=>{
    if (state.storedSessionId!==stored) return state
    const exists=state.messages.some(m=>m.id===id)
    if (remove) return exists ? {...state,messages:state.messages.filter(m=>m.id!==id)} : state
    if (exists) return state
    return {...state,messages:[...state.messages,{id,role:'user',parts:[textPart(text)]}]}
  })
}

export function useNativeWorkFile(stored?:string|null,runtime?:string|null) {
  const directory = useStore($directory)
  const cid=directory && stored && Object.keys(directory.bindings).find(k=>directory.bindings[k]===stored)
  const key=directory?.workspace.main_id+'/'+(cid||'')
  const work=useWorkFile(key,!!(cid && directory?.workspace.work_tools),directory?.workspace.work_capabilities?.sources,directory?.workspace.work_capabilities?.library,true)
  const [message,notify]=useState({key:'',text:''})
  const last=useRef<{identity:string;rid:string;pending:boolean}|null>(null)
  const send=async(text:string) => {
    if (work.error) { notify({key,text:work.error}); return false }
    if (!cid || !work.work || !text.trim() || last.current?.pending) return false
    const identity=JSON.stringify([cid,work.work,text])
    const rid=last.current?.identity===identity ? last.current.rid : crypto.randomUUID()
    last.current={identity,rid,pending:true}
    notify({key,text:'提交中…'})
    const messageId='user-pa-'+rid
    try {
      if (stored && runtime) reflectInput(stored,runtime,messageId,text)
      await api('requests',{entry_id:cid, client_request_id:rid, text, work:work.work,
        timezone:Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'})
      if (last.current?.rid===rid) last.current=null
      work.clear()
      notify({key,text:''})
      refreshDirectory()
      return true
    } catch(e) {
      if (stored && runtime) reflectInput(stored,runtime,messageId,text,true)
      notify({key,text:e instanceof Error?e.message:'发送失败，请重试。'})
      return false
    } finally { if (last.current?.rid===rid) last.current.pending=false }
  }
  const controls=work.controls && <div className="pa-child-work">
    {work.controls}
    {message.key===key && message.text && <small role="status">{message.text}</small>}
  </div>
  return {controls,send:work.work || work.error ? send : null}
}
