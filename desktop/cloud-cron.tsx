import { useNavigate } from 'react-router'
import { forgetSessionOwnerHintsForSession, requestSessionResume, sessionOwnerRouteFromRow } from '@/store/session'
import { CronView } from './cron'
import { openSession } from './open-session'
import { navigateToWorkspacePage, NEW_CHAT_ROUTE } from './routes'

export default function CloudCron() {
  const navigate = useNavigate()
  return <CronView embedded onClose={() => navigateToWorkspacePage(navigate, NEW_CHAT_ROUTE)}
    onOpenSession={(id, row) => {
      const owner = sessionOwnerRouteFromRow(row)
      if (owner) requestSessionResume(id, owner)
      else {
        forgetSessionOwnerHintsForSession(id)
        requestSessionResume(id)
      }
      openSession(id, navigate)
    }} />
}
