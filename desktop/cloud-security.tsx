import { useStore } from '@nanostores/react'
import { atom } from 'nanostores'
import { type FormEvent, useEffect, useRef, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Codicon } from '@/components/ui/codicon'
import { EmptyState } from '@/components/ui/empty-state'
import { ErrorBanner } from '@/components/ui/error-state'
import { Input } from '@/components/ui/input'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { Textarea } from '@/components/ui/textarea'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'

import { api, CloudError, type Payload } from './cloud-api'
import { $nativeRequests, NativeRequests } from './cloud-native-requests'
import './cloud-transfer.js'

import { DeskHeader, DeskSearch, matches, NothingFound, stampCN } from './cloud-desk'

export const securityPath = '/personal-agent-security'
export const securityTitle = '审批与活动'

type Device = { id: string; active: boolean }
export type Capability = { enabled: boolean; paused?: boolean; device_id?: string; pending_count?: number;
  devices?: Device[]; connector_enabled?: boolean
  report_connectors?:boolean
  outlook?: {linked?:boolean;address?:string;can_send?:boolean;consumed?:boolean;offline?:boolean} }
type Revocation = { action: 'revoke_device' | 'revoke_connector'; target_id: string }
type Approval = {
  id: string
  status: string
  intent_hash: string
  recipient: string
  sender_account?: string
  sender_address?: string
  connector?: string
  report_id?:string
  report_size?:number
  subject: string
  body: string
  attachments?: { name: string; sha256: string }[]
  purpose: string
  task_revision?: number
  source_item_id?: string
  source_item_title?: string
  source_item_revision?: number
  invalidation_reason?: string | null
  expires_at?: number
  approval_expires_at?: number | null
  receipt?: string | { id?: string; execution_id?: string; message_id?: string }
}
type Activity = { id?: string; status?: string; event?: string; action?: string; kind?: string; at?: number; created_at?: number;
  device?: string; action_id?: string; execution_id?: string; sequence?: number; reason?: string }
type SourceItem = { id: string; title: string; revision: number; status: string }
const approvalLabels: Record<string, string> = {
  pending: '待审批', approved: '已批准', submitted: '已提交', executing: '执行中', completed: '已完成', rejected: '已拒绝',
  accepted: '已受理 · 待核实送达', expired: '已过期', invalidated: '已失效', revoked: '已撤销', superseded: '已被新版替代', unknown: '待核对', failed: '执行失败'
}
const activityLabels: Record<string, string> = {
  accepted:'微软已受理', link_outlook:'启动邮箱授权', unlink_outlook:'断开测试邮箱',
  work_prepared:'准备处理资料', work_tool:'处理任务文件', reference_requested:'请求公开资料',
  reference_verified:'已核对资料', compute_started:'开始计算', compute_complete:'计算完成',
  proposed: '发起审批', approved: '批准', rejected: '拒绝', invalidated: '审批失效', submitted: '提交执行',
  completed: '记录回执', failed: '执行失败', unknown: '待核对', paused: '暂停外部动作', resumed: '恢复外部动作',
  device_revoked: '撤销设备', connector_revoked: '撤销连接器'
}
const invalidationLabels: Record<string, string> = {
  source_changed: '关联事项已变更或不可用。', replaced: '原草稿已被修订版替代。', expired: '审批有效期已结束。',
  paused: '外部动作已暂停。', connector_revoked: '连接器已断开。', delivery_changed:'报告、目标或连接状态变化，请重新送审。', device_revoked: '授权设备已撤销。',
  cancelled: '动作已取消。', authority_changed: '执行权限已变更。', invalid_intent: '已审阅的内容无法验证。'
}
const pageSize = 100
const mailFields = ['recipient', 'subject', 'body', 'purpose'] as const

function canEditDraft(row: Approval | null) {
  return row?.status === 'pending' || row?.status === 'approved'
}

function MailFields({ draft }: { draft?: Approval }) {
  return <>
    <label className="grid gap-1">收件人<Input name="recipient" type="email" required maxLength={254}
      defaultValue={draft?.recipient} /></label>
    <label className="grid gap-1">主题<Input name="subject" required maxLength={300}
      defaultValue={draft?.subject} /></label>
    <label className="grid gap-1">正文<Textarea rows={5} name="body" required maxLength={16000}
      defaultValue={draft?.body} /></label>
    <label className="grid gap-1">用途<Input name="purpose" required maxLength={500}
      defaultValue={draft?.purpose} /></label>
  </>
}

function nextCursor(cursor: number, before = Infinity) {
  return Number.isSafeInteger(cursor) && cursor > 0 && cursor < before ? cursor : 0
}
function uniqueRows<T extends { id?: string; sequence?: number }>(rows: T[]) {
  const seen = new Set<string | number>()
  return rows.filter(row => {
    const key = row.id ?? row.sequence
    if (key === undefined) return true
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}
function approvalRows(rows: Approval[]) {
  return uniqueRows(rows).sort((a,b) => Number(b.status === 'pending') - Number(a.status === 'pending'))
}
function versionLabel(row: Approval) {
  return row.task_revision ? `第 ${row.task_revision} 版` : ''
}
function approvalLabel(row: Approval) {
  const version = versionLabel(row)
  return '查看审批：' + row.subject + (version ? `（${approvalLabels[row.status] || '状态待核对'}，${version}）` : '')
}
const timeFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' })
function stamp(value?: number | null) {
  if (!value) return ''
  const date = new Date(value < 1e11 ? value * 1000 : value)
  return Number.isNaN(date.getTime()) ? '' : timeFormat.format(date)
}
function receiptLabel(receipt: Approval['receipt']) {
  return typeof receipt === 'string' ? receipt : receipt?.id || receipt?.execution_id || receipt?.message_id || ''
}

function reconcileDecision(rows: Approval[], result: Approval) {
  const { id, status, receipt, invalidation_reason, approval_expires_at } = result
  return rows.map(row => row.id === id
    ? { ...row, status, receipt, invalidation_reason, approval_expires_at }
    : row)
}

const blank = { enabled: false, paused: false, rows: [] as Approval[], count: 0, next: 0, error: '',
  revision: 0, updatesSince: 0, outlook: undefined as Capability['outlook'],reportConnectors:false,
  devices: [] as Device[], deviceId: undefined as string | undefined, connectorEnabled: undefined as boolean | undefined }
export const $cloudSecurity = atom(blank)
let pollNow: (afterCurrent?: boolean) => Promise<void> = async () => {}
let decisionVersion = 0
export function startCloudSecurityPolling() {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout>
  let running: Promise<void> | null = null
  let unavailable = false
  $cloudSecurity.set(blank)
  async function read() {
    const signal = controller.signal
    const version = decisionVersion
    try {
      const capability = await api<Capability>('security/status', undefined, signal)
      if (version !== decisionVersion) return
      if (capability.enabled !== true) { unavailable = true; return }
      const list = await api<{ approvals: Approval[]; cursor: number; pending?: Approval[]; pending_count?: number;
        updates?: Approval[]; revision?: number; updates_since?: number }>(
        'security/approvals?before=0', undefined, signal)
      if (version !== decisionVersion) return
      const rows = approvalRows([...list.approvals, ...(list.pending ?? []), ...(list.updates ?? [])])
      $cloudSecurity.set({ enabled: true, paused: !!capability.paused, rows, next: nextCursor(list.cursor),
        revision: list.revision ?? 0, updatesSince: list.updates_since ?? 0,
        count: list.pending_count ?? capability.pending_count ?? rows.filter(row => row.status === 'pending').length, error: '',
        devices: capability.devices || [], deviceId: capability.device_id, connectorEnabled: capability.connector_enabled, outlook:capability.outlook,reportConnectors:!!capability.report_connectors })
    } catch (error) {
      if (signal.aborted || version !== decisionVersion) return
      if (error instanceof CloudError && [401, 403, 404].includes(error.status)) {
        unavailable = error.status === 404
        $cloudSecurity.set(blank)
      } else {
        $cloudSecurity.set({ ...$cloudSecurity.get(), error: String(error) })
      }
    } finally {
      if (!signal.aborted && !unavailable) timer = setTimeout(refresh, document.hidden ? 15000 : 4500)
    }
  }
  function refresh(afterCurrent = false): Promise<void> {
    if (controller.signal.aborted || unavailable) return Promise.resolve()
    if (running && afterCurrent) return running.then(() => refresh())
    clearTimeout(timer)
    if (!running) running = read().finally(() => { running = null })
    return running
  }
  pollNow = refresh
  const onChange = () => { void refresh() }
  window.addEventListener('pa-platform-change', onChange)
  void refresh()
  return () => {
    window.removeEventListener('pa-platform-change', onChange)
    controller.abort()
    clearTimeout(timer)
    if (pollNow === refresh) {
      $cloudSecurity.set(blank)
      pollNow = async () => {}
    }
  }
}

export function CloudSecurityNotice({ open }: { open: () => void }) {
  const { enabled, count } = useStore($cloudSecurity)
  if (!enabled || !count) return null
  return <aside aria-label="待审批动作" className="flex shrink-0 items-center gap-3 border-b p-2 px-4 text-sm">
    <span role="status">有 {count} 个动作等待批准</span>
    <Button type="button" size="sm" variant="outline" onClick={open}>查看待审批</Button>
  </aside>
}

const approvalFilters = [
  { id: 'all', label: '全部' }, { id: 'pending', label: '待我审批' },
  { id: 'progress', label: '处理中' }, { id: 'history', label: '已结束' }
] as const

function groupOf(row: Approval) {
  if (row.status === 'pending') return 'pending'
  return ['approved', 'submitted', 'executing', 'unknown'].includes(row.status) ? 'progress' : 'history'
}
function approvalTone(status: string) {
  if (status === 'completed') return 'success'
  if (['pending', 'unknown'].includes(status)) return 'warn'
  if (['approved', 'submitted', 'executing'].includes(status)) return 'default'
  if (status === 'failed') return 'destructive'
  return 'muted'
}
type ViewAction = (id: string, trigger: HTMLButtonElement) => Promise<void>
interface HistoryProps { busy: boolean; view: ViewAction; more: number; load: () => void }
interface ApprovalProps extends HistoryProps { rows: Approval[] }

function ApprovalList({ rows, view, busy, more, load }: ApprovalProps) {
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<(typeof approvalFilters)[number]['id']>('all')
  const results = rows.filter(row => (status === 'all' || groupOf(row) === status) &&
    matches(query, row.subject, row.recipient, approvalLabels[row.status], receiptLabel(row.receipt)))
  const pending = rows.filter(row => row.status === 'pending').length
  const clear = () => { setStatus('all'); setQuery('') }
  return <section className="pa-approval-pane" aria-labelledby="pa-approval-records">
    <div className="pa-line-title">
      <h2 id="pa-approval-records">审批记录</h2>
      <DeskSearch label="搜索审批" placeholder="搜索主题、收件人或回执" value={query} onChange={setQuery} />
    </div>
    <div className="pa-approval-filters pa-line-title">
      <SegmentedControl options={approvalFilters} value={status} sizing="content" onChange={setStatus} />
      <span className="pa-meta">{results.length} 条{more ? '已载入' : ''}</span>
    </div>
    {pending > 0 && results.filter(row => row.status === 'pending').length < pending &&
      <Button size="sm" variant="text" onClick={clear}>查看全部 {pending} 条待审批请求</Button>}
    {!rows.length ? <EmptyState title="暂无审批记录。" description="需要你确认的动作会在这里列出。" /> :
      !results.length ? <NothingFound reset={clear} description={more ? '已载入的记录中没有匹配项，可以继续加载更早的审批。' : undefined} /> :
        <div key={status + ':' + query} className="pa-approval-scroll" tabIndex={0} aria-label="审批列表">
          {results.map(row => {
            const receipt = receiptLabel(row.receipt)
            const pending = row.status === 'pending'
            return <article key={row.id} className="pa-approval-row" data-pending={pending || undefined}>
              <div className="pa-mail-sign"><Codicon name={pending ? 'mail' : 'mail-read'} size={17} /></div>
              <div className="pa-mail-summary">
                <strong className="pa-cut">{row.subject}</strong>
                <div className="pa-mail-meta">
                  <Badge variant={approvalTone(row.status)}>{approvalLabels[row.status] || '状态待核对'}</Badge>
                  {row.connector && row.connector!=='mock_mail' && <span>{window.paTransfer.delivery(row.connector)?.label||'未识别操作'}</span>}
                  {versionLabel(row) && <span>{versionLabel(row)}</span>}
                  {row.recipient && <span className="pa-cut">{row.recipient}</span>}
                </div>
                {pending && row.expires_at && <small>有效期至 {stampCN(row.expires_at)}</small>}
                {row.invalidation_reason && invalidationLabels[row.invalidation_reason] &&
                  <p className="pa-meta">{invalidationLabels[row.invalidation_reason]}</p>}
                {receipt && <details className="pa-receipt"><summary>{row.connector && row.connector!=='mock_mail'?'执行编号':'模拟回执'}</summary><span>{receipt}</span></details>}
              </div>
              <Button size="sm" variant={pending ? 'default' : 'ghost'} aria-label={approvalLabel(row)}
                disabled={busy} onClick={e => void view(row.id, e.currentTarget)}>
                {pending ? '审阅' : '查看详情'}<Codicon name="chevron-right" size={14} />
              </Button>
            </article>
          })}
        </div>}
    {!!more && <Button size="sm" variant="outline" disabled={busy} onClick={load}>加载更多审批</Button>}
  </section>
}

interface LogProps extends HistoryProps { events: Activity[]; subjects: Map<string, string>; loading: boolean }
function ActivityLog({ events, subjects, view, busy, more, load, loading }: LogProps) {
  return <section className="pa-events" aria-labelledby="pa-approval-activity">
    <h2 id="pa-approval-activity"><Codicon name="history" />活动记录</h2>
    {loading ? <p role="status">正在读取活动…</p> : !events.length ?
      <p className="pa-meta">暂无活动记录。</p> :
      <ol tabIndex={0} key="events" aria-label="近期活动">
        {events.map((event, index) => {
          const id = event.action_id
          const kind = event.kind || event.event || event.action || ''
          const label = activityLabels[kind] || approvalLabels[event.status || ''] || '活动'
          const at = stampCN(event.at || event.created_at, true)
          return <li key={event.id ?? event.sequence ?? index}>
            <div className="pa-event-title"><strong>{label}</strong>{at && <time>{at}</time>}</div>
            {event.device && <span className="pa-meta">设备 {event.device}</span>}
            {event.reason && invalidationLabels[event.reason] && <p className="pa-meta">{invalidationLabels[event.reason]}</p>}
            {event.execution_id && <p className="pa-meta">执行 {event.execution_id.slice(-8)}</p>}
            {id && <div className="pa-event-open">
              <Button size="inline" variant="text" disabled={busy} aria-label={'查看动作 ' + id.slice(-8)}
                onClick={e => void view(id, e.currentTarget)}>
                <span className="pa-cut">{subjects.get(id) || '查看动作 ' + id.slice(-8)}</span><Codicon name="link-external" size={13} />
              </Button></div>}
          </li>
        })}
      </ol>}
    {!!more && <Button size="sm" variant="outline" disabled={busy} onClick={load}>加载更多活动</Button>}
  </section>
}

function OutlookControl({status,disabled}:{status:NonNullable<Capability['outlook']>;disabled:boolean}) {
  const [url,setUrl]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [confirm,setConfirm]=useState(false)
  useEffect(()=>{setConfirm(false);setUrl('')},[status.linked,status.address])
  async function change() {
    if (status.linked&&!confirm) { setConfirm(true);return }
    setBusy(true);setError('');setUrl('')
    try {
      const value=await api<{url?:string}>('security/controls',
        {action:status.linked?'unlink_outlook':'link_outlook',operation_id:crypto.randomUUID()})
      if (!status.linked) setUrl(window.paTransfer.loginLink(value.url||''))
      setConfirm(false)
      void pollNow(true)
    } catch { setError('连接状态无法更新，请稍后重试。') }
    finally { setBusy(false) }
  }
  return <div className="grid gap-1 text-sm">
    <div className="pa-device">
      <span>Outlook 测试邮箱</span>
      <Button size="sm" variant="ghost" disabled={disabled||busy||status.offline}
        onClick={()=>void change()}>{status.offline?'暂不可用':status.linked?(confirm?'确认断开':'断开'):'连接'}</Button>
    </div>
    <small className="pa-meta">{status.address} {status.linked?(status.consumed?'本次试用已使用':status.can_send?'批准后仅寄给自己':'真实外发已关闭'):'仅限个人测试账号'}</small>
    {url&&!status.linked&&<a className="underline" href={url} target="_blank" rel="noreferrer noopener">前往 Microsoft 核对权限</a>}
    {confirm&&<div>断开后待发送的审批将失效。<button onClick={()=>setConfirm(false)}>取消</button></div>}
    {error&&<small role="alert">{error}</small>}
  </div>
}

export function CloudSecurityPage() {
  const native = useStore($nativeRequests)
  const { enabled, paused, rows, next, count, error, devices, deviceId, connectorEnabled,
    revision, updatesSince, outlook, reportConnectors } = useStore($cloudSecurity)
  const lastRevision = useRef(revision)
  const historyVersion = useRef(0)
  const [loadingEvents, setLoadingEvents] = useState(true)
  const [activity, setActivity] = useState<Activity[]>([])
  const [activityStart, setActivityStart] = useState(0)
  const [extraApprovals, setExtraApprovals] = useState<Approval[]>([])
  const [extraEvents, setExtraEvents] = useState<Activity[]>([])
  const [nextApprovals, setNextApprovals] = useState<number | null>(null)
  const [nextEvents, setNextEvents] = useState<number | null>(null)
  const [detail, setDetail] = useState<Approval | null>(null)
  const [issue, setIssue] = useState('')
  const [detailIssue, setDetailIssue] = useState('')
  const [revocation, setRevocation] = useState<Revocation | null>(null)
  const [busy, setBusy] = useState(false)
  const [stale, setStale] = useState(false)
  const [editing, setEditing] = useState(false)
  const [sources, setSources] = useState<SourceItem[]>([])
  const [sourceId, setSourceId] = useState('')
  const [sourceStatus, setSourceStatus] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const running = useRef(false)
  const sourceRequest = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  const operations = useRef(new Map<string, string>())
  const detailTrigger = useRef<HTMLButtonElement | null>(null)
  const controlTrigger = useRef<HTMLButtonElement | null>(null)
  const cancelControl = useRef<HTMLButtonElement | null>(null)

  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    // A disconnected device can miss the entire update window. Reload history on demand.
    if (!enabled || lastRevision.current < updatesSince) {
      historyVersion.current++
      setExtraApprovals([])
      setNextApprovals(null)
    } else if (revision !== lastRevision.current) {
      const current = new Map(rows.map(row => [row.id, row]))
      setExtraApprovals(previous => previous.length ? previous.map(row => current.get(row.id) ?? row) : previous)
    }
    lastRevision.current = revision
  }, [enabled, rows, revision, updatesSince])
  useEffect(() => () => {
    sourceRequest.current?.abort()
    sourceRequest.current = null
  }, [enabled])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const read = async () => {
      try {
        const { events, cursor } = await api<{ events: Activity[]; cursor: number }>('security/activity?before=0', undefined, controller.signal)
        setActivity(events)
        setActivityStart(nextCursor(cursor))
      } catch (error) {
        if (!controller.signal.aborted) setIssue(String(error))
      } finally {
        if (!controller.signal.aborted) {
          setLoadingEvents(false)
          timer = setTimeout(read, document.hidden ? 15000 : 4500)
        }
      }
    }
    void read()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [enabled])

  async function view(id: string, trigger: HTMLButtonElement) {
    if (running.current) return
    running.current = true
    setIssue('')
    setBusy(true)
    try {
      const row = await api<Approval>('security/approvals/' + encodeURIComponent(id))
      if (!mounted.current) return
      setDetailIssue('')
      setStale(false)
      setEditing(false)
      detailTrigger.current = trigger
      setDetail(row)
    } catch (error) { if (mounted.current) setIssue(String(error)) }
    finally { running.current = false; if (mounted.current) setBusy(false) }
  }

  async function write(path: string, payload: Payload, detailWrite = false) {
    if (running.current) return false
    const key = JSON.stringify([path, payload])
    const operationId = operations.current.get(key) || crypto.randomUUID()
    operations.current.set(key, operationId)
    running.current = true
    setBusy(true)
    const issueForAction = detailWrite ? setDetailIssue : setIssue
    const refresh = pollNow
    issueForAction('')
    try {
      const result = await api<Approval | undefined>(path, { ...payload, operation_id: operationId })
      operations.current.delete(key)
      if (path.endsWith('/decision') && result?.id) {
        if (pollNow === refresh) {
          decisionVersion++
          const current = $cloudSecurity.get()
          const before = current.rows.find(row => row.id === result.id) ||
            extraApprovals.find(row => row.id === result.id) || detail
          const decided = before?.id === result.id && before.status === 'pending' && result.status !== 'pending'
          $cloudSecurity.set({ ...current, rows: reconcileDecision(current.rows, result),
            count: decided ? Math.max(0, current.count - 1) : current.count })
          if (mounted.current) {
            setExtraApprovals(previous => reconcileDecision(previous, result))
            setDetail(null)
          }
          void refresh(true)
        }
        return true
      }
      if (mounted.current && detailWrite) {
        if (result?.id) setExtraApprovals(previous => previous.map(row => row.id === result.id ? result : row))
        setDetail(null)
      }
      await pollNow()
      return true
    } catch (error) {
      if (mounted.current) {
        issueForAction(String(error))
        if (detailWrite && error instanceof CloudError && [404,409,410].includes(error.status)) {
          setStale(true)
          await pollNow()
        }
      }
      return false
    } finally { running.current = false; if (mounted.current) setBusy(false) }
  }

  async function loadMore(events: boolean) {
    const before = events ? (nextEvents ?? activityStart) : (nextApprovals ?? next)
    if (running.current || !before) return
    running.current = true
    setBusy(true)
    try {
      if (events) {
        const response = await api<{ events: Activity[]; cursor: number }>(`security/activity?before=${before}&limit=${pageSize}`)
        if (!mounted.current) return
        setExtraEvents(previous => uniqueRows([...activity, ...previous, ...response.events]))
        setNextEvents(nextCursor(response.cursor, before))
      } else {
        const version = historyVersion.current
        const response = await api<{ approvals: Approval[]; cursor: number }>(`security/approvals?before=${before}&limit=${pageSize}`)
        if (!mounted.current || version !== historyVersion.current) return
        const first = $cloudSecurity.get().rows
        setExtraApprovals(previous => uniqueRows([...first, ...previous, ...response.approvals]))
        setNextApprovals(nextCursor(response.cursor, before))
      }
    } catch (error) { if (mounted.current) setIssue(String(error)) }
    finally { running.current = false; if (mounted.current) setBusy(false) }
  }

  async function readSources() {
    if (sourceId || sourceRequest.current) return
    const controller = new AbortController()
    sourceRequest.current = controller
    setSourceStatus('loading')
    try {
      const { items } = await api<{ items: SourceItem[] }>('assistant', undefined, controller.signal)
      setSources((items || []).filter(item => item.status === 'active' || item.status === 'waiting'))
      setSourceStatus('ready')
    } catch {
      if (!controller.signal.aborted) {
        setSources([])
        setSourceStatus('error')
      }
    } finally {
      if (sourceRequest.current === controller) sourceRequest.current = null
    }
  }

  async function propose(event: FormEvent<HTMLFormElement>, draft?: Approval) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    const values = Object.fromEntries(mailFields.map(key => [key, String(data.get(key) || '').trim()]))
    if (draft) {
      if (!stale && !changed && canEditDraft(draft)) {
        await write('security/proposals', { ...values, attachments: draft.attachments || [], replace_id: draft.id }, true)
      }
    } else if (await write('security/proposals',
      { ...values, attachments: [], ...(sourceId && { source_item_id: sourceId }) })) {
      form.reset()
      setSourceId('')
    }
  }

  function decide(decision: 'approve' | 'reject') {
    if (!detail || !showDecision) return
    void write('security/approvals/' + encodeURIComponent(detail.id) + '/decision', { decision, intent_hash: detail.intent_hash,
      ...(external && decision==='approve' && {confirm_connector:detail.connector}) }, true)
  }

  function requestRevocation(action: Revocation['action'], target_id: string, trigger: HTMLButtonElement) {
    controlTrigger.current = trigger
    setIssue('')
    setRevocation({action, target_id})
  }

  async function confirmRevocation() {
    if (revocation && await write('security/controls', revocation)) setRevocation(null)
  }

  if (!enabled && (native.pending.length || native.history.length)) {
    return <div className="min-w-0 overflow-auto p-5"><NativeRequests /></div>
  }
  if (!enabled) return <div className="p-4 text-sm" role="status">此工作区未启用审批。</div>
  const approvals = approvalRows([...rows,...extraApprovals])
  const events = uniqueRows([...activity,...extraEvents])
  const freshDetail = detail && approvals.find(row => row.id === detail.id)
  const changed = detail && canEditDraft(detail) &&
    (!freshDetail || freshDetail.intent_hash !== detail.intent_hash ||
      (freshDetail.status !== detail.status && !(detail.status === 'approved' && freshDetail.status === 'pending')))
  const sourceTitle = changed && (!freshDetail || freshDetail.invalidation_reason === 'source_changed') ? undefined : detail?.source_item_title
  const action=window.paTransfer?.delivery?.(detail?.connector)
  const external=!!detail?.connector && detail.connector!=='mock_mail'
  const form=detail?.connector==='form_trial'
  const detailFields = detail && [
    ['状态', approvalLabels[detail.status]], [form?'提交身份':'发件账号', detail.sender_address||detail.sender_account], [form?'提交目标':'收件人', detail.recipient], [form?'标题':'主题', detail.subject], [form?'摘要':'正文', detail.body],
    ...(!external ? [['附件', detail.attachments?.map(file => [file.name, file.sha256].filter(Boolean).join(' · ')).join('\n')],['用途',detail.purpose]] : []),
    ...(detail.task_revision && !external ? [['草稿版本', String(detail.task_revision)]] : []),
    ...(detail.source_item_id ? [['关联个人事项', [sourceTitle || detail.source_item_id,
      detail.source_item_revision && '第 ' + detail.source_item_revision + ' 版'].filter(Boolean).join(' · ')]] : []),
    ...(detail.invalidation_reason && invalidationLabels[detail.invalidation_reason] ?
      [['失效原因', invalidationLabels[detail.invalidation_reason]]] : []),
    ['有效期', stamp(detail.approval_expires_at || detail.expires_at)],
    ...(receiptLabel(detail.receipt) ? [[external?'执行编号':'模拟回执', receiptLabel(detail.receipt)]] : [])
  ]
  const showEdit = canEditDraft(detail) && !stale && !changed && !editing
  const showDecision = showEdit && (!external||!!action) && detail?.status === 'pending' && detail.intent_hash
  const detailError = (changed && invalidationLabels[freshDetail?.invalidation_reason || '']) || detailIssue ||
    (changed && '此动作已更新，请返回审批记录查看最新状态。')
  const sourceMessage = sourceStatus === 'error' ? '无法读取个人事项，可继续起草独立邮件。'
    : sourceStatus === 'loading' ? '正在读取个人事项…'
    : sourceStatus === 'ready' && !sources.length ? '暂无可关联的个人事项。' : ''
  const revokingDevice = revocation?.action === 'revoke_device'
  const revocationChanged = revocation && (revokingDevice
    ? !devices.some(device => device.id === revocation.target_id && device.active)
    : connectorEnabled !== true)
  const waiting = Math.max(count, approvals.filter(row => row.status === 'pending').length) + native.pending.length
  const headline = error || native.offline ? '部分审批状态暂时无法更新' : paused && !native.pending.length ? '外部动作已暂停'
    : waiting ? '有 ' + waiting + ' 个动作待你审阅' : '目前没有待审批的动作'
  return <section aria-label={securityTitle} className="pa-desk pa-security">
    <div className="pa-frame">
      <DeskHeader id="security" title={securityTitle} caption={headline + '。请逐项核对目标和内容。'} />
      <NativeRequests />
      {(issue || error) && <div role="alert" className="pa-issue"><ErrorBanner>{issue || error}</ErrorBanner></div>}
      <div className="pa-security-tools">
        <details className="pa-draft" onToggle={event => { if (event.currentTarget.open) void readSources() }}>
          <summary><Codicon name="mail" />起草模拟邮件<Codicon name="chevron-down" size={14} /></summary>
          <form onSubmit={event => void propose(event)} className="pa-draft-form">
            <p className="text-muted-foreground">模拟邮件只写入测试回执。</p>
            <MailFields />
            <label htmlFor="pa-security-source">关联个人事项（可选）</label>
            <select id="pa-security-source" aria-describedby={sourceMessage ? 'pa-security-source-status' : undefined}
              value={sourceId} onChange={event => setSourceId(event.target.value)} disabled={sourceStatus === 'loading'}
              className="pa-pick">
              <option value="">不关联事项</option>
              {sources.map(item => <option key={item.id} value={item.id}>{item.title} · 第 {item.revision} 版</option>)}
            </select>
            {sourceMessage && <p id="pa-security-source-status" role="status" className="text-muted-foreground">{sourceMessage}</p>}
            {sourceStatus === 'error' && <Button type="button" variant="outline" className="justify-self-start"
              onClick={() => void readSources()}>重试读取个人事项</Button>}
            <Button type="submit" disabled={busy || connectorEnabled === false}
              className="justify-self-start">提交模拟审批</Button>
          </form>
        </details>
        <Button type="button" variant="outline" disabled={busy} onClick={() => void write('security/controls', { action: paused ? 'resume' : 'pause' })}>
          <Codicon name={paused ? 'play' : 'debug-pause'} size={15} />
          {paused ? '恢复外部动作' : '暂停外部动作'}
        </Button>
      </div>
      <div className="pa-security-body">
        <ApprovalList rows={approvals} busy={busy} view={view} more={nextApprovals ?? next} load={() => void loadMore(false)} />
        <aside className="pa-security-side">
          <ActivityLog events={events} subjects={new Map(approvals.map(row => [row.id, row.subject]))}
            busy={busy} view={view} more={nextEvents ?? activityStart} load={() => void loadMore(true)} loading={loadingEvents} />
          {(devices.length > 0 || typeof connectorEnabled === 'boolean') &&
            <section aria-labelledby="pa-security-controls" className="pa-device-list">
              <h2 id="pa-security-controls"><Codicon name="device-desktop" />设备与连接器</h2>
              {outlook && <OutlookControl status={outlook} disabled={busy||!!error}/>}
              {devices.map(device => <div key={device.id} className="pa-device">
                <span>{device.id}{device.id === deviceId && <small>本设备</small>}</span>
                {device.active
                  ? <Button size="sm" variant="ghost" aria-label={'撤销设备：' + device.id} disabled={busy}
                    onClick={e => requestRevocation('revoke_device', device.id, e.currentTarget)}>撤销</Button>
                  : <span className="pa-meta">已撤销</span>}
              </div>)}
              {typeof connectorEnabled === 'boolean' && <div className="pa-device">
                <span>{reportConnectors?'全部外部操作':'模拟邮件'}</span>
                {connectorEnabled
                  ? <Button size="sm" variant="ghost" aria-label={reportConnectors?'关闭所有外发':'断开模拟邮件连接器'} disabled={busy}
                    onClick={e => requestRevocation('revoke_connector', 'mock_mail', e.currentTarget)}>断开</Button>
                  : <span className="pa-meta">已断开</span>}
              </div>}
            </section>}
        </aside>
      </div>
    </div>
    <Dialog open={!!detail} onOpenChange={open => { if (!open) setDetail(null) }}>
      <DialogContent bodyClassName="pa-review" onCloseAutoFocus={event => {
        if (detailTrigger.current?.isConnected) { event.preventDefault(); detailTrigger.current.focus() }
      }}>
        <DialogTitle>审阅{action?.label||(external?'未识别操作':'模拟邮件')}</DialogTitle>
        <DialogDescription>{action?.hint || '请先核对目标与正文。'}</DialogDescription>
        {!editing && <dl className="pa-review-text">
          {detailFields?.map(([label, value]) => <div className="pa-review-field" data-field={label} key={label}>
            <dt className="text-muted-foreground">{label}</dt><dd className="break-words whitespace-pre-wrap">{value || '无'}</dd>
          </div>)}
        </dl>}
        {external && detail && !form && detail.attachments?.map(f=>
          <div key={f.sha256} className="pa-review-file">
            <Button type="button" size="sm" variant="outline" disabled={!detail.report_id || !detail.report_size}
              onClick={()=>void window.paTransfer.download(api,{id:detail.report_id!,size:detail.report_size!,...f})
                .catch(()=>setDetailIssue('文件校验失败，请先返回核对最新报告。'))}>
              <Codicon name="cloud-download" size={14}/> {f.name}
            </Button>
            <details><summary>文件校验值</summary><code>{f.sha256}</code></details>
          </div>)}
        {detailError && <p role="alert" className="text-sm text-destructive">{detailError}</p>}
        {showEdit && <div className="mt-2 flex flex-wrap justify-end gap-2">
          {!external && <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(true)}>编辑草稿</Button>}
          {showDecision && <>
            <Button type="button" variant="outline" disabled={busy} onClick={() => decide('reject')}>拒绝</Button>
            <Button type="button" disabled={busy} onClick={() => decide('approve')}>{action?.confirm||'批准一次'}</Button>
          </>}
        </div>}
        {editing && detail && <form className="grid gap-2 text-sm" onSubmit={event => void propose(event, detail)}>
          <p className="text-muted-foreground">提交修订后，原草稿失效，新草稿需要重新审批。</p>
          <MailFields draft={detail} />
          <div className="mt-2 flex justify-end gap-2">
            <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(false)}>取消编辑</Button>
            <Button type="submit" disabled={busy || stale || !!changed}>提交修订审批</Button>
          </div>
        </form>}
      </DialogContent>
    </Dialog>
    <Dialog open={!!revocation} onOpenChange={open => { if (!open) setRevocation(null) }}>
      <DialogContent onOpenAutoFocus={event => {
        if (cancelControl.current) { event.preventDefault(); cancelControl.current.focus() }
      }} onCloseAutoFocus={event => {
        if (controlTrigger.current?.isConnected) { event.preventDefault(); controlTrigger.current.focus() }
      }}>
        <DialogTitle>{revokingDevice ? '撤销设备' : reportConnectors?'关闭所有外发':'断开模拟邮件连接器'}</DialogTitle>
        <DialogDescription>{revokingDevice
          ? `撤销设备 ${revocation?.target_id} 会结束它的会话，并停止使用该设备授权的待执行动作。`
          : reportConnectors?'关闭后，所有待审和已批准但尚未执行的外发都会失效。请另行断开已连接的邮箱。'
          : '断开连接器会使待执行的模拟邮件审批失效。已完成的动作保留在活动记录中。'}</DialogDescription>
        {(issue || revocationChanged) && <p className="text-sm text-destructive" role="alert">{issue || '权限已更新，请查看最新状态。'}</p>}
        <div className="mt-2 flex justify-end gap-2">
          <Button ref={cancelControl} type="button" variant="outline" onClick={() => setRevocation(null)}>取消</Button>
          <Button type="button" variant="destructive" disabled={busy || !!revocationChanged} onClick={() => void confirmRevocation()}>
            {revokingDevice ? '确认撤销设备' : '确认断开连接器'}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  </section>
}
