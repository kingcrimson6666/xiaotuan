import { lazy, type ReactNode, Suspense, useState } from 'react'
import { nativeManagement, restrictedCloudRelay } from './cloud-relay'
import type { ToolName } from './cloud-tools'
import './cloud-tool-route.css'

const CloudTools = lazy(() => import('./cloud-tools'))
const CloudCron = lazy(() => import('./cloud-cron'))
const Workbench = lazy(() => import('./cloud-workbench'))
const labels = {
  capabilities: ['技能与工具', '常用工具', '云端工作区'],
  messaging: ['消息平台', '站内通知'],
  artifacts: ['会话产物', '工作报告'],
  cron: ['定时任务', '提醒与简报']
} as const

// Mount only the chosen view. Unenrolled builds retain the previous workflow.
export function CloudToolRoute({ name, children }: { name: ToolName; children?: ReactNode }) {
  if (!restrictedCloudRelay()) return children ?? null
  if (!nativeManagement()) return <CloudTools name={name} />
  return <OwnerTool key={name} name={name}>{children}</OwnerTool>
}

function OwnerTool({ name, children }: { name: ToolName; children?: ReactNode }) {
  const [page, setPage] = useState(0)
  return <div className="xt-tool-page">
    <div className="xt-tool-switch" role="group" aria-label="切换工具视图">
      {labels[name].map((label, index) => (
        <button type="button" key={label} aria-pressed={page === index}
          onClick={() => setPage(index)}>{label}</button>
      ))}
    </div>
    <div className="xt-tool-content">
      <Suspense fallback={<div className="xt-tool-pending" role="status">正在打开…</div>}>
        {page === 2 ? <Workbench /> : page === 1 ? <CloudTools name={name} /> : name === 'cron' ? <CloudCron /> : children}
      </Suspense>
    </div>
  </div>
}
