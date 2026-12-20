'use strict'
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

;(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PA_BROWSER || undefined })
  try {
    const page = await browser.newPage()
    page.setDefaultTimeout(3500)
    const errors = [],
      commands = []
    let read = false
    let finishSettings
    const settingsGate = new Promise(resolve => { finishSettings = resolve })
    page.on('pageerror', (e) => errors.push(e.message))
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        close() {}
      }
    })
    const at = '2026-12-08T12:00:00Z'
    const src = { id: 'origin', conversation_id: 'main', role: 'user', text: '偏好：中文', created_at: at }
    const notice = {
      id: 'notice',
      kind: 'assistant_notice',
      role: 'assistant',
      text: '预算尚未交付',
      result_seq: 2,
      conversation_id: 'trip',
      created_at: at
    }
    const data = {
      memories: [{ id: 'm', text: '中文', source_id: 'origin', cid: 'main' }],
      items: [
        {
          id: 'budget',
          title: '杭州预算',
          notice: '归档会话提醒',
          notice_at: at,
          status: 'active',
          revision: 7,
          cid: 'trip',
          source_id: 'origin'
        }
      ],
      deliveries: [{ id: 'notice', cid: 'trip', item_id: 'budget', at }],
      briefs: [{ id: 'b', text: '差旅审批', sources: ['origin'] }],
      settings: { mode: 'secretary' }
    }
    await page.route('https://agent.test/**', async (r) => {
      const url = new URL(r.request().url()).pathname
      if (url === '/' || url.startsWith('/static/'))
        return r.fulfill({ path: path.resolve(__dirname, '../../static', url === '/' ? 'index.html' : url.slice(8)) })
      if (url.endsWith('/workspace/open'))
        return r.fulfill({
          json: {
            main_id: 'main',
            conversations: [
              { id: 'main', title: '主会话', kind: 'main' },
              { id: 'trip', title: '差旅', kind: 'child', latest_result_seq: 2, unread: !read, read_seq: read ? 2 : 0 }
            ],
            cursor: 1
          }
        })
      if (url.endsWith('/read')) {
        await new Promise((resolve) => setTimeout(resolve, 5000))
        read = true
        return r.fulfill({ json: {} })
      }
      if (url.endsWith('/timeline'))
        return r.fulfill({ json: { items: [url.includes('/main/') ? src : notice], has_more: false } })
      if (url.endsWith('/sources/origin')) return r.fulfill({ json: src })
      if (url.endsWith('/assistant')) return r.fulfill({ json: data })
      if (url.endsWith('/commands')) {
        const cmd = r.request().postDataJSON()
        commands.push(cmd)
        if (cmd.action === 'correct') data.memories[0].text = cmd.payload.text
        if (cmd.action === 'settings') {
          await settingsGate
          data.schedule = cmd.payload
        }
        if (cmd.action === 'brief') data.briefs[0].text = '已完成本周差旅审批'
        if (cmd.action === 'pause') {
          data.items[0].status = 'paused'
          return r.fulfill({ status: 409, json: {} })
        }
        return r.fulfill({ json: data })
      }
      return r.fulfill({ json: {} })
    })
    await page.goto('https://agent.test/')
    const click = (name) => page.getByRole('button', { name, exact: true }).click()
    await click('我的记忆')
    await click('纠正')
    await page.getByLabel('纠正内容').fill('中英文')
    await click('保存纠正')
    await page.getByText('中英文', { exact: true }).waitFor()
    await click('关闭')
    await click('事项与目标')
    await page.getByText('归档会话提醒', { exact: true }).waitFor()
    await click('暂停')
    await page.getByText('恢复跟进', { exact: true }).waitFor()
    assert.equal(commands[1].expected_revision, 7)
    assert.equal(commands.length, 2)
    await click('关闭')
    await click('今日简报')
    await page.getByText('差旅审批').waitFor()
    await page.getByLabel('早报时间').selectOption('09:00')
    await click('生成本周简报')
    await click('生成本周简报')
    finishSettings()
    await page.getByText('已完成本周差旅审批').waitFor()
    assert.deepEqual(commands.slice(2).map(c => c.action), ['settings','brief'])
    assert.equal(await page.getByLabel('早报时间').inputValue(), '09:00')
    await page.getByRole('link', { name: '查看依据' }).click()
    await page.locator('[data-source="origin"].highlight').waitFor()
    assert.equal(await page.locator('.unread-dot').count(), 1)
    await page.locator('[data-conversation-id="trip"]').click()
    await page.getByText('预算尚未交付').waitFor()
    await page.getByText('恢复跟进', { exact: true }).waitFor()
    assert.equal(await page.locator('.unread-dot').count(), 0)
    assert.deepEqual(errors, [])
    console.log('PASS assistant web corrections, conflict refresh, evidence, notice, read-on-open')
  } finally {
    await browser.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
