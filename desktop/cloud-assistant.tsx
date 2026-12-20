import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { ErrorBanner } from '@/components/ui/error-state'
import { Loader } from '@/components/ui/loader'

import { api, CloudError, type TimelineRow } from './cloud-api'
import { labels, type Act, type Open, type Snapshot } from './cloud-assistant-model'
import { Agenda, Controls } from './cloud-agenda'
import { Briefs } from './cloud-briefs'
import { DeskHeader, stampCN } from './cloud-desk'
import { Evidence } from './cloud-evidence'
import { Memories } from './cloud-memories'
import { ReminderSettings } from './cloud-reminders'

export const assistantSections = [
  { id: 'items', label: '事项与目标', icon: 'checklist', path: '/personal-agent-items',
    empty: '还没有要跟进的事项。试着在主会话里交代一项任务、一个截止日期或一个学习目标。' },
  { id: 'briefs', label: '简报与回顾', icon: 'graph', path: '/personal-agent-briefs',
    empty: '还没有简报。选择一个时间范围，生成一份回顾。' },
  { id: 'memories', label: '我的记忆', icon: 'book', path: '/personal-agent-memory',
    empty: '还没有记忆。可以在会话里告诉助理你希望它记住的偏好或事实。' },
  { id: 'settings', label: '提醒设置', icon: 'bell', path: '/personal-agent-reminders', empty: '' }
] as const

type AssistantSection = (typeof assistantSections)[number]
export function useAssistant(enabled: boolean) {
  const [state, setState] = useState<Snapshot>()
  const [error, setError] = useState('')
  const [readError, setReadError] = useState('')
  const [busy, setBusy] = useState(false)
  const keys = useRef(new Map<string, string>())
  const serial = useRef(0)
  const pending = useRef(false)
  async function load(clearError = false) {
    const id = ++serial.current
    try {
      const value = await api<Snapshot>('assistant')
      if (id === serial.current) {
        setState(value)
        setReadError('')
        if (clearError) setError('')
      }
    } catch (e) {
      if (id === serial.current) {
        setState(undefined)
        setReadError(String(e))
      }
    }
  }
  useEffect(() => {
    if (!enabled) return
    setError('')
    void load()
    const refresh = () => {
      if (!document.hidden && !pending.current) void load()
    }
    const timer = setInterval(refresh, 4000)
    window.addEventListener('focus', refresh)
    window.addEventListener('pa-platform-change', refresh)
    return () => {
      ++serial.current
      clearInterval(timer)
      window.removeEventListener('focus', refresh)
      window.removeEventListener('pa-platform-change', refresh)
    }
  }, [enabled])
  const act: Act = async (action, entry, payload = {}) => {
    if (pending.current) return false
    const body = {
      action,
      target_id: entry?.id || '',
      payload,
      ...(entry?.revision == null ? {} : { expected_revision: entry.revision })
    }
    const key = JSON.stringify(body)
    const command_id = keys.current.get(key) || crypto.randomUUID()
    keys.current.set(key, command_id)
    pending.current = true
    setBusy(true)
    setError('')
    const id = ++serial.current
    try {
      const next = await api<Snapshot>('assistant/commands', { ...body, command_id })
      keys.current.delete(key)
      if (serial.current === id) setState(next)
      return true
    } catch (e) {
      if (e instanceof CloudError && e.status === 409) {
        keys.current.delete(key)
        setError('其他设备已更新，请核对最新状态。')
        await load()
      } else setError(String(e))
      return false
    } finally {
      pending.current = false
      setBusy(false)
    }
  }
  return { state, act, error: readError || error, busy, load }
}

interface PanelProps { section: AssistantSection; open: Open; mainId?: string }
export function AssistantPanel({ section, open, mainId }: PanelProps) {
  const { state, act, error, busy, load } = useAssistant(true)
  const shared = { act, open, mainId }
  const settings = section.id === 'settings'
  return <section className={'pa-desk pa-assistant' + (settings ? '' : ' pa-simple')} aria-label={section.label}>
    <div className="pa-frame">
      {settings && <DeskHeader id="settings" title={section.label} caption="设置助理何时主动跟进，时间均按北京时间显示" />}
      {!settings && (!state || (section.id !== 'briefs' && !state[section.id].length)) &&
        <header className="pa-simple-head"><h1>{section.label}</h1></header>}
      {error && <div role="alert" className="pa-issue">
        <ErrorBanner>{error} <Button variant="text" size="inline" onClick={() => void load(true)}>刷新</Button></ErrorBanner>
      </div>}
      {!state && !error && <div className="pa-loading"><Loader label="正在读取" /></div>}
      {state && <fieldset key={section.id} disabled={busy} className="pa-sheet" aria-busy={busy}>
        {section.id === 'items' && (state.items.length ? <Agenda title={section.label} state={state} {...shared} /> :
          <div className="pa-assistant-empty"><EmptyState title="暂无跟进事项" description={section.empty} /></div>)}
        {section.id === 'memories' && (state.memories.length ? <Memories title={section.label} rows={state.memories} {...shared} /> :
          <div className="pa-assistant-empty"><EmptyState title="还没有保存的记忆" description={section.empty} /></div>)}
        {section.id === 'briefs' && <Briefs title={section.label} rows={state.briefs} {...shared} />}
        {section.id === 'settings' && <ReminderSettings state={state} act={act} />}
      </fieldset>}
    </div>
  </section>
}

export function NoticeActions({ rows }: { rows: TimelineRow[] }) {
  const { state, act, error, busy } = useAssistant(rows.length > 0)
  return (
    <>
      {rows.map((row) => {
        const delivery = state?.deliveries?.find((d) => d.id === row.id && d.cid === row.conversation_id)
        const item = state?.items?.find((i) => i.id === delivery?.item_id)
        return (
          <article key={row.id} className="pa-notice" data-pa-record={row.id}>
            <small>站内提醒 · {stampCN(row.created_at)}</small>
            <p>{row.text}</p>
            {item && (
              <fieldset disabled={busy}>
                <span>{labels[item.status] || item.status}</span> <Controls item={item} act={act} />
                {item.source_id && <Evidence ids={[item.source_id]} />}
              </fieldset>
            )}
          </article>
        )
      })}
      {error && <p role="alert">{error}</p>}
    </>
  )
}
