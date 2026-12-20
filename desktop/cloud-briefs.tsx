import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import { EmptyState } from '@/components/ui/empty-state'

import type { Act, Entry, Open } from './cloud-assistant-model'
import { useSearchTarget } from './cloud-search-state'
import { stampCN } from './cloud-desk'
import { Options, ReadingHeader } from './cloud-reading'
import { Evidence, evidenceIds } from './cloud-evidence'

const periods = [
  { label: '今日', period: 'day' }, { label: '本周', period: 'week' },
  { label: '本月', period: 'month' }, { label: '本季', period: 'quarter' }, { label: '年度', period: 'year' }
]
const titles: Record<string, string> = {
  day: '今日简报', evening: '今日晚报', week: '本周回顾', month: '本月回顾', quarter: '本季回顾', year: '年度回顾'
}
const headings = new Set(['待确认', '待补时间', '失败与阻碍', '待办', '等待他人',
  '草稿（未发送）', '已完成', '已有产出', '可选下一步', '已暂停'])

function shortRange(range?: string) {
  const parts = /^(\d{4}-\d\d-\d\d) 至 (\d{4}-\d\d-\d\d) (\d\d:\d\d)$/.exec(range || '')
  if (!parts) return range
  const [, start, end, time] = parts
  return start === end ? end + ' ' + time : range
}

function report(entry: Entry) {
  const lines = (entry.text || '').split(/\r?\n/)
  const head = /^(今日简报|今日晚报|本周回顾|本月回顾|本季回顾|年度回顾) · (.+)$/.exec(lines[0] || '')
  if (head) lines.shift()
  const sections: { heading: string; lines: string[] }[] = []
  for (const line of lines) {
    if (headings.has(line)) sections.push({ heading: line, lines: [] })
    else if (line.trim()) {
      if (!sections.length) sections.push({ heading: '', lines: [] })
      sections.at(-1)!.lines.push(line.replace(/^•\s*/, ''))
    }
  }
  return { title: head?.[1] || titles[entry.period || ''] || '简报', range: shortRange(head?.[2]), sections }
}

interface BriefsProps { rows: Entry[]; act: Act; open: Open; mainId?: string }
export function Briefs({ title, rows, act, open, mainId }: BriefsProps & { title: string }) {
  const [selected, select] = useState<string | undefined>(rows[0]?.id)
  const [writing, setWriting] = useState(false)
  useSearchTarget('briefs',({target})=>{
    if (target.type === 'briefs' && rows.some(row=>row.id===target.id)) select(target.id)
  })
  const active = rows.find(row => row.id === selected) || rows[0]
  useEffect(() => {
    if (selected !== active?.id) select(active?.id)
  }, [active?.id, selected])
  async function generate(period: string) {
    setWriting(true)
    try {
      if (await act('brief', undefined, { period })) select(undefined)
    } finally { setWriting(false) }
  }
  const body = active && report(active)
  return <div className="pa-ready">
    <ReadingHeader title={title}>
      <Options label="生成简报" loading={writing}>
        {periods.map(({ label, period }) => <Button key={period} size="sm" type="button" variant="ghost"
          aria-label={'生成' + label + '简报'} onClick={() => void generate(period)}>{label}</Button>)}
      </Options>
    </ReadingHeader>
    {active && body ? <article className="pa-brief-reader" aria-label="简报正文">
      <header>
        <h2>{rows.length > 1 ? <label className="pa-archive">
          {body.title}<Codicon name="chevron-down" size={15} />
          <select aria-label="历史简报" value={active.id} onChange={e => select(e.target.value)}>
            {rows.map(entry => <option key={entry.id} value={entry.id}>
              {report(entry).title}　{stampCN(entry.at)}
            </option>)}
          </select>
        </label> : body.title}</h2>
        <span className="pa-meta">{body.range || stampCN(active.at)}</span>
      </header>
      {body.sections.map(({ heading, lines }, i) => <section className="pa-brief-section" key={i}>
        {heading && <h3>{heading}</h3>}
        {lines.map((line, n) => heading === '草稿（未发送）' && line.length > 65
          ? <details className="pa-excerpt" key={active.id + ':' + n}>
              <summary><span>{line}</span><Codicon name="chevron-down" size={14} /></summary>
            </details>
          : <p key={n}>{line}</p>)}
      </section>)}
      <footer><Evidence key={active.id} ids={evidenceIds(active)} open={open} mainId={mainId} /></footer>
    </article> : <EmptyState title="还没有简报" description="点击「生成简报」选择要回顾的时间。" />}
  </div>
}
