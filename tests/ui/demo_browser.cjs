const assert = require('node:assert/strict')
const { chromium } = require('playwright')

async function run() {
  const url = new URL(process.env.XT_DEMO_URL)
  assert.equal(url.hostname, '127.0.0.1')
  const browser = await chromium.launch({ headless: true, executablePath: process.env.PA_BROWSER || undefined })
  const errors = []
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 800}})
    page.setDefaultTimeout(15000)
    page.on('pageerror', error => errors.push(error.message))
    await page.goto(url.href)
    await page.getByLabel('访问令牌').fill(process.env.XT_DEMO_TOKEN)
    await page.getByRole('button', {name:'登录',exact:true}).click()
    await page.getByRole('heading', {name:'主会话',exact:true}).waitFor()
    const send = async text => {
      await page.getByLabel('消息正文').fill(text)
      await page.locator('#send').click()
      await page.locator('#timeline').getByText(text,{exact:true}).first().waitFor()
    }
    await send('准备明天的评审提纲，另列周末骑行清单')
    const list = page.locator('#active-list')
    await list.getByText('明天的评审提纲',{exact:true}).first().waitFor()
    await list.getByText('周末骑行清单',{exact:true}).first().waitFor()
    await list.locator('.unread-dot').nth(1).waitFor()
    if (process.env.XT_DEMO_SCREENSHOT) {
      await page.screenshot({path: process.env.XT_DEMO_SCREENSHOT, animations:'disabled'})
    }
    await send('给评审加一条风险检查')
    await page.locator('#timeline').getByText(/逐项确定风险/).first().waitFor()
    await list.getByText('明天的评审提纲',{exact:true}).first().click()
    await page.getByRole('heading',{name:'明天的评审提纲',exact:true}).waitFor()
    await page.locator('#timeline').getByText(/逐项确定风险/).first().waitFor()
    await list.locator('.unread-dot').nth(1).waitFor({state:'detached'})
    assert.equal(await list.locator('.unread-dot').count(),1)
    assert.deepEqual(errors,[])
    console.log('PASS · Web demo login, two results, follow-up and scoped read state')
  } finally {
    await browser.close()
  }
}
run().catch(error => { console.error(error); process.exitCode=1 })
