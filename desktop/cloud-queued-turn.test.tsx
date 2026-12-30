import { act, cleanup } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { type ChatMessage, chatMessageText, textPart } from '@/lib/chat-messages'

import { acceptCloudQueue, finishCloudQueue, insertCloudQuestion, startCloudQueue } from './cloud-queued-turn'
import { renderMessageStream } from './session/hooks/use-message-stream/test-harness'

beforeEach(() => { vi.stubGlobal('personalAgentCloud', { restrictedRelay: true }) })
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function question(id: string): ChatMessage {
  return { id, role: 'user', timestamp: 1, parts: [textPart('same question')] }
}

function admit(id: string, session = 'sid') {
  return acceptCloudQueue(session, { admission_id: id, status: 'queued' }, question('local-' + id))
}

it('shows the next queued question at its actual start, before any of its answer arrives', () => {
  const session = 'live-queue'
  const stream = renderMessageStream(session)
  const send = (type: string, id: string, text = '') => act(() => stream.handleEvent({
    type, admission_id: id, session_id: session, payload: { text }
  } as never))
  stream.states.set(session, { ...stream.state(), messages: [question('initial')] })
  send('message.start', 'first')
  expect(admit('next', session)).toBeUndefined()
  expect(stream.state().messages).toHaveLength(1)
  send('message.complete', 'first', 'one')
  send('message.start', 'next')
  expect(stream.state().messages.map(m => chatMessageText(m))).toEqual(['same question', 'one', 'same question'])
  send('message.complete', 'next', 'two')
  expect(stream.state().messages.map(m => chatMessageText(m))).toEqual(['same question', 'one', 'same question', 'two'])
  expect(admit('next', session)).toBeUndefined()
  expect(startCloudQueue(session, 'next', 'default', 4)).toBeUndefined()
})

it('joins a late ACK before already painted deltas without duplicating either row', () => {
  expect(startCloudQueue('sid', 'early', 'default', 9)).toBeUndefined()
  const row = admit('early')
  expect(row).toMatchObject({ id: 'local-early', role: 'user', timestamp: 9 })
  const delta: ChatMessage = { id: 'stream', role: 'assistant', parts: [textPart('partial')] }
  const rows = insertCloudQuestion([delta], row, 'stream')
  expect(rows).toEqual([row, delta])
  expect(insertCloudQuestion(rows, row, 'stream')).toBe(rows)
  expect(admit('early')).toBeUndefined()
})

it('distinguishes equal prompts by admission, keeps profiles separate and ignores missing identity', () => {
  const receipt = { admission_id: 'same', status: 'queued', ref: { profile: 'blue' } }
  acceptCloudQueue('one', receipt, question('a'))
  acceptCloudQueue('two', receipt, question('b'))
  expect(startCloudQueue('one', 'same', 'green', 1)).toBeUndefined()
  expect(startCloudQueue('one', undefined, 'blue', 1)).toBeUndefined()
  expect(startCloudQueue('two', 'same', 'blue', 1)?.id).toBe('b')
  expect(startCloudQueue('one', 'same', 'blue', 1)?.id).toBe('a')
})

it('does not append a question already present in committed history', () => {
  const rows = [{ ...question('server'), rowId: 41 }]
  acceptCloudQueue('sid', { admission_id: 'seen', status: 'started', user_row_id: 41 }, question('optimistic'))
  const row = startCloudQueue('sid', 'seen', undefined, 10)
  expect(row?.rowId).toBe(41)
  expect(insertCloudQuestion(rows, row)).toBe(rows)
  expect(insertCloudQuestion(rows, question('no-row-id'))).toBe(rows)
})

it.each(['unknown', 'terminal'])('ignores %s receipts and subsequent stale events', status => {
  const receipt = { status, admission_id: status }
  expect(acceptCloudQueue('sid', receipt, question(status))).toBeUndefined()
  expect(startCloudQueue('sid', status, undefined, 1)).toBeUndefined()
  expect(admit(status)).toBeUndefined()
})

it('does not append a question if a completed event beats both the start and ACK', () => {
  finishCloudQueue('sid', 'finished', 'default')
  expect(admit('finished')).toBeUndefined()
  expect(startCloudQueue('sid', 'finished', undefined, 1)).toBeUndefined()
})

it('does not change a regular Hermes session', () => {
  vi.unstubAllGlobals()
  expect(admit('local')).toBeUndefined()
  vi.stubGlobal('personalAgentCloud', { restrictedRelay: true })
  expect(startCloudQueue('sid', 'local', undefined, 1)).toBeUndefined()
})
