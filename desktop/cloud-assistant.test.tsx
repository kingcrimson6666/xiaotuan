// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { AssistantPanel, assistantSections } from './cloud-assistant'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('opens the exact source, applies revisions and refreshes a conflicting command without replay', async () => {
  const open = vi.fn()
  const state = {
    memories: [{ id: 'pref', text: '用中文', cid: 'trip', source_id: 'origin' }],
    items: [
      {
        id: 'i',
        title: '核对机票',
        notice: '归档会话提醒',
        notice_at: '2026-12-01T00:00:00Z',
        status: 'active',
        revision: 7,
        cid: 'trip'
      }
    ],
    briefs: [{ id: 'b', text: '今日差旅' }],
    deliveries: [],
    settings: { mode: 'secretary' }
  }
  const commands: Record<string, unknown>[] = []
  vi.stubGlobal('personalAgentCloud', {
    request: async (url: string, options: { body?: Record<string, unknown> }) => {
      if (url.endsWith('/sources/origin'))
        return { status: 200, body: { id: 'origin', text: '请用中文', conversation_id: 'trip' } }
      if (options.body) {
        commands.push(options.body)
        state.items[0]!.status = 'paused'
        return { status: 409, body: {} }
      }
      return { status: 200, body: structuredClone(state) }
    }
  })
  const page = (id: (typeof assistantSections)[number]['id']) =>
    <AssistantPanel section={assistantSections.find(section => section.id === id)!} open={open} mainId="main" />
  const { rerender } = render(page('memories'))
  expect(await screen.findByText('用中文')).toBeTruthy()
  expect(screen.queryByText('查看依据')).toBeNull()
  fireEvent.click(screen.getByText('用中文'))
  fireEvent.click(screen.getByText('查看依据'))
  fireEvent.click(await screen.findByText('打开原会话'))
  expect(open).toHaveBeenCalledWith('trip', 'origin')
  rerender(page('items'))
  fireEvent.click(await screen.findByText('核对机票'))
  expect(await screen.findByText('归档会话提醒')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '更多操作' }))
  fireEvent.click(await screen.findByText('暂停'))
  await waitFor(() => expect(screen.getByText('恢复跟进')).toBeTruthy())
  expect(commands).toEqual([
    { action: 'pause', target_id: 'i', expected_revision: 7, command_id: expect.any(String), payload: {} }
  ])
  rerender(page('briefs'))
  expect(await screen.findByText('今日差旅')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '生成本周简报' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '生成简报' }))
  expect(await screen.findByRole('button', { name: '生成本周简报' })).toBeTruthy()
  expect(screen.queryByLabelText('早报时间')).toBeNull()
  rerender(page('settings'))
  expect(screen.getByLabelText('早报时间')).toBeTruthy()
  expect(screen.getByLabelText('晚报时间')).toBeTruthy()
})

it('forwards only the bound, admitted native turn and checks revocations before admission', async () => {
  const { nativeCommand } = await import('./cloud-native-turn')
  const calls: unknown[] = []
  vi.stubGlobal('personalAgentCloud', {
    request: async (url: string, opts: { body: unknown }) => {
      if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: { trip: 'stored' } } }
      calls.push(opts.body)
      return { status: 200, body: {} }
    }
  })
  await nativeCommand('native_control', 'stored', 'a', '帮我记住早餐')
  await nativeCommand('native_turn', 'stored', 'b', 'token=sk-123456789abcdefghijk')
  await nativeCommand('native_turn', 'other', 'c', '普通消息')
  expect(calls).toHaveLength(0)
  await nativeCommand('native_control', 'stored', 'd', '别再提醒我')
  await nativeCommand('native_turn', 'stored', 'd', '别再提醒我')
  expect(calls).toEqual(
    ['native_control', 'native_turn'].map((action) => ({
      action,
      target_id: 'trip',
      command_id: action + '-d',
      payload: { text: '别再提醒我', stored_id: 'stored', submission_id: 'd' }
    }))
  )
})
