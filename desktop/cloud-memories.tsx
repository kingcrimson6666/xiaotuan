import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Codicon } from '@/components/ui/codicon'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Options, ReadingList } from './cloud-reading'
import { Textarea } from '@/components/ui/textarea'

import type { Act, Entry, Open } from './cloud-assistant-model'
import { matches, stampCN } from './cloud-desk'
import { Evidence, evidenceIds } from './cloud-evidence'

const kinds: Record<string, [string, string]> = {
  preference: ['个人偏好', 'heart'],
  procedure: ['做事习惯', 'list-ordered'],
  experience: ['经验', 'lightbulb'],
  relationship: ['人物关系', 'organization'],
  future: ['未来计划', 'calendar'],
  fact: ['事实', 'bookmark'],
  record: ['会话记录', 'comment-discussion']
}
const category = (entry: Entry) => kinds[entry.kind || ''] ?? ['其他', 'note']
const views = [{ id: 'all', label: '全部' }, { id: 'mine', label: '我说的' },
  { id: 'replies', label: '助理回复' }, { id: 'edited', label: '已纠正' }] as const

interface MemoryDetailProps { entry: Entry; act: Act; open: Open; mainId?: string }

function MemoryDetail({ entry, act, open, mainId }: MemoryDetailProps) {
  const [editing, setEditing] = useState<Entry>()
  const [confirm, setConfirm] = useState<{ action: 'forget' | 'disable_source'; original: Entry }>()
  const [text, setText] = useState('')
  const changed = editing && (entry.revision !== editing.revision || entry.text !== editing.text)
  const disable = confirm?.action === 'disable_source'
  const [label, icon] = category(entry)
  const basis = entry.basis || (entry.revision && entry.revision > 1 ? '用户纠正' : entry.role === 'user' ? '用户说明' : '来自记录')
  return <article className="pa-reading pa-memory-detail" aria-label="记忆详情">
    <div className="pa-type">
      <Codicon name={icon!} size={15} />{label}
      <span>{basis}</span>
      {entry.at && <time>{stampCN(entry.at)}</time>}
      {entry.expires && <span>有效期至 {stampCN(entry.expires)}</span>}
    </div>
    {editing && <form className="pa-correct" onSubmit={async e => {
      e.preventDefault()
      if (!changed && text.trim() && await act('correct', editing, { text: text.trim() })) setEditing(undefined)
    }}>
      <label htmlFor="pa-correction">纠正内容</label>
      <Textarea id="pa-correction" autoFocus rows={5} maxLength={2000} value={text} onChange={e => setText(e.target.value)} />
      {changed && <p role="alert">这条记忆已在其他设备更新为“{entry.text}”。你可以保留草稿继续编辑，或取消并查看新版本。</p>}
      <div className="pa-flexline">
        {changed ? <Button type="button" key="resume" size="sm" variant="outline" onClick={() => setEditing(entry)}>用当前草稿继续编辑</Button>
          : <Button type="submit" size="sm" disabled={!text.trim()}>保存纠正</Button>}
        <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(undefined)}>取消</Button>
      </div>
    </form>}
    <Evidence ids={evidenceIds(entry)} shownText={entry.text} open={open} mainId={mainId} />
    {!editing && <div className="pa-detail-tools">
      <Button size="sm" variant="outline" onClick={() => { setText(entry.text || ''); setEditing(entry) }}>
        <Codicon name="edit" />纠正
      </Button>
      <Options label="更多操作">
        <Button size="sm" variant="ghost" onClick={() => setConfirm({ action: 'forget', original: entry })}>遗忘</Button>
        {entry.cid && <Button size="sm" variant="ghost" onClick={() => setConfirm({ action: 'disable_source', original: entry })}>不再记忆此会话</Button>}
      </Options>
    </div>}
    {confirm && <ConfirmDialog open destructive dismissOnConfirm
      title={disable ? '停止记忆整个会话？' : '遗忘这条记忆？'}
      description={disable ? '该会话已提取的记忆及相关跟进会一起撤回，后续内容也不再记忆。原始聊天保留。'
        : '这条内容不再用于后续回忆。关联的简报或跟进可能被撤回，原始聊天保留。'}
      confirmLabel={disable ? '确认停用' : '确认遗忘'} cancelLabel="取消"
      onClose={() => setConfirm(undefined)}
      onConfirm={async () => {
        if (entry.revision !== confirm.original.revision || entry.cid !== confirm.original.cid) {
          throw new Error('这条记忆已更新，请先取消并核对最新内容。')
        }
        const ok = await act(confirm.action, disable ? { id: confirm.original.cid! } : confirm.original)
        if (!ok) throw new Error('未能确认更改，请核对最新记录。')
      }} />}
  </article>
}

interface MemoriesProps { rows: Entry[]; act: Act; open: Open; mainId?: string }

export function Memories({ title, rows, ...props }: MemoriesProps & { title: string }) {
  const [kind, setKind] = useState('')
  const [view, setView] = useState('all')
  const available = new Set(rows.map(entry => entry.kind))
  const matchesView = (entry: Entry) => view === 'all' || (view === 'mine' && entry.role === 'user') ||
    (view === 'replies' && entry.role === 'assistant') || (view === 'edited' && (entry.revision ?? 1) > 1)
  return <ReadingList title={title} subject="记忆" rows={rows}
    main={m => m.role !== 'assistant' || (m.revision ?? 1) > 1}
    search={(entry, query) => matchesView(entry) && (!kind || entry.kind === kind) &&
      matches(query, entry.text, category(entry)[0], entry.basis)}
    filters={<>
      <select className="pa-pick" aria-label="记忆来源" value={view} onChange={e => setView(e.target.value)}>
        {views.map(v => <option key={v.id} value={v.id}>{v.id === 'all' ? '全部来源' : v.label}</option>)}
      </select>
      <select className="pa-pick" aria-label="记忆类型" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="">所有类型</option>
        {Object.entries(kinds).map(([key, [label]]) =>
          (available.has(key) || key === kind) && <option key={key} value={key}>{label}</option>)}
      </select>
    </>}
    reset={() => { setKind(''); setView('all') }}
    group={m => stampCN(m.at, true).split(' ')[0] || ''}
    label={m => m.text || '未命名记忆'}
    note={(m, searching) => searching && m.role === 'assistant' ? '助理回复' : stampCN(m.at, true).split(' ')[1] || ''}
    detail={entry => <MemoryDetail entry={entry} {...props} />} />
}
