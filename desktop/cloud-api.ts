export interface Conversation {
  id: string
  title: string
  archived: boolean
  summary: string
  created_at?: string
  last_reply_at?: string
  result_record_id?: string | null
  latest_result_seq?: number
  read_seq?: number
  unread?: boolean
  needs_attention?: boolean
  version?: number
}
export type Reference = { id:string; label:string; url:string; digest:string; prefix?:string }
export type WorkChoice = { file_id?:string; file_sha256?:string; source_id?:string; source_digest?:string; source_url?:string }
export type Citation = { label:string; url:string; sha256:string }
export interface Workspace {
  work_capabilities?: {sources:Reference[]; compute:boolean; library?:boolean; deliveries?:{id:string;label:string}[]}
  work_tools?: boolean
  main_id: string
  conversations: Conversation[]
  cursor: number
  recent_ids?: string[]
  pinned_ids?: string[]
  pins_initialized?: boolean
}
export interface Dispatch {
  id: string
  text: string
  action: string
  status: string
  target_id: string | null
  pending_target_id: string | null
  result_preview?: string
  result: string | null
  result_id: string | null
  error: string | null
  error_code?: string
  version: number
  candidates: string[]
  sources: string[]
  topics?: { title: string; outcome: string; refs: number[] }[]
  source_conversations?: Record<string, string>
}
export type Artifact = { id: string; name: string; size: number; sha256: string }
export interface TimelineRow {
  artifact?: Artifact
  citation?: Citation
  id: string
  role: 'user' | 'system' | 'assistant' | 'dispatch'
  text: string
  kind: string
  created_at: string
  request_id: string
  conversation_id: string
  native_row_id?: string | number | null
  result_seq?: number
  sendError?: string
  dispatch?: Dispatch
}
export type Bindings = Record<string, string>
export type Payload = Record<string, string | boolean | number | string[] | Record<string,string|number> | Record<string,string|number>[]>
export class CloudError extends Error {
  constructor(
    readonly status: number,
    message: string
  ) {
    super(message)
  }
}

const gatewayMessages = new Map([
  ['agent_offline', '云电脑暂时离线，恢复连接后可继续。'],
  ['not_bound', '此账号还没有绑定云电脑。'],
  ['invalid_credentials', '登录已过期，请重新登录。'],
  ['authorization_changed', '设备权限已变更，请重新登录。'],
  ['result_unknown', '尚未收到回执，正在核对。重试会沿用原请求。'],
  ['rate_limited', '操作太频繁，请稍后重试。'],
  ['busy', '云端正在处理其他请求，请稍后重试。'],
  ['route_unavailable', '暂时无法确认云电脑的位置，请稍后重试。'],
  ['identity_unavailable', '暂时无法核验身份，请稍后重试。']
])

export async function api<T>(path: string, payload?: Payload, signal?: AbortSignal, method?: 'PATCH'): Promise<T> {
  const { personalAgentCloud } = window as Window & {
    personalAgentCloud?: {
      request: (
        url: string,
        options: { method: 'GET' | 'POST' | 'PATCH'; body?: Payload }
      ) => Promise<{ status: number; body: unknown }>
    }
  }
  if (!personalAgentCloud) throw new Error('主会话连接尚未就绪，请重新打开桌面客户端。')
  signal?.throwIfAborted()
  const { status, body } = await personalAgentCloud.request(
    'pa-cloud://api/v1/' + path,
    payload ? { method: method || 'POST', body: payload } : { method: 'GET' }
  )
  signal?.throwIfAborted()
  if (status < 200 || status >= 300) {
    const data = body as { message?: string; detail?: string; error?: string } | null
    throw new CloudError(status, data?.message || data?.detail || gatewayMessages.get(data?.error || '') || data?.error || '请求失败（' + status + '）')
  }
  return body as T
}

export async function readMainTimeline(id: string, signal?: AbortSignal) {
  const rows: TimelineRow[] = []
  let cursor = 0
  for (;;) {
    const page = await api<{ items: TimelineRow[]; cursor: number; has_more: boolean }>(
      'conversations/' + encodeURIComponent(id) + '/timeline?after=' + cursor + '&limit=500',
      undefined,
      signal
    )
    rows.push(...page.items)
    if (!page.has_more) return rows
    if (!(page.cursor > cursor)) throw new Error('历史分页中断，请重试。')
    cursor = page.cursor
  }
}

export const recapGroups = ['用户确认完成', '助理产出', '进行中', '讨论、计划与更正']
export type RecapEntry = { group: string; time: string; actor: string; text: string; source: string }

export function parseRecap(result: string, sources: string[]) {
  const [header, ...lines] = result.trim().split(/\r?\n/)
  if (!header?.startsWith('会话回顾 · ')) return null
  const entries: RecapEntry[] = []
  let group = '',
    note = '',
    buffer = ''
  for (const line of lines) {
    if (!buffer && !line.trim()) continue
    if (!buffer && recapGroups.includes(line)) {
      group = line
      continue
    }
    if (!buffer && (line.startsWith('未覆盖或未能核实的记录：') || line === '这段时间的会话里没有找到已完成记录。')) {
      note = line
      continue
    }
    buffer += (buffer ? '\n' : '') + line
    const match = /^- (\d\d-\d\d \d\d:\d\d) · (用户|助理|任务状态)：([\s\S]*?) \[来源 (\d+)\]$/.exec(buffer)
    if (!match) continue
    const source = sources[entries.length]
    if (!group || !source || Number(match[4]) !== entries.length + 1) return null
    entries.push({ group, time: match[1]!, actor: match[2]!, text: match[3]!, source })
    buffer = ''
  }
  return buffer || entries.length !== sources.length
    ? null
    : { period: header.slice('会话回顾 · '.length), entries, note }
}
