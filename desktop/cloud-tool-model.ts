import type { Workspace } from './cloud-api'
import type { Item } from './cloud-assistant-model'
import type { Capability } from './cloud-security'

const documents = '用左下角的加号添加文件，或从工作区选择后再发送。'
const table = '请先添加一份 CSV 表格，再发送。'
export const reminderDraft = {
  text: '请在明天下午 3 点提醒我', hint: '可以改时间，补充要提醒的事情后再发送。'
}

// Templates describe the installed managed_skills and file_scope contract.
// A template cannot grant a tool, select a source, upload a file or send a turn.
const cards = {
  meeting: { title: '会议跟进', note: '从会议记录里列出行动项、负责人和截止日期。', format: 'TXT / MD',
    text: '请用会议跟进技能整理这份会议记录。列出行动项、负责人、截止日期和原文行号，没写明的地方标为待确认。', hint: documents },
  audit: { title: '表格核验', note: '检查重复记录、缺失字段和异常列。', format: 'CSV',
    text: '请用表格核验技能检查这份 CSV，先指出影响结论的问题，再列出重复记录和缺失字段。', hint: table },
  weekly: { title: '任务表周报', note: '按指定日期统计进度、到期和逾期任务。', format: 'CSV',
    text: '请核对这份任务表，按今天的日期统计已完成、逾期、今天到期和未定期限的事项，生成可下载的周报。', hint: table },
  report: { title: '整理成报告', note: '提炼文件中的要点，生成可下载的报告。', format: 'TXT / MD / CSV',
    text: '请阅读这份文件，整理结论、依据和待确认的问题，生成一份可下载的 Markdown 报告。', hint: documents },
  compute: { title: '数据计算', note: '在隔离环境里分析所选数据，说明计算过程。', format: 'CSV',
    text: '请分析这份 CSV，汇总主要数值列的分布和异常值，说明计算方法和限制。', hint: table },
  source: { title: '核对公开资料', note: '从已开放的站点核对信息，附上来源。', format: '',
    text: '请核对我选定的公开资料，概括主要信息，注明来源并区分事实与推测。', hint: '请在输入框下方选择公开资料，再发送。' }
}
export type CardId = keyof typeof cards
export function toolCards(workspace: Workspace) {
  const caps = workspace.work_capabilities
  const ids: CardId[] = []
  if (workspace.work_tools && caps) {
    if (caps.compute) ids.push('meeting', 'audit', 'weekly')
    ids.push('report')
    if (caps.compute) ids.push('compute')
    if (caps.sources?.length) ids.push('source')
  }
  return ids.map(id => ({ id, ...cards[id] }))
}

export function canDeliver(status: Capability) {
  return status.enabled === true && status.paused === false && status.connector_enabled === true &&
    status.report_connectors === true
}

export function channelRows(workspace: Workspace, status: Capability) {
  const available = new Set(workspace.work_tools ? workspace.work_capabilities?.deliveries?.map(x => x.id) : [])
  const lock = status.paused ? '已暂停' : !canDeliver(status) ? '已关闭' : ''
  const list: { id: string; name: string; note: string; state: string; ready: boolean }[] = []
  if (available.has('trial_self')) list.push({ id: 'trial_self', name: '站内邮件演练',
    note: '批准后只送到测试收件箱，不会发出真实邮件。', state: lock || '可演练', ready: !lock })
  if (available.has('form_trial')) list.push({ id: 'form_trial', name: '测试表单',
    note: '批准后向指定测试表单提交标题和摘要。', state: lock || '可送审', ready: !lock })
  const mail = status.outlook
  if (mail) {
    const message = mail.offline ? '暂时离线' : !mail.linked ? '未连接' : mail.consumed ? '已使用' :
      !mail.can_send || !available.has('outlook_self') ? '未开放' : lock
    list.push({ id: 'outlook_self', name: 'Outlook 测试邮箱',
      note: '单独批准后可向已验证的本人邮箱发送一次报告。', state: message || '可送审', ready: !message })
  }
  return list
}

// A deadline is not a scheduled reminder. Only show actual reminder times.
export function upcoming(items: Item[]) {
  return items.filter(item => (item.status === 'active' || item.status === 'waiting') &&
    !!item.scope?.length && !!item.remind_at && Number.isFinite(Date.parse(item.remind_at)))
    .sort((a, b) => Date.parse(a.remind_at!) - Date.parse(b.remind_at!))
}
