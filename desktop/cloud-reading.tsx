import { type ReactNode, useEffect, useId, useRef, useState } from 'react'
import { Bookmark, ListCheck } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { SearchField } from '@/components/ui/search-field'
import { useSearchTarget } from './cloud-search-state'
import { NothingFound } from './cloud-desk'

export function ReadingHeader({ title, children }: { title: string; children: ReactNode }) {
  return <header className="pa-simple-head"><h1>{title}</h1>{children}</header>
}

export function Options({ label, children, loading = false }: {
  label: string; children: ReactNode; loading?: boolean
}) {
  const [open, setOpen] = useState(false)
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger asChild>
      <Button type="button" size="sm" variant="ghost" loading={loading}>
        {label}<Codicon name="chevron-down" size={13} />
      </Button>
    </PopoverTrigger>
    <PopoverContent variant="menu" align="end" aria-label={label} className="pa-options"
      onClick={event => { if ((event.target as HTMLElement).closest('button')) setOpen(false) }}>
      {children}
    </PopoverContent>
  </Popover>
}

interface ReadingProps<T> {
  title: string
  subject: '记忆' | '事项'
  rows: T[]
  search: (row: T, query: string) => boolean
  main: (row: T) => boolean
  filters: ReactNode
  reset: () => void
  group: (row: T, searching: boolean) => string
  label: (row: T) => string
  note: (row: T, searching: boolean) => string
  detail: (row: T) => ReactNode
}

const batch = 7

// Use a complete opening sentence for a long entry. Searches always use the full text.
function previewLine(text: string) {
  if (text.length < 22) return text
  return /^([^\n。！？]{6,}[。！？])\s*\S/.exec(text)?.[1] || text
}

export function ReadingList<T extends { id: string }>(props: ReadingProps<T>) {
  const { rows, subject, group } = props
  const LineIcon = subject === '记忆' ? Bookmark : ListCheck
  const [finding, setFinding] = useState(false)
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState('')
  const [limit, setLimit] = useState(batch)
  const input = useRef<HTMLInputElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const reveal = useRef(false)
  const panelId = useId()
  useSearchTarget(subject === '记忆' ? 'memories' : 'items', ({target})=>{
    if (target.type !== 'memories' && target.type !== 'items') return
    const match = rows.find(row=>row.id === target.id)
    if (!match) return
    props.reset()
    setQuery('')
    setFinding(!props.main(match))
    reveal.current = true
    setExpanded(match.id)
  })
  const matches = finding ? rows.filter(row => props.search(row, query)) : rows.filter(props.main)
  const selectedIndex = matches.findIndex(row => row.id === expanded)
  // Newer records can arrive while a draft is open on the last visible row.
  const shown = matches.slice(0, Math.max(limit, selectedIndex + 1))
  useEffect(() => {
    if (expanded && selectedIndex < 0) setExpanded('')
  }, [expanded, selectedIndex])
  useEffect(() => {
    if (finding) input.current?.focus()
  }, [finding])
  useEffect(() => {
    if (!reveal.current) return
    reveal.current = false
    const button = list.current?.querySelector<HTMLElement>('button[aria-expanded="true"]')
    if (!button) return
    const y = button.getBoundingClientRect().top
    if (y < 36 || y > window.innerHeight - 210) button.scrollIntoView?.({ block: 'start' })
  }, [expanded])
  function resetList() {
    setExpanded('')
    setLimit(batch)
  }
  function reset() {
    setQuery('')
    props.reset()
    resetList()
  }
  function toggleSearch() {
    reset()
    setFinding(!finding)
    if (finding) trigger.current?.focus()
  }
  function toggleRow(id: string) {
    reveal.current = id !== expanded
    setExpanded(id === expanded ? '' : id)
  }
  return <div className="pa-ready">
    <ReadingHeader title={props.title}>
      <Button ref={trigger} size="sm" variant="ghost" type="button" aria-expanded={finding}
        aria-label={finding ? '收起查找' : '查找' + subject} onClick={toggleSearch}>
        <Codicon name={finding ? 'close' : 'search'} size={15} />{finding ? '收起' : '查找'}
      </Button>
    </ReadingHeader>
    {finding && <div className="pa-find" role="search" aria-label={'查找' + subject}
      onKeyDown={e => {
        if (e.key === 'Escape' && !e.nativeEvent.isComposing) {
          e.stopPropagation()
          e.preventDefault()
          if (query) { setQuery(''); resetList(); input.current?.focus() }
          else toggleSearch()
        }
      }}>
      <SearchField variant="box" inputRef={input} aria-label={'搜索' + subject}
        placeholder={subject === '记忆' ? '搜索全部记忆和助理回复' : '搜索全部事项和目标'}
        value={query} onChange={s => { setQuery(s); resetList() }} />
      <div className="pa-find-options" onChange={resetList}>{props.filters}</div>
    </div>}
    {!shown.length && (finding ? <NothingFound reset={() => { reset(); input.current?.focus() }} />
      : <p className="pa-empty-note">{subject === '记忆' ? '还没有个人记忆。点「查找」可查看助理回复。' : '暂无待办。点「查找」可查看已结束的事项。'}</p>)}
    <div className="pa-lines" ref={list}>
      {shown.map((row, i) => {
        const heading = group(row, finding)
        const active = expanded === row.id
        const note = props.note(row, finding)
        const text = props.label(row)
        const displayed = active || finding ? text : previewLine(text)
        const start = !i || heading !== group(shown[i - 1]!, finding)
        return <div key={row.id}>
          {heading && start && <h2 className="pa-group" data-late={heading === '已逾期' || undefined}>{heading}</h2>}
          <div className="pa-entry" data-expanded={active || undefined}>
            <button type="button" className="pa-line" aria-expanded={active} aria-controls={active ? panelId : undefined}
              onClick={() => toggleRow(row.id)}>
              <LineIcon size={16} strokeWidth={1.65} aria-hidden="true" className="pa-list-icon" />
              <span className="pa-line-text">{displayed}</span>
              {note && <span className="pa-line-note">{note}</span>}
              <Codicon name={active ? 'chevron-up' : 'chevron-down'} size={14} />
            </button>
            {active && <div id={panelId}>{props.detail(row)}</div>}
          </div>
        </div>
      })}
    </div>
    {shown.length < matches.length && <Button variant="ghost" type="button" size="sm" className="pa-load-next"
      onClick={() => setLimit(shown.length + batch)}>查看更多<Codicon name="chevron-down" size={13} /></Button>}
  </div>
}
