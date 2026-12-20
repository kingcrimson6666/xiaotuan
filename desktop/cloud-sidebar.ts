import type { SidebarSessionsRequest, SidebarSessionsResponse } from '@/api/sessions'
import type { PaginatedSessions, SessionInfo } from '@/types/hermes'

// The cloud relay only has one default profile. It cannot express the legacy
// source filters. Fetch one page, then partition it without minting three
// tickets or treating a failed read as an empty directory.
export async function readCloudSidebar(
  req: SidebarSessionsRequest, fetchPage: (limit: number) => Promise<PaginatedSessions>
): Promise<SidebarSessionsResponse> {
  const limit = Math.max(1, req.recentsLimit, req.cronLimit, req.messagingLimit)
  const read = () => fetchPage(limit)
  const page = await read().catch(async error => {
    if (!(error instanceof Error) || !/\b(?:502|503|504):\s*\{[^}]*"error"\s*:\s*"product_unavailable"/.test(error.message)) {
      throw error
    }
    // Retry only one idempotent list read. Each attempt needs a fresh ticket.
    await new Promise(resolve => setTimeout(resolve, 550))
    return read()
  })
  const take = (include: (row: SessionInfo) => boolean, max: number) => ({
    sessions: page.sessions.filter(include).slice(0, max),
    ...(page.errors?.length ? {errors: page.errors} : {})
  })
  const recents = take(row => !req.recentsExclude.includes(row.source || ''), req.recentsLimit)
  return {
    recents: {
      ...recents,
      profiles_truncated: { default: recents.sessions.length >= req.recentsLimit || page.sessions.length >= limit }
    },
    cron: take(row => row.source === 'cron', req.cronLimit),
    messaging: take(row => !!row.source && !req.messagingExclude.includes(row.source), req.messagingLimit),
    ...(page.storage ? {storage: page.storage} : {})
  }
}
