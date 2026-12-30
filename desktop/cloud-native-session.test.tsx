// @vitest-environment jsdom
import { cleanup, renderHook } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { desktopGit } from '@/lib/desktop-git'
import { $connection, $gatewayState } from '@/store/session'
import { useBusyInputMode } from '@/app/session/hooks/use-busy-input-mode'
import { routeSessionId } from '@/app/routes'
import { cloudAttachmentWarning, outsideCloudWorkspace } from './cloud-relay'

function cloud() {
  vi.stubGlobal('personalAgentCloud', { restrictedRelay: true, nativeManagement: true })
}

afterEach(() => {
  cleanup()
  $gatewayState.set('closed')
  $connection.set(null)
  vi.unstubAllGlobals()
})

it('queues typed input on a managed chat without trying to redirect or fetch the interrupt default', () => {
  cloud()
  $connection.set({ mode: 'remote', wsUrl: 'ws://localhost/api/ws?native_dial=fixture' } as never)
  $gatewayState.set('open')
  const request = vi.fn().mockResolvedValue({ value: 'interrupt' })
  const view = renderHook(() => useBusyInputMode({ sessionId: 'abc', storedSessionId: null, requestGateway: request }))
  expect(view.result.current).toBe('queue')
  expect(request).not.toHaveBeenCalled()
})

it('does not resolve the optional board as a session on a cloud profile', () => {
  cloud()
  expect(routeSessionId('/kanban?tab=board')).toBeNull()
  expect(routeSessionId('/kanban-notes')).toBe('kanban-notes')
  expect(routeSessionId('/new-project')).toBe('new-project')
})

it('skips automatic git reads for a runtime directory and preserves the mounted project', async () => {
  cloud()
  const api = vi.fn()
  vi.stubGlobal('hermesDesktop', { api })
  expect(outsideCloudWorkspace('/workspace')).toBe(false)
  expect(outsideCloudWorkspace('/workspace/notes')).toBe(false)
  expect(outsideCloudWorkspace('/workspace-more')).toBe(true)
  expect(outsideCloudWorkspace('/workspace/../elsewhere')).toBe(true)
  await expect(desktopGit()?.repoStatus('/runtime')).resolves.toBeNull()
  await expect(desktopGit()?.review.revParse('/runtime', 'HEAD')).resolves.toBeNull()
  await expect(desktopGit()?.review.list('/runtime', 'uncommitted' as never))
    .resolves.toEqual({ files: [], base: null })
  expect(api).not.toHaveBeenCalled()
})

it('warns about unsupported bytes before submitting the text or clearing the chips', () => {
  const images = [{ kind: 'image', path: 'sample.png' }]
  expect(cloudAttachmentWarning(images)).toBeNull()
  cloud()
  expect(cloudAttachmentWarning(images)).toContain('移除图片')
  expect(cloudAttachmentWarning([{ kind: 'file', path: 'notes.txt' }])).toContain('工作区')
  expect(cloudAttachmentWarning([{ kind: 'url' }])).toBeNull()
  expect(cloudAttachmentWarning([])).toBeNull()
  expect(images).toHaveLength(1)
})
