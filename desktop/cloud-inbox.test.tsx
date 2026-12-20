// @vitest-environment jsdom
import { expect, it } from 'vitest'
import { $gatewayState } from '@/store/session'
import { boundConversationTitle, cancelPendingOpen, directorySessions, readVisibleResults, whenNativeReady } from './cloud-inbox'

it('holds the latest navigation until native RPC is up, independently of the event socket', () => {
  const opened: string[] = []
  const oldState = $gatewayState.get()
  try {
    document.documentElement.dataset.paEvents = 'online'
    $gatewayState.set('connecting')
    whenNativeReady(() => opened.push('first'))
    whenNativeReady(() => opened.push('last'))
    expect(opened).toEqual([])
    $gatewayState.set('open')
    expect(opened).toEqual(['last'])
    $gatewayState.set('connecting')
    whenNativeReady(() => opened.push('cancelled'))
    cancelPendingOpen()
    $gatewayState.set('open')
    expect(opened).toEqual(['last'])
    whenNativeReady(() => opened.push('online'))
    expect(opened).toEqual(['last','online'])
  } finally {
    cancelPendingOpen()
    $gatewayState.set(oldState)
    delete document.documentElement.dataset.paEvents
  }
})

it('keeps cloud ordering, includes a folded pin and materializes native rows beyond the gateway page', () => {
  const workspace = {
    main_id: 'm',
    cursor: 4,
    conversations: ['m', 'b', 'a', 'p', 'old'].map((id) => ({
      id,
      title: id,
      summary: '',
      archived: false,
      unread: id === 'a'
    })),
    pinned_ids: ['p'],
    recent_ids: ['a', 'b', 'p']
  }
  const state = { workspace, bindings: { a: 'native-a', b: 'native-b', p: 'native-p' } }
  const groups = directorySessions(state, new Map())
  expect(groups.pins.map((s) => s.id)).toEqual(['native-p'])
  expect(groups.recent.map((s) => s.id)).toEqual(['native-a', 'native-b'])
  expect(groups.recent[0]?.unread).toBe(true)
})

it('uses only the currently bound child for a native tab title', () => {
  const directory = {
    workspace: { main_id: 'main', cursor: 3, conversations: ['main', 'one', 'two'].map(id =>
      ({ id, title: 'Title ' + id, summary: '', archived: false })) },
    bindings: { main: 'root', one: 'native-1', two: 'native-2' }
  }
  expect(boundConversationTitle(directory, 'root')).toBe('')
  expect(boundConversationTitle(directory, 'native-1')).toBe('Title one')
  expect(boundConversationTitle(directory, 'one')).toBe('')
  directory.bindings.one = 'rotated'
  expect(boundConversationTitle(directory, 'native-1')).toBe('')
  expect(boundConversationTitle(directory, 'rotated')).toBe('Title one')
  expect(boundConversationTitle(directory, null)).toBe('')
  expect(boundConversationTitle(null, 'native-2')).toBe('')
})

it('only acknowledges stable result rows intersecting a foreground transcript', () => {
  const ids = new Map([
    ['21', 4],
    ['22', 7]
  ])
  expect(readVisibleResults(ids, ['21', 'unrelated'], false)).toBe(0)
  expect(readVisibleResults(ids, ['unrelated'], true)).toBe(0)
  expect(readVisibleResults(ids, ['21'], true)).toBe(4)
  expect(readVisibleResults(ids, ['21', '22'], true)).toBe(7)
})
