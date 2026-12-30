import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUp, ChevronRight, Download, FilePlus2, FileText, Folder, FolderPlus, Play, RefreshCw, Save, Terminal, Upload, Wrench } from 'lucide-react'
import { Tip } from '@/components/ui/tooltip'
import './cloud-workbench.css'

type Entry = { name: string; path: string; isDirectory: boolean }
type Document = { path: string; text: string; stamp: string; truncated?: boolean; redacted?: boolean; binary?: boolean; byteSize?: number; mimeType?:string }
type Server = { name: string; enabled: boolean }
type Tool = { name: string; description: string; enabled?: boolean; inputSchema?: { required?: string[] } }
type Job = { command: string; output: string; exit: number }
type Tab = 'files' | 'shell' | 'mcp'

function api<T>(path: string, body?: Record<string, unknown>) {
  return window.hermesDesktop.api<T>({ path, ...(body ? { method: 'POST', body } : {}) })
}

const reason = (e: unknown) => e instanceof Error ?
  e.message.replace(/^Error invoking remote method 'hermes:api': (?:Error: )?/, '') : '请检查云端工作区连接。'
const parentOf = (path: string) => path.slice(0, path.lastIndexOf('/')) || '/workspace'

export default function CloudWorkbench() {
  const [tab, setTab] = useState<Tab>('files')
  const [directory, setDirectory] = useState('/workspace')
  const [rows, setRows] = useState<Entry[]>([])
  const [doc, setDoc] = useState<Document | null>(null)
  const [preview,setPreview]=useState('')
  const [notice,setNotice]=useState('')
  const [draft, setDraft] = useState('')
  const [create, setCreate] = useState<'file' | 'folder' | null>(null)
  const [name, setName] = useState('')
  const [command, setCommand] = useState('')
  const [jobs, setJobs] = useState<Job[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const running = useRef(false)
  const modified = doc && !doc.binary && !doc.truncated && draft !== doc.text
  const work = useCallback(async (task: () => Promise<void>) => {
    if (running.current) return
    running.current = true
    setError('')
    setNotice('')
    setBusy(true)
    try { await task() } catch (e) { setError(reason(e)) }
    finally { running.current = false; setBusy(false) }
  }, [])
  const browse = useCallback(async (path: string) => {
    const { entries } = await api<{ entries: Entry[] }>('/api/fs/list?path=' + encodeURIComponent(path))
    setRows(entries)
    setDirectory(path)
    setCreate(null)
  }, [])
  useEffect(() => { void work(() => browse('/workspace')) }, [browse, work])
  const open = async (path: string) => {
    if (modified && !window.confirm('放弃还没保存的修改？')) return
    const item = await api<Document>('/api/fs/read-text?path=' + encodeURIComponent(path))
    setDoc(item)
    setPreview('')
    if (item.binary && item.mimeType?.startsWith('image/') && (item.byteSize??0)<=670000) {
      const media=await api<{dataUrl:string}>('/api/fs/read-data-url?path='+encodeURIComponent(path)).catch(()=>null)
      if(media && /^data:image\/(png|jpeg|webp|gif);base64,/.test(media.dataUrl)) setPreview(media.dataUrl)
    }
    setDraft(item.text)
  }
  const transfer=(action:'upload'|'download',path:string)=>work(async()=>{
    const result=await api<{saved:boolean;path?:string}>('/api/desktop/'+action,{path})
    if(!result.saved)return
    if(action==='upload')await browse(path)
    setNotice(action==='upload'?'已上传到云端工作区。':'已保存到这台电脑。')
  })
  const save = () => work(async () => {
    if (!doc || !modified) return
    await api('/api/fs/write-text', { path: doc.path, content: draft, stamp: doc.stamp })
    const item = await api<Document>('/api/fs/read-text?path=' + encodeURIComponent(doc.path))
    setDoc(item)
    setDraft(item.text)
  })
  const submit = () => work(async () => {
    if (!command.trim()) return
    const result = await api<Job>('/api/terminal/run', { path: directory, command })
    setJobs(prev => [...prev.slice(-19), { ...result, command }])
    setCommand('')
    await browse(directory)
  })
  const createItem = () => work(async () => {
    if (!name.trim() || /[/\\\x00-\x1f]/.test(name) || ['.', '..'].includes(name.trim())) throw new Error('请填写有效的名称。')
    const path = directory + '/' + name.trim()
    const file = create === 'file'
    if (file) await api('/api/fs/write-text', { path, content: '', create: true })
    else await api('/api/files/mkdir', { path })
    await browse(directory)
    setName('')
    if (file) await open(path)
  })
  return <section className="xt-work" aria-label="云端工作区">
    <header className="xt-work-head">
      <h2>云端工作区</h2>
      <div role="group" aria-label="工作区工具">
        {([['files', '文件'], ['shell', '终端'], ['mcp', 'MCP']] as const).map(([id, title]) =>
          <button key={id} type="button" disabled={busy} aria-pressed={tab === id}
            onClick={() => {setError('');setTab(id)}}>{title}</button>)}
      </div>
    </header>
    {error && <div role="alert" className="xt-work-error">{error}</div>}
    {tab === 'mcp' ? <McpPane busy={busy} work={work} /> :
      <div className="xt-work-panel">
        <div className="xt-work-browser">
          <div className="xt-work-path">
            <button aria-label="上一级" type="button" disabled={busy || directory === '/workspace'}
              onClick={() => void work(() => browse(parentOf(directory)))}><ArrowUp /></button>
            <span title={directory} dir="rtl">{directory.replace(/^\/workspace/, '~')}</span>
            <Tip label="上传文件，最大 8 MiB">
              <button aria-label="上传文件" aria-description="最大 8 MiB" type="button" disabled={busy}
                onClick={()=>void transfer('upload',directory)}><Upload /></button>
            </Tip>
            <button aria-label="刷新" type="button" disabled={busy}
              onClick={() => void work(() => browse(directory))}><RefreshCw /></button>
          </div>
          <div className="xt-work-actions">
            <button type="button" disabled={busy} onClick={() => {setName('');setCreate('file')}}><FilePlus2 />新建文件</button>
            <button type="button" disabled={busy} onClick={() => {setName('');setCreate('folder')}}><FolderPlus />文件夹</button>
          </div>
          {create && <form onSubmit={e => {e.preventDefault();void createItem()}}>
            <input aria-label="名称" value={name} placeholder={create === 'file' ? '文件名，按回车确认' : '文件夹名称'}
              onChange={e => setName(e.target.value)} disabled={busy} onKeyDown={e => {if(e.key==='Escape')setCreate(null)}} />
            <button type="submit" aria-label="创建" disabled={busy || !name.trim()}><ChevronRight /></button>
          </form>}
          <div className="xt-work-tree">
            {rows.map(row => <Tip key={row.path} label={row.name}>
              <button type="button" disabled={busy} aria-description={row.isDirectory ? '文件夹' : '文件'}
                aria-pressed={row.path === doc?.path} onClick={() => void work(async () => {
                  if(row.isDirectory) await browse(row.path)
                  else {setTab('files');await open(row.path)}
                })}>{row.isDirectory ? <Folder /> : <FileText />}<span>{row.name}</span></button>
            </Tip>)}
            {!busy && !rows.length && <p>目录为空</p>}
          </div>
        </div>
        {tab === 'files' ? <div className="xt-work-editor">
          {!doc ? <div className="xt-work-empty"><FileText /><h3>选择或新建一个文件</h3>
            <p>文件保存在云电脑，可在这里编辑，也能用终端处理。</p></div> :
            <>
              <div className="xt-work-path"><span>{doc.path}{modified ? ' · 未保存' : ''}</span>
                <Tip label="下载到本机">
                  <button aria-label="下载到本机" type="button" disabled={busy || !!modified}
                    onClick={()=>void transfer('download',doc.path)}><Download /></button>
                </Tip>
                <button type="button" disabled={busy || !modified} onClick={() => void save()}><Save />保存</button></div>
              {preview ? <img className="xt-file-image" src={preview} alt={doc.path} /> :
                doc.binary ? <div className="xt-work-empty"><FileText /><p>此文件无法在文本编辑器打开，可下载到本机。</p></div> : <>
                {doc.truncated && <p>{doc.redacted ? '已隐藏疑似凭据。为保留原文，此处只读。' : '仅预览部分内容，无法覆盖保存。'}</p>}
                <textarea aria-label="文件正文" spellCheck={false} readOnly={busy || doc.truncated}
                  value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={e => {
                    if(e.key.toLowerCase()==='s' && (e.ctrlKey||e.metaKey)){e.preventDefault();void save()}
                  }} />
              </>}
            </>}
        </div> : <div className="xt-work-editor xt-work-terminal">
          <div className="xt-work-path"><Terminal /><span>{directory}</span></div>
          <div className="xt-work-output" role="log">
            {!jobs.length && <p>每条命令单独运行。仅能读写此工作区，网络已隔离。</p>}
            {jobs.map((job, index) => <article key={index}>
              <b>$ {job.command}</b><pre>{job.output}</pre><small>退出码 {job.exit}</small>
            </article>)}
          </div>
          <form onSubmit={e => {e.preventDefault();void submit()}}>
            <span>$</span><input aria-label="云端命令" spellCheck={false} value={command}
              placeholder="输入命令，回车后确认执行" maxLength={1000} disabled={busy}
              onChange={e => setCommand(e.target.value)} />
            <button type="submit" disabled={!command.trim() || busy}><Play />执行</button>
          </form>
        </div>}
      </div>}
    {(busy||notice) && <div className="xt-work-note" role="status">{busy?'正在处理…':notice}</div>}
  </section>
}

function McpPane({busy,work}:{busy:boolean;work:(fn:()=>Promise<void>)=>Promise<void>}) {
  const [servers,setServers]=useState<Server[]>([])
  const [selected,setSelected]=useState('')
  const [tools,setTools]=useState<Tool[]>([])
  const [name,setName]=useState('')
  const [args,setArgs]=useState('{}')
  const [result,setResult]=useState('')
  const load=useCallback(async()=>{
    const data=await api<{servers:Server[]}>('/api/mcp/servers')
    setServers(data.servers)
    setSelected('')
    setName('')
    setTools([])
    setResult('')
  },[])
  useEffect(()=>{void work(load)},[work,load])
  const choose=(tool:Tool)=>{
    setName(tool.name)
    setArgs(JSON.stringify(Object.fromEntries((tool.inputSchema?.required??[]).map(p=>[p,''])),null,2))
    setResult('')
  }
  const probe=(server:string)=>work(async()=>{
    const data=await api<{ok:boolean;tools:Tool[];error?:string}>('/api/mcp/servers/'+encodeURIComponent(server)+'/test',{})
    if(!data.ok)throw new Error(data.error || '连接失败。')
    setSelected(server)
    const available=data.tools.filter(t=>t.enabled!==false)
    setTools(available)
    setName('')
    setResult('')
    if(available.length)choose(available[0])
  })
  const invoke=()=>work(async()=>{
    let params
    try{params=JSON.parse(args)}catch{throw new Error('请使用 JSON 对象填写工具参数。')}
    if(!params || Array.isArray(params) || typeof params!=='object')throw new Error('请填写 JSON 对象。')
    const value=await api<{ok:boolean;content:{text:string}[]}>('/api/mcp/servers/'+encodeURIComponent(selected)+'/call',
      {name,arguments:params})
    setResult(value.content.map(item=>item.text).join('\n') || (value.ok?'已执行。':'工具未返回结果。'))
  })
  return <div className="xt-work-panel">
    <div className="xt-work-browser">
      <div className="xt-work-path"><span>已配置的服务</span>
        <button type="button" disabled={busy} onClick={()=>void work(load)} aria-label="刷新服务"><RefreshCw /></button></div>
      <div className="xt-work-tree">
        {servers.map(item=><button key={item.name} type="button" aria-pressed={selected===item.name}
          disabled={busy||!item.enabled} onClick={()=>void probe(item.name)}><Wrench /><span>{item.name}</span></button>)}
        {!servers.some(s=>s.name==='xiaotuan-workspace') &&
          <button type="button" disabled={busy} onClick={()=>void work(async()=>{
            await api('/api/mcp/catalog/install',{name:'xiaotuan-workspace',enable:true,env:{}})
            await load()
          })}><FilePlus2 />添加文档工具</button>}
      </div>
    </div>
    <div className="xt-work-editor">
      {!selected ? <div className="xt-work-empty"><Wrench /><h3>选择服务，测试连接</h3>
        <p>添加文档工具后可以统计工作区文件的字数。其他服务在「技能与工具」中管理。</p></div> :
        <div className="xt-mcp-detail"><h3>{selected}</h3>
          {tools.length ? <><select aria-label="选择 MCP 工具" disabled={busy} value={name}
            onChange={e=>{const tool=tools.find(item=>item.name===e.target.value);if(tool)choose(tool)}}>
            {tools.map(item=><option key={item.name} value={item.name}>{item.name}</option>)}</select>
            <p>{tools.find(item=>item.name===name)?.description}</p>
            <textarea aria-label="工具参数" disabled={busy} value={args} onChange={e=>setArgs(e.target.value)} />
            <button type="button" disabled={busy||!name} onClick={()=>void invoke()}><Play />调用工具</button>
            <pre aria-live="polite">{result}</pre>
          </> : <p>当前没有可调用的工具，请在「技能与工具」检查工具开关。</p>}
        </div>}
    </div>
  </div>
}
