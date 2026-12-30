import { useStore } from '@nanostores/react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import { ArrowUpRight, Bell, CalendarClock, ChartNoAxesColumn, ChevronRight, ClipboardCheck,
  FileText, Globe2, Inbox, ListChecks, Mail, Plus, RefreshCw, ShieldCheck, Table2,
  type LucideIcon } from 'lucide-react'
import { navigateToWorkspacePage } from '@/app/routes'
import { Loader } from '@/components/ui/loader'
import { Tip } from '@/components/ui/tooltip'
import { api, CloudError, type Workspace } from './cloud-api'
import { useAssistant } from './cloud-assistant'
import { stampCN } from './cloud-desk'
import { ReportFile } from './cloud-files'
import { $directory, cancelPendingOpen, refreshDirectory } from './cloud-inbox'
import { libraryBatch, mergeFiles } from './cloud-library'
import { BriefSchedules } from './cloud-reminders'
import type { LibraryFile } from './cloud-search-model'
import { clearSearchTarget, focusSearchTarget } from './cloud-search-state'
import type { Capability } from './cloud-security'
import { channelRows, reminderDraft, toolCards, upcoming } from './cloud-tool-model'
import './cloud-tools.css'

const titles = { capabilities: '技能与工具', messaging: '消息平台', artifacts: '产物', cron: '定时任务' }
export type ToolName = keyof typeof titles
type Go = (path: string, target?: Parameters<typeof focusSearchTarget>[1]) => void
type ToolsProps = { workspace: Workspace; status: Capability; go: Go }
const icons = { meeting: ListChecks, audit: Table2, weekly: CalendarClock, report: FileText,
  compute: ChartNoAxesColumn, source: Globe2 }

function Group({ title, children }: { title: string; children: ReactNode }) {
  return <section className="xt-tool-group" aria-label={title}><h2>{title}</h2>{children}</section>
}

function Row({ icon: Icon, title, note, detail, action, onClick }: {
  icon: LucideIcon; title: string; note: string; detail?: string; action?: string; onClick?: () => void
}) {
  const body = <>
    <span className="xt-tool-icon"><Icon aria-hidden="true" size={19} strokeWidth={1.7} /></span>
    <span className="xt-tool-copy"><strong>{title}</strong><span>{note}</span></span>
    {detail && <span className="xt-tool-detail">{detail}</span>}
    {onClick && <ChevronRight aria-hidden="true" size={16} strokeWidth={1.7} />}
  </>
  return onClick ? <Tip label={action}>
    <button className="xt-tool-row" type="button" aria-description={action} onClick={onClick}>{body}</button>
  </Tip> : <div className="xt-tool-row">{body}</div>
}

function Problem({ children, retry }: { children: ReactNode; retry: () => void }) {
  return <div role="alert" className="pa-issue xt-tool-problem">
    <span>{children}</span><button type="button" className="xt-tool-text" onClick={retry}>重试</button>
  </div>
}

function Pending() {
  return <div className="pa-loading" role="status"><Loader label="正在读取" /></div>
}

function explain(e: unknown) {
  if (e instanceof CloudError) {
    if (e.status === 401) return '登录已过期，请重新登录小团。'
    if (e.status === 403) return '当前设备暂时无法访问，请检查「审批与活动」中的授权和暂停状态。'
    if (e.status === 404) return '当前工作区尚未开放这项功能。'
    if (e.status === 429) return '操作太频繁，请稍后重试。'
  }
  return '暂时无法读取云端数据，请检查连接后重试。'
}

function Capabilities({ workspace, go }: ToolsProps) {
  const cards = toolCards(workspace)
  if (!cards.length) return <p className="xt-tool-caption">当前工作区还未开放文件和资料工具。</p>
  const row = (card: typeof cards[number]) => <Row key={card.id} title={card.title} icon={icons[card.id]}
    note={card.note} detail={card.format} action="在主会话里使用"
    onClick={() => go('/personal-agent', {type:'prompt', text:card.text, hint:card.hint})} />
  const skills = cards.filter(c => c.id === 'meeting' || c.id === 'audit')
  return <>
    <p className="xt-tool-caption">选择一项，在主会话中添加资料，确认后再发送。</p>
    {skills.length > 0 && <Group title="技能">{skills.map(row)}</Group>}
    <Group title="工具">{cards.filter(c => !skills.includes(c)).map(row)}</Group>
  </>
}

function Messaging({ workspace, status, go }: ToolsProps) {
  const channels = channelRows(workspace, status)
  return <>
    <Group title="小团">
      <Row title="站内提醒" icon={Bell} note="提醒和简报都留在小团里。" detail="提醒设置"
        onClick={() => go('/personal-agent-reminders')} />
    </Group>
    <Group title="报告送审">
      {channels.map(c => <Row key={c.id} title={c.name} icon={c.id === 'form_trial' ? ClipboardCheck : Mail}
        note={c.note} detail={c.state} action="去产物中选择报告"
        onClick={c.ready && workspace.work_capabilities?.library ? () => go('/artifacts') : undefined} />)}
      {!channels.length && <p className="xt-tool-caption">目前没有可用的报告通道。</p>}
      {status.enabled && <Row title="审批与活动" icon={ShieldCheck} note="核对收件方、内容和附件，查看处理结果。"
        onClick={() => go('/personal-agent-security')} />}
    </Group>
    {!channels.some(c => c.id === 'outlook_self' && c.ready) &&
      <p className="xt-tool-footnote">当前未接入外部聊天平台，真实邮件发送未开放。</p>}
  </>
}

function Reports({ workspace, status, go }: ToolsProps) {
  const channels = channelRows(workspace, status).filter(c => c.ready).map(c => c.id)
  const [files, setFiles] = useState<LibraryFile[]>([])
  const [next, setNext] = useState<number>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const active = useRef<AbortController | null>(null)
  const enabled = workspace.work_tools && workspace.work_capabilities?.library
  const load = useCallback(async (offset: number) => {
    active.current?.abort()
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    try {
      const batch = await libraryBatch(offset, controller.signal, true)
      if (controller.signal.aborted) return
      setFiles(old => mergeFiles(offset ? old : [], batch.files))
      setNext(batch.next)
    } catch (e) {
      if (controller.signal.aborted) return
      if (e instanceof CloudError && [401, 403].includes(e.status)) {
        setFiles([])
        setNext(undefined)
      }
      setError(explain(e))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }, [])
  useEffect(() => {
    if (enabled) void load(0)
    return () => active.current?.abort()
  }, [enabled, load])
  if (!enabled) return <p className="xt-tool-caption">当前工作区尚未开放报告目录。</p>
  return <>
    {files.length > 0 && <Group title="云端报告">
      {files.map(file => <article className="xt-report" key={file.id}>
        <ReportFile file={file} allowedChannels={channels} />
        <div className="xt-report-meta">
          <time dateTime={new Date(file.created * 1000).toISOString()}>{stampCN(file.created, true)}</time>
          <button type="button" className="xt-tool-text" onClick={() => go('/personal-agent', {type:'files', file})}>
            添加到主会话<ArrowUpRight aria-hidden="true" size={14} /></button>
        </div>
      </article>)}
    </Group>}
    {error ? <Problem retry={() => void load(next ?? 0)}>{error}</Problem> : busy ? <Pending /> :
      next != null ? <button type="button" className="xt-tool-action" onClick={() => void load(next)}>
        {files.length ? '更多报告' : '继续查找较早的报告'}</button> :
      !files.length && <div className="xt-tool-empty">
        <Inbox size={30} aria-hidden="true" strokeWidth={1.45} /><h2>还没有生成报告</h2>
        <p>小团根据文件或公开资料生成的报告会保存在这里。</p>
        <button type="button" className="xt-tool-action" onClick={() => go('/capabilities')}>选择工具</button>
      </div>}
    {files.length > 0 && <p className="xt-tool-footnote">点击文件名下载。{channels.length > 0 && '送审后仍需你在「审批与活动」中确认。'}</p>}
  </>
}

// Read the product's authorization state. No raw Hermes configuration, credential
// or cross-session REST requests are needed, including when the page is restored.
function ToolContent({ name, workspace, go }: Omit<ToolsProps, 'status'> & { name: ToolName }) {
  const [status, setStatus] = useState<Capability>()
  const [problem, setProblem] = useState('')
  const [revision, setRevision] = useState(0)
  const reload = () => setRevision(v => v + 1)
  useEffect(() => {
    const controller = new AbortController()
    setProblem('')
    void api<Capability>('security/status', undefined, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (typeof data?.enabled !== 'boolean') throw new Error()
      setStatus(data)
    }).catch(e => {
      if (controller.signal.aborted) return
      setStatus(undefined)
      setProblem(explain(e))
    })
    const change = () => { if (!document.hidden) reload() }
    window.addEventListener('focus', change)
    window.addEventListener('pa-platform-change', change)
    return () => {
      controller.abort()
      window.removeEventListener('focus', change)
      window.removeEventListener('pa-platform-change', change)
    }
  }, [revision])
  if (problem) return <Problem retry={reload}>{problem}</Problem>
  if (!status) return <Pending />
  if (name === 'messaging') return <Messaging workspace={workspace} status={status} go={go} />
  if (!status.enabled) return <p className="xt-tool-caption">当前工作区没有开放受管工具。</p>
  if (status.paused) return <Row title="工具已暂停" icon={ShieldCheck} note="在「审批与活动」中恢复后就可以继续使用。"
    onClick={() => go('/personal-agent-security')} />
  return name === 'artifacts' ? <Reports workspace={workspace} status={status} go={go} /> :
    <Capabilities workspace={workspace} status={status} go={go} />
}

function Scheduled({ go }: { go: Go }) {
  const { state, act, error, busy, load } = useAssistant(true)
  const reminders = upcoming(state?.items || [])
  return <>
    {error && <Problem retry={() => void load(true)}>{state ? '未能确认修改，请刷新核对。' : '暂时无法读取定时任务，请检查连接。'}</Problem>}
    {!state && !error && <Pending />}
    {state && <fieldset className="pa-sheet" disabled={busy} aria-busy={busy}>
      <Group title="每日简报">
        <BriefSchedules schedule={state.schedule} act={act} />
        <p className="xt-tool-footnote">按北京时间生成，在
          <button type="button" className="xt-tool-text" onClick={() => go('/personal-agent-briefs')}>简报与回顾</button>
          中查看。</p>
      </Group>
      <Group title="待提醒">
        {reminders.map(item => <Row key={item.id} title={item.title} icon={CalendarClock}
          note={stampCN(item.remind_at)} action="查看事项"
          onClick={() => go('/personal-agent-items', {type:'items', id:item.id})} />)}
        {!reminders.length && <p className="xt-tool-caption">还没有安排提醒。</p>}
        <button type="button" className="xt-tool-action" onClick={() => go('/personal-agent', {type:'prompt', ...reminderDraft})}>
          <Plus size={16} aria-hidden="true" />新建提醒</button>
      </Group>
    </fieldset>}
  </>
}

export default function CloudTools({ name }: { name: ToolName }) {
  const workspace = useStore($directory)?.workspace
  const navigate = useNavigate()
  const [version, setVersion] = useState(0)
  const go: Go = (path, target) => {
    if (!workspace || $directory.get()?.workspace.main_id !== workspace.main_id) return
    cancelPendingOpen()
    clearSearchTarget()
    if (target) focusSearchTarget(workspace.main_id, target)
    navigateToWorkspacePage(navigate, path)
  }
  const retry = () => { refreshDirectory(); setVersion(v => v + 1) }
  const title = titles[name]
  const key = [workspace?.main_id, name, version].join(':')
  return <section className="pa-desk pa-simple xt-tools" data-xt-tool={name} aria-label={title}>
    <div className="pa-frame">
      <header className="pa-simple-head">
        <h1>{title}</h1>
        <Tip label={'刷新' + title}>
          <button type="button" aria-label={'刷新' + title} className="xt-tool-refresh" onClick={retry}>
            <RefreshCw size={16} strokeWidth={1.7} aria-hidden="true" /></button>
        </Tip>
      </header>
      {!workspace ? <Problem retry={retry}>工作区尚未连接，请稍后重试。</Problem> :
        name === 'cron' ? <Scheduled key={key} go={go} /> :
        <ToolContent key={key} name={name} workspace={workspace} go={go} />}
    </div>
  </section>
}
