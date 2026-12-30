import { act, cleanup, render, renderHook, waitFor } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { useHistoryWindow } from '@/app/chat/history-window'
import { TIMELINE_REVEAL_EVENT } from '@/components/assistant-ui/thread/timeline-data'
import { TranscriptWindowProvider } from '@/components/assistant-ui/thread/transcript-window'
import { useTimelineReveal } from '@/components/assistant-ui/thread/use-timeline-reveal'
import type { ChatMessage } from '@/lib/chat-messages'

const view = { $messages: { get: () => [] } }
vi.mock('@/app/chat/session-view', () => ({ useSessionView: () => view }))

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const index = (ids: number[], more = false) => ({
  entries: ids.map(row_id => ({ row_id, preview: 'prompt', timestamp: row_id })),
  pagination: { has_more: more, next_cursor: more ? ids.at(-1) : null }
})

function reader(storedId: string) {
  const api = vi.fn()
  vi.stubGlobal('hermesDesktop', { api })
  const { result } = renderHook(() => useHistoryWindow({
    scopeKey: storedId, storedId, scope: { profile: 'default' }, isCurrent: () => true
  }))
  const page = (includeAnswer: boolean) => ({
    session_id: storedId,
    messages: [
      { id: 40, role: 'user', content: 'question', timestamp: 40 },
      ...(includeAnswer ? [{ id: 45, role: 'assistant', content: 'answer', timestamp: 45 }] : [])
    ],
    pagination: { has_older: true, has_newer: true, limit: 120, offset: 20, order: 'oldest' }
  })
  return { api, result, page }
}

it('pages the prompt index and opens the exact answer in the bounded owner history window', async () => {
  const { api, result, page } = reader('fixture-deep')
  api.mockResolvedValueOnce(index([10, 20], true))
    .mockResolvedValueOnce(index([40, 50]))
    .mockResolvedValueOnce(page(true))
  let selected: string | null = null
  await act(async () => {
    selected = await result.current.revealRow(45, new AbortController().signal, true)
  })
  const calls = api.mock.calls.map(([r]) => new URL(r.path, 'https://fixture.invalid'))
  expect(calls.map(c => c.pathname)).toEqual([
    '/api/sessions/fixture-deep/timeline', '/api/sessions/fixture-deep/timeline',
    '/api/sessions/fixture-deep/messages/around'
  ])
  expect(calls[1].searchParams.get('after_row_id')).toBe('20')
  expect(calls[2].searchParams.get('row_id')).toBe('40')
  expect(calls[2].searchParams.get('limit')).toBe('120')
  expect(selected).toBeTruthy()
  expect(result.current.page?.messages.find(m => m.id === selected)?.rowId).toBe(45)
})

it('does not substitute the preceding question for a missing answer', async () => {
  const { api, result, page } = reader('fixture-absent')
  api.mockResolvedValueOnce(index([40, 50])).mockResolvedValueOnce(page(false))
  await act(async () => {
    expect(await result.current.revealRow(45, new AbortController().signal, true)).toBeNull()
  })
  expect(api).toHaveBeenCalledTimes(2)
  expect(result.current.page).toBeNull()
})

it('preserves the current view without calling around if no prompt precedes the answer', async () => {
  const { api, result } = reader('fixture-orphan')
  api.mockResolvedValueOnce(index([60]))
  await act(async () => {
    expect(await result.current.revealRow(45, new AbortController().signal, true)).toBeNull()
  })
  expect(api).toHaveBeenCalledTimes(1)
  expect(api.mock.calls[0][0].path).toContain('/timeline?')
  expect(result.current.page).toBeNull()
})

it('ignores a late index after navigation without opening a history page', async () => {
  const { api, result } = reader('fixture-cancel')
  const controller = new AbortController()
  let resolve!: (page: ReturnType<typeof index>) => void
  api.mockReturnValueOnce(new Promise(r => { resolve = r }))
  await act(async () => {
    const pending = result.current.revealRow(45, controller.signal, true)
    controller.abort()
    expect(await pending).toBeNull()
    resolve(index([40, 50]))
  })
  expect(api).toHaveBeenCalledTimes(1)
  expect(result.current.page).toBeNull()
})

it('waits for a grouped answer to mount without reading a page already in memory', async () => {
  vi.stubGlobal('CSS', { escape: (id: string) => id })
  const revealRow = vi.fn(async () => null)
  const messages: ChatMessage[] = [{ id: 'part', role: 'assistant', rowId: 45, parts: [{ type: 'text', text: 'ok' }] }]
  function Pane({ ready }: { ready: boolean }) {
    const viewport = useRef<HTMLDivElement>(null)
    useTimelineReveal({
      viewport, groups: [{ id: 'folded', weight: 1, indices: [0] }], hiddenCount: 0,
      renderBudget: 100, olderAvailable: false, revealBudget: vi.fn(), expandWindow: vi.fn(), prepare: vi.fn()
    })
    return <div ref={viewport} data-testid="target">{ready && <div data-message-id="part" />}</div>
  }
  const screen = (ready: boolean) => (
    <TranscriptWindowProvider value={{ currentMessages: messages, olderAvailable: false, expandWindow: vi.fn(), revealRow }}>
      <Pane ready={ready} />
    </TranscriptWindowProvider>
  )
  const ui = render(screen(false))
  const complete = vi.fn()
  const signal = new AbortController().signal
  act(() => {
    ui.getByTestId('target').dispatchEvent(new CustomEvent(TIMELINE_REVEAL_EVENT, {
      detail: { id: 'history:45', rowId: 45, answerRow: true, complete, signal }
    }))
  })
  ui.rerender(screen(true))
  await waitFor(() => expect(complete).toHaveBeenCalledWith('part'))
  expect(revealRow).not.toHaveBeenCalled()
})
