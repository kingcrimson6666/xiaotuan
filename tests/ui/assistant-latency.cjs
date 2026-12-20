// Synthetic local interaction benchmark. No model, account or cloud service required.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
async function run() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PA_BROWSER || undefined })
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } })
    const errors = []
    const acks = []
    page.on('pageerror', (e) => errors.push(e.message))
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        close() {}
      }
    })
    const conversations = [
      { id: 'main', kind: 'main', title: '主会话' },
      ...Array.from({ length: 100 }, (_, i) => ({
        id: 'child' + i,
        kind: 'child',
        title: '待查看事项 ' + i,
        unread: true,
        read_seq: 0,
        latest_result_seq: i + 1
      }))
    ]
    const workspace = { main_id: 'main', conversations, cursor: 1, recent_ids: conversations.slice(1).map((c) => c.id) }
    await page.route('https://agent.test/**', async (route) => {
      const url = new URL(route.request().url()).pathname
      if (url === '/' || url.startsWith('/static/')) {
        const file = path.resolve(__dirname, '../../static', url === '/' ? 'index.html' : url.slice(8))
        return route.fulfill({ path: file })
      }
      if (url.endsWith('/workspace/open')) return route.fulfill({ json: workspace })
      if (url.endsWith('/timeline')) return route.fulfill({ json: { items: [], has_more: false } })
      if (url.endsWith('/read')) {
        const cid = url.split('/')[3],
          seq = route.request().postDataJSON().result_seq
        const row = conversations.find((c) => c.id === cid)
        acks.push([cid, seq])
        await new Promise((resolve) => setTimeout(resolve, 5000))
        row.unread = false
        row.read_seq = seq
      }
      if (url.endsWith('/requests')) await new Promise((resolve) => setTimeout(resolve, 100))
      await route.fulfill({ json: {} }).catch(() => {})
    })
    await page.goto('https://agent.test/')
    await page.locator('#active-list .unread-dot').first().waitFor()
    const perf = await page.evaluate(async () => {
      const send = [],
        read = []
      const frame = () => new Promise((resolve) => requestAnimationFrame(() => resolve(performance.now())))
      const editor = document.getElementById('message')
      for (let i = 0; i < 100; i++) {
        const text = '连续发送验收 ' + i + '。'
        editor.value = text
        editor.dispatchEvent(new Event('input', { bubbles: true }))
        const start = performance.now()
        editor.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'Enter' }))
        const end = await frame()
        if (editor.value || !document.querySelector('#timeline').textContent.includes(text))
          throw Error('send missing ' + i)
        send.push(end - start)
      }
      for (let i = 0; i < 100; i++) {
        const selector = '[data-conversation-id="child' + i + '"]'
        const b = document.querySelector(selector)
        if (!b.querySelector('.unread-dot')) throw Error('missing dot ' + i)
        b.scrollIntoView({ block: 'nearest' })
        const start = performance.now()
        b.click()
        const end = await frame()
        if (document.querySelector(selector + ' .unread-dot')) throw Error('dot remained ' + i)
        read.push(end - start)
      }
      const p95 = (arr) => arr.sort((a, b) => a - b)[94]
      return { sendN: send.length, readN: read.length, sendP95: p95(send), readP95: p95(read) }
    })
    await page.waitForTimeout(5300)
    assert.equal(acks.length, 100)
    assert.ok(acks.every(([id, seq]) => id === 'child' + (seq - 1)))
    assert.deepEqual(errors, [])
    console.log(JSON.stringify({ ...perf, delayedReadAcks: acks.length, delayMs: 5000, synthetic: true }))
    assert.ok(perf.sendP95 <= 200 && perf.readP95 <= 150)
  } finally {
    await browser.close()
  }
}
run().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
