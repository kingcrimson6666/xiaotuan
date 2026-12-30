import { atom } from 'nanostores'

// This identifier also exists when a legacy server delegates recents to Hermes.
// Keep it independent of the sidebar, its session list and timeline updates.
export const $cloudWorkspaceId = atom<string | undefined>(undefined)
