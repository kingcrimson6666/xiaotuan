import { lazy, type ReactNode } from 'react'
import { restrictedCloudRelay } from './cloud-relay'
import type { ToolName } from './cloud-tools'

const CloudTools = lazy(() => import('./cloud-tools'))

// The shell supplies Suspense for both the workspace and split panes. Select
// before mounting native views so their privileged REST queries never start.
export function CloudToolRoute({ name, children }: { name: ToolName; children?: ReactNode }) {
  return restrictedCloudRelay() ? <CloudTools name={name} /> : (children ?? null)
}
