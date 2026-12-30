import { AssistantRuntimeProvider, type ThreadMessage, useAuiState } from '@assistant-ui/react'
import { ArrowUpRight, Bell, BookOpen, CalendarCheck2, ChartNoAxesColumn, ChevronDown, GitBranch, MessageSquare, MessagesSquare, ShieldCheck, X } from 'lucide-react'
import { atom, computed } from 'nanostores'
import { useStore } from '@nanostores/react'
import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router'

import { ChatBar } from '@/app/chat/composer'
import { useRuntimeMessageRepository } from '@/app/chat/runtime-repository'
import type { WorkChoice } from './cloud-api'
import { ReportFile, SourceNote, useWorkFile } from './cloud-files'
import { ComposerScopeProvider, ComposerSurfaceProvider } from '@/app/chat/composer/scope'
import { type SessionView, SessionViewProvider } from '@/app/chat/session-view'
import { SidebarRowBody, SidebarRowLabel, SidebarRowLead, SidebarRowShell } from '@/app/chat/sidebar/chrome'
import { navigateToWorkspacePage } from '@/app/routes'
import { AssistantMessage } from '@/components/assistant-ui/thread/assistant-message'
import { ThreadMessageList } from '@/components/assistant-ui/thread/list'
import { SystemMessage } from '@/components/assistant-ui/thread/system-message'
import { UserMessage } from '@/components/assistant-ui/thread/user-message'
import { Tip } from '@/components/ui/tooltip'
import { registry } from '@/contrib/registry'
import { type ChatMessage, chatMessageText, textPart } from '@/lib/chat-messages'
import { useIncrementalExternalStoreRuntime } from '@/lib/incremental-external-store-runtime'
import { createComposerAttachmentScope } from '@/store/composer'
import { $sessionsChangeTick, notifySessionsChanged } from '@/store/live-sync'
import { $privateMainSessionId } from '@/store/personal-agent-main'
import { $connection } from '@/store/session'
import { $activeProfile } from '@/store/profile'
import { requestScrollToBottom } from '@/store/thread-scroll'
import { api, CloudError, parseRecap, recapGroups, type RecapEntry, readMainTimeline, type Bindings, type Conversation, type Dispatch, type Payload, type TimelineRow, type Workspace } from './cloud-api'
import { TIMELINE_REVEAL_EVENT, type TimelineRevealRequest } from '@/components/assistant-ui/thread/timeline-data'
import { useSearchTarget } from './cloud-search-state'
import { nativeManagement, restrictedCloudRelay } from './cloud-relay'
import { CloudModelPicker } from './cloud-model-picker'
import { $nativeRequests, startNativeRequests } from './cloud-native-requests'
import { $directory, $directoryRefresh, cancelPendingOpen, CloudDirectoryPage, directoryRoute, openCloudConversation, publishDirectory, resetCloudDirectory } from './cloud-inbox'
export { parseRecap, readMainTimeline } from './cloud-api'
import { AssistantPanel, assistantSections } from './cloud-assistant'
import { $cloudSecurity, CloudSecurityNotice, CloudSecurityPage, securityPath, securityTitle, startCloudSecurityPolling } from './cloud-security'
import './cloud-workspace.css'
import './cloud-design.css'

const route = '/personal-agent'
const title = '主会话'
const buttonClass = 'rounded-md border border-border/70 px-2 py-1 text-xs hover:bg-accent focus-visible:outline-ring disabled:opacity-50'
const fieldClass = 'min-w-0 rounded-md border border-border bg-background px-2 py-1 text-xs'
const stateNames: Record<string, string> = {
  clarify: '等待选择', queued: '排队中', running: '执行中', completed: '已完成',
  failed: '执行失败', unknown: '待核对', confirm_redirect: '待确认改派'
}

type Snapshot = { workspace: Workspace; bindings: Bindings; rows: TimelineRow[] }

interface OutgoingRequest {
  payload: { entry_id: string; client_request_id: string; text: string; timezone: string; target_id?: string; reply_to?: string; work?: WorkChoice }
  createdAt: string
  sequence?: number
  status: 'queued' | 'sending' | 'accepted' | 'failed'
  error?: string
}

function validOutgoing(entry: OutgoingRequest | null, mainId: string): entry is OutgoingRequest {
  return entry?.payload?.entry_id === mainId && typeof entry.payload.client_request_id === 'string'
    && typeof entry.payload.text === 'string' && typeof entry.payload.timezone === 'string'
    && typeof entry.createdAt === 'string'
}

function createOutbox(owner: string, mainId: string, oldScope: string) {
  const prefix = 'personal-agent.outbox.v2.' + JSON.stringify([owner, mainId]) + '.'
  const entries = atom<OutgoingRequest[]>([])
  // Each send owns one immutable payload. Other windows may only acknowledge
  // that ID. A late failure marker cannot resurrect an acknowledged payload.
  const keyOf = (id: string) => prefix + 'message.' + id
  const failureKey = (id: string) => prefix + 'failed.' + id
  const sequence = () => entries.get().reduce((max, entry) => Math.max(max, entry.sequence || 0), 0) + 1
  function migrate(key: string, read: (raw: string) => OutgoingRequest[]) {
    const raw = sessionStorage.getItem(key)
    if (!raw) return
    const legacy = read(raw)
    for (const [index, entry] of legacy.entries()) {
      if (!validOutgoing(entry, mainId)) continue
      const id = entry.payload.client_request_id
      if (localStorage.getItem(keyOf(id)) !== null) continue
      localStorage.setItem(keyOf(id), JSON.stringify({ ...entry, sequence: index + 1 }))
      if (entry.status === 'failed') localStorage.setItem(failureKey(id), entry.error || '连接中断')
    }
    sessionStorage.removeItem(key)
  }
  function load() {
    // A renderer update can leave the previous same-window outbox or a single
    // fingerprint from the older composer. Keep the request ID in both cases.
    migrate('personal-agent.outbox.v1.' + JSON.stringify([oldScope, mainId]), JSON.parse)
    migrate('personal-agent.send.' + mainId, raw => {
      const { fingerprint, key } = JSON.parse(raw)
      const payload = JSON.parse(fingerprint)
      return [{ payload: { ...payload, client_request_id: key }, createdAt: new Date().toISOString(), status: 'queued' }]
    })
    const restored: OutgoingRequest[] = []
    for (let index = 0; index < localStorage.length; index++) {
      const key = localStorage.key(index)
      if (!key?.startsWith(prefix + 'message.')) continue
      const raw = localStorage.getItem(key)
      if (!raw) continue
      const entry: OutgoingRequest = JSON.parse(raw)
      if (!validOutgoing(entry, mainId) || key !== keyOf(entry.payload.client_request_id)) continue
      const error = localStorage.getItem(failureKey(entry.payload.client_request_id))
      restored.push({ ...entry, error: error || undefined, status: error ? 'failed' : 'queued' })
    }
    restored.sort((a, b) => (a.sequence || 0) - (b.sequence || 0) || a.createdAt.localeCompare(b.createdAt))
    entries.set(restored)
  }
  let loaded = false
  function restore() {
    if (!loaded) { load(); loaded = true }
  }
  function enqueue(entry: OutgoingRequest) {
    restore()
    const item = { ...entry, sequence: sequence() }
    localStorage.setItem(keyOf(item.payload.client_request_id), JSON.stringify(item))
    entries.set([...entries.get(), item])
  }
  function update(id: string, status: OutgoingRequest['status'], error?: string) {
    if (!entries.get().some(entry => entry.payload.client_request_id === id)) return
    if (status === 'failed') {
      try {
        if (localStorage.getItem(keyOf(id)) !== null) localStorage.setItem(failureKey(id), error || '连接中断')
      }
      catch { /* The payload is durable; keep the retry visible and continue delivering. */ }
    }
    if (status === 'queued') localStorage.removeItem(failureKey(id))
    entries.set(entries.get().map(entry => entry.payload.client_request_id === id ? { ...entry, status, error } : entry))
  }
  function reconcile(seen: Set<string>) {
    restore()
    const remaining = entries.get().filter(entry => !seen.has(entry.payload.client_request_id))
    if (remaining.length === entries.get().length) return
    for (const entry of entries.get()) {
      const id = entry.payload.client_request_id
      if (seen.has(id)) { localStorage.removeItem(keyOf(id)); localStorage.removeItem(failureKey(id)) }
    }
    entries.set(remaining)
  }
  return { entries, enqueue, update, reconcile, draining: false }
}
type Outbox = ReturnType<typeof createOutbox>

function createMainCache(bridge: object, scope: string) {
  return { bridge, scope, snapshot: atom<Snapshot | null>(null), receipts: atom(0), outboxes: new Map<string, Outbox>() }
}
type MainCache = ReturnType<typeof createMainCache>
const mainScope = computed([$connection, $activeProfile], (connection, profile) =>
  JSON.stringify([connection?.connectionId, connection?.baseUrl, profile]))
const outboxOwner = computed([$connection, $activeProfile], (connection, profile) => {
  // The bridge gets a fresh loopback port on every start. The platform scope,
  // profile and server-issued per-account main UUID are stable across restarts.
  const host = connection?.authMode === 'native' && connection.mode === 'remote' ? connection.remoteHost : undefined
  return JSON.stringify([host || connection?.connectionId || connection?.baseUrl, profile])
})
const bridgeCaches = new WeakMap<object, Map<string, MainCache>>()

function cacheFor(bridge: object, scope: string) {
  let scopes = bridgeCaches.get(bridge)
  if (!scopes) { scopes = new Map(); bridgeCaches.set(bridge, scopes) }
  let cache = scopes.get(scope)
  if (!cache) { cache = createMainCache(bridge, scope); scopes.set(scope, cache) }
  return cache
}

export function cachedMainRows(workspace: Workspace): TimelineRow[] | undefined {
  const view = bridgeCaches.get(currentBridge())?.get(mainScope.get())?.snapshot.get()
  if (view?.workspace.main_id === workspace.main_id && view.workspace.cursor === workspace.cursor) return view.rows
}

function outboxFor(cache: MainCache, mainId: string) {
  let outbox = cache.outboxes.get(mainId)
  if (!outbox) { outbox = createOutbox(outboxOwner.get(), mainId, cache.scope); cache.outboxes.set(mainId, outbox) }
  return outbox
}

function currentBridge() {
  return (window as Window & { personalAgentCloud?: object }).personalAgentCloud || window
}

async function deliverQueued(cache: MainCache, mainId: string) {
  const box = outboxFor(cache, mainId)
  if (box.draining) return
  box.draining = true
  try {
    while (currentBridge() === cache.bridge && mainScope.get() === cache.scope && cache.snapshot.get()?.workspace.main_id === mainId) {
      const entry = box.entries.get().find(item => item.status === 'queued')
      if (!entry) break
      const id = entry.payload.client_request_id
      box.update(id, 'sending')
      try {
        await api('requests', entry.payload)
        box.update(id, 'accepted')
      } catch (error) {
        // A lost reply after commit is ambiguous. Never submit a new request
        // as part of reconciliation and never infer acceptance from a timeout.
        if (error instanceof CloudError && [502, 503, 504].includes(error.status)) {
          try {
            const known = await api<{ id: string; entry_id: string; text: string }>('requests/' + encodeURIComponent(id))
            if (known.id === id && known.entry_id === mainId && known.text === entry.payload.text) {
              box.update(id, 'accepted')
              cache.receipts.set(cache.receipts.get() + 1)
              continue
            }
          } catch { /* Preserve the original message and ID in the user's outbox. */ }
        }
        box.update(id, 'failed', errorText(error))
      }
      cache.receipts.set(cache.receipts.get() + 1)
    }
  } finally { box.draining = false }
}

function groupRequests(rows: TimelineRow[]) {
  const requests = new Set(rows.filter(row => row.role === 'user').map(row => row.request_id))
  const dispatches = new Map<string, TimelineRow[]>()
  for (const row of rows) {
    if (row.dispatch) {
      const group = dispatches.get(row.request_id) || []
      group.push(row)
      dispatches.set(row.request_id, group)
    }
  }
  return rows.flatMap(row => row.role === 'user' ? [row, ...(dispatches.get(row.request_id) || [])] :
    row.dispatch && requests.has(row.request_id) ? [] : [row])
}

export function mainChatMessages(rows: TimelineRow[], mainId: string, previous: ChatMessage[] = []): ChatMessage[] {
  // Stable message identities let the native transcript reuse its conversion and paint caches.
  const existing = new Map(previous.map(m => [m.id, m]))
  return groupRequests(rows).map(row => {
    const d = row.dispatch
    let text = d ? d.result_preview || d.result || '' : row.text
    if (d?.target_id && d.target_id !== mainId) {
      text = resultPreview(text)
    }
    const role = row.role === 'dispatch' ? 'assistant' : row.role
    const timestamp = Date.parse(row.created_at) / 1000
    const saved = existing.get(row.id)
    if (saved && saved.role === role && saved.timestamp === timestamp && chatMessageText(saved) === text) return saved
    return { id: row.id, role, parts: [textPart(text)], timestamp }
  })
}

function resultPreview(text: string) {
  const chars = Array.from(text.replace(/\*\*(.+?)\*\*/gs, '$1').trim().replace(/\s+/g, ' '))
  return chars.slice(0, 88).join('') + (chars.length > 88 ? '…' : '')
}

type MainActions = {
  snapshot: Snapshot
  rows: Map<string, TimelineRow>
  requests: Map<string, TimelineRow>
  latestRequest?: string
  routedRequests: Set<string>
  retrySend: (id: string) => void
  mutate: (path: string, payload: Payload) => Promise<boolean>
  open: (id: string, recordId?: string | null) => Promise<void>
  follow: (d: Dispatch) => void
}

const MainContext = createContext<MainActions | null>(null)

function useMainActions() {
  const actions = useContext(MainContext)
  if (!actions) throw new Error('主会话未加载')
  return actions
}

function conversationLabel(item: Conversation, conversations: Conversation[]) {
  return conversations.some(c => c.id !== item.id && c.title === item.title)
    ? item.title + ' · ' + [item.created_at?.slice(0,10), item.summary?.slice(0,26) || item.id.slice(-6)].filter(Boolean).join(' · ') : item.title
}

function NativeLink({ id, label, recordId, preview = false }: { id: string; label: string; recordId?: string | null; preview?: boolean }) {
  const { snapshot, open } = useMainActions()
  return <Tip label={preview ? '进入「' + label + '」查看全文' : undefined}>
    <button type="button" className={preview ? 'pa-session-link' : 'text-left font-medium text-primary underline-offset-4 hover:underline'}
      aria-label={label} data-native-session-id={snapshot.bindings[id]} onClick={() => void open(id, recordId)}>
      {preview && <MessageSquare size={15} aria-hidden="true" />}<span>{label}</span>
      {preview && <ArrowUpRight className="pa-open-arrow" size={14} aria-hidden="true" />}
    </button>
  </Tip>
}

function Evidence({ source, label }: { source: string; label: string }) {
  const { snapshot } = useMainActions()
  const [opened, setOpened] = useState(false)
  const [row, setRow] = useState<TimelineRow | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!opened || row) return
    const controller = new AbortController()
    setError('')
    api<TimelineRow>('sources/' + encodeURIComponent(source), undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setRow(value) })
      .catch(e => { if (!controller.signal.aborted) setError(errorText(e)) })
    return () => controller.abort()
  }, [opened, row, source])
  return <div>
    <button type="button" aria-expanded={opened} className="text-left text-xs text-muted-foreground hover:underline"
      onClick={() => setOpened(!opened)}>{opened ? '收起原文' : label}</button>
    {opened && <div role="region" aria-label="引用原文" className="mt-1 border-l-2 border-border pl-3 text-sm">
      {row ? <>{row.conversation_id !== snapshot.workspace.main_id && <NativeLink id={row.conversation_id} recordId={row.id}
        label={snapshot.workspace.conversations.find(c => c.id === row.conversation_id)?.title || '打开原会话'} />}
        <p className="max-h-56 overflow-auto whitespace-pre-wrap break-words">{row.text}</p></> :
        <span role="status">{error || '读取中…'}</span>}
    </div>}
  </div>
}

function Sources({ ids }: { ids: string[] }) {
  return ids.length ? <details className="text-xs text-muted-foreground"><summary className="cursor-pointer">查看 {ids.length} 条来源</summary>
    {ids.map((id, index) => <Evidence key={id} source={id} label={'来源 ' + (index + 1)} />)}</details> : null
}

function Recap({ dispatch: d }: { dispatch: Dispatch }) {
  const { snapshot } = useMainActions()
  const [expanded, setExpanded] = useState(false)
  const recap = useMemo(() => parseRecap(d.result || '', d.sources), [d.result, d.sources])
  if (!recap) return <><AssistantMessage /><Sources ids={d.sources} /></>
  const { entries, period, note } = recap
  const topic = (entry: RecapEntry) => d.source_conversations?.[entry.source]
  return <section aria-label="会话回顾" className="pa-recap">
    <header><h2>{/周|星期/.test(d.text) ? '工作周回顾' : '工作回顾'}</h2><div className="pa-period">{period}</div></header>
    {d.topics?.map((item, index) => <section key={index} className="pa-topic">
      <h3>{item.title}</h3><p>{item.outcome}</p>
      <details className="text-xs text-muted-foreground"><summary className="cursor-pointer">{item.refs.length} 条依据</summary>
        {item.refs.map(ref => {
          const entry = entries[ref - 1]
          return entry && <Evidence key={entry.source} source={entry.source} label={entry.time + ' · ' + entry.actor + ' · 查看原文'} />
        })}
      </details></section>)}
    {!d.topics && entries.length > 0 && <p>这条回顾尚未生成事项摘要。</p>}
    {d.topics?.length === 0 && !note && <p>这段时间没有可归纳的工作事项。</p>}
    {note && <p className="text-xs text-muted-foreground">{note}</p>}
    {entries.length > 0 && <button type="button" className="text-sm font-medium text-primary hover:underline"
      aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? '收起记录' : '查看全部 ' + entries.length + ' 条记录'}</button>}
    {expanded && <div role="region" aria-label="全部回顾记录" className="space-y-3">{recapGroups.map(group => {
      const items = entries.filter(entry => entry.group === group)
      if (!items.length) return null
      return <section key={group}><h3 className="mb-1 font-medium">{group}</h3>
        <ul className="space-y-2 border-l border-border pl-3">{items.map(entry => {
          const conversation = snapshot.workspace.conversations.find(c => c.id === topic(entry) && c.id !== snapshot.workspace.main_id)
          return <li key={entry.source}>{conversation && <strong className="mr-2">{conversation.title}</strong>}
            <span className="whitespace-pre-wrap">{entry.text}</span>
            <Evidence source={entry.source} label={entry.time + ' · ' + entry.actor + ' · 查看原文'} /></li>
        })}</ul></section>
    })}</div>}
  </section>
}

function DispatchMessage() {
  const { rows, requests, latestRequest, snapshot, mutate, follow } = useMainActions()
  const messageId = useAuiState(state => state.message.id)
  const row = rows.get(messageId)
  const d = row?.dispatch
  const [mode, setMode] = useState<'title' | 'detail' | 'redirect' | 'retry' | 'target_id' | null>(null)
  const [value, setValue] = useState('')
  const [pending, setPending] = useState(false)
  if (!row || !d) return <AssistantMessage />
  const { main_id: mainId, conversations } = snapshot.workspace
  const target = conversations.find(c => c.id === d.target_id)
  const routed = Boolean(d.target_id && d.target_id !== mainId)
  const options = conversations.filter(c => !c.archived && c.id !== mainId && c.id !== d.target_id)
  const choicePath = 'requests/' + encodeURIComponent(row.request_id) + '/choice'
  const dispatchPath = 'dispatches/' + encodeURIComponent(d.id)
  const send = async (path: string, body: Payload) => {
    setPending(true)
    try {
      if (await mutate(path, { expected_version: d.version, ...body })) setMode(null)
    } finally { setPending(false) }
  }
  const choice = (body: Payload) => send(choicePath, { dispatch_id: d.id, ...body })
  const edit = (next: typeof mode) => {
    setValue(next === 'redirect' || next === 'target_id' ? options[0]?.id || '' : '')
    setMode(next)
  }
  const preview = routed ? d.result_preview || d.result : null
  const recap = !routed && d.action === 'summary' && Boolean(d.result)
  const quiet = d.status === 'completed'
  const pastFailure = d.status === 'failed' && latestRequest != null && latestRequest !== row.request_id
  const notice = !quiet && d.status !== 'queued' && d.status !== 'running' && d.error
  return <article data-dispatch-id={d.id} data-request-id={row.request_id} data-status={d.status}
    className={routed ? 'pa-reply pa-routed' : 'pa-reply'}>
    {(routed || !quiet) && <div className="pa-route-heading">
      {routed && d.target_id && <NativeLink preview id={d.target_id} recordId={d.result_id} label={target?.title || '打开二级会话'} />}
      {!quiet && <span role={pastFailure ? undefined : 'status'} className="pa-state">
        {d.error_code === 'turn_interrupted' && d.status === 'failed' ? '已中断' : stateNames[d.status] || d.status}
      </span>}
    </div>}
    {!d.result && !preview && d.text && requests.get(row.request_id)?.text !== d.text && <span className="text-xs text-muted-foreground">{d.text}</span>}
    {recap ? <Recap dispatch={d} /> : preview ? <p className="pa-preview">{resultPreview(preview)}</p> : d.result && <AssistantMessage />}
    {notice && (pastFailure ? <details className="text-xs text-muted-foreground" data-xt-past-error>
      <summary className="cursor-pointer">查看当时的错误 · <time dateTime={row.created_at}>
        {new Date(row.created_at).toLocaleString()}
      </time></summary>
      <p className="mt-1">{notice}</p>
    </details> : <p role="alert" className="text-sm text-destructive">{notice}</p>)}
    {row.artifact && <ReportFile file={row.artifact} />}
    {row.citation && <SourceNote source={row.citation} />}
    {!recap && !routed && <Sources ids={d.sources} />}
    {(!quiet || options.length > 0 || (d.result_id && target && !target.archived)) && <div className={quiet ? 'pa-actions pa-secondary-actions' : 'pa-actions'}>
    <fieldset disabled={pending} className="flex flex-wrap items-center gap-2">
      {d.result_id && target && !target.archived &&
        <button type="button" className={buttonClass} onClick={() => follow(d)}>追问此答复</button>}
      {d.status === 'clarify' && <>
        {conversations.filter(c => d.candidates.includes(c.id)).map(c =>
          <button className={buttonClass} type="button" key={c.id} onClick={() => void choice({ target_id: c.id, ...(c.archived ? {restore:true} : {}) })}>
            {c.archived ? '恢复并继续' : '选择'} {conversationLabel(c, conversations)}</button>)}
        {options.some(c => !d.candidates.includes(c.id)) && <button className={buttonClass} type="button"
          onClick={() => edit('target_id')}>另选会话</button>}
        <button className={buttonClass} type="button" onClick={() => edit('title')}>新建二级会话</button>
        <button className={buttonClass} type="button" onClick={() => edit('detail')}>补充说明</button>
      </>}
      {options.length > 0 && ['queued', 'running', 'completed', 'unknown', 'failed'].includes(d.status) &&
        <button className={buttonClass} type="button" onClick={() => edit('redirect')}>改派</button>}
      {d.status === 'confirm_redirect' && d.pending_target_id &&
        <button className={buttonClass} type="button" onClick={() => void send(dispatchPath + '/redirect',
          { target_id: d.pending_target_id!, confirm: true })}>
          确认在「{conversations.find(c => c.id === d.pending_target_id)?.title || '目标会话'}」续办</button>}
      {['failed', 'unknown'].includes(d.status) && <button className={buttonClass} type="button"
        onClick={() => d.status === 'unknown' || d.error_code === 'turn_interrupted' ? edit('retry') : void send(dispatchPath + '/retry', {})}>重试</button>}
    </fieldset></div>}
    {mode && <form className="flex flex-wrap items-center gap-2" onSubmit={e => {
      e.preventDefault()
      if (mode === 'retry') void send(dispatchPath + '/retry', {})
      else if (value.trim()) {
        if (mode === 'redirect') void send(dispatchPath + '/redirect', { target_id: value })
        else void choice({ [mode]: value.trim() })
      }
    }}>
      {mode === 'retry' ? <span className="text-xs">上次执行的结果尚未确定，重试可能重复执行。</span> :
        mode === 'redirect' || mode === 'target_id' ? <select aria-label={mode === 'redirect' ? '改派到' : '另选会话'} className={fieldClass} value={value} onChange={e => setValue(e.target.value)}>
          {options.map(c => <option key={c.id} value={c.id}>{conversationLabel(c, conversations)}</option>)}</select> :
          <input autoFocus required className={fieldClass} aria-label={mode === 'title' ? '会话名称' : '补充说明'}
            placeholder={mode === 'title' ? '会话名称' : '希望如何分派？'} value={value} onChange={e => setValue(e.target.value)} />}
      <button className={buttonClass} disabled={pending} type="submit">确认</button>
      <button className={buttonClass} type="button" onClick={() => setMode(null)}>取消</button>
    </form>}
  </article>
}

function MainUserMessage() {
  const { rows, routedRequests, retrySend } = useMainActions()
  const id = useAuiState(state => state.message.id)
  const row = rows.get(id)
  return <div data-main-user-request={row?.request_id}><UserMessage />{row && row.kind !== 'history' && !routedRequests.has(row.request_id) &&
    <span className="text-xs text-muted-foreground" role="status">{row.kind === 'failed' ? <>
      发送未确认 · {row.sendError} <button className={buttonClass} type="button" onClick={() => retrySend(row.request_id)}>重新发送</button>
    </> : row.kind === 'queued' ? '等待发送…' : row.kind === 'sending' ? '发送中…' : '正在判断会话…'}</span>}</div>
}

const messageComponents = { UserMessage: MainUserMessage, AssistantMessage: DispatchMessage, SystemMessage }
const composerState = {
  model: { canSwitch: false, model: '', provider: '' },
  tools: { enabled: false, label: '' }, voice: { enabled: false, active: false }
}

function createMainView(): SessionView & { $messages: ReturnType<typeof atom<ChatMessage[]>> } {
  const messages = atom<ChatMessage[]>([])
  const idle = atom(false)
  const empty = atom('')
  return {
    kind: 'tile', $runtimeId: atom(null), $storedId: atom(null), $messages: messages, $busy: idle,
    $awaitingResponse: idle, $messagesEmpty: computed(messages, list => !list.length),
    $lastVisibleIsUser: computed(messages, list => list.at(-1)?.role === 'user'),
    $turnStartedAt: atom(null), $cwd: empty, $model: empty, $provider: empty, $fast: idle,
    $reasoningEffort: empty, $reasoningEffortPending: idle, $reasoningEffortWire: empty
  }
}

function DestinationPicker({ choices, target, onTarget, reply, onCancelReply }: {
  choices: { id: string; label: string }[]
  target: string
  onTarget: (id: string) => void
  reply: string | null
  onCancelReply: () => void
}) {
  const current = choices.find(c => c.id === target)
  return <div className="pa-destination" data-targeted={Boolean(reply || target) || undefined}>
    <GitBranch size={15} aria-hidden="true" />
    {reply ? <>
      <span title={reply}>追问 · {reply}</span>
      <button type="button" aria-label="取消追问" onClick={onCancelReply}><X size={14} /></button>
    </> : <>
      <label className="pa-target-choice">
        <span aria-hidden="true">{target ? current?.label || '请重新选择' : '自动分派'}</span>
        <ChevronDown size={13} aria-hidden="true" />
        <select aria-label="消息去向" value={target} onChange={e => onTarget(e.target.value)}>
          <option value="">自动分派</option>
          {target && !current && <option value={target}>目标已归档，请重新选择</option>}
          {choices.map(c => <option key={c.id} value={c.id}>{c.label}</option>)}
        </select>
      </label>
      {target && <button type="button" aria-label="切回自动分派" onClick={() => onTarget('')}><X size={14} /></button>}
    </>}
  </div>
}

function MainChat({ snapshot, cache, refresh, report }: { snapshot: Snapshot; cache: MainCache; refresh: () => void; report: (error: string) => void }) {
  const navigate = useNavigate()
  const { workspace } = snapshot
  const mainId = workspace.main_id
  const file = useWorkFile(mainId, !!workspace.work_tools, workspace.work_capabilities?.sources, workspace.work_capabilities?.library)
  const outbox = outboxFor(cache, mainId)
  const transcript = useRef<HTMLDivElement>(null)
  const [jump,setJump] = useState('')
  useSearchTarget('main',({owner,target})=>{
    if (target.type === 'main' && owner === mainId) setJump(target.record)
  })
  useEffect(()=>{
    if (!jump) return
    const controller = new AbortController()
    const frame = requestAnimationFrame(()=>{
      const viewport = transcript.current?.querySelector<HTMLElement>('[data-slot="aui_thread-viewport"]')
      if (!viewport) return
      const locate = () => {
        if (controller.signal.aborted) return
        const node = Array.from(viewport.querySelectorAll<HTMLElement>('[data-message-id]'))
          .find(n=>n.dataset.messageId===jump)
        if (!node) return false
        node.scrollIntoView?.({block:'center'})
        if (!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches)
          node.animate?.([{backgroundColor:'var(--xt-active)'},{backgroundColor:'transparent'}],{duration:1600})
        setJump('')
        return true
      }
      if (locate()) return
      const detail: TimelineRevealRequest={id:jump,signal:controller.signal,complete:()=>requestAnimationFrame(locate)}
      viewport.dispatchEvent(new CustomEvent(TIMELINE_REVEAL_EVENT,{detail}))
    })
    const stop=setTimeout(()=>setJump(''),4500)
    return ()=>{cancelAnimationFrame(frame);controller.abort();clearTimeout(stop)}
  },[jump])
  const pending = useStore(outbox.entries)
  const rows = useMemo(() => {
    if (!pending.length) return snapshot.rows
    const confirmed = new Set(snapshot.rows.filter(r => r.role === 'user').map(r => r.request_id))
    return snapshot.rows.concat(pending.filter(entry => !confirmed.has(entry.payload.client_request_id)).map(entry => ({
      id: 'local-' + entry.payload.client_request_id, request_id: entry.payload.client_request_id, conversation_id: mainId,
      created_at: entry.createdAt, role: 'user', kind: entry.status, text: entry.payload.text, sendError: entry.error
    })))
  }, [snapshot.rows, pending, mainId])
  const surfaceId = useId()
  const [target, setTarget] = useState('')
  const [reply, setReply] = useState<Dispatch | null>(null)
  const inFlight = useRef(new Map<string, string>())
  const view = useMemo(createMainView, [])
  const scope = useMemo(() => ({
    $awaitingInput: atom(false), $messages: view.$messages, target: surfaceId, attachments: createComposerAttachmentScope()
  }), [surfaceId, view])
  const messages = useMemo(() => mainChatMessages(rows, mainId, view.$messages.get()), [rows, mainId, view])
  const rowsById = useMemo(() => new Map(rows.map(row => [row.id, row])), [rows])
  const requests = useMemo(() => new Map(rows.filter(row => row.role === 'user').map(row => [row.request_id, row])), [rows])
  const routedRequests = useMemo(() => new Set(rows.filter(row => row.dispatch).map(row => row.request_id)), [rows])
  useEffect(() => { view.$messages.set(messages) }, [messages, view])
  const active = useMemo(() => {
    const titles = new Map<string, number>()
    for (const c of workspace.conversations) titles.set(c.title, 1 + (titles.get(c.title) || 0))
    return workspace.conversations.filter(c => !c.archived && c.id !== mainId)
      .map(c => ({ id: c.id, label: titles.get(c.title) === 1 ? c.title : conversationLabel(c, workspace.conversations) }))
  }, [workspace.conversations, mainId])
  const submit = (value: string) => {
    const text = value.trim()
    if (!text) return false
    const payload: OutgoingRequest['payload'] = { entry_id: mainId, client_request_id: crypto.randomUUID(), text,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' }
    if (reply?.result_id) payload.reply_to = reply.result_id
    else if (target) payload.target_id = target
    if (file.error) { report(file.error); return false }
    if (file.work) payload.work=file.work
    try {
      outbox.enqueue({ payload, createdAt: new Date().toISOString(), status: 'queued' })
    } catch {
      report('无法保存待发送消息，请保留草稿后重试。')
      return false
    }
    setReply(null)
    file.clear()
    report('')
    requestAnimationFrame(() => requestScrollToBottom(surfaceId))
    void deliverQueued(cache, mainId)
    return true
  }
  // A server receipt replaces a local row with a different record id. Reconcile
  // the full visible chain so retired drafts cannot become alternate branches.
  const messageRepository = useRuntimeMessageRepository(messages)
  const runtime = useIncrementalExternalStoreRuntime<ThreadMessage>({
    messageRepository, isRunning: false,
    onNew: async message => {
      const text = message.content.flatMap(part => part.type === 'text' ? [part.text] : []).join('\n')
      await submit(text)
    }
  })
  const actions: MainActions = {
    snapshot, rows: rowsById, requests, routedRequests, latestRequest: rows.findLast(r => r.role === 'user')?.request_id,
    retrySend: id => {
      try { outbox.update(id, 'queued'); void deliverQueued(cache, mainId) }
      catch (error) { report(errorText(error)) }
    },
    mutate: async (path, payload) => {
      const token = JSON.stringify([path, payload])
      const key = inFlight.current.get(token) || crypto.randomUUID()
      inFlight.current.set(token, key)
      try {
        await api(path, { ...payload, idempotency_key: key })
        inFlight.current.delete(token)
        report('')
        refresh()
        return true
      } catch (e) {
        if (e instanceof CloudError && e.status === 409) { inFlight.current.delete(token); refresh() }
        report(errorText(e))
        return false
      }
    },
    open: async (id, recordId) => {
      try {
        await openCloudConversation(navigate, id, recordId)
      } catch (e) { report(errorText(e)) }
    },
    follow: d => { setReply(d); setTarget('') }
  }
  return <MainContext.Provider value={actions}><SessionViewProvider value={view}><ComposerScopeProvider value={scope}>
    <ComposerSurfaceProvider value={surfaceId}><AssistantRuntimeProvider runtime={runtime}>
      <div data-chat-surface="" data-composer-surface-id={surfaceId} data-composer-target={surfaceId}
        className="pa-chat relative isolate flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-(--ui-chat-surface-background)">
        <header className="pa-header"><h1>{title}</h1>
          {restrictedCloudRelay() && <Tip label="查看审批与活动">
            <button type="button" className="pa-policy" aria-label="查看外发审批与活动"
              onClick={() => navigateToWorkspacePage(navigate, securityPath)}>
              <ShieldCheck size={15} aria-hidden="true" />
              <span>{workspace.work_tools ? '外发需逐次批准' : '仅模拟外发'}</span>
            </button>
          </Tip>}
        </header>
        <CloudSecurityNotice open={() => navigateToWorkspacePage(navigate, securityPath)} />
        <div data-slot="composer-bounds" data-xt-empty={messages.length === 0 || undefined} className="relative flex min-h-0 flex-1 flex-col overflow-hidden">
          <div className="pa-transcript min-h-0 flex-1" ref={transcript}>
            <ThreadMessageList nativeCloudResults={false} components={messageComponents} clampToComposer={false} sessionKey={mainId}
              emptyPlaceholder={<div className="pa-empty"><img src="./xiaotuan.png" alt="" draggable={false} />
                <h2>今天有什么想交给小团？</h2></div>} />
          </div>
          <div role="region" className="pa-composer" aria-label="主会话消息输入">
            {/* The product ID scopes the draft. This routing surface has no native session of its own. */}
            <ChatBar state={composerState} busy={false} disabled={false} freshDraftKey={mainId}
              gateway={null} onCancel={() => {}} onSubmit={submit}
              workControls={<div className="pa-work-controls">
                {file.controls}
                <DestinationPicker choices={active} target={target} onTarget={setTarget}
                  reply={reply ? workspace.conversations.find(c => c.id === reply.target_id)?.title || '原会话' : null}
                  onCancelReply={() => setReply(null)} />
                {nativeManagement() && <CloudModelPicker mainId={mainId} />}
              </div>} />
          </div>
        </div>
      </div>
    </AssistantRuntimeProvider></ComposerSurfaceProvider>
  </ComposerScopeProvider></SessionViewProvider></MainContext.Provider>
}

function errorText(e: unknown) { return e instanceof Error ? e.message : '连接失败，请重试。' }

let knownBindings: Bindings | null = null
function publishMainBinding(id: string, bindings: Bindings) {
  $privateMainSessionId.set(bindings[id] || null)
  const previous = knownBindings
  knownBindings = bindings
  if (!previous || Object.keys(previous).length !== Object.keys(bindings).length ||
      Object.keys(bindings).some(key => previous[key] !== bindings[key])) notifySessionsChanged()
}

// Resolve the private gateway row even on a deep link or a restored child tab.
// A new account can be summary-only, with no native main until its first direct
// answer. The normal gateway's session-list event then triggers another lookup.
function watchMainBinding() {
  knownBindings = null
  $privateMainSessionId.set(undefined)
  let pending = false
  let dirty = false
  let disposed = false
  let generation = 0
  let retry: ReturnType<typeof setTimeout> | undefined
  const controller = new AbortController()
  async function resolve() {
    if (disposed) return
    if (pending) { dirty = true; return }
    dirty = false
    clearTimeout(retry)
    pending = true
    const current = generation
    try {
      const workspace = await api<Workspace>('workspace/open', {}, controller.signal)
      if (disposed || current !== generation) return
      const { bindings } = await api<{ bindings: Bindings }>('native/bindings', undefined, controller.signal)
      if (!disposed && current === generation) {
        publishMainBinding(workspace.main_id, bindings)
        publishDirectory(workspace, bindings)
      }
    } catch (e) {
      if (!disposed && current === generation && e instanceof CloudError && [401,403].includes(e.status)) resetCloudDirectory()
    } finally {
      pending = false
      if (!disposed) retry = setTimeout(resolve, dirty ? 80 : workspaceInterval())
    }
  }
  const unsubscribe = $sessionsChangeTick.listen(() => void resolve())
  const unrefresh = $directoryRefresh.listen(() => void resolve())
  const change = (event: Event) => {
    if ((event as CustomEvent).detail?.reset) {
      // A restored workspace can have a smaller cursor. Ignore all responses
      // still in flight from the previous timeline, including the unread map.
      generation++
      resetCloudDirectory()
    }
    void resolve()
  }
  window.addEventListener('pa-platform-change', change)
  void resolve()
  return () => {
    window.removeEventListener('pa-platform-change', change)
    disposed = true; controller.abort(); clearTimeout(retry); unsubscribe(); unrefresh(); resetCloudDirectory()
  }
}

function workspaceInterval() {
  if (document.documentElement.dataset.paEvents === 'online') return document.hidden ? 60000 : 18000
  return document.hidden ? 11000 : 2200
}

export function CloudWorkspace() {
  const scope = useStore(mainScope)
  const bridge = currentBridge()
  return <MainWorkspaceView key={scope} cache={cacheFor(bridge, scope)} />
}

function MainWorkspaceView({ cache }: { cache: MainCache }) {
  const snapshot = useStore(cache.snapshot)
  const [loadError, setLoadError] = useState('')
  const [actionError, setActionError] = useState('')
  const refresh = useCallback(() => cache.receipts.set(cache.receipts.get() + 1), [cache])
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let running = false
    let dirty = false
    let reset = false
    const poll = async () => {
      if (controller.signal.aborted) return
      if (running) { dirty = true; return }
      clearTimeout(timer)
      running = true
      dirty = false
      const rebuild = reset
      reset = false
      try {
        const workspace = await api<Workspace>('workspace/open', {}, controller.signal)
        if (controller.signal.aborted || reset) return
        const prev = cache.snapshot.get()
        if (prev && prev.workspace.main_id !== workspace.main_id) {
          cache.snapshot.set(null)
        }
        if (rebuild || !prev || prev.workspace.main_id !== workspace.main_id || prev.workspace.cursor !== workspace.cursor ||
            JSON.stringify(prev.workspace.conversations) !== JSON.stringify(workspace.conversations)) {
          const [rows, { bindings }] = await Promise.all([
            readMainTimeline(workspace.main_id, controller.signal),
            api<{ bindings: Bindings }>('native/bindings', undefined, controller.signal)
          ])
          if (controller.signal.aborted || reset) return
          const latest = cache.snapshot.get()
          if (!rebuild && latest !== prev && latest?.workspace.main_id === workspace.main_id &&
              latest.workspace.cursor > workspace.cursor) return
          const next = { workspace, bindings, rows }
          publishMainBinding(workspace.main_id, bindings)
          publishDirectory(workspace,bindings)
          const box = outboxFor(cache, workspace.main_id)
          box.reconcile(new Set(rows.filter(r => r.role === 'user').map(r => r.request_id)))
          cache.snapshot.set(next)
        }
        void deliverQueued(cache, workspace.main_id)
        setLoadError('')
      } catch (e) {
        if (!controller.signal.aborted && !reset) {
          if (rebuild) reset = true
          if (e instanceof CloudError && (e.status === 401 || e.status === 403)) {
            cache.snapshot.set(null)
          }
          setLoadError(errorText(e))
        }
      }
      finally {
        running = false
        if (!controller.signal.aborted) timer = setTimeout(poll, dirty ? 80 : workspaceInterval())
      }
    }
    const onEvent = (event: Event) => {
      if ((event as CustomEvent).detail?.reset) reset = true
      void poll()
    }
    const unlisten = cache.receipts.listen(() => void poll())
    window.addEventListener('pa-platform-change', onEvent)
    void poll()
    return () => {
      window.removeEventListener('pa-platform-change', onEvent)
      unlisten()
      controller.abort()
      clearTimeout(timer)
    }
  }, [cache])
  return <section aria-label={title} className="flex size-full min-h-0 min-w-0 flex-col">
    {(loadError || actionError) && <div role="alert" className="flex items-center gap-3 px-5 py-2 text-sm">
      {actionError || loadError}
      <button className={buttonClass} type="button" onClick={() => { setActionError(''); refresh() }}>刷新</button>
    </div>}
    {snapshot ? <MainChat key={snapshot.workspace.main_id} snapshot={snapshot} cache={cache} refresh={refresh} report={setActionError} /> :
      !loadError && <div role="status" className="m-auto text-sm">正在读取主会话…</div>}
  </section>
}

function CloudAssistantPage({ section }: { section: (typeof assistantSections)[number] }) {
  const navigate = useNavigate()
  const mainId = useStore($directory)?.workspace.main_id
  const [error, setError] = useState('')
  async function open(id: string, recordId?: string) {
    setError('')
    try {
      await openCloudConversation(navigate, id, recordId)
    } catch (e) {
      setError(errorText(e))
    }
  }
  return <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
    {error && <div className="border-b border-destructive/30 px-4 py-2 text-sm text-destructive" role="alert">{error}</div>}
    <AssistantPanel section={section} open={open} mainId={mainId} />
  </div>
}

export function registerCloudWorkspace() {
  let stopWatching = watchMainBinding()
  let stopSecurity = startCloudSecurityPolling()
  let stopNative = startNativeRequests()
  const unscope = mainScope.listen(() => {
    stopWatching(); stopSecurity(); stopNative()
    stopWatching = watchMainBinding()
    stopSecurity = startCloudSecurityPolling()
    stopNative = startNativeRequests()
  })
  const dispose = registry.registerMany([
    { id: 'personal-agent-page', area: 'routes', title, data: { path: route }, render: () => <CloudWorkspace /> },
    { id: 'personal-agent-directory', area: 'routes', title: '全部会话', data: { path: directoryRoute }, render: () => <CloudDirectoryPage /> },
    { id: 'personal-agent-security', area: 'routes', title: securityTitle, data: { path: securityPath }, render: () => <SecurityWorkspace /> },
    ...assistantSections.map(section => ({ id: 'personal-agent-' + section.id, area: 'routes', title: section.label,
      data: { path: section.path }, render: () => <CloudAssistantPage key={section.id} section={section} /> })),
    { id: 'personal-agent-main-row', area: 'sidebar.sessions.header', title: '个人助理', render: () => <AssistantNavigation /> }
  ])
  if (!location.hash || location.hash === '#/') location.hash = route
  return () => { unscope(); stopWatching(); stopSecurity(); stopNative(); dispose(); $privateMainSessionId.set(null) }
}

function SecurityWorkspace() {
  const scope = useStore(mainScope)
  return <CloudSecurityPage key={scope} />
}

const assistantIcons = {
  'comment-discussion': MessagesSquare, checklist: CalendarCheck2, graph: ChartNoAxesColumn,
  book: BookOpen, bell: Bell, shield: ShieldCheck
} as const
const assistantLinks = [{ path: route, label: title, icon: 'comment-discussion' }, ...assistantSections]

function AssistantNavigation() {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const { enabled, count } = useStore($cloudSecurity)
  const nativeCount = useStore($nativeRequests).pending.length
  const pending = count + nativeCount
  const links = enabled || nativeCount ? [...assistantLinks, { path: securityPath, label: pending ? securityTitle + '（' + pending + '）' : securityTitle, icon: 'shield' }] : assistantLinks
  return <nav aria-label="个人助理" className="pa-sidebar-nav">
    {links.map(link => {
      const Icon = assistantIcons[link.icon as keyof typeof assistantIcons] || MessageSquare
      return <SidebarRowShell className="pa-sidebar-row" key={link.path}>
        <SidebarRowBody type="button" aria-current={pathname === link.path ? 'page' : undefined}
          data-personal-agent-main-row={link.path === route ? '' : undefined}
          onClick={() => { cancelPendingOpen(); navigateToWorkspacePage(navigate, link.path) }}>
          <SidebarRowLead><Icon size={17} strokeWidth={1.7} aria-hidden="true" /></SidebarRowLead>
          <SidebarRowLabel>{link.label}</SidebarRowLabel>
        </SidebarRowBody>
      </SidebarRowShell>
    })}
  </nav>
}
