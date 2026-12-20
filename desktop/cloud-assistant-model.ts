export type Entry = {
  id: string
  cid?: string
  source_id?: string
  revision?: number
  at?: string
  basis?: string
  kind?: string
  period?: string
  role?: string
  expires?: number
  subject?: string
  text?: string
  sources?: string[]
  source_ids?: string[]
}
export type Item = Entry & {
  title: string
  status: string
  notice?: string
  notice_at?: string
  due_at?: string
  remind_at?: string
  reason?: string
  draft?: string
  scope?: string[]
  created_at?: string
  last_notice_at?: string
  plan?: string[]
  history?: { source_id?: string }[]
  owner?: string
  recipient?: string
  project?: string
}
export type Snapshot = {
  memories: Entry[]
  items: Item[]
  briefs: Entry[]
  deliveries: (Entry & { item_id: string })[]
  settings: { mode: string; quiet_start?: string; quiet_end?: string; daily_limit?: number; work_mode?: string; life_mode?: string }
  schedule?: Record<string, string>
  usage?: { requests?: number; reserved?: number; uncertain?: number; tokens: number; limit: number; cost_micros: number | null }
}
export type Data = Record<string, string | number>
export type Act = (action: string, entry?: Entry, payload?: Data) => Promise<boolean>
export type Open = (id: string, record?: string) => void

export const labels: Record<string, string> = {
  pending: '待确认',
  needs_time: '待补时间',
  active: '跟进中',
  waiting: '等待中',
  paused: '已暂停',
  completed: '已完成',
  stopped: '已停止',
  rejected: '已拒绝',
  expired: '已过期',
  cancelled: '已取消'
}
export const scopes: Record<string, string> = {
  follow: '持续跟进',
  remind: '提醒',
  ask_once: '询问一次',
  draft: '准备草稿',
  compare: '预算比较',
  study_plan: '学习计划'
}
