'use strict'
const assert = require('node:assert/strict')
const path = require('node:path')
const { chromium } = require('playwright')

async function realFixture(browser, rawUrl) {
  const url = new URL(rawUrl)
  assert.ok(['http:', 'https:'].includes(url.protocol) && ['127.0.0.1','localhost','[::1]'].includes(url.hostname) && !url.username && !url.password,
    'Live simulator test requires a loopback staging URL.')
  const tokens = [process.env.PA_SECURITY_DEVICE_A_TOKEN, process.env.PA_SECURITY_DEVICE_B_TOKEN]
  assert.ok(tokens.every(Boolean) && tokens[0] !== tokens[1], 'Two different staging-device tokens are required.')
  const [one, two] = await Promise.all(tokens.map(async token => {
    const page = await browser.newPage()
    await page.goto(url.href)
    await page.getByLabel('访问令牌', { exact:true }).fill(token)
    await page.getByRole('button', { name:'登录', exact:true }).click()
    await page.getByRole('button', { name:/^审批与活动/ }).click({ timeout:15000 })
    return page
  }))
  const subject = '双端验收-' + Date.now()
  if (process.env.PA_SECURITY_SEEDED) {
    for (const page of [one,two]) {
      await page.getByText('历史草稿-0', { exact:true }).waitFor()
      assert.match(await page.locator('.security-card').first().textContent(), /历史草稿-0/)
      await page.getByText('历史草稿-102', { exact:true }).waitFor()
    }
  }
  await one.getByText('起草模拟邮件', { exact:true }).click()
  await one.getByLabel('收件人', { exact:true }).fill('synthetic-qa@example.test')
  await one.getByLabel('主题', { exact:true }).fill(subject)
  await one.getByLabel('正文', { exact:true }).fill('专用于模拟回执的验收文字')
  await one.getByLabel('用途', { exact:true }).fill('确认隔离试用版的跨端审批')
  await one.getByRole('button', { name:'提交模拟审批' }).click()
  const review = `查看审批：${subject}（待审批，第 1 版）`
  await one.getByRole('button', { name:review, exact:true }).waitFor()
  await two.getByRole('button', { name:review, exact:true }).click({ timeout:12000 })
  const dialog = two.getByRole('dialog', { name:'审阅模拟邮件' })
  await dialog.getByText('synthetic-qa@example.test', { exact:true }).waitFor()
  await dialog.getByRole('button', { name:'批准一次' }).click()
  const receipt = page => page.locator('.security-card').filter({hasText:subject}).getByText(/^mock-[a-f0-9]+$/)
  await Promise.all([receipt(one).waitFor({ timeout:15000 }), receipt(two).waitFor({ timeout:15000 })])
  assert.equal(await receipt(one).textContent(), await receipt(two).textContent())
  if (process.env.PA_SECURITY_SEEDED) {
    await two.getByRole('button', { name:'加载更多审批' }).click()
    await two.getByText('历史草稿-1', { exact:true }).waitFor()
    assert.equal(await two.getByText('历史草稿-0', { exact:true }).count(), 1)
    assert.equal(await two.locator('.security-card').count(), 104)
    assert.equal(await two.getByRole('button', { name:'加载更多审批' }).count(), 0)
    const older = '查看审批：历史草稿-0（待审批，第 1 版）'
    await Promise.all([one,two].map(page => page.getByRole('button', { name:older, exact:true }).click()))
    await dialog.getByRole('button', { name:'批准一次' }).waitFor()
    await one.getByRole('button', { name:'拒绝', exact:true }).click()
    await dialog.getByText(/此动作已更新/).waitFor({timeout:13000})
    assert.equal(await dialog.getByRole('button', { name:'批准一次' }).count(), 0)
    await dialog.getByRole('button', {name:'返回审批记录'}).click()
    await two.locator('#security-preview:empty').waitFor({state:'attached'})
    await two.getByRole('button', {name:'查看审批：历史草稿-0（已拒绝，第 1 版）',exact:true}).waitFor()
    assert.equal(await two.getByText('历史草稿-0', {exact:true}).count(), 1)
    assert.equal(await two.locator('.security-card').count(), 104)
  }
  console.log('PASS approval via real loopback HTTP, distinct devices, and shared simulator receipt')
}

// Receipt values are collapsed by default. Verify a real user can reveal
// the same receipt after a decision, a cross-device update and pagination.
async function revealReceipt(page, timeout) {
  const details = page.locator('#security-list details').filter({hasText:'mock-1'})
  const summary = details.locator('summary')
  await summary.waitFor({timeout})
  if (!(await details.evaluate(node => node.open))) await summary.click()
  await details.getByText('mock-1', {exact:true}).waitFor({timeout})
}

async function run() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PA_BROWSER || undefined })
  try {
    if (process.env.PA_SECURITY_URL) return await realFixture(browser, process.env.PA_SECURITY_URL)
    let approval, replaced, enabled = false, decisions = 0, paged = false, connectorEnabled = true
    const invalidated = {id:'lost', subject:'旧草稿', status:'invalidated', invalidation_reason:'source_changed',
      source_item_id:'removed', source_item_revision:1, task_revision:1}
    const devices = [{id:'device',active:true},{id:'tablet',active:true}]
    let holdWebList = false, releaseStaleList = () => {}, releaseFreshList = () => {}
    const staleList = new Promise(resolve => { releaseStaleList = resolve })
    const freshList = new Promise(resolve => { releaseFreshList = resolve })
    const controls = []
    const open = async (client) => {
      const page = await browser.newPage()
      await page.addInitScript(() => { window.EventSource = class extends EventTarget { close() {} } })
      await page.route('https://agent.test/**', async route => {
        const request = route.request()
        const parsed = new URL(request.url())
        const url = parsed.pathname
        if (url === '/' || url.startsWith('/static/')) {
          return route.fulfill({ path: path.resolve(__dirname, '../../static', url === '/' ? 'index.html' : url.slice(8)) })
        }
        if (url.endsWith('/workspace/open')) return route.fulfill({ json: { main_id:'main', cursor:0, conversations:[{ id:'main',title:'主会话' }] } })
        if (url.endsWith('/timeline')) return route.fulfill({ json: { items:[], has_more:false } })
        if (!enabled) return route.fulfill({ status:404, json:{} })
        if (url === '/v1/assistant') return route.fulfill({ json: { items: [
          { id:'matter-1', title:'预算事项', revision:5, status:'active' },
          { id:'closed', title:'旧事项', revision:1, status:'expired' }
        ] } })
        if (url === '/v1/security/status') return route.fulfill({ json: { enabled:true, device_id:'device', paused:false, devices, connector_enabled:connectorEnabled } })
        if (url === '/v1/security/controls') {
          const body = request.postDataJSON()
          controls.push(body)
          if (body.action === 'revoke_device') devices.find(device => device.id === body.target_id).active = false
          if (body.action === 'revoke_connector') connectorEnabled = false
          return route.fulfill({ json:{} })
        }
        if (url === '/v1/security/approvals') {
          if (paged && parsed.searchParams.get('before') !== '100') {
            const pending = {id:'pending',subject:'历史待审批',status:'pending'}
            return route.fulfill({ json: { approvals: Array.from({length:100}, (_,i) => ({id:`old-${i}`,subject:`历史-${i}`,status:'rejected'})),
              pending:[pending], pending_count:1, cursor:100 } })
          }
          const approvals = [replaced, approval, paged && {id:'pending',subject:'历史待审批',status:'pending'}].filter(Boolean)
          if (client === 'web' && holdWebList) await (approval.status === 'pending' ? staleList : freshList)
          return route.fulfill({ json: { approvals, cursor:0 } })
        }
        if (url === '/v1/security/activity') return route.fulfill({ json: { events: replaced ?
          [{ kind:'invalidated', action_id:'lost', reason:'source_changed', sequence:1 }] : [], cursor:0 } })
        if (url === '/v1/security/proposals') {
          const submitted = request.postDataJSON()
          const {operation_id, ...data} = submitted
          assert.equal(typeof operation_id, 'string')
          assert.deepEqual(data, {
            recipient:'test@example.test', subject:'预算草稿', body: approval ? '修订后的正文' : '仅模拟发送',
            purpose:'核对内容', attachments:[], ...(approval ? {replace_id:'original'} : {source_item_id:'matter-1'})
          })
          if (approval) replaced = { ...approval, status:'invalidated', invalidation_reason:'replaced' }
          approval = { ...data, id:replaced ? 'abc' : 'original', task_revision:replaced ? 2 : 1,
            source_item_id:'matter-1', source_item_title:'预算事项', source_item_revision:5,
            intent_hash:'immutable', status:'pending', expires_at:Date.now()/1000+3600 }
          return route.fulfill({ json:approval })
        }
        if (url === '/v1/security/approvals/lost') return route.fulfill({ json:invalidated })
        if (url === '/v1/security/approvals/original') return route.fulfill({ json:replaced || approval })
        if (url === '/v1/security/approvals/abc') return route.fulfill({ json:approval })
        if (url === '/v1/security/approvals/abc/decision') {
          const received = request.postDataJSON()
          assert.equal(received.intent_hash,'immutable')
          assert.equal(received.decision,'approve')
          assert.equal(typeof received.operation_id,'string')
          decisions++
          approval = { ...approval, status:'completed', receipt:'mock-1' }
          return route.fulfill({ json:approval })
        }
        return route.fulfill({ status:404, json:{} })
      })
      await page.goto('https://agent.test/')
      await page.getByRole('heading', { name:'主会话' }).waitFor()
      return page
    }
    const legacy = await open()
    assert.equal(await legacy.getByRole('button', { name:/审批与活动/ }).count(), 0)
    await legacy.close()
    enabled = true
    const desktop = await open()
    const web = await open('web')
    await desktop.getByRole('button', { name:/审批与活动/ }).click({ timeout:5000 })
    await desktop.getByText('起草模拟邮件', { exact:true }).click()
    await desktop.getByLabel('收件人').fill('test@example.test')
    await desktop.getByLabel('主题').fill('预算草稿')
    await desktop.getByLabel('正文', {exact:true}).fill('仅模拟发送')
    await desktop.getByLabel('用途').fill('核对内容')
    const source = desktop.getByLabel('关联个人事项（可选）')
    await source.locator('option', {hasText:'预算事项'}).waitFor({state:'attached', timeout:3000})
    assert.equal(await source.locator('option', {hasText:'旧事项'}).count(), 0)
    await source.selectOption('matter-1')
    await desktop.getByRole('button', { name:'提交模拟审批' }).click()
    await desktop.getByRole('button', { name:'查看审批：预算草稿' }).click()
    const otherDetail = desktop.getByRole('dialog', { name:'审阅模拟邮件' })
    await otherDetail.getByText('预算事项 · 第 5 版').waitFor()
    await otherDetail.getByText('草稿版本').waitFor()
    await otherDetail.getByRole('button', { name:'编辑草稿' }).click()
    assert.equal(await otherDetail.getByRole('button', { name:'批准一次' }).count(), 0)
    await otherDetail.getByLabel('正文', {exact:true}).fill('修订后的正文')
    await otherDetail.getByRole('button', { name:'提交修订审批' }).click()
    const activity = desktop.getByRole('region', {name:'活动记录'})
    const audit = activity.getByRole('button', {name:'查看动作 lost'})
    await audit.waitFor()
    assert.ok(!(await activity.textContent()).includes('仅模拟发送'))
    await audit.click()
    await otherDetail.getByText('关联事项已变更或不可用。').waitFor()
    assert.equal(await otherDetail.getByRole('button', { name:'批准一次' }).count(), 0)
    await otherDetail.getByRole('button', { name:'返回审批记录' }).click()
    await desktop.getByRole('button', { name:'查看审批：预算草稿（已失效，第 1 版）', exact:true }).waitFor()
    await desktop.getByRole('button', { name:'查看审批：预算草稿（待审批，第 2 版）', exact:true }).click()
    await otherDetail.getByRole('button', { name:'批准一次' }).waitFor()
    assert.equal(decisions,0)
    await web.getByText('有 1 个动作等待批准').waitFor({ timeout:9000 })
    assert.equal(await web.getByRole('dialog').count(),0)
    await web.getByRole('button', { name:'查看待审批' }).click()
    await web.getByRole('button', { name:'查看审批：预算草稿（待审批，第 2 版）', exact:true }).click()
    const detail = web.getByRole('dialog', { name:'审阅模拟邮件' })
    await detail.getByText('test@example.test').waitFor()
    assert.equal(await detail.getByText('修订后的正文').count(),1)
    holdWebList = true
    await web.waitForRequest(request => new URL(request.url()).pathname === '/v1/security/approvals', {timeout:8000})
    await detail.getByRole('button', { name:'批准一次' }).click()
    await revealReceipt(web, 1200)
    const nextList = web.waitForRequest(request => new URL(request.url()).pathname === '/v1/security/approvals', {timeout:4000})
    releaseStaleList()
    await nextList
    assert.equal(await web.getByText('mock-1').count(), 1)
    releaseFreshList()
    await otherDetail.getByText('此动作已更新，请返回审批记录查看最新状态。').waitFor({timeout:9000})
    assert.equal(await otherDetail.getByRole('button', { name:'批准一次' }).count(), 0)
    await otherDetail.getByRole('button', { name:'返回审批记录' }).click()
    await revealReceipt(desktop, 9000)
    assert.equal(decisions,1)
    paged = true
    await desktop.getByText('历史待审批',{exact:true}).waitFor({timeout:9500})
    assert.match(await desktop.locator('.security-card').first().textContent(),/历史待审批/)
    await desktop.getByRole('button', { name:'加载更多审批' }).click({ timeout:9500 })
    await revealReceipt(desktop, 9000)
    await desktop.getByText('历史-0', { exact:true }).waitFor()
    assert.equal(await desktop.getByText('历史待审批',{exact:true}).count(),1)
    await desktop.getByRole('button', { name:'撤销设备：tablet' }).click()
    const revoke = desktop.getByRole('dialog', { name:'撤销设备' })
    await revoke.getByText(/tablet/).waitFor()
    assert.equal(controls.length, 0)
    await revoke.getByRole('button', { name:'取消' }).click()
    assert.equal(controls.length, 0)
    await desktop.getByRole('button', { name:'撤销设备：tablet' }).click()
    await revoke.getByRole('button', { name:'确认撤销设备' }).click()
    await desktop.getByText('已撤销', { exact:true }).waitFor()
    await desktop.getByRole('button', { name:'断开模拟邮件连接器' }).click()
    const disconnect = desktop.getByRole('dialog', { name:'断开模拟邮件连接器' })
    assert.equal(controls.length, 1)
    await disconnect.getByRole('button', { name:'确认断开连接器' }).click()
    await desktop.getByText('已断开', { exact:true }).waitFor()
    assert.deepEqual(controls.map(({action,target_id}) => [action,target_id]),
      [['revoke_device','tablet'], ['revoke_connector','mock_mail']])
    assert.ok(controls.every(item => typeof item.operation_id === 'string'))
    console.log('Web approval capability, intentional dialog, and cross-client polling passed.')
  } finally { await browser.close() }
}

run().catch(error => { console.error(error); process.exitCode=1 })
