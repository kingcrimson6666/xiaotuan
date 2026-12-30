import { useStore } from '@nanostores/react'
import { atom } from 'nanostores'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router'

import { openSession } from '@/app/open-session'
import { navigateToWorkspacePage } from '@/app/routes'
import { SidebarSessionsSection } from '@/app/chat/sidebar/sessions-section'
import { $pinnedSessionIds } from '@/store/layout'
import { notifyError } from '@/store/notifications'
import { $gatewayState, sessionPinId } from '@/store/session'
import type { SessionInfo } from '@/types/hermes'
import { dismissWorkspaceSearch } from './cloud-search-state'
import { $cloudWorkspaceId } from './cloud-model-scope'
import { api, type Bindings, type Conversation, type Workspace } from './cloud-api'

export const directoryRoute = '/personal-agent-directory'
export interface Directory {
  workspace: Workspace
  bindings: Bindings
}
export const $directory = atom<Directory | null>(null)

// A native session can be open before the Hermes recents cache has a row.
// Use the same binding as the sidebar. Never substitute a title by list index.
export function boundConversationTitle(directory: Directory | null, sessionId: string | null) {
  if (!directory || !sessionId) return ''
  const { workspace, bindings } = directory
  return workspace.conversations.find(c => c.id !== workspace.main_id && bindings[c.id] === sessionId)?.title || ''
}
const $openingReads = atom(new Map<string, number>())
const $waitingForNative = atom(false)
let cancelPending: (() => void) | undefined
let navigationIntent = 0
function requiresNativeConnection() {
  return !!document.documentElement.dataset.paEvents && $gatewayState.get() !== 'open'
}

// Workspace notifications and the Hermes RPC socket reconnect separately.
// Keep only the last navigation intent, never queue a prompt or mark a result
// as read until the native route is usable.
export function cancelPendingOpen() { navigationIntent++; cancelPending?.() }
export function whenNativeReady(action: () => void) {
  cancelPendingOpen()
  if (!requiresNativeConnection()) { action(); return }
  const scope = $directory.get()?.workspace.main_id
  const locationKey = window.location.href
  $waitingForNative.set(true)
  const unlisten = $gatewayState.listen(state => {
    if (state !== 'open') return
    release()
    if (scope === $directory.get()?.workspace.main_id && locationKey === window.location.href) action()
  })
  const timeout = setTimeout(() => {
    release()
    notifyError(new Error('会话连接仍未恢复，请稍后再试。'), '打开会话')
  }, 30000)
  function release() {
    clearTimeout(timeout)
    unlisten()
    window.removeEventListener('hashchange', release)
    window.removeEventListener('popstate', release)
    $waitingForNative.set(false)
    cancelPending = undefined
  }
  cancelPending = release
  window.addEventListener('hashchange', release)
  window.addEventListener('popstate', release)
}

function readKey(mainId: string, cid: string) {
  return JSON.stringify([mainId, cid])
}

function isUnread(row: Conversation, mainId: string, reads: Map<string, number>) {
  const opening = reads.get(readKey(mainId, row.id))
  return row.unread && (!opening || (row.latest_result_seq || 0) > opening)
}

// Snapshot the result at click time. A newer reply must outlive a slow receipt.
export function readOnOpen(cid: string, clicked?: Conversation) {
  const workspace = $directory.get()?.workspace
  const row = clicked || workspace?.conversations.find(c => c.id === cid)
  const seq = row?.latest_result_seq
  if (!workspace || cid === workspace.main_id || !row?.unread || !seq) return
  const key = readKey(workspace.main_id, cid)
  if (($openingReads.get().get(key) || 0) >= seq) return
  $openingReads.set(new Map($openingReads.get()).set(key, seq))
  void api('conversations/' + encodeURIComponent(cid) + '/read', { result_seq: seq })
    .then(refreshDirectory)
    .catch(() => {
      if ($openingReads.get().get(key) !== seq) return
      const next = new Map($openingReads.get())
      next.delete(key)
      $openingReads.set(next)
      refreshDirectory()
    })
}
export const $directoryRefresh = atom(0)
export const $resultAnchor = atom<{ cid: string; recordId: string } | null>(null)
export function refreshDirectory() {
  $directoryRefresh.set($directoryRefresh.get() + 1)
}

export async function openCloudConversation(
  navigate: ReturnType<typeof useNavigate>, id: string, recordId?: string | null, selected?: Conversation
) {
  const clicked = selected || $directory.get()?.workspace.conversations.find(row => row.id === id)
  const locationKey = window.location.href
  const mainId = $directory.get()?.workspace.main_id
  const defer = () => whenNativeReady(() => {
    void resolve().catch(error => notifyError(error, '打开会话'))
  })
  async function resolve() {
    const intent = navigationIntent
    const current = () => intent === navigationIntent && window.location.href === locationKey &&
      (!mainId || $directory.get()?.workspace.main_id === mainId)
    // Resolve only after reconnect. Compression can rotate the binding while
    // offline. A late response must never hijack the user's next navigation.
    let data: { bindings: Bindings }
    try {
      data = await api<{ bindings: Bindings }>('native/bindings')
    } catch (e) {
      if (!current()) return
      if (requiresNativeConnection()) { defer(); return }
      throw e
    }
    if (!current()) return
    if (requiresNativeConnection()) { defer(); return }
    const native = data.bindings[id]
    if (!native) throw new Error('此会话尚未在 Hermes 建立，请稍后重试。')
    $resultAnchor.set(recordId ? { cid: id, recordId } : null)
    openSession(native, navigate, 'main')
    if (clicked) readOnOpen(id, clicked)
  }
  if (requiresNativeConnection()) { defer(); return }
  cancelPendingOpen()
  await resolve()
}

export function resetCloudDirectory() {
  dismissWorkspaceSearch()
  cancelPendingOpen()
  $directory.set(null)
  $cloudWorkspaceId.set(undefined)
  $resultAnchor.set(null)
  $openingReads.set(new Map())
}

export function publishDirectory(workspace: Workspace, bindings: Bindings) {
  $cloudWorkspaceId.set(workspace.main_id)
  // Older product gateways keep their original native list.
  if (!workspace.recent_ids) return
  const previous = $directory.get()
  if (previous?.workspace.main_id === workspace.main_id && previous.workspace.cursor > workspace.cursor) return
  if (JSON.stringify(previous) !== JSON.stringify({ workspace, bindings })) $directory.set({ workspace, bindings })
  const reads = $openingReads.get()
  if (reads.size) {
    const pending = new Map<string, number>()
    for (const row of workspace.conversations) {
      const key = readKey(workspace.main_id, row.id)
      const seq = reads.get(key)
      if (seq && (row.read_seq || 0) < seq) pending.set(key, seq)
    }
    if (pending.size !== reads.size) $openingReads.set(pending)
  }
}

function nativeRow(row: Conversation, nativeId: string, cached?: SessionInfo): SessionInfo {
  const started_at = Date.parse(row.created_at || '') / 1000 || 0
  const last_active = Date.parse(row.last_reply_at || '') / 1000 || started_at
  return {
    ended_at: null,
    input_tokens: 0,
    output_tokens: 0,
    message_count: 0,
    model: null,
    source: 'desktop',
    tool_call_count: 0,
    is_active: false,
    ...cached,
    id: nativeId,
    title: row.title,
    preview: row.summary,
    started_at,
    last_active,
    archived: row.archived,
    unread: row.unread,
    cloudResultUnread: row.unread,
    cloudNeedsAttention: row.needs_attention,
    parent_session_id: null,
    _branched_from: null
  }
}

export function directorySessions({ workspace, bindings }: Directory, cached: ReadonlyMap<string, SessionInfo>, reads = $openingReads.get()) {
  const records = new Map(workspace.conversations.map((c) => [c.id, c]))
  const materialize = (ids: string[]) =>
    ids.flatMap((id) => {
      const row = records.get(id)
      const native = bindings[id] || id
      if (!row || row.archived || id === workspace.main_id) return []
      return [nativeRow({ ...row, unread: isUnread(row, workspace.main_id, reads) }, native, cached.get(native))]
    })
  const pins = new Set(workspace.pinned_ids)
  return {
    pins: materialize([...pins]),
    recent: materialize((workspace.recent_ids || []).filter((id) => !pins.has(id)))
  }
}

export function readVisibleResults(ids: ReadonlyMap<string, number>, visible: Iterable<string>, foreground: boolean) {
  let seq = 0
  if (foreground) for (const key of visible) seq = Math.max(seq, ids.get(key) || 0)
  return seq
}

function ErrorLine({ error }: { error: string }) {
  return error ? (
    <p role="alert" className="p-2 text-xs text-destructive">
      {error}
    </p>
  ) : null
}
const fail = (error: unknown) => (error instanceof Error ? error.message : '读取失败，请重试。')
const button = 'rounded-md px-2 py-1 text-xs hover:bg-accent disabled:opacity-40'

function SearchList({ query, compact = false }: { query: string; compact?: boolean }) {
  const directory = useStore($directory)
  const reads = useStore($openingReads)
  const navigate = useNavigate()
  const [page, setPage] = useState(0)
  const [data, setData] = useState<{ conversations: Conversation[]; total: number } | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const limit = compact ? 12 : 25
  useEffect(() => {
    const controller = new AbortController()
    setData(null)
    setError('')
    api<{ conversations: Conversation[]; total: number }>(
      'conversations/search?' +
        new URLSearchParams({
          q: query,
          offset: String(page * limit),
          limit: String(limit)
        }),
      undefined,
      controller.signal
    )
      .then(setData)
      .catch((e) => {
        if (!controller.signal.aborted) setError(fail(e))
      })
    return () => controller.abort()
  }, [query, page, limit, revision, directory?.workspace.cursor])
  async function open(row: Conversation) {
    try {
      await openCloudConversation(navigate, row.id, row.result_record_id, row)
    } catch (e) {
      setError(fail(e))
    }
  }
  async function restore(row: Conversation) {
    try {
      await api(
        'conversations/' + encodeURIComponent(row.id),
        { archived: false, expected_version: row.version! },
        undefined,
        'PATCH'
      )
      setRevision((n) => n + 1)
      refreshDirectory()
    } catch (e) {
      setError(fail(e))
    }
  }
  return (
    <div className="min-h-0 overflow-y-auto">
      {data?.conversations.map((row) => (
        <div className="flex items-center gap-1 border-b border-border/40" key={row.id}>
          <button
            type="button"
            onClick={() => void open(row)}
            className="min-w-0 flex-1 rounded-md p-2 text-left hover:bg-accent"
          >
            <span className="flex items-center gap-2 text-sm">
              {isUnread(row, directory?.workspace.main_id || '', reads) && <ResultDot />}
              {row.title}
              {row.archived && <small>已归档</small>}
            </span>
            <small className="block truncate text-muted-foreground">
              {(row.last_reply_at || row.created_at || '').slice(0, 10)} · {row.summary}
            </small>
          </button>
          {row.archived && (
            <button className={button} type="button" onClick={() => void restore(row)}>
              恢复
            </button>
          )}
        </div>
      ))}
      {!data && !error && (
        <p role="status" className="p-2 text-sm">
          读取中…
        </p>
      )}
      {data?.total === 0 && <p className="p-2 text-sm">没有匹配的会话</p>}
      <ErrorLine error={error} />
      {error && (
        <button className={button} onClick={() => setRevision((n) => n + 1)}>
          重试
        </button>
      )}
      {data && (page > 0 || (page + 1) * limit < data.total) && (
        <div className="flex items-center gap-2 py-2">
          <button className={button} disabled={!page} onClick={() => setPage((n) => n - 1)}>
            上一页
          </button>
          <span className="text-xs">
            {page + 1} / {Math.ceil(data.total / limit)}
          </span>
          <button className={button} disabled={(page + 1) * limit >= data.total} onClick={() => setPage((n) => n + 1)}>
            下一页
          </button>
        </div>
      )}
    </div>
  )
}

export function ResultDot() {
  return (
    <span aria-label="有未读答复" title="有未读答复" className="inline-block size-2 shrink-0 rounded-full bg-black dark:ring-1 dark:ring-white/70" />
  )
}

export function CloudDirectoryPage() {
  const [query, setQuery] = useState('')
  return (
    <section className="mx-auto flex h-full w-full max-w-3xl flex-col gap-3 p-5">
      <h1 className="font-semibold">全部会话</h1>
      <input
        aria-label="搜索标题或消息"
        placeholder="搜索标题或消息"
        className="rounded-md border px-3 py-2"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <SearchList key={query} query={query} />
    </section>
  )
}

interface SidebarProps {
  directory: Directory
  cached: Map<string, SessionInfo>
  query: string
  active: string | null
  onResumeSession: (id: string, row?: SessionInfo) => void
  onArchiveSession: (id: string) => void
  onDeleteSession: (id: string) => void
  onBranchSession?: (id: string, profile?: string) => void
  onToggleUnread: (id: string) => void
}

export function CloudSidebar({ directory, cached, query, active, onResumeSession, ...actions }: SidebarProps) {
  const navigate = useNavigate()
  const waiting = useStore($waitingForNative)
  const nativeState = useStore($gatewayState)
  const { workspace, bindings } = directory
  const reads = useStore($openingReads)
  const groups = useMemo(() => directorySessions(directory, cached, reads), [directory, cached, reads])
  const logical = (id: string) =>
    workspace.conversations.find((c) => {
      const native = bindings[c.id] || c.id
      const row = cached.get(native)
      return native === id || (row && sessionPinId(row) === id)
    })
  const [saving, setSaving] = useState(false)
  async function savePins(ids: string[], initialize = false) {
    if (saving) return
    setSaving(true)
    try {
      await api('workspace/pins', { ids, ...(initialize ? { initialize_only: true } : {}) })
      refreshDirectory()
    } catch (e) {
      notifyError(e, '置顶顺序保存失败')
    } finally {
      setSaving(false)
    }
  }
  const oldPins = useStore($pinnedSessionIds)
  useEffect(() => {
    if (workspace.pins_initialized !== false || workspace.pinned_ids?.length || !Object.keys(bindings).length) return
    const ids = [...new Set([...oldPins, ...[...cached.values()].filter((row) => row.pinned).map((row) => row.id)])]
    const found = [
      ...new Set(ids.map((id) => logical(id)?.id).filter((id): id is string => !!id && id !== workspace.main_id))
    ]
    if (found.length) void savePins(found, true)
  }, [workspace, bindings, cached, oldPins])
  function togglePin(id: string) {
    const row = logical(id)
    if (!row) return
    const pins = workspace.pinned_ids || []
    void savePins(pins.includes(row.id) ? pins.filter((cid) => cid !== row.id) : [...pins, row.id])
  }
  const props = {
    ...actions,
    activeSessionId: active,
    onTogglePin: togglePin,
    onResumeSession: (id: string, session?: SessionInfo) => {
      const row = logical(id)
      if (row && !bindings[row.id]) {
        notifyError(new Error('原生会话正在建立，请稍后重试。'), '打开会话')
        return
      }
      whenNativeReady(() => {
        $resultAnchor.set(row?.result_record_id ? { cid: row.id, recordId: row.result_record_id } : null)
        if (row) readOnOpen(row.id, row)
        onResumeSession(id, session)
      })
    },
    preserveOrder: true,
    onToggle: () => {},
    collapsible: false,
    open: true,
    emptyState: null
  }
  return (
    <div className="min-h-0 flex-1 overflow-y-auto" data-pa-native-state={nativeState}>
      {waiting && <p role="status" className="px-3 py-1 text-xs text-muted-foreground">正在恢复会话连接…</p>}
      {query ? (
        <SearchList key={query} query={query} compact />
      ) : (
        <>
          {groups.pins.length > 0 && (
            <SidebarSessionsSection
              {...props}
              label="置顶"
              sessions={groups.pins}
              pinned
              sortable={groups.pins.length > 1}
              onReorderSessions={(ids) => void savePins(ids.map((id) => logical(id)!.id))}
            />
          )}
          <SidebarSessionsSection {...props} label="最近会话" sessions={groups.recent} pinned={false} />
        </>
      )}
      <button className={button} type="button" onClick={() => navigateToWorkspacePage(navigate, directoryRoute)}>
        全部会话
      </button>
    </div>
  )
}
