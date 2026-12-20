import { atom } from 'nanostores'
import { useStore } from '@nanostores/react'
import { useEffect } from 'react'
import type { Target } from './cloud-search-model'

export const $workspaceSearch = atom(false)
type Landing = {
  owner: string
  target: Exclude<Target, { type: 'chat' } | { type: 'pages' }> | { type: 'prompt'; text: string; hint: string }
}
const $landing = atom<Landing | null>(null)
let expiry: ReturnType<typeof setTimeout> | undefined
export function clearSearchTarget() {
  clearTimeout(expiry)
  $landing.set(null)
}
export function dismissWorkspaceSearch() {
  clearSearchTarget()
  $workspaceSearch.set(false)
}
export function focusSearchTarget(owner: string, target: Landing['target']) {
  clearSearchTarget()
  $landing.set({owner,target})
  expiry = setTimeout(clearSearchTarget,15000)
}
export function useSearchTarget(kind: Landing['target']['type'] | null, open: (item: Landing) => void) {
  const request = useStore($landing)
  useEffect(() => {
    if (!request || request.target.type !== kind || $landing.get() !== request) return
    clearSearchTarget()
    open(request)
  }, [request,kind,open])
}
