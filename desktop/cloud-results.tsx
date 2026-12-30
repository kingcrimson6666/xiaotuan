import { NoticeActions } from './cloud-assistant'
import { ReportFile, SourceNote } from './cloud-files'
import { useStore } from '@nanostores/react'
import { type RefObject, useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router'

import { useSessionView } from '@/app/chat/session-view'
import { openSession } from '@/app/open-session'
import { TIMELINE_REVEAL_EVENT, type TimelineRevealRequest } from '@/components/assistant-ui/thread/timeline-data'
import { api, parseRecap, readMainTimeline, type TimelineRow } from './cloud-api'
import { $directory, $resultAnchor, readOnOpen, readVisibleResults, refreshDirectory } from './cloud-inbox'

function SourceExcerpt({ id, index }: { id: string; index: number }) {
  const [opened, setOpened] = useState(false)
  const [row, setRow] = useState<TimelineRow | null>(null)
  const [error, setError] = useState('')
  const navigate = useNavigate()
  const directory = useStore($directory)
  useEffect(() => {
    if (!opened || row) return
    const controller = new AbortController()
    setError('')
    api<TimelineRow>('sources/' + encodeURIComponent(id), undefined, controller.signal)
      .then(setRow)
      .catch((e) => {
        if (!controller.signal.aborted) setError(String(e))
      })
    return () => controller.abort()
  }, [opened, row, id])
  const native = row && directory?.bindings[row.conversation_id]
  return (
    <div className="my-1">
      <button type="button" className="text-xs text-primary" aria-expanded={opened} onClick={() => setOpened(!opened)}>
        来源 {index + 1}
      </button>
      {opened && (
        <div className="border-l pl-2 text-sm">
          {error ||
            (row ? (
              <>
                {native && (
                  <button
                    type="button"
                    className="text-primary"
                    onClick={() => {
                      $resultAnchor.set({ cid: row.conversation_id, recordId: row.id })
                      readOnOpen(row.conversation_id)
                      openSession(native, navigate, 'main')
                    }}
                  >
                    {directory?.workspace.conversations.find((c) => c.id === row.conversation_id)?.title || '原会话'} ↗
                  </button>
                )}
                <p className="whitespace-pre-wrap">{row.text}</p>
              </>
            ) : (
              '读取中…'
            ))}
        </div>
      )}
    </div>
  )
}

function StoredReport({ row }: { row: TimelineRow }) {
  const [showSources, setShowSources] = useState(false)
  const dispatch = row.dispatch
  const result = dispatch?.result || row.text
  const sources = dispatch?.sources || []
  const recap = parseRecap(result, sources)
  const topics = dispatch?.topics
  // A free-form report predating item summaries is itself the readable answer.
  const legacyText = !Array.isArray(topics) && !recap
  const coverage = recap?.note.startsWith('未覆盖或未能核实的记录：') ? recap.note : ''
  const period = recap?.period || row.created_at.slice(0, 10)
  return (
    <article className="pa-recap my-4" data-pa-record={row.id} data-message-id={row.id}>
      <header>
        <h2>工作回顾</h2>
        <div className="pa-period">{period}</div>
      </header>
      {topics?.map((topic, index) => (
        <section className="pa-topic" key={index}>
          <h3>{topic.title}</h3>
          <p>{topic.outcome}</p>
          {topic.refs.length > 0 && (
            <details>
              <summary className="cursor-pointer text-xs">{topic.refs.length} 条依据</summary>
              {topic.refs.map((n) => sources[n - 1] && <SourceExcerpt key={n} index={n - 1} id={sources[n - 1]!} />)}
            </details>
          )}
        </section>
      ))}
      {legacyText && <div className="whitespace-pre-wrap break-words">{result}</div>}
      {!legacyText && !topics?.length && (
        <p>{!topics && sources.length ? '这条回顾尚未生成事项摘要。' : '这段时间没有可归纳的工作事项。'}</p>
      )}
      {coverage && <p className="text-xs text-muted-foreground">{coverage}</p>}
      {sources.length > 0 && (
        <details className="mt-2" onToggle={(event) => setShowSources(event.currentTarget.open)}>
          <summary className="cursor-pointer text-xs">查看 {sources.length} 条来源</summary>
          {showSources && (
            <div className="space-y-2 border-l border-border pl-3 text-sm">
              {!recap && !legacyText && <p className="whitespace-pre-wrap break-words">{result}</p>}
              {sources.map((id, index) => {
                const entry = recap?.entries[index]
                return (
                  <div key={id}>
                    {entry && (
                      <>
                        <small className="text-muted-foreground">
                          {entry.time} · {entry.actor}
                        </small>
                        <p className="whitespace-pre-wrap break-words">{entry.text}</p>
                      </>
                    )}
                    <SourceExcerpt id={id} index={index} />
                  </div>
                )
              })}
            </div>
          )}
        </details>
      )}
    </article>
  )
}

// A receipt is tied to the exact intersecting assistant/ledger element, never to opening a tab.
export function observeVisibleResults(viewport: HTMLElement, ids: Map<string, number>, read: (seq: number) => void) {
  const visible = new Set<Element>()
  const observed = new Set<Element>()
  const key = (n: Element) => n.getAttribute('data-pa-record') || n.getAttribute('data-native-row-id') || ''
  const flush = () => {
    const seq = readVisibleResults(
      ids,
      [...visible].filter((n) => viewport.contains(n)).map(key),
      document.visibilityState === 'visible' && document.hasFocus()
    )
    if (seq) read(seq)
  }
  const observer = new IntersectionObserver(
    (entries) => {
      for (const e of entries) {
        if (e.isIntersecting && e.intersectionRect.height > 0 && e.intersectionRect.width > 0) visible.add(e.target)
        else visible.delete(e.target)
      }
      flush()
    },
    { root: viewport }
  )
  const bind = () => {
    for (const node of observed)
      if (!viewport.contains(node) || !ids.has(key(node))) {
        observer.unobserve(node)
        observed.delete(node)
        visible.delete(node)
      }
    for (const node of viewport.querySelectorAll(
      '[data-role="assistant"][data-native-row-id],[data-role="assistant-text"][data-native-row-id],[data-pa-record]'
    )) {
      if (ids.has(key(node)) && !observed.has(node)) {
        observed.add(node)
        observer.observe(node)
      }
    }
  }
  const mutation = new MutationObserver(bind)
  mutation.observe(viewport, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ['data-native-row-id', 'data-pa-record']
  })
  bind()
  window.addEventListener('focus', flush)
  document.addEventListener('visibilitychange', flush)
  return () => {
    mutation.disconnect()
    observer.disconnect()
    window.removeEventListener('focus', flush)
    document.removeEventListener('visibilitychange', flush)
  }
}

export function NativeCloudResults({
  viewport,
  paneVisible
}: {
  viewport: RefObject<HTMLElement | null>
  paneVisible: boolean
}) {
  const directory = useStore($directory)
  const view = useSessionView()
  const stored = useStore(view.$storedId)
  const historyEmpty = useStore(view.$messagesEmpty)
  const cid =
    stored &&
    directory &&
    Object.keys(directory.bindings).find((k) => directory.bindings[k] === stored && k !== directory.workspace.main_id)
  const row = directory?.workspace.conversations.find((c) => c.id === cid)
  return row && paneVisible ? (
    <ChildResults
      key={directory!.workspace.main_id + '/' + row.id}
      viewport={viewport}
      cid={row.id}
      historyEmpty={historyEmpty}
      activity={row.needs_attention ? directory!.workspace.cursor : undefined}
      latest={row.latest_result_seq || 0}
      lastRead={row.read_seq || 0}
    />
  ) : null
}

export function childRecords(items: TimelineRow[], cid: string) {
  const records = new Map<string, TimelineRow>()
  for (const item of items) {
    const d = item.dispatch
    if (item.role === 'dispatch' && d?.result_id && d.target_id === cid && d.result) {
      records.set(d.result_id, {
        ...item,
        id: d.result_id,
        role: 'assistant',
        text: d.result,
        kind: d.action === 'summary' ? 'summary' : 'result',
        conversation_id: cid
      })
    } else if (item.conversation_id === cid && !records.has(item.id)) {
      records.set(item.id, item)
    }
  }
  return [...records.values()]
}

// Native history may fold several rows into one response. Bind to the exact
// final text part whenever it exists, falling back to its own response root.
// A single observer handles page replacement, streaming and remounts.
export function ChildFiles({viewport,rows}:{
  viewport:RefObject<HTMLElement|null>
  rows:TimelineRow[]
}) {
  const files=useMemo(()=>rows.filter(r=>r.artifact||r.citation),[rows])
  const [hosts,setHosts]=useState<Map<string,HTMLElement>>(new Map())
  useEffect(()=>{
    const el=viewport.current
    if (!el || !files.length) return
    const wanted=new Set(files.filter(r=>r.native_row_id!=null).map(r=>String(r.native_row_id)))
    if (!wanted.size) return
    const bind=()=>{
      const found=new Map<string,HTMLElement>()
      el.querySelectorAll<HTMLElement>('[data-role="assistant"][data-native-row-id],[data-role="assistant-text"][data-native-row-id]').forEach(node=>{
        const id=node.dataset.nativeRowId!
        if (wanted.has(id)&&(!found.has(id)||node.dataset.role==='assistant-text')) found.set(id,node)
      })
      setHosts(previous=>previous.size===found.size&&[...found].every(([k,v])=>previous.get(k)===v)?previous:found)
    }
    bind()
    const reconnect=new MutationObserver(events=>{
      if (events.every(e=>(e.target as Element).closest?.('[data-pa-files]'))) return
      bind()
    })
    reconnect.observe(el,{subtree:true,childList:true,attributes:true,attributeFilter:['data-native-row-id']})
    return ()=>reconnect.disconnect()
  },[viewport,files])
  return <>{files.map(row=>{
    const host=row.native_row_id==null ? undefined : hosts.get(String(row.native_row_id))
    const material=<div data-pa-files={row.id} key={row.id} className="pa-answer-files">
      {row.citation&&<SourceNote source={row.citation}/>}
      {row.artifact&&<ReportFile file={row.artifact}/>}
    </div>
    return host?.isConnected ? createPortal(material,host,row.id) : material
  })}</>
}

const noRecords: TimelineRow[] = []

// A dispatch belongs to one turn. A past failure is never the status of the
// current composer, even when both turns share the same native session.
function ChildTurns({rows, pending, retry}: {
  rows: TimelineRow[]
  pending: string | null
  retry: (row: TimelineRow) => Promise<void>
}) {
  const [expanded, setExpanded] = useState(false)
  const turns = rows.filter(r => r.kind !== 'assistant_notice' && r.role !== 'system')
  const current = turns.at(-1)
  const failures = turns.filter(r => r.role === 'dispatch' && r.dispatch &&
    (r.dispatch.status === 'failed' || r.dispatch.status === 'unknown'))
  const history = failures.filter(r => r !== current)
  const waiting = turns.filter(r => r.role === 'dispatch' && r.dispatch?.status === 'queued')
  const blocked = waiting.length > 0 && failures.some(r => r.dispatch?.status === 'unknown')
  const failure = (r: TimelineRow, live: boolean) => (
    <div key={r.id} role={live ? 'alert' : undefined}
      className={live ? 'my-2 text-sm text-destructive' : 'my-2 text-sm text-muted-foreground'}>
      {!live && <p className="truncate" title={r.dispatch!.text}>
        <time dateTime={r.created_at}>{new Date(r.created_at).toLocaleString()}</time> · {r.dispatch!.text}
      </p>}
      {r.dispatch!.error || '任务未完成'}{' '}
      <button type="button" className="underline" disabled={pending !== null} onClick={() => void retry(r)}>
        重试任务
      </button>
    </div>
  )
  return <>
    {history.length > 0 && <div className="my-2 text-xs text-muted-foreground" data-xt-past-turns>
      <button type="button" aria-expanded={expanded} onClick={() => setExpanded(v => !v)}>
        {expanded ? '收起' : '查看'}历史未完成任务（{history.length}）
      </button>
      {expanded && history.map(r => failure(r, false))}
    </div>}
    {current && failures.includes(current) && failure(current, true)}
    {waiting.length > 0 && <p role="status" className="my-2 text-sm text-muted-foreground">
      {blocked ? '前一项任务的结果待核对，后续消息正在排队。' : '有 ' + waiting.length + ' 条消息正在排队。'}
    </p>}
  </>
}

export function ChildResults({
  viewport,
  cid,
  latest,
  lastRead,
  historyEmpty = false,
  activity
}: {
  viewport: RefObject<HTMLElement | null>
  cid: string
  latest: number
  lastRead: number
  historyEmpty?: boolean
  activity?: number
}) {
  const anchor = useStore($resultAnchor)
  const [missing, setMissing] = useState<typeof anchor>(null)
  const target = anchor?.cid === cid ? anchor.recordId : null
  const [snapshot, setSnapshot] = useState<{cid: string; rows: TimelineRow[]} | null>(null)
  const rows = snapshot?.cid === cid ? snapshot.rows : noRecords
  const [sourceExcerpt, setSourceExcerpt] = useState<TimelineRow | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [pending, setPending] = useState<string | null>(null)
  const retryKeys = useRef(new Map<string, string>())
  async function retryDispatch(row: TimelineRow) {
    const d = row.dispatch
    if (!d || pending) return
    if ((d.status === 'unknown' || d.error_code === 'turn_interrupted') &&
      !window.confirm('上次执行可能已完成部分操作。请先核对，确认要重试吗？')) return
    setPending(d.id)
    const key = d.id + '/' + d.version
    const token = retryKeys.current.get(key) || crypto.randomUUID()
    retryKeys.current.set(key, token)
    try {
      await api('dispatches/' + encodeURIComponent(d.id) + '/retry', {
        expected_version: d.version,
        idempotency_key: token
      })
      retryKeys.current.delete(key)
      refreshDirectory()
      setRevision((n) => n + 1)
    } catch (e) {
      setError(String(e))
    } finally {
      setPending(null)
    }
  }
  const acknowledged = useRef(0)
  useEffect(() => {
    acknowledged.current = 0
    setSourceExcerpt(null)
    setError('')
  }, [cid])
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      try {
        const list = childRecords(await readMainTimeline(cid, controller.signal), cid)
        if (controller.signal.aborted) return
        if (target && !list.some((r) => r.id === target)) {
          const source = await api<TimelineRow>('sources/' + encodeURIComponent(target), undefined, controller.signal)
          // A detached citation is older than the visible page. It must not
          // replace the status of the last submit when resolving a deep link.
          if (source.conversation_id === cid) list.unshift(source)
        }
        if (controller.signal.aborted) return
        if (target) {
          const source = list.find((r) => r.id === target && !r.result_seq && r.native_row_id == null)
          setSourceExcerpt(source || null)
        }
        setSnapshot({cid, rows:list})
        setError('')
        if (
          list.some(r => r.role === 'dispatch' && r.dispatch && ['queued','running','unknown'].includes(r.dispatch.status)) ||
          list.some(
            (r) =>
              r.result_seq &&
              r.native_row_id == null &&
              r.kind !== 'summary' && r.kind !== 'assistant_notice' &&
              (r.result_seq > lastRead || r.id === target)
          )
        )
          timer = setTimeout(load, 3000)
      } catch (e) {
        if (!controller.signal.aborted) {
          setError(String(e))
          timer = setTimeout(load, 5000)
        }
      }
    }
    void load()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [cid, latest, target, revision, lastRead, activity])
  useEffect(() => {
    if (!viewport.current || latest <= lastRead) return
    const ids = new Map<string, number>()
    for (const row of rows) {
      if (row.role !== 'assistant' || !row.result_seq || row.result_seq <= lastRead) continue
      if (row.kind === 'summary' || row.native_row_id == null) ids.set(row.id, row.result_seq)
      if (row.native_row_id != null) ids.set(String(row.native_row_id), row.result_seq)
    }
    let sending = 0
    let retry: ReturnType<typeof setTimeout>
    const controller = new AbortController()
    const stop = observeVisibleResults(viewport.current, ids, (seq) => {
      if (seq <= Math.max(lastRead, acknowledged.current, sending)) return
      sending = seq
      api('conversations/' + encodeURIComponent(cid) + '/read', { result_seq: seq }, controller.signal)
        .then(() => {
          acknowledged.current = Math.max(acknowledged.current, seq)
          refreshDirectory()
        })
        .catch(() => {
          if (!controller.signal.aborted) retry = setTimeout(() => setRevision((n) => n + 1), 2500)
        })
        .finally(() => {
          if (sending === seq) sending = 0
        })
    })
    return () => {
      stop()
      controller.abort()
      clearTimeout(retry)
    }
  }, [cid, latest, lastRead, rows, viewport])
  useEffect(() => {
    const el = viewport.current
    const row = rows.find((r) => r.id === target)
    if (!el || !row || !anchor) return
    const record = () =>
      [...el.querySelectorAll<HTMLElement>('[data-pa-record],[data-native-row-id]')].find(
        (n) =>
          n.dataset.paRecord === row.id ||
          (row.native_row_id != null && n.dataset.nativeRowId === String(row.native_row_id))
      )
    const controller = new AbortController()
    function locate() {
      const node = record()
      if (!node || controller.signal.aborted || $resultAnchor.get() !== anchor) return false
      node.scrollIntoView({ block: 'start' })
      $resultAnchor.set(null)
      return true
    }
    if (locate()) return
    // After reconnect the cloud record can arrive before the native transcript.
    // Wait for its first page before asking for a historical page. The reveal
    // callback can also finish before React commits the individual text part.
    const observer = new MutationObserver(locate)
    observer.observe(el, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-native-row-id'] })
    setMissing(null)
    const deadline = setTimeout(() => {
      if (!controller.signal.aborted && $resultAnchor.get() === anchor && !locate()) setMissing(anchor)
    }, 16000)
    if (!historyEmpty && row.native_row_id != null && Number.isSafeInteger(Number(row.native_row_id))) {
      const detail: TimelineRevealRequest = {
        id: 'history:' + row.native_row_id,
        rowId: Number(row.native_row_id),
        answerRow: row.role === 'assistant',
        signal: controller.signal,
        complete: () => { locate() }
      }
      el.dispatchEvent(new CustomEvent(TIMELINE_REVEAL_EVENT, { detail }))
    }
    return () => {
      clearTimeout(deadline)
      controller.abort()
      observer.disconnect()
    }
  }, [rows, anchor, target, viewport, historyEmpty, revision])
  return (
    <>
      <ChildTurns key={cid} rows={rows} pending={pending} retry={retryDispatch} />
      <NoticeActions rows={rows.filter(r => r.kind === 'assistant_notice')} />
      <ChildFiles rows={rows} viewport={viewport} />
      {rows.map((r) => {
        if (r.kind === 'assistant_notice') return null
        if (r.role === 'assistant' && r.kind === 'summary') return <StoredReport key={r.id} row={r} />
        // A product result can arrive before its native history row is correlated. Render
        // the persisted reply while the binding is pending so its deep link is usable.
        if (r.result_seq && r.native_row_id == null && r.text && r.role !== 'dispatch')
          return (
            <article key={r.id} className="my-3 whitespace-pre-wrap" data-pa-record={r.id}>
              {r.text}
            </article>
          )
        return null
      })}
      {sourceExcerpt && sourceExcerpt.conversation_id === cid && sourceExcerpt.kind !== 'summary' && (
        <article className="my-3 whitespace-pre-wrap" data-pa-record={sourceExcerpt.id}>
          <button className="block text-xs" type="button" onClick={() => setSourceExcerpt(null)}>
            收起原文
          </button>
          {sourceExcerpt.text}
        </article>
      )}
      {(error || (target && missing === anchor)) && (
        <p role="alert" className="text-sm">
          {error || '尚未定位到这条原文，请重试。'} <button onClick={() => setRevision((n) => n + 1)}>重试</button>
        </p>
      )}
    </>
  )
}
