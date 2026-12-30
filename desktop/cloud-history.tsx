import { ArrowLeft, ArrowRight } from 'lucide-react'
import { createContext, type ReactNode, useContext, useLayoutEffect, useState } from 'react'
import { useLocation, useNavigate, useNavigationType } from 'react-router'
import { Tip } from '@/components/ui/tooltip'

export interface HistoryBounds { first: number; index: number; last: number }
const History = createContext<HistoryBounds | null>(null)

// HashRouter owns idx. Establish a new lower bound on reload, so back never
// crosses the current app instance. A push after back drops the forward branch.
export function advanceHistory(old: HistoryBounds | null, raw: unknown, action: string): HistoryBounds | null {
  if (typeof raw !== 'number' || !Number.isSafeInteger(raw) || raw < 0) return null
  if (!old || raw < old.first || raw > old.last + 1) return { first: raw, index: raw, last: raw }
  return { first: old.first, index: raw, last: action === 'PUSH' ? raw : Math.max(raw, old.last) }
}

// Stay above the title bar, which is remounted when a page takes the focus.
export function WorkspaceHistoryProvider({ children }: { children: ReactNode }) {
  const location = useLocation()
  const action = useNavigationType()
  const [range, setRange] = useState<HistoryBounds | null>(null)
  useLayoutEffect(() => {
    const index: unknown = window.history.state?.idx
    setRange(old => advanceHistory(old, index, action))
  }, [action, location.key])
  return <History.Provider value={range}>{children}</History.Provider>
}

export function WorkspaceHistory() {
  const navigate = useNavigate()
  const range = useContext(History)
  if (!range) return null
  return <div className="xt-history">
    <Tip label="后退">
      <button type="button" aria-label="后退" disabled={range.index <= range.first} onClick={() => navigate(-1)}>
        <ArrowLeft size={16} strokeWidth={1.7} />
      </button>
    </Tip>
    <Tip label="前进">
      <button type="button" aria-label="前进" disabled={range.index >= range.last} onClick={() => navigate(1)}>
        <ArrowRight size={16} strokeWidth={1.7} />
      </button>
    </Tip>
  </div>
}
