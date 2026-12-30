import type { ChatMessage } from '@/lib/chat-messages'

import { restrictedCloudRelay } from './cloud-relay'

// The client submission id names the bubble. The owner's admission id names
// the execution. The two differ, and either the ACK or message.start can win.
// Only hold display state in this renderer. History remains authoritative.
type Receipt = {
  admission_id?: string
  ref?: { profile?: string }
  status?: string
  user_row_id?: number | null
}
type Turn = { waiting: ChatMessage } | { started: number } | 'consumed'
const turns = new Map<string, Turn>()

function turnKey(session: string, admission: unknown, profile: unknown) {
  if (!restrictedCloudRelay() || !session || typeof admission !== 'string' || !admission) return
  return JSON.stringify([profile || 'default', session, admission])
}

function remember(key: string, value: Turn) {
  turns.set(key, value)
  // Bound abandoned submissions and replay markers. A missed event can
  // always fall back to the ordinary committed-history refresh.
  if (turns.size > 200) turns.delete(turns.keys().next().value!)
}

function join(key: string, message: ChatMessage, started: number) {
  remember(key, 'consumed')
  return { ...message, timestamp: started }
}

export function acceptCloudQueue(session: string, receipt: Receipt, bubble: ChatMessage) {
  const key = turnKey(session, receipt.admission_id, receipt.ref?.profile)
  if (!key || bubble.role !== 'user') return
  if (receipt.status !== 'queued' && receipt.status !== 'started') {
    remember(key, 'consumed')
    return
  }
  const prior = turns.get(key)
  if (prior === 'consumed') return
  const id = receipt.user_row_id
  const message = typeof id === 'number' && Number.isSafeInteger(id) && id > 0 ? { ...bubble, rowId: id } : bubble
  if (prior && 'started' in prior) return join(key, message, prior.started)
  remember(key, { waiting: message })
}

export function startCloudQueue(session: string, admission: unknown, profile: unknown, at: number) {
  const key = turnKey(session, admission, profile)
  if (!key) return
  const prior = turns.get(key)
  if (prior && prior !== 'consumed' && 'waiting' in prior) return join(key, prior.waiting, at)
  if (!prior) remember(key, { started: at })
}

export function finishCloudQueue(session: string, admission: unknown, profile: unknown) {
  const key = turnKey(session, admission, profile)
  if (key) remember(key, 'consumed')
}

export function insertCloudQuestion(messages: ChatMessage[], question?: ChatMessage, streamId?: string | null) {
  if (!question || messages.some(row => row.id === question.id ||
      (question.rowId !== undefined && row.rowId === question.rowId))) return messages
  const stream = streamId ? messages.findIndex(row => row.id === streamId && row.role === 'assistant') : -1
  const index = stream < 0 ? messages.length : stream
  // A concurrent resume can already have hydrated the current user row
  // before the stream starts, even if the receipt lacked a row id.
  const tail = messages[index - 1]
  if (question.rowId === undefined && tail?.role === 'user' && tail.rowId !== undefined) return messages
  return [...messages.slice(0, index), question, ...messages.slice(index)]
}
