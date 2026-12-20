import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import { api, type TimelineRow } from './cloud-api'
import type { Item, Entry, Open } from './cloud-assistant-model'
import { stampCN } from './cloud-desk'

export function evidenceIds(entry: Entry, history?: Item['history']) {
  return [...new Set([...(entry.sources || []), ...(entry.source_ids || []), entry.source_id,
    ...(history || []).map(h => h.source_id)].filter((id): id is string => !!id))]
}

interface EvidenceProps { ids: string[]; open?: Open; mainId?: string; shownText?: string }

export function Evidence(props: EvidenceProps) {
  if (!props.ids.length) return null
  return <Reader key={JSON.stringify(props.ids)} {...props} />
}

// Fetch only the selected reference. Never infer a per-paragraph reference from a report-wide list.
function Reader({ ids, open, mainId, shownText }: EvidenceProps) {
  const [row, setRow] = useState<TimelineRow>()
  const [index, setIndex] = useState(-1)
  const [error, setError] = useState(false)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  async function show(at: number) {
    request.current?.abort()
    setRow(undefined)
    setIndex(at)
    setError(false)
    if (at < 0) return
    const controller = new AbortController()
    request.current = controller
    try {
      const source = await api<TimelineRow>('sources/' + encodeURIComponent(ids[at]!), undefined, controller.signal)
      if (!controller.signal.aborted) setRow(source)
    } catch {
      if (!controller.signal.aborted) setError(true)
    }
  }
  return <div className="pa-evidence">
    <div className="pa-flexline">
      <Button type="button" size="sm" variant="secondary" aria-expanded={index >= 0}
        onClick={() => void show(index >= 0 ? -1 : 0)}>
        <Codicon name="references" />{index >= 0 ? '收起依据' : '查看依据'}
      </Button>
      {ids.length > 1 && (index < 0 ? <small>共 {ids.length} 条</small> :
        <>
          <Button type="button" size="icon-sm" variant="ghost" aria-label="上一条依据" disabled={!index}
            onClick={() => void show(index - 1)}><Codicon name="chevron-left" /></Button>
          <span>{index + 1} / {ids.length}</span>
          <Button type="button" size="icon-sm" variant="ghost" aria-label="下一条依据" disabled={index + 1 >= ids.length}
            onClick={() => void show(index + 1)}><Codicon name="chevron-right" /></Button>
        </>)}
    </div>
    {error && <p role="alert">这条依据暂时无法读取。 <Button variant="text" size="inline" onClick={() => void show(index)}>重试</Button></p>}
    {index >= 0 && !error && !row && <p role="status">正在读取依据…</p>}
    {row && <blockquote>
      {row.text === shownText ? <small>与原文一致</small> : <>
        {row.created_at && <small>{stampCN(row.created_at)}</small>}
        <p>{row.text}</p>
      </>}
      {open && row.conversation_id !== mainId && <Button size="sm" variant="outline" onClick={() => open(row.conversation_id, row.id)}>
        打开原会话<Codicon name="link-external" size={13} />
      </Button>}
    </blockquote>}
  </div>
}
