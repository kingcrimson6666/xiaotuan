import { type ReactNode } from 'react'

import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { SearchField } from '@/components/ui/search-field'

type DeskId = 'settings' | 'security'

// Each section has a different object on the same small sheet of paper.
const drawings = {
  settings: <>
    <g transform="rotate(10 80 43)">
      <path d="M74 24v-4a5 5 0 0 1 10 0v4M72 62a7 7 0 0 0 14 0" className="pa-ribbon" />
      <path d="M55 61q-5 0-2-5 7-6 8-16c0-24 36-24 36 0q1 11 8 16 3 5-2 5Z" className="pa-ink" />
      <path d="M68 41q0-8 7-10M60 54h38M49 27q-5 4-5 13m63-12q6 6 5 12" />
    </g>
  </>,
  security: <>
    <path d="M78 14q11 9 25 10v14q0 23-25 33-25-10-25-33V24q14-1 25-10Z" className="pa-ink" />
    <path d="M78 22q8 6 18 7v10q0 16-18 25-18-9-18-25V29q10-1 18-7Z" className="pa-paper" />
    <path d="m70 42 6 6 12-14" strokeWidth="3.2"/>
  </>
}

export function DeskHeader({ id, title, caption }: { id: DeskId; title: string; caption: ReactNode }) {
  return <header className="pa-desk-title">
    <div>
      <h1>{title}</h1>
      <div className="pa-caption">{caption}</div>
    </div>
    <svg className="pa-sketch" aria-hidden="true" width="154" height="84" viewBox="0 0 154 84"
      fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
      <path opacity=".36" strokeDasharray="2 5" d="M4 54q15 15 29 2c14-17-8-23-8-12 0 25 93 16 116-20" />
      <path d="M37 19q6 0 6-7 0 7 6 7-6 0-6 7 0-7-6-7Zm84 32q5 0 5-6 0 6 5 6-5 0-5 6 0-6-5-6Z" strokeWidth="1.2" />
      <ellipse cx="79" cy="74" rx="43" ry="3" opacity=".08" fill="currentColor" stroke="none" />
      {drawings[id]}
    </svg>
  </header>
}

const localDay = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' })
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
export function stampCN(value?: string | number | null, short = false) {
  if (value == null || value === '') return ''
  const date = new Date(typeof value === 'number' && value < 1e11 ? value * 1000 : value)
  if (Number.isNaN(date.getTime())) return String(value)
  const day = localDay.format(date)
  const today = localDay.format(new Date())
  if (!short) return day + ' ' + clock.format(date)
  return (day === today ? '今天' : day.slice(0, 4) === today.slice(0, 4) ? day.slice(5) : day) + ' ' + clock.format(date)
}

export function searchText(input: string) {
  return input.normalize('NFKC').toLowerCase().replace(/\s+/g, '')
}
export function matches(query: string, ...values: (string | undefined | null)[]) {
  const term = searchText(query)
  return !term || values.some(text => text && searchText(text).includes(term))
}

export function DeskSearch({ label, value, onChange, placeholder }: {
  label: string; value: string; onChange: (value: string) => void; placeholder: string
}) {
  return <div className="pa-search">
    <SearchField variant="box" placeholder={placeholder} aria-label={label} value={value}
      onChange={onChange} onKeyDown={event => {
        if (event.key === 'Escape' && value && !event.nativeEvent.isComposing) {
          event.stopPropagation()
          onChange('')
        }
      }} />
  </div>
}

export function NothingFound({ reset, description }: { reset: () => void; description?: string }) {
  return <div className="pa-no-match">
    <EmptyState title="没有匹配的记录" description={description || '试试其他关键词，或清除当前筛选。'} />
    <Button variant="outline" size="sm" onClick={reset}>清除筛选</Button>
  </div>
}
