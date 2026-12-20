// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'

import { CanonicalDesktopProtocol } from '@/api/canonical-protocol'
import { localDisplayConfig, restrictedCloudRelay, saveLocalLanguage } from './cloud-relay'

afterEach(() => {
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

it('requests the transcript on a restricted cold or background resume without changing the target', () => {
  vi.stubGlobal('personalAgentCloud', { restrictedRelay: true })
  const protocol = new CanonicalDesktopProtocol()
  const params = { session_id: 'a', profile: 'default', defer_history: true, omit_messages: true }
  expect(restrictedCloudRelay()).toBe(true)
  expect(protocol.prepare('session.resume', params)).toEqual({ ...params, omit_messages: false })
  expect(params.omit_messages).toBe(true)
  expect(protocol.prepare('session.resume', { ...params, lazy: true })).toEqual({ ...params, omit_messages: false })
  expect(protocol.prepare('session.control.read', { session_id: 'a' })).toEqual({ session_id: 'a' })
})

it('keeps REST-backed Hermes and non-joint clients on their original paging protocol', () => {
  const protocol = new CanonicalDesktopProtocol()
  const params = { session_id: 'a', omit_messages: true }
  for (const bridge of [undefined, {}, { restrictedRelay: false }, { restrictedRelay: 'true' }]) {
    vi.stubGlobal('personalAgentCloud', bridge)
    expect(restrictedCloudRelay()).toBe(false)
    expect(protocol.prepare('session.resume', params)).toEqual(params)
  }
})

it('stores only a local language preference and leaves the remote config untouched', () => {
  expect(localDisplayConfig().display.language).toBe('zh')
  expect(saveLocalLanguage(undefined).ok).toBe(false)
  expect(saveLocalLanguage('en').ok).toBe(true)
  expect(localDisplayConfig()).toEqual({ display: { language: 'en' } })
})
