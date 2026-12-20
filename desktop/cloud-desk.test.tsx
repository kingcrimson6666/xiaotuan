// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AssistantPanel, assistantSections } from './cloud-assistant'
import { CloudSecurityPage, startCloudSecurityPolling } from './cloud-security'

let stop: undefined | (() => void)
afterEach(() => { cleanup(); stop?.(); stop = undefined; vi.unstubAllGlobals() })

function page(id: string, overrides: Record<string, unknown>) {
  const writes: unknown[] = []
  const open = vi.fn()
  const state = { memories: [], briefs: [], items: [], deliveries: [], settings: { mode: 'secretary' }, ...overrides }
  vi.stubGlobal('personalAgentCloud', { request: async (_: string, opts: { body?: unknown }) => {
    if (opts.body) writes.push(opts.body)
    return { status: 200, body: structuredClone(state) }
  } })
  render(<AssistantPanel section={assistantSections.find(s => s.id === id)!} open={open} />)
  return { writes, open }
}

it('filters the entire memory index and keeps the correction on the selected entry', async () => {
  const memories = Array.from({ length: 29 }, (_, i) => ({ id: String(i), text: '路线 ' + i, kind: 'record' }))
  const { writes } = page('memories', { memories: [...memories, { id: 'm', revision: 5, text: '偏好合并周报', kind: 'preference' }] })
  fireEvent.click(await screen.findByRole('button', { name: '查找记忆' }))
  fireEvent.change(await screen.findByRole('textbox', { name: '搜索记忆' }), { target: { value: '周报' } })
  expect(screen.queryByText('路线 0')).toBeNull()
  fireEvent.click(screen.getByText('偏好合并周报'))
  fireEvent.click(screen.getByRole('button', { name: '纠正' }))
  fireEvent.change(screen.getByLabelText('纠正内容'), { target: { value: '按周发送周报' } })
  expect(writes).toEqual([])
  await act(async () => { fireEvent.click(screen.getByText('保存纠正')) })
  expect(writes).toEqual([expect.objectContaining({ action: 'correct', target_id: 'm', expected_revision: 5, payload: { text: '按周发送周报' } })])
})

it('keeps the draft on its original record across insertions and reconciles a remote correction before saving', async () => {
  const memories = [{ id: 'old', revision: 4, text: '旧习惯', kind: 'preference' }]
  const { writes } = page('memories', { memories })
  fireEvent.click(await screen.findByText('旧习惯'))
  fireEvent.click(await screen.findByRole('button', { name: '纠正' }))
  fireEvent.change(screen.getByLabelText('纠正内容'), { target: { value: '我的草稿' } })
  memories.unshift({ id: 'new', revision: 1, text: '新话题', kind: 'fact' })
  await act(async () => { window.dispatchEvent(new Event('focus')) })
  expect(screen.getByText('新话题')).toBeTruthy()
  expect(screen.getByDisplayValue('我的草稿')).toBeTruthy()
  memories[1] = { ...memories[1]!, revision: 5, text: '另一台设备上的修改' }
  await act(async () => { window.dispatchEvent(new Event('focus')) })
  expect(screen.getByRole('alert').textContent).toContain('另一台设备上的修改')
  expect(screen.queryByText('保存纠正')).toBeNull()
  fireEvent.click(screen.getByText('用当前草稿继续编辑'))
  expect(writes).toEqual([])
  await act(async () => { fireEvent.click(screen.getByText('保存纠正')) })
  expect(writes).toEqual([expect.objectContaining({ action: 'correct', target_id: 'old', expected_revision: 5, payload: { text: '我的草稿' } })])
})

it('asks before forgetting a memory or stopping a whole conversation and never submits on cancel', async () => {
  const { writes } = page('memories', { memories: [
    { id: 'm', text: '晨跑后开会', role: 'user', revision: 3, cid: 'c' }
  ] })
  fireEvent.click(await screen.findByText('晨跑后开会'))
  for (const name of ['遗忘', '不再记忆此会话']) {
    fireEvent.click(screen.getByRole('button', { name: '更多操作' }))
    fireEvent.click(await screen.findByRole('button', { name }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(name === '遗忘' ? '确认遗忘' : '确认停用')).toBeTruthy()
    await act(async () => { fireEvent.click(dialog.getByRole('button', { name: '取消' })) })
    expect(writes).toEqual([])
  }
})

it('uses the overdue filter only for active work with a missed deadline', async () => {
  const due_at = '2020-03-20T14:55:00+08:00'
  const { writes } = page('items', { items: [
    { id: 'a', title: '已提交', status: 'completed', due_at },
    { id: 'b', title: '整理访谈', status: 'active', due_at },
    { id: 'c', title: '核对明细', status: 'waiting', due_at },
    { id: 'd', title: '稍后处理', status: 'paused', due_at }
  ] })
  expect(await screen.findByRole('heading', { name: '已逾期' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '查找事项' }))
  fireEvent.change(screen.getByLabelText('事项筛选'), { target: { value: 'late' } })
  expect(screen.getByText('整理访谈')).toBeTruthy()
  expect(screen.getByText('核对明细')).toBeTruthy()
  expect(screen.queryByText('已提交')).toBeNull()
  expect(screen.queryByText('稍后处理')).toBeNull()
  expect(writes).toEqual([])
})

it('keeps quiet hours local until an explicit save and accepts a zero daily limit', async () => {
  const { writes } = page('settings', { settings: { mode: 'secretary', quiet_start: '23:00', quiet_end: '08:00', daily_limit: 2 } })
  fireEvent.click(await screen.findByText('调整时段与上限'))
  fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '22:00' } })
  fireEvent.click(screen.getByText('取消'))
  expect(writes).toEqual([])
  fireEvent.click(screen.getByText('调整时段与上限'))
  fireEvent.change(screen.getByLabelText('每日主动提醒上限'), { target: { value: '0' } })
  await act(async () => { fireEvent.click(screen.getByText('保存设置')) })
  expect(writes).toEqual([expect.objectContaining({ action: 'settings', payload: {
    quiet_start: '23:00', quiet_end: '08:00', daily_limit: 0
  } })])
})

it('puts the proposal ahead of closed items and can reopen the exact reminder from history', async () => {
  const { writes, open } = page('items', { items: [
    { id: 'c', title: '差旅核销', status: 'completed' }, { id: 'a', title: '核对车票', status: 'pending', scope: ['follow'] }
  ], deliveries: [{ id: 'msg', cid: 'travel', item_id: 'c', at: '2026-12-14T12:12:00+08:00' }] })
  fireEvent.click(await screen.findByText('核对车票'))
  expect(await screen.findByRole('button', { name: '同意' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '查找事项' }))
  fireEvent.change(screen.getByRole('textbox', { name: '搜索事项' }), { target: { value: '差旅' } })
  expect(screen.queryByRole('button', { name: '同意' })).toBeNull()
  fireEvent.click(screen.getByText('差旅核销'))
  fireEvent.click(screen.getByRole('button', { name: /查看提醒/ }))
  expect(open).toHaveBeenCalledWith('travel', 'msg')
  expect(writes).toEqual([])
})

it('reads each saved report separately without regenerating its history or loading all sources', async () => {
  const { writes } = page('briefs', { briefs: [
    { id: 'w', at: '2026-12-14T14:22:00+08:00', period: 'week', text: '本周回顾 · 2026-12-14 至 2026-12-14 14:22\n已完成\n• 发出会前资料', sources: ['a','b','a'] },
    { id: 'd', at: '2026-12-13T13:15:00+08:00', period: 'day', text: '今日简报 · 2026-12-13 至 2026-12-13 13:15\n待办\n• 预订车票' }
  ] })
  expect(await screen.findByRole('heading', { name: '已完成' })).toBeTruthy()
  expect(screen.getByText('发出会前资料')).toBeTruthy()
  fireEvent.change(screen.getByLabelText('历史简报'), { target: { value: 'd' } })
  expect(screen.getByText('预订车票')).toBeTruthy()
  expect(screen.queryByText('发出会前资料')).toBeNull()
  expect(writes).toEqual([])
})

it('loads only the chosen source and preserves the correct original conversation after switching', async () => {
  const open = vi.fn()
  const paths: string[] = []
  vi.stubGlobal('personalAgentCloud', { request: async (url: string) => {
    if (url.endsWith('/assistant')) return { status: 200, body: {
      briefs: [{ id: 'r', text: '本周小结', sources: ['first', 'second', 'first'] }]
    } }
    const id = url.split('/').at(-1)
    paths.push(id!)
    return { status: 200, body: { id, text: '依据 ' + id, conversation_id: 'chat-' + id } }
  } })
  render(<AssistantPanel section={assistantSections.find(s => s.id === 'briefs')!} open={open} />)
  expect(await screen.findByText('共 2 条')).toBeTruthy()
  expect(paths).toEqual([])
  fireEvent.click(screen.getByText('查看依据'))
  await screen.findByText('依据 first')
  expect(paths).toEqual(['first'])
  fireEvent.click(screen.getByLabelText('下一条依据'))
  await screen.findByText('依据 second')
  fireEvent.click(screen.getByText('打开原会话'))
  expect(screen.queryByText('依据 first')).toBeNull()
  expect(paths).toEqual(['first', 'second'])
  expect(open).toHaveBeenCalledWith('chat-second', 'second')
})

it('keeps the first view quiet and lets a single row expand and collapse without acting', async () => {
  const { writes } = page('items', { items: [
    { id: 'due', title: '确认时间', status: 'pending' }, { id: 'follow', title: '改讲稿', status: 'active' },
    { id: 'past', title: '寄出样品', status: 'completed' }
  ] })
  await screen.findByText('改讲稿')
  expect(screen.queryByText('寄出样品')).toBeNull()
  expect(screen.queryByRole('article')).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(screen.queryByRole('combobox')).toBeNull()
  expect(screen.queryByText('拒绝')).toBeNull()
  fireEvent.click(screen.getByText('确认时间'))
  expect(screen.getByText('拒绝')).toBeTruthy()
  fireEvent.click(screen.getByText('改讲稿'))
  expect(screen.queryByText('拒绝')).toBeNull()
  expect(screen.getByText('完成')).toBeTruthy()
  expect(screen.queryByText('停止跟进')).toBeNull()
  fireEvent.click(screen.getByText('改讲稿'))
  expect(screen.queryByRole('article')).toBeNull()
  expect(writes).toEqual([])
})

it('keeps assistant transcripts in search and restores the personal list when closing search', async () => {
  const { writes } = page('memories', { memories: [
    { id: 'a', role: 'assistant', kind: 'record', text: '长回复' },
    { id: 'u', role: 'user', text: '喜欢自然光' }
  ] })
  await screen.findByText('喜欢自然光')
  expect(screen.queryByText('长回复')).toBeNull()
  expect(screen.queryByText('纠正')).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '查找记忆' }))
  expect(screen.getByText('长回复')).toBeTruthy()
  fireEvent.change(screen.getByLabelText('记忆来源'), { target: { value: 'replies' } })
  expect(screen.queryByText('喜欢自然光')).toBeNull()
  fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' })
  expect(screen.getByText('喜欢自然光')).toBeTruthy()
  expect(screen.queryByText('长回复')).toBeNull()
  expect(writes).toEqual([])
})

it('starts with a single generation entry and no history selector for one report', async () => {
  const { writes } = page('briefs', { briefs: [{ id: 'a', period: 'day', text: '今日安排' }] })
  await screen.findByText('今日安排')
  expect(screen.queryByLabelText('历史简报')).toBeNull()
  expect(screen.getAllByRole('button')).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: '生成简报' }))
  expect(writes).toEqual([])
  const generate = await screen.findByRole('button', { name: '生成本周简报' })
  await act(async () => { fireEvent.click(generate) })
  expect(writes).toEqual([expect.objectContaining({ action: 'brief', payload: { period: 'week' } })])
})

it('shows a short opening sentence, expands in place and leaves subsequent content searchable', async () => {
  const text = '整理读书会的交接单。请把议程、资料和时间都列出来。'
  const { writes } = page('memories', { memories: [{ id: 'm', role: 'user', text }] })
  const short = await screen.findByText('整理读书会的交接单。')
  expect(screen.queryByText(text)).toBeNull()
  fireEvent.click(short)
  expect(screen.getByText(text)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '查找记忆' }))
  fireEvent.change(screen.getByLabelText('搜索记忆'), { target: { value: '议程' } })
  expect(screen.getByText(text)).toBeTruthy()
  expect(writes).toEqual([])
})

it('shows identical source content once without losing the link to its original', async () => {
  const open = vi.fn()
  const memory = { id: 'a', text: '每天留十分钟读书', role: 'user', source_id: 'src' }
  vi.stubGlobal('personalAgentCloud', { request: async (url: string) => ({ status: 200, body:
    url.endsWith('/assistant') ? { memories: [memory] } : { text: memory.text, id: 'src', conversation_id: 'book' }
  }) })
  render(<AssistantPanel section={assistantSections.find(s => s.id === 'memories')!} open={open} />)
  fireEvent.click(await screen.findByText(memory.text))
  fireEvent.click(screen.getByText('查看依据'))
  expect(await screen.findByText('与原文一致')).toBeTruthy()
  expect(screen.getAllByText(memory.text)).toHaveLength(1)
  fireEvent.click(screen.getByText('打开原会话'))
  expect(open).toHaveBeenCalledWith('book', 'src')
})

it('condenses a same-day range, preserves draft text and switches reports without a write', async () => {
  const draft = '邀请大家参加周末的活动。'.repeat(10)
  const { writes } = page('briefs', { briefs: [
    { id: 'day', text: '今日简报 · 2026-12-14 至 2026-12-14 15:00\n草稿（未发送）\n• ' + draft },
    { id: 'week', text: '本周回顾 · 2026-12-10 至 2026-12-14 14:00\n已完成\n• 周报' }
  ] })
  await screen.findByText('2026-12-14 15:00')
  const summary = screen.getByText(draft).closest('summary')!
  expect(summary.closest('details')?.open).toBe(false)
  fireEvent.click(summary)
  expect(summary.closest('details')?.open).toBe(true)
  fireEvent.change(screen.getByLabelText('历史简报'), { target: { value: 'week' } })
  expect(screen.getByText('2026-12-10 至 2026-12-14 14:00')).toBeTruthy()
  expect(screen.queryByText(draft)).toBeNull()
  expect(writes).toEqual([])
})

it('keeps approval search local and shows activity without opening a decision', async () => {
  const request = vi.fn(async (url: string) => ({ status: 200, body:
    url.endsWith('security/status') ? { enabled: true } : url.includes('activity') ? { events: [{ kind: 'rejected', device: '平板' }] } :
    { approvals: [{ id: 'a', subject: '会议变更', status: 'pending' }, { id: 'b', subject: '行程回执', status: 'completed' }] }
  }))
  vi.stubGlobal('personalAgentCloud', { request })
  stop = startCloudSecurityPolling()
  render(<CloudSecurityPage />)
  fireEvent.change(await screen.findByRole('textbox', { name: '搜索审批' }), { target: { value: '行程' } })
  const pane = within(screen.getByRole('region', { name: '审批记录' }))
  expect(pane.queryByText('会议变更')).toBeNull()
  expect(pane.getByText('行程回执')).toBeTruthy()
  expect(await screen.findByText(/平板/)).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(request.mock.calls.every(([url]) => !url.endsWith('/decision'))).toBe(true)
})
