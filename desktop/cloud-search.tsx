import { useStore } from '@nanostores/react'
import { Dialog } from 'radix-ui'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { ArrowLeft, ArrowUpRight, Bookmark, CheckSquare, ChevronRight, CornerDownLeft, FileText, History,
  MessageSquare, Newspaper, Search, SlidersHorizontal, X } from 'lucide-react'
import { navigateToWorkspacePage } from '@/app/routes'
import { api, readMainTimeline, type Conversation, type TimelineRow, type Workspace } from './cloud-api'
import type { Snapshot } from './cloud-assistant-model'
import { $directory, cancelPendingOpen, openCloudConversation } from './cloud-inbox'
import { libraryBatch, mergeFiles } from './cloud-library'
import { restrictedCloudRelay } from './cloud-relay'
import { childRecords } from './cloud-results'
import { cachedMainRows } from './cloud-workspace'
import { $cloudSecurity } from './cloud-security'
import { $workspaceSearch, clearSearchTarget, focusSearchTarget } from './cloud-search-state'
import { findMessage, scopes, searchHits, type Hit, type Scope, type LibraryFile } from './cloud-search-model'
import './cloud-search.css'

const icons = {chats:MessageSquare,items:CheckSquare,memories:Bookmark,briefs:Newspaper,files:FileText,pages:SlidersHorizontal}
const noRows: Conversation[] = []
const noMain: TimelineRow[] = []
const noFiles: LibraryFile[] = []
const scopeList = Object.keys(scopes) as Scope[]
const limit = 40

type Part<T> = { data: T; busy?: boolean; error?: boolean; next?: number }
type Chats = Part<Conversation[]> & { query: string }
function useSources(workspace: Workspace, scope: Scope, query: string) {
  const [revision,retry] = useState(0)
  const [chats,setChats] = useState<Chats>({query:'',data:noRows})
  const [records,setRecords] = useState<Part<TimelineRow[]>>(()=>({data:cachedMainRows(workspace) ?? noMain}))
  const [assistant,setAssistant] = useState<Part<Snapshot|undefined>>({data:undefined})
  const [files,setFiles] = useState<Part<LibraryFile[]>>({data:noFiles})
  const [chatPage,setChatPage] = useState({q:'', offset:0})
  const [fileOffset,setFileOffset] = useState(0)
  const [readFiles,enableFiles] = useState(false)
  const [readAssistant,enableAssistant] = useState(false)
  const useChats = scope === 'all' || scope === 'chats'
  const ask = useChats ? query : ''
  const offset = chatPage.q === ask ? chatPage.offset : 0
  const hasLibrary = !!workspace.work_capabilities?.library && !!workspace.work_tools
  const mainId = workspace.main_id
  const readHistory = !!ask
  const wantAssistant = scope === 'all' ? !!query : ['memories','items','briefs'].includes(scope)
  const wantFiles = hasLibrary && (scope === 'files' || scope === 'all' && !!query)

  // Never request the contents of the workspace just for opening the picker.
  useEffect(()=>{
    if (wantAssistant) enableAssistant(true)
    if (wantFiles) enableFiles(true)
  },[wantAssistant,wantFiles])

  useEffect(()=>{
    if (!ask) return
    const c = new AbortController()
    setChats(prev=>({query:ask,data:offset && prev.query===ask ? prev.data : noRows,busy:true}))
    const timer = setTimeout(()=>{
      const params = new URLSearchParams({q:ask,offset:String(offset),limit:String(limit)})
      void api<{conversations:Conversation[];total:number}>('conversations/search?'+params,undefined,c.signal)
        .then(page=>{
          if(c.signal.aborted) return
          const end=offset+page.conversations.length
          setChats(prev=>({query:ask,data:offset ? prev.data.concat(page.conversations) : page.conversations,
            next:page.total>end && end>offset ? end : undefined}))
        }).catch(()=>{if(!c.signal.aborted)setChats(prev=>({...prev,busy:false,error:true}))})
    },offset ? 0 : 180)
    return ()=>{clearTimeout(timer);c.abort()}
  },[ask,offset,revision])

  useEffect(()=>{
    if(!readHistory || records.data!==noMain && !records.error) return
    const c=new AbortController()
    const timer=setTimeout(()=>{
      setRecords({data:noMain,busy:true})
      void readMainTimeline(mainId,c.signal).then(data=>{if(!c.signal.aborted)setRecords({data})})
        .catch(()=>{if(!c.signal.aborted)setRecords({data:noMain,error:true})})
    },160)
    return ()=>{c.abort();clearTimeout(timer)}
  },[mainId,readHistory,revision])

  useEffect(()=>{
    if(!readAssistant)return
    const c=new AbortController()
    setAssistant({busy:true,data:undefined})
    const timer=setTimeout(()=>{
      void api<Snapshot>('assistant',undefined,c.signal).then(data=>{
        if(!c.signal.aborted)setAssistant({data})
      }).catch(()=>{if(!c.signal.aborted)setAssistant({data:undefined,error:true})})
    },60)
    return ()=>{clearTimeout(timer);c.abort()}
  },[readAssistant,revision])

  useEffect(()=>{
    if(!readFiles || !hasLibrary)return
    const c=new AbortController()
    setFiles(prev=>({data:fileOffset?prev.data:noFiles,busy:true}))
    // Bounded batches. Only request metadata, never download or pin during search.
    const timer=setTimeout(()=>{
      void (async()=>{
        const {files: batch, next} = await libraryBatch(fileOffset,c.signal)
        if (!c.signal.aborted) setFiles(prev=>({data:mergeFiles(fileOffset ? prev.data : noFiles,batch),next}))
      })().catch(()=>{if(!c.signal.aborted)setFiles(prev=>({...prev,busy:false,error:true}))})
    },70)
    return ()=>{clearTimeout(timer);c.abort()}
  },[readFiles,hasLibrary,fileOffset,revision])

  const parts = [
    ...(ask && chats.query === ask ? [{label:'会话',...chats}] : []),
    ...(readHistory ? [{label:'主会话',...records}] : []),
    ...(wantAssistant ? [{label:'助理记录',...assistant}] : []),
    ...(wantFiles ? [{label:'文件',...files}] : [])
  ]
  const errors = parts.filter(p=>p.error).map(p=>p.label)
  const busy = Boolean(ask && chats.query!==ask || wantAssistant && !readAssistant || wantFiles && !readFiles ||
    parts.some(p=>p.busy))
  return {
    remote: ask && chats.query===ask ? chats.data : noRows,main:records.data,
    files:hasLibrary ? files.data : noFiles,assistant:assistant.data,errors,busy,hasLibrary,
    retry:()=>retry(n=>n+1),
    moreChats:ask && chats.query===ask && chats.next!=null ? ()=>setChatPage({q:ask,offset:chats.next!}) : undefined,
    moreFiles:wantFiles && files.next!=null ? ()=>setFileOffset(files.next!) : undefined,
    resetPages:()=>setChatPage({q:'',offset:0})
  }
}

function Mark({text,q}:{text:string;q:string}) {
  const i=q ? text.toLowerCase().indexOf(q.toLowerCase()) : -1
  return i<0 ? <>{text}</> : <>{text.slice(0,i)}<mark>{text.slice(i,i+q.length)}</mark>{text.slice(i+q.length)}</>
}

export function WorkspaceSearchHost(){
  const open=useStore($workspaceSearch)
  const directory=useStore($directory)
  const owner=directory?.workspace.main_id
  const previous=useRef(owner)
  useEffect(()=>{
    if(previous.current && previous.current!==owner){
      $workspaceSearch.set(false)
      clearSearchTarget()
    }
    previous.current=owner
  },[owner])
  if(!restrictedCloudRelay() || !open)return null
  return <Dialog.Root open onOpenChange={v=>$workspaceSearch.set(v)}>
    <Dialog.Portal>
      <Dialog.Overlay className="xt-find-overlay" />
      <Dialog.Content className="xt-find" aria-describedby={undefined}>
        <Dialog.Title className="sr-only">全局搜索</Dialog.Title>
        {directory ? <SearchPanel key={owner} workspace={directory.workspace}/> :
          <div className="xt-find-top"><span role="status">正在连接工作区…</span><Dialog.Close aria-label="关闭搜索"><X size={17}/></Dialog.Close></div>}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

function SearchPanel({workspace}:{workspace:Workspace}){
  const navigate=useNavigate()
  const security=useStore($cloudSecurity).enabled
  const [value,setValue]=useState('')
  const [scope,setScope]=useState<Scope>('all')
  const [composing,compose]=useState(false)
  const [selected,setSelected]=useState('')
  const [file,setFile]=useState<LibraryFile>()
  const [problem,setProblem]=useState('')
  const [pending,setPending]=useState('')
  const [size,setSize]=useState(32)
  const [saving,setSaving]=useState(false)
  const input=useRef<HTMLInputElement>(null)
  const list=useRef<HTMLDivElement>(null)
  const action=useRef<AbortController|null>(null)
  const id=useId()
  const q=value.trim()
  const {remote,main,files,assistant,errors,busy,hasLibrary,retry,moreChats,moreFiles,resetPages}=
    useSources(workspace,scope,composing ? '' : q)
  const hits=useMemo(()=>searchHits({workspace,remote,main,files,assistant,security},q,scope),
    [workspace,remote,main,files,assistant,security,q,scope])
  const visible=hits.slice(0,size)
  const index=Math.max(0,visible.findIndex(h=>h.key===selected))
  const recent=!q && (scope==='all'||scope==='chats')
  const isCurrent=()=> $directory.get()?.workspace.main_id === workspace.main_id && $workspaceSearch.get()
  useEffect(()=>()=>{action.current?.abort()},[])
  useEffect(()=>{
    if (!file) input.current?.focus()
  },[file])
  function reset(){
    action.current?.abort()
    setProblem('')
    setPending('')
    setSize(32)
    setSelected('')
    if(list.current)list.current.scrollTop=0
    resetPages()
  }
  function filter(next:Scope) {
    setScope(next)
    reset()
    input.current?.focus()
  }
  function change(text:string) {
    setValue(text)
    reset()
  }
  function close(){
    $workspaceSearch.set(false)
    cancelPendingOpen()
    clearSearchTarget()
  }
  function useFile(){
    if(!file || !isCurrent())return
    close()
    focusSearchTarget(workspace.main_id,{type:'files',file})
    navigateToWorkspacePage(navigate,'/personal-agent')
  }
  async function download(){
    if(!file || saving)return
    setSaving(true)
    setProblem('')
    try{await window.paTransfer.download(api,file)}
    catch{setProblem('文件暂时无法下载，请稍后重试。')}
    finally{setSaving(false)}
  }
  async function choose(hit:Hit) {
    if(!isCurrent() || pending)return
    setProblem('')
    const target=hit.target
    if(target.type==='files'){setFile(target.file);return}
    if(target.type==='chat'){
      const c=new AbortController()
      action.current?.abort()
      action.current=c
      setPending(hit.key)
      try{
        // Only resolve the selected transcript, never every search result.
        let record:string|undefined
        if(target.bodyMatch){
          const timeline=await readMainTimeline(target.row.id,c.signal)
          record=findMessage(childRecords(timeline,target.row.id),q)?.id
        }
        if(c.signal.aborted || !isCurrent())return
        clearSearchTarget()
        await openCloudConversation(navigate,target.row.id,record,target.row)
        if(!c.signal.aborted && isCurrent())$workspaceSearch.set(false)
      }catch{
        if(!c.signal.aborted)setProblem('无法打开这条会话，请检查连接后重试。')
      }finally{if(!c.signal.aborted)setPending('')}
      return
    }
    close()
    if(target.type==='pages'){
      navigateToWorkspacePage(navigate,target.path)
      return
    }
    focusSearchTarget(workspace.main_id,target)
    navigateToWorkspacePage(navigate,{
      main:'/personal-agent',items:'/personal-agent-items',memories:'/personal-agent-memory',briefs:'/personal-agent-briefs'
    }[target.type])
  }
  function step(direction:1|-1){
    if(!visible.length)return
    const next=(index+direction+visible.length)%visible.length
    setSelected(visible[next].key)
    document.getElementById(id+'-'+next)?.scrollIntoView?.({block:'nearest'})
  }
  const heading=recent ? '最近会话' : q ? '搜索结果' : scopes[scope]
  return <>
    <div className="xt-find-top">
      {file ? <><button type="button" aria-label="返回搜索结果" onClick={()=>{setProblem('');setFile(undefined)}}><ArrowLeft size={18}/></button><span>工作区文件</span></> :
      <>
        <Search size={20} strokeWidth={1.7} aria-hidden="true"/>
        <input ref={input} role="combobox" aria-controls={id} aria-expanded="true" aria-autocomplete="list"
          aria-activedescendant={visible.length?id+'-'+index:undefined} aria-label="全局搜索" maxLength={500}
          placeholder="搜索会话、事项、记忆、简报和文件" autoComplete="off" spellCheck={false} value={value}
          onChange={e=>change(e.target.value)}
          onCompositionStart={()=>compose(true)} onCompositionEnd={()=>compose(false)}
          onKeyDown={e=>{
            if(composing||e.nativeEvent.isComposing||e.keyCode===229)return
            if(e.key==='ArrowDown'||e.key==='ArrowUp'){
              e.preventDefault()
              step(e.key==='ArrowDown'?1:-1)
            }else if(e.key==='Enter'){
              e.preventDefault()
              if(!e.repeat&&visible[index])void choose(visible[index])
            }
          }} />
        {q && <button type="button" className="xt-find-clear" aria-label="清空关键词" onClick={()=>{change('');input.current?.focus()}}><X size={13}/></button>}
      </>}
      <Dialog.Close className="xt-find-esc" aria-label="关闭搜索" title="关闭搜索 (Esc)">Esc</Dialog.Close>
    </div>
    {file ? <div className="xt-find-file">
      <FileText size={32} strokeWidth={1.4}/><strong>{file.name}</strong>
      <span>{file.kind==='report' ? '报告' : '上传文件'} · {Math.ceil(file.size/1024)} KB</span>
      <div>{file.kind==='report' && <button type="button" onClick={()=>void download()} disabled={saving}>{saving?'校验中…':'下载报告'}</button>}
      <button type="button" onClick={useFile}>添加到主会话</button></div>
    </div> : <>
      <div className="xt-find-scopes" role="group" aria-label="搜索范围">
        {scopeList.filter(s=>s!=='files'||hasLibrary).map(s=><button key={s} type="button" aria-pressed={s===scope}
          onClick={()=>filter(s)}>{scopes[s]}</button>)}
      </div>
      <div className="xt-find-list" ref={list}>
        <div className="xt-find-caption" aria-live="polite">{pending ? '正在打开…' : busy ? '正在搜索…' : heading}</div>
        <div role="listbox" aria-label={heading} id={id}>
          {visible.map((hit,i)=>{
            const Icon=recent?History:icons[hit.category]
            return <div key={hit.key} role="option" aria-selected={i===index} id={id+'-'+i}
              className="xt-find-row" data-xt-category={hit.category}
              onMouseMove={()=>{if(i!==index)setSelected(hit.key)}}
              onMouseDown={e=>e.preventDefault()} onClick={()=>void choose(hit)}>
              <Icon size={17} aria-hidden="true" strokeWidth={1.7}/>
              <div><strong><Mark text={hit.name} q={q}/></strong>
                {!!hit.detail&&<span><Mark text={hit.detail} q={q}/></span>}</div>
              {hit.time && <small className="xt-find-time">{hit.time}</small>}
              {!recent && scope==='all' && <small>{scopes[hit.category]}</small>}
              {hit.category==='pages' ? <ArrowUpRight size={14}/> :
                hit.category==='files' ? <ChevronRight size={14}/> : <CornerDownLeft className="xt-find-return" size={14}/>}
            </div>
          })}
        </div>
        {!visible.length&&!busy&&!composing&&<div className="xt-find-none">
          {q?'没有匹配的结果':recent?'还没有最近会话':'暂无相关内容'}</div>}
        {errors.length>0&&<div className="xt-find-retry" role="status">{errors.join('、')}暂时无法读取
          <button onClick={retry}>重试</button></div>}
        <div className="xt-find-more">
          {hits.length>size ? <button onClick={()=>setSize(n=>n+32)}>查看更多结果</button> :
          !busy && <>{moreChats&&<button onClick={moreChats}>继续查找会话</button>}
           {moreFiles&&<button onClick={moreFiles}>继续查找文件</button>}</>}
        </div>
      </div>
    </>}
    {problem&&<p className="xt-find-problem" role="alert">{problem}</p>}
  </>
}
