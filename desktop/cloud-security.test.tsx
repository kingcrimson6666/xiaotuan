// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { CloudSecurityNotice, CloudSecurityPage, startCloudSecurityPolling } from './cloud-security'

let stop: (() => void) | undefined
afterEach(() => { cleanup(); stop?.(); stop = undefined; vi.useRealTimers(); vi.unstubAllGlobals() })

it('shows the POST decision while a poll is pending and ignores the older approval list', async () => {
  vi.useFakeTimers()
  const original = { id:'a', status:'pending', intent_hash:'approved-hash', recipient:'qa@example.test',
    subject:'预算', body:'旧正文', purpose:'核对内容' }
  let releaseStale = () => {}
  let releaseFresh = () => {}
  const stale = new Promise<void>(resolve => { releaseStale = resolve })
  const fresh = new Promise<void>(resolve => { releaseFresh = resolve })
  let lists = 0
  vi.stubGlobal('personalAgentCloud', { request: async (url: string) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true, pending_count:lists < 2 ? 1 : 0}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[]}}
    if (url.endsWith('/security/approvals/a')) return {status:200, body:original}
    if (url.endsWith('/security/approvals/a/decision')) return {status:200, body:{...original, status:'approved'}}
    lists++
    if (lists === 2) await stale
    if (lists === 3) { await fresh; return {status:200, body:{approvals:[{...original, status:'completed', receipt:'mock-confirmed'}]}} }
    return {status:200, body:{approvals:[original]}}
  } })
  await act(async () => {
    stop = startCloudSecurityPolling()
    render(<><CloudSecurityNotice open={() => {}} /><CloudSecurityPage /></>)
  })
  await act(async () => { fireEvent.click(screen.getByRole('button', {name:'查看审批：预算'})) })
  await act(async () => { await vi.advanceTimersByTimeAsync(document.hidden ? 15000 : 4500) })
  expect(lists).toBe(2)
  await act(async () => { fireEvent.click(screen.getByRole('button', {name:'批准一次'})) })
  expect(screen.getByText('已批准')).toBeTruthy()
  expect(screen.queryByText('有 1 个动作等待批准')).toBeNull()
  await act(async () => { releaseStale() })
  expect(lists).toBe(3)
  expect(screen.getByText('已批准')).toBeTruthy()
  await act(async () => { releaseFresh() })
  expect(screen.getByText('mock-confirmed')).toBeTruthy()
})

it('presents the actual sender and exact confirmation for a protected Outlook trial',async()=>{
  const row={id:'a',status:'pending',intent_hash:'fixed',connector:'outlook_self',report_id:'r',report_size:25,
    sender_account:'local',sender_address:'qa@example.invalid',recipient:'qa@example.invalid',subject:'核对报告',
    body:'唯一试用编号',attachments:[{name:'验收报告.md',sha256:'a'.repeat(64)}],purpose:'试用'}
  const sent:unknown[]=[]
  vi.stubGlobal('personalAgentCloud',{request: async (url:string,r:{body?:unknown})=>{
    if (url.endsWith('/security/status')) return {status:200,body:{enabled:true,device_id:'desktop',paused:false}}
    if (url.endsWith('/security/activity?before=0')) return {status:200,body:{events:[]}}
    if (url.endsWith('/security/approvals?before=0')) return {status:200,body:{approvals:[{...row}]}}
    if (url.endsWith('/security/approvals/a')) return {status:200,body:row}
    sent.push(r.body);row.status='accepted'
    return {status:200,body:{...row}}
  }})
  stop=startCloudSecurityPolling()
  render(<CloudSecurityPage/>)
  fireEvent.click(await screen.findByRole('button',{name:'查看审批：核对报告'}))
  const review=within(await screen.findByRole('dialog',{name:'审阅Outlook 测试邮件'}))
  expect(review.getAllByText('qa@example.invalid')).toHaveLength(2)
  expect(review.queryByText('编辑草稿')).toBeNull()
  expect(review.getByText('验收报告.md')).toBeTruthy()
  expect(sent).toEqual([])
  fireEvent.click(review.getByText('批准并发送一次'))
  await waitFor(()=>expect(sent).toEqual([{decision:'approve',intent_hash:'fixed',operation_id:expect.any(String),confirm_connector:'outlook_self'}]))
  expect(await screen.findByText('已受理 · 待核实送达')).toBeTruthy()
})

it('opens a pending approval only when the user chooses it and binds the decision to the displayed hash', async () => {
  const row = { id:'a', status:'pending', intent_hash:'frozen-preview', recipient:'qa@example.test', subject:'预算',
    body:'确认预算内容', attachments:[{ name:'mock.txt', sha256:'a'.repeat(64) }], expires_at:2e9, purpose:'模拟验收' }
  const decisions: unknown[] = []
  vi.stubGlobal('personalAgentCloud', { request: async (url: string, request: { body?: unknown }) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true, device_id:'desktop', paused:false}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[]}}
    if (url.endsWith('/security/approvals?before=0')) return {status:200, body:{approvals:[{...row}]}}
    if (url.endsWith('/security/approvals/a')) return {status:200, body:{...row}}
    decisions.push(request.body)
    row.status = 'completed'
    return {status:200, body:{...row}}
  } })
  stop = startCloudSecurityPolling()
  render(<CloudSecurityPage />)
  const review = await screen.findByRole('button', {name:'查看审批：预算'})
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.click(review)
  const modal = within(await screen.findByRole('dialog', {name:'审阅模拟邮件'}))
  expect(modal.getByText('qa@example.test')).toBeTruthy()
  expect(modal.getByText('确认预算内容')).toBeTruthy()
  fireEvent.click(modal.getByRole('button', {name:'批准一次'}))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(decisions).toEqual([{decision:'approve', intent_hash:'frozen-preview', operation_id:expect.any(String)}])
})

it('revises an approved draft from a compact activity entry and keeps its attachment without approving again', async () => {
  const attachments = [{ name:'review.txt', sha256:'a'.repeat(64) }]
  const original = { id:'approved', status:'approved', intent_hash:'approved-hash', recipient:'qa@example.test',
    subject:'预算', body:'旧正文', purpose:'核对内容', attachments, task_revision:1,
    source_item_id:'matter-1', source_item_title:'预算事项', source_item_revision:5 }
  let rows = [original]
  const writes: unknown[] = []
  vi.stubGlobal('personalAgentCloud', { request: async (url: string, request: { body?: Record<string, unknown> }) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[{kind:'approved', action_id:'approved'}]}}
    if (url.endsWith('/security/approvals?before=0')) return {status:200, body:{approvals:rows}}
    if (url.endsWith('/security/approvals/approved')) return {status:200, body:original}
    writes.push(request.body)
    const revised = {...original, ...request.body, id:'revised', subject:'修订预算', status:'pending', task_revision:2}
    rows = [{...original, status:'invalidated'}, revised]
    return {status:200, body:revised}
  } })
  stop = startCloudSecurityPolling()
  render(<CloudSecurityPage />)
  const activity = within(await screen.findByRole('region', {name:'活动记录'}))
  expect(activity.queryByText('旧正文')).toBeNull()
  fireEvent.click(await activity.findByRole('button', {name:/查看动作.*approved/}))
  const modal = within(await screen.findByRole('dialog', {name:'审阅模拟邮件'}))
  expect(modal.getByText('预算事项 · 第 5 版')).toBeTruthy()
  fireEvent.click(modal.getByRole('button', {name:'编辑草稿'}))
  fireEvent.change(modal.getByLabelText('主题'), {target:{value:'修订预算'}})
  fireEvent.click(modal.getByRole('button', {name:'提交修订审批'}))
  expect(await screen.findByRole('button', {name:'查看审批：修订预算（待审批，第 2 版）'})).toBeTruthy()
  expect(screen.getByRole('button', {name:'查看审批：预算（已失效，第 1 版）'})).toBeTruthy()
  expect(writes).toEqual([{recipient:'qa@example.test', subject:'修订预算', body:'旧正文', purpose:'核对内容',
    attachments, replace_id:'approved', operation_id:expect.any(String)}])
})

it('lets the user link a current matter by sending only its ID with a proposal', async () => {
  const writes: unknown[] = []
  vi.stubGlobal('personalAgentCloud', { request: async (url: string, request: { body?: unknown }) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[]}}
    if (url.endsWith('/security/approvals?before=0')) return {status:200, body:{approvals:[]}}
    if (url.endsWith('/assistant')) return {status:200, body:{items:[
      {id:'matter-1', title:'预算事项', revision:5, status:'active'},
      {id:'old', title:'旧事项', revision:2, status:'expired'}
    ]}}
    writes.push(request.body)
    return {status:200, body:{}}
  } })
  stop = startCloudSecurityPolling()
  render(<CloudSecurityPage />)
  const summary = await screen.findByText('起草模拟邮件')
  fireEvent.click(summary)
  const picker = screen.getByLabelText('关联个人事项（可选）')
  expect(await within(picker).findByRole('option', {name:/预算事项/})).toBeTruthy()
  expect(within(picker).queryByRole('option', {name:/旧事项/})).toBeNull()
  fireEvent.change(picker, {target:{value:'matter-1'}})
  for (const [name, value] of [['收件人','qa@example.test'], ['主题','预算'], ['正文','新正文'], ['用途','核对内容']]) {
    fireEvent.change(screen.getByLabelText(name, {exact:true}), {target:{value}})
  }
  fireEvent.click(screen.getByRole('button', {name:'提交模拟审批'}))
  await waitFor(() => expect(writes).toEqual([{recipient:'qa@example.test', subject:'预算', body:'新正文',
    purpose:'核对内容', attachments:[], source_item_id:'matter-1', operation_id:expect.any(String)}]))
})

it('pins unresolved older work and keeps the newest page while paging into history', async () => {
  const prior = Array.from({ length:100 }, (_, index) => ({ id:'old-' + index, status:'rejected', subject:'历史-' + index }))
  const pending = {id:'a',status:'pending',subject:'待处理的旧审批'}
  vi.stubGlobal('personalAgentCloud', {request: async (url: string) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true, pending_count:0}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[{kind:'proposed',device:'新终端',sequence:5}], cursor:0}}
    if (url.endsWith('/approvals?before=100&limit=100')) return {status:200, body:{approvals:[pending,{id:'old',status:'rejected',subject:'更早的审批'}],cursor:0}}
    if (url.endsWith('/approvals?before=0')) return {status:200, body:{approvals:prior, pending:[pending], pending_count:1, cursor:100}}
    return {status:400, body:{}}
  }})
  stop = startCloudSecurityPolling()
  render(<><CloudSecurityNotice open={() => {}} /><CloudSecurityPage /></>)
  expect(await screen.findByText('有 1 个动作等待批准')).toBeTruthy()
  expect(screen.getAllByRole('article')[0].textContent).toContain('待处理的旧审批')
  expect(await screen.findByText(/新终端/)).toBeTruthy()
  fireEvent.click(await screen.findByRole('button', { name:'加载更多审批' }))
  expect(await screen.findByText('更早的审批', { exact:true })).toBeTruthy()
  expect(screen.getAllByText('待处理的旧审批', { exact:true })).toHaveLength(1)
  expect(screen.getByText('历史-0', { exact:true })).toBeTruthy()
  expect(screen.queryByRole('button', { name:'加载更多审批' })).toBeNull()
})

it('retires the review controls if another device rejects a paged approval', async () => {
  vi.useFakeTimers()
  const old = {id:'a',status:'pending',subject:'旧审批',intent_hash:'frozen',body:'演示正文',task_revision:1}
  const current = {id:'new',status:'rejected',subject:'新审批'}
  let revision = 110
  vi.stubGlobal('personalAgentCloud', {request: async (url: string) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[]}}
    if (url.endsWith('/approvals/a')) return {status:200, body:old}
    if (url.endsWith('/approvals?before=100&limit=100')) return {status:200, body:{approvals:[old], cursor:0}}
    if (url.endsWith('/approvals?before=0')) return {status:200, body:{approvals:[current],
      pending:revision === 110 ? [old] : [], pending_count:revision === 110 ? 1 : 0, cursor:100,
      revision, updates_since:revision-100, updates:revision === 111 ? [{...old,status:'rejected'}] : []}}
    throw new Error('unexpected call')
  }})
  await act(async () => {
    stop = startCloudSecurityPolling()
    render(<CloudSecurityPage />)
  })
  await act(async () => { fireEvent.click(screen.getByRole('button', {name:'加载更多审批'})) })
  await act(async () => { fireEvent.click(screen.getByRole('button', {name:/查看审批：旧审批（待审批/})) })
  expect(screen.getByRole('button', {name:'批准一次'})).toBeTruthy()
  const poll = async (next: number) => act(async () => {
    revision = next
    await vi.advanceTimersByTimeAsync(document.hidden ? 15000 : 4500)
  })
  await poll(111)
  expect(screen.queryByRole('button', {name:'批准一次'})).toBeNull()
  expect(screen.getByText(/此动作已更新/)).toBeTruthy()
  expect(screen.getAllByText('旧审批', {exact:true}).filter(node => node.closest('article'))).toHaveLength(1)
  expect(screen.getByRole('button', {name:/查看审批：旧审批（已拒绝/,hidden:true})).toBeTruthy()
  // The change rolls out of the server's window. A cached card must never revert to pending.
  await poll(211)
  expect(screen.getByRole('button', {name:/查看审批：旧审批（已拒绝/,hidden:true})).toBeTruthy()
  // If a whole window was missed, drop that page and require a fresh history read.
  await poll(312)
  expect(screen.queryByRole('button', {name:/查看审批：旧审批/,hidden:true})).toBeNull()
  expect(screen.queryByRole('button', {name:'批准一次'})).toBeNull()
  expect(screen.getByRole('button', {name:'加载更多审批',hidden:true})).toBeTruthy()
})

it('asks for explicit confirmation before revoking a device or disconnecting the simulated connector', async () => {
  const devices = [{ id:'desktop', active:true }, { id:'tablet', active:true }]
  let connectorEnabled = true
  const controls: { action:string; target_id:string }[] = []
  vi.stubGlobal('personalAgentCloud', { request: async (url: string, request: { body?: { action:string; target_id:string } }) => {
    if (url.endsWith('/security/status')) return {status:200, body:{enabled:true, device_id:'desktop', paused:false, devices:structuredClone(devices), connector_enabled:connectorEnabled}}
    if (url.endsWith('/security/activity?before=0')) return {status:200, body:{events:[]}}
    if (url.endsWith('/security/approvals?before=0')) return {status:200, body:{approvals:[]}}
    if (request.body) {
      const body = request.body
      controls.push(body)
      if (body.action === 'revoke_device') devices.find(device => device.id === body.target_id)!.active = false
      if (body.action === 'revoke_connector') connectorEnabled = false
    }
    return {status:200, body:{}}
  } })
  stop = startCloudSecurityPolling()
  render(<CloudSecurityPage />)
  fireEvent.click(await screen.findByRole('button', {name:'撤销设备：tablet'}))
  const revoke = within(await screen.findByRole('dialog', {name:'撤销设备'}))
  expect(revoke.getByText(/tablet/)).toBeTruthy()
  expect(controls).toHaveLength(0)
  fireEvent.click(revoke.getByRole('button', {name:'取消'}))
  expect(controls).toHaveLength(0)
  fireEvent.click(screen.getByRole('button', {name:'撤销设备：tablet'}))
  fireEvent.click(within(await screen.findByRole('dialog', {name:'撤销设备'})).getByRole('button', {name:'确认撤销设备'}))
  expect(await screen.findByText('已撤销', {exact:true})).toBeTruthy()
  fireEvent.click(screen.getByRole('button', {name:'断开模拟邮件连接器'}))
  const disconnect = within(await screen.findByRole('dialog', {name:'断开模拟邮件连接器'}))
  expect(controls).toHaveLength(1)
  fireEvent.click(disconnect.getByRole('button', {name:'确认断开连接器'}))
  expect(await screen.findByText('已断开', {exact:true})).toBeTruthy()
  expect(controls).toEqual([
    {action:'revoke_device', target_id:'tablet', operation_id:expect.any(String)},
    {action:'revoke_connector', target_id:'mock_mail', operation_id:expect.any(String)}
  ])
})
