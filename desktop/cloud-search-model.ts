import type { Artifact, Conversation, TimelineRow, Workspace } from './cloud-api'
import { labels, type Snapshot } from './cloud-assistant-model'

export const scopes = {
  all: '全部', chats: '会话', items: '事项', memories: '记忆', briefs: '简报', files: '文件', pages: '功能'
} as const
export type Scope = keyof typeof scopes
export type LibraryFile = Artifact & { created: number; kind: 'input' | 'report'; pinned?: boolean }
export type Target =
  | { type: 'chat'; row: Conversation; bodyMatch: boolean }
  | { type: 'main'; record: string }
  | { type: 'items' | 'memories' | 'briefs'; id: string }
  | { type: 'files'; file: LibraryFile }
  | { type: 'pages'; path: string }

export type Hit = {
  key: string
  category: Exclude<Scope, 'all'>
  name: string
  detail: string
  target: Target
  rank: number
  time?: string
}
type Source = {
  workspace: Workspace
  main: TimelineRow[]
  remote: Conversation[]
  assistant?: Snapshot
  files: LibraryFile[]
  security: boolean
}
export const pages = [
  ['主会话','/personal-agent','首页 自动分派 路由'],
  ['事项与目标','/personal-agent-items','计划 任务 待办 日程 承诺 截止'],
  ['我的记忆','/personal-agent-memory','长期记忆 偏好'],
  ['简报与回顾','/personal-agent-briefs','总结 周报 日报 月报 复盘'],
  ['提醒设置','/personal-agent-reminders','安静时段 勿扰 提醒频率'],
  ['审批与活动','/personal-agent-security','批准 授权 安全 审计 外发'],
  ['全部会话','/personal-agent-directory','归档 历史聊天'],
  ['外观设置','/settings?tab=config:appearance','主题 界面 字体 缩放 浅色 深色 暗色 夜间模式 语言'],
  ['键盘快捷键','/settings?tab=keybinds','热键 快捷键'],
  ['技能与工具','/capabilities','Skills MCP 工具 表格核验 会议跟进 任务表周报 公开资料 数据计算'],
  ['产物','/artifacts','成果 云端报告 下载 报告文件'],
  ['定时任务','/cron','自动化 任务 日程 按时提醒 早报 晚报'],
  ['消息平台','/messaging','渠道 站内邮件演练 通知 表单']
] as const

export const clean = (text: string) => text.trim().normalize('NFKC').toLowerCase()
export const includesText = (text: string, q: string) => clean(text).includes(clean(q))
function excerpt(value: string, query: string) {
  const line = value.replace(/\s+/gu, ' ').trim()
  const start = Math.max(0, clean(line).indexOf(query) - 24)
  return (start ? '…' : '') + line.slice(start, start + 124) + (line.length > start + 124 ? '…' : '')
}
function when(value?: string) {
  const ts = value ? Date.parse(value) : NaN
  if (!Number.isFinite(ts)) return ''
  const d = new Date(ts)
  return (d.getFullYear() === new Date().getFullYear() ? '' : d.getFullYear() + '/') +
    (d.getMonth() + 1) + '/' + d.getDate()
}

export function findMessage(rows: TimelineRow[], query: string) {
  if (!query.trim()) return
  return [...rows].reverse().find(r =>
    (r.role === 'user' || r.role === 'assistant') && includesText(r.text || '', query))
}

// Keep result data local to the open dialog. Only the user's own gateway
// resolves full-text chat hits. Never fan out over private transcripts.
export function searchHits(s: Source, raw: string, scope: Scope): Hit[] {
  const query = clean(raw)
  const hits = new Map<string, Hit>()
  const allow = (category: Hit['category']) => scope === category || scope === 'all'
  function add(category: Hit['category'], id: string, title: string, detail: string,
    target: Target, meta = '', force = false, alias = '') {
    if (!allow(category) || !title) return
    const name = clean(title)
    let rank = !query ? 0 : name === query ? 100 : name.startsWith(query) ? 88 :
      name.includes(query) ? 76 : clean(detail).includes(query) ? 64 : force ? 56 :
      clean(alias).includes(query) ? 47 : 0
    if (query && !rank) return
    if (category === 'pages' && rank < 100) rank -= 5
    const key = category + ':' + id
    const existing = hits.get(key)
    if (!existing || existing.rank < rank) {
      hits.set(key, {key, category, name: excerpt(title, query), detail: excerpt(detail, query),
        target, time: meta, rank})
    }
  }
  if (allow('chats')) {
    const ws = s.workspace
    const local = new Map(ws.conversations.map(c => [c.id,c]))
    const recents = (ws.recent_ids || []).map(id => local.get(id)).filter((c): c is Conversation => !!c)
    const seen = new Set<string>()
    const collect = (row: Conversation, remote: boolean) => {
      if (row.id === ws.main_id || seen.has(row.id) || (!query && row.archived)) return
      if (!remote && query && !clean(row.title).includes(query)) return
      seen.add(row.id)
      const bodyMatch = Boolean(query && !clean(row.title).includes(query))
      const summary = bodyMatch && !includesText(row.summary || '',query) ? '消息中包含「' + raw.trim() + '」' : row.summary || ''
      add('chats',row.id,row.title || '未命名会话',query ? summary : '',
        {type:'chat',row,bodyMatch},row.archived ? '已归档' : when(row.last_reply_at || row.created_at),remote)
    }
    for (const c of recents) collect(c,false)
    for (const c of ws.conversations) collect(c,false)
    if(query) {
      for(const c of s.remote) collect(c,true)
      for(let i = s.main.length - 1; i >= 0; i--) {
        const row = s.main[i]
        if (row.conversation_id !== ws.main_id || !['user','assistant'].includes(row.role) ||
            !row.text || !includesText(row.text,query)) continue
        add('chats','main/'+row.id,'主会话',row.text,{type:'main',record:row.id},when(row.created_at))
      }
    }
  }
  if (!query && scope === 'all') return [...hits.values()].slice(0,7)
  if (allow('items')) for (const row of s.assistant?.items || []) {
    const detail = [row.project,row.owner,row.notice,row.reason,row.draft,...(row.plan || [])].filter(Boolean).join(' · ')
    add('items', row.id,row.title,detail,{type:'items',id:row.id}, labels[row.status] || '')
  }
  if (allow('memories')) for (const row of s.assistant?.memories || []) {
    const content = row.text || row.subject || ''
    add('memories',row.id,content,row.subject && row.subject !== content ? row.subject : '',
      {type:'memories',id:row.id},when(row.at))
  }
  if (allow('briefs')) for (const row of s.assistant?.briefs || []) {
    const [head,...lines] = (row.text || '').trim().split(/\r?\n/)
    add('briefs',row.id,head || row.subject || '简报',lines.join(' '),{type:'briefs',id:row.id},when(row.at))
  }
  if (allow('files')) for (const file of s.files) {
    add('files',file.id,file.name,'',{type:'files',file},file.kind === 'report' ? '报告' : '上传文件')
  }
  if (allow('pages')) for (const [title,path,alias] of pages) {
    if(path === '/personal-agent-security' && !s.security) continue
    add('pages',path,title,'',{type:'pages',path},'',false,alias)
  }
  // Stable sort preserves the server's order for equally relevant hits.
  return [...hits.values()].sort((a,b) => b.rank - a.rank)
}
