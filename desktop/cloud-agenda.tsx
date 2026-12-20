import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'

import { labels, scopes, type Act, type Item, type Open, type Snapshot } from './cloud-assistant-model'
import { matches, stampCN } from './cloud-desk'
import { Options, ReadingList } from './cloud-reading'
import { Evidence, evidenceIds } from './cloud-evidence'

const kindLabels: Record<string, string> = {
  task: '任务', goal: '目标', comparison: '比较', proposal: '建议', wait: '等待回复', constraint: '学习安排'
}
const filters = [
  { id: 'all', label: '全部' }, { id: 'open', label: '进行中' }, { id: 'late', label: '已逾期' }, { id: 'goals', label: '目标' },
  { id: 'closed', label: '已结束' }
] as const
const needsInput = (item: Item) => item.status === 'pending' || item.status === 'needs_time'
export const ongoing = (item: Item) => needsInput(item) || ['active', 'waiting', 'paused'].includes(item.status)
export const overdue = (item: Item) => ['active', 'waiting'].includes(item.status) &&
  !!item.due_at && Date.parse(item.due_at) < Date.now()
const priority = (item: Item) => needsInput(item) ? 0 : !ongoing(item) ? 3 : item.status === 'paused' ? 2 : 1
function agendaTime(item: Item) {
  return Math.min(...[item.due_at, item.remind_at].map(t => t ? Date.parse(t) : Infinity).filter(Number.isFinite))
}
function sortItems(a: Item, b: Item) {
  const diff = priority(a) - priority(b) || Number(overdue(b)) - Number(overdue(a))
  return diff || (priority(a) < 2 ? agendaTime(a) - agendaTime(b) || 0 : 0)
}

export function Controls({ item, act, simple = false }: { item: Item; act: Act; simple?: boolean }) {
  if (item.status === 'pending') return <div className="pa-flexline">
    <Button size="sm" onClick={() => void act('accept', item)}>同意</Button>
    <Button size="sm" variant="outline" onClick={() => void act('reject', item)}>拒绝</Button>
  </div>
  if (!ongoing(item)) return null
  const options = <>
    {item.status !== 'needs_time' && item.status !== 'paused' && <>
      <Button size="sm" variant={simple ? 'ghost' : 'outline'} onClick={() => void act('pause', item)}>暂停</Button>
      {item.kind !== 'constraint' && <Button size="sm" variant={simple ? 'ghost' : 'secondary'}
        onClick={() => void act('snooze', item, { minutes: 120 })}>延后两小时</Button>}
    </>}
    <Button size="sm" variant="ghost" onClick={() => void act('stop', item)}>停止跟进</Button>
  </>
  return <div className="pa-flexline">
    <Button size="sm" onClick={() => void act('complete', item)}><Codicon name="check" />完成</Button>
    {item.status === 'paused' && <Button size="sm" variant="outline" onClick={() => void act('resume', item)}>恢复跟进</Button>}
    {simple ? <Options label="更多操作">{options}</Options> : options}
  </div>
}

function itemTone(item: Item) {
  if (overdue(item)) return 'destructive'
  if (needsInput(item)) return 'warn'
  if (item.status === 'completed') return 'success'
  return priority(item) === 1 ? 'default' : 'muted'
}
interface AgendaProps { state: Snapshot; act: Act; open: Open; mainId?: string }

function TaskDetail({ item, act, state, open, mainId }: AgendaProps & { item: Item }) {
  const deliveries = (state.deliveries || []).filter(d => d.item_id === item.id && d.cid)
  const facts = [
    ['所属项目', item.project], ['负责人', item.owner], ['交付给', item.recipient],
    ['截止时间', stampCN(item.due_at)], ['提醒时间', stampCN(item.remind_at)],
    ['授权范围', item.scope?.map(k => scopes[k] || k).join('、')]
  ].filter(pair => pair[1])
  return <article className="pa-reading pa-task-detail" aria-label="事项详情">
    <div className="pa-flexline"><Badge variant={itemTone(item)}>{labels[item.status] || item.status}</Badge>
      <span className="pa-meta">{kindLabels[item.kind || ''] || '事项'}</span>
      {overdue(item) && <span className="pa-due">已逾期</span>}</div>
    {!!facts.length && <dl className="pa-facts">{facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>}
    {item.reason && <p className="pa-reason">{item.reason}</p>}
    {item.draft && <section className="pa-prose"><h3>草稿</h3><p>{item.draft}</p></section>}
    {item.plan?.length ? <section className="pa-prose"><h3>计划</h3><ol>{item.plan.map((line, i) =>
      typeof line === 'string' && <li key={i}>{line}</li>)}</ol></section> : null}
    {item.notice && <div><small>归档会话提醒 · {stampCN(item.notice_at)}</small><p>{item.notice}</p></div>}
    <Controls item={item} act={act} simple />
    {deliveries.length > 0 && <div className="pa-reminded">
      <h3><Codicon name="bell" />已送达的提醒</h3>
      {deliveries.map(d => <Button key={d.id} variant="text" size="inline" onClick={() => open(d.cid!, d.id)}
        aria-label={'查看提醒 · ' + stampCN(d.at)}>
        {stampCN(d.at)}<Codicon name="link-external" size={13} />
      </Button>)}
    </div>}
    <Evidence ids={evidenceIds(item, item.history)} open={open} mainId={mainId} />
  </article>
}

function itemGroup(item: Item) {
  if (needsInput(item)) return '待确认'
  if (overdue(item)) return '已逾期'
  if (item.status === 'paused') return '已暂停'
  return ongoing(item) ? '跟进中' : '已结束'
}

function itemNote(item: Item) {
  if (!ongoing(item) || needsInput(item)) return labels[item.status] || item.status
  if (item.due_at) return (overdue(item) ? '' : '截止 ') + stampCN(item.due_at, true)
  if (item.remind_at) return '提醒 ' + stampCN(item.remind_at, true)
  if (item.kind === 'goal') return '目标'
  if (item.status === 'waiting') return '等待回复'
  return item.last_notice_at ? '已提醒' : ''
}

export function Agenda({ title, ...props }: AgendaProps & { title: string }) {
  const [view, setView] = useState('all')
  const rows = [...props.state.items].sort(sortItems)
  const check = (item: Item) => view === 'all' || (view === 'goals' ? item.kind === 'goal'
    : view === 'late' ? overdue(item) : view === 'open' ? ongoing(item) : !ongoing(item))
  return <ReadingList title={title} subject="事项" rows={rows} main={ongoing}
    search={(item, query) => check(item) && matches(query, item.title, item.project, item.owner,
      item.recipient, labels[item.status], kindLabels[item.kind || ''], itemGroup(item))}
    filters={<select className="pa-pick" aria-label="事项筛选" value={view} onChange={e => setView(e.target.value)}>
      {filters.map(f => <option key={f.id} value={f.id}>{f.label}</option>)}
    </select>}
    reset={() => setView('all')} group={itemGroup} label={item => item.title} note={itemNote}
    detail={item => <TaskDetail item={item} {...props} />} />
}
