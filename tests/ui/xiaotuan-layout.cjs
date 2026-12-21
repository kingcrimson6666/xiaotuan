// Offline acceptance for the actual Vite bundle. No live accounts, requests or user data.
// node tests/ui/xiaotuan-layout.cjs <dist> <upstream package.json> [snapshot folder]
// Point XT_BROWSER to a local Chromium executable, or use Playwright's Chromium.
const { createRequire } = require('node:module')
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const [bundle, manifest, dest] = process.argv.slice(2)
assert.ok(bundle && manifest, 'Expected renderer directory and native package.json')
const dir = path.resolve(bundle)
assert.ok(fs.existsSync(path.join(dir, 'pa-workspace-renderer.json')))
const { chromium } = createRequire(path.resolve(manifest))('playwright')
const out = dest ? path.resolve(dest) : undefined
if (out) fs.mkdirSync(out, { recursive: true })
function install(mode) {
  document.addEventListener('DOMContentLoaded', () => (document.documentElement.dataset.paEvents = 'online'))
  localStorage.setItem('hermes.locale', 'zh-CN')
  localStorage.setItem('hermes-onboarding-skipped-v1', '1')
  if (mode === 'settings-route') {
    window.xtAccountOpens = 0
    window.xiaotuanOwner = { open: () => { window.xtAccountOpens += 1 } }
  }
  window.hermesDesktop = new Proxy(
    {
      platform: 'win32',
      getGatewayWsUrl: async () => 'ws://127.0.0.1:59014/ws',
      getConnection: async () => ({
        connectionId: 'local',
        profile: 'default',
        url: 'http://127.0.0.1:59014',
        baseUrl: 'http://127.0.0.1:59014',
        gatewayWsUrl: 'ws://127.0.0.1:59014/ws',
        wsUrl: 'ws://127.0.0.1:59014/ws',
        token: 'offline-test',
        type: 'local'
      }),
      api: async (p, ...args) => {
        const route = typeof p === 'string' ? p : p?.path
        if (mode.startsWith('more') && /^\/api\/(skills|tools|messaging|cron|sessions\/[^/]+\/messages)(\/|\?|$)/.test(route)) {
          window.xtBlockedNative.push(route)
          throw new Error('403 Forbidden')
        }
        return { profiles: [], sessions: [], backends: [], ok: true }
      }
    },
    {
      get(obj, prop) {
        if (prop in obj) return obj[prop]
        if (typeof prop !== 'string' || prop === 'then') return
        if (prop.startsWith('on')) return () => () => {}
        if (/^(get|list|set|read|fetch|is|record)/.test(prop)) return async () => null
        return undefined
      }
    }
  )
  const items = [
    '主会话',
    '下周的产品评审',
    '周末露营计划',
    '年度体检预约',
    '新家书房布置',
    '十二月的工作回顾',
    '北京之行',
    '周五的会议纪要',
    '读书清单',
    '礼物选购',
    '年度学习计划',
    '客户回访',
    '厨房收纳',
    '团队分享会'
  ]
  const rows = items.map((title, i) => ({
    id: 'cid-' + i,
    title,
    archived: false,
    created_at: new Date(Date.now() - 90000000).toISOString(),
    last_reply_at: new Date(
      Date.now() - [1, 2, 5, 55, 122, 400, 1500, 1700, 2300, 3000, 4900, 6000, 8000, 9000][i] * 60000
    ).toISOString(),
    latest_result_seq: i * 10,
    read_seq: i === 2 ? 0 : i * 10,
    unread: i === 2,
    summary: i===1?'讨论评审议程和新版原型，确认负责人及交付时间。':'',
    version: 1
  }))
  const workspace = {
    work_tools: true,
    work_capabilities: {
      sources: [{ id: 'src1', url: 'https://example.org/', label: '示例来源', digest: 'demo' }],
      compute: true,
      library: true
    },
    main_id: rows[0].id,
    cursor: 6,
    pinned_ids: ['cid-6'],
    recent_ids: rows.slice(1).map((x) => x.id),
    conversations: rows
  }
  const messages = []
  const add = (text, turns) => {
    const n = messages.length
    const user = {
      id: 'user' + n,
      role: 'user',
      text,
      created_at: new Date(Date.now() - 1300000 + n * 300000).toISOString(),
      conversation_id: 'cid-0',
      request_id: 'r' + n,
      kind: 'message'
    }
    messages.push(user)
    for (const [k, part, result] of turns)
      messages.push({
        ...user,
        id: 'dispatch' + n + '-' + k,
        role: 'dispatch',
        dispatch: {
          id: 'd' + n + '-' + k,
          text: part,
          action: 'route',
          target_id: 'cid-' + k,
          pending_target_id: null,
          status: 'completed',
          version: 1,
          result_id: 'res' + k,
          result,
          candidates: [],
          sources: [],
          error: null
        }
      })
  }
  if (mode !== 'empty') {
    add('上次我们聊的书房改造，最后定了哪些事？', [
      [
        4,
        '书房改造回顾',
        '你选了靠窗的长桌，书架放在对面的墙上。还差一件事没定下来，周六量一下窗台的高度，再决定买哪把椅子。'
      ]
    ])
    add('帮我整理下周产品评审的议程，再列一份周末露营要带的东西。', [
      [
        1,
        '产品评审',
        '建议把 45 分钟分成三段。先过一遍上周的反馈，再用 20 分钟讨论新版原型，最后确认负责人和交付时间。'
      ],
      [2, '露营计划', '按两人一晚整理好了清单。帐篷、睡袋和防潮垫是必带的，周六夜里会凉，再装一件外套和一盏营灯。']
    ])
  }
  const state = {
    items: [
      {
        id: '1',
        title: '准备产品评审材料',
        kind: 'task',
        status: 'active',
        revision: 1,
        due_at: '2026-12-21T08:00:00Z'
      },
      { id: '2', title: '确认周末露营路线', kind: 'task', status: 'active', revision: 1 }
    ],
    memories: [
      { id: 'm1', kind: 'preference', text: '简报尽量简短，先列出需要我决定的事。', revision: 1 },
      { id: 'm2', kind: 'fact', text: '每周五下午预留时间做工作回顾。', revision: 1 }
    ],
    briefs: [],
    deliveries: [],
    settings: { mode: 'secretary', quiet_start: '22:00', quiet_end: '08:00', daily_limit: 3 }
  }
  window.xtRetries=[]
  if(mode==='quota'||mode==='quota-child'){
    const text='请帮我整理下周评审要讨论的问题。'
    add(text,[[1,text,null]])
    const d=messages.at(-1).dispatch
    Object.assign(d,{status:'running',result_id:null,version:2,...(mode==='quota'?{target_id:null,action:'clarify'}:{})})
    window.xtReject=()=>{
      Object.assign(d,{status:'failed',version:3,error_code:'insufficient_quota',
        error:'模型额度不足。请检查账户余额或套餐额度，恢复后再重试。'})
      workspace.cursor++
      window.dispatchEvent(new CustomEvent('pa-platform-change'))
    }
  }
  window.xtBlockedNative = []
  window.xtToolChanges = []
  window.xtToolReads = []
  if (mode.startsWith('more')) {
    state.items.push({id:'3',title:'确认周会参加人',kind:'task',status:'active',revision:1,
      scope:['remind'],remind_at:'2026-12-21T01:00:00Z'})
    state.schedule = { day:'08:00' }
    workspace.work_capabilities.deliveries = [
      {id:'trial_self',label:'站内邮件演练'}, {id:'form_trial',label:'测试表单'}
    ]
  }
  window.xtSearchMutations=[]
  if(mode.startsWith('search')){
    state.memories.push({id:'m3',kind:'preference',text:'评审材料按结论、依据、待确认事项的顺序写。',revision:1})
    state.briefs=[{id:'b2',text:'今日简报 · 12月18日\n待办\n确认行程',at:'2026-12-18T03:00:00Z'},
      {id:'b1',text:'本周回顾 · 12月7日—12月13日\n待办\n产品评审前完成预算核准。',at:'2026-12-13T09:00:00Z'}]
  }
  window.personalAgentCloud = {
    restrictedRelay: true,
    request: async (url, options = {}) => {
      const u = new URL(url),
        p = u.pathname.replace('/v1/', '')
      if(document.querySelector('.xt-find')&&options.method!=='GET'&&p!=='workspace/open')window.xtSearchMutations.push(p)
      if(mode.startsWith('quota')&&p.startsWith('dispatches/')&&p.endsWith('/retry')){
        const d=messages.at(-1).dispatch
        window.xtRetries.push([p,options.body?.expected_version])
        if(options.body?.expected_version!==d.version)return {status:409,body:{error:'outdated'}}
        Object.assign(d,{version:4,status:'completed',error:null,error_code:null,target_id:'cid-1',action:'existing',
          result_id:'res1',result:'已整理好评审议程。'})
        workspace.cursor++
        return {status:200,body:{dispatches:[structuredClone(d)]}}
      }
      if (mode.startsWith('more')) {
        if (options.method !== 'GET' && p !== 'workspace/open') window.xtToolChanges.push(p)
        if (p==='assistant/commands' && options.body.action==='settings') {
          Object.assign(state.schedule, options.body.payload)
          return {status:200, body:structuredClone(state)}
        }
        if (p==='security/proposals') return {status:202,body:{}}
        if (p==='security/status') return {status:200,body:{enabled:true,device_id:'demo',devices:[],
          paused:!!window.xtPaused,report_connectors:true,connector_enabled:true}}
        if (p==='tools/library'||p.startsWith('tools/files/')) {
          const offset=Number(u.searchParams.get('offset'))
          window.xtToolReads.push([p,offset])
          if (window.xtUnavailable) return {status:403,body:{error:'forbidden'}}
          const data=new TextEncoder().encode('仅供本地验收的会议记录')
          const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),b=>b.toString(16).padStart(2,'0')).join('')
          const report={id:'b'.repeat(32),name:'产品评审会议纪要.md',kind:'report',size:data.length,sha256:hash,created:1797386400}
          if (p==='tools/library') {
            if(window.xtEmpty)return {status:200,body:{files:[],next:null}}
            if(!offset)return {status:200,body:{files:[{...report,id:'a'.repeat(32),name:'原始记录.txt',kind:'input'}],next:20}}
            return {status:200,body:{files:[report,{...report,id:'c'.repeat(32),name:'十二月工作周报.md',created:1797300000}],next:null}}
          }
          return {status:200,body:{...report,offset,data:btoa(String.fromCharCode(...data))}}
        }
      }
      if(p==='conversations/search'){
        const q=u.searchParams.get('q')
        if(q==='旧关键词')await new Promise(r=>setTimeout(r,500))
        const results=['窗台前次记录','旧关键词'].includes(q)?[rows[1]]:rows.slice(1).filter(c=>c.title.includes(q))
        return {status:200,body:{conversations:structuredClone(results),total:results.length}}
      }
      const answer = {
        'tools/library':{files:[{name:'产品评审清单.md',id:'a'.repeat(32),size:2104,kind:'input',sha256:'1'.repeat(64),created:1797386400}]},
        'conversations/cid-1/timeline': {
          items: [
            {
              id: 'res1',
              conversation_id: 'cid-1',
              role: 'assistant',
              text: '产品评审的窗台前次记录',
              request_id: 'r2',
              native_row_id: 2,
              result_seq: 10
            }
          ],
          cursor: 1,
          has_more: false
        },
        'workspace/open': workspace,
        'native/bindings': { bindings: Object.fromEntries(rows.map((x, i) => [x.id, 's-' + i])) },
        'security/status': { enabled: true, devices: [], device_id: 'demo' },
        'security/approvals': { approvals: [], cursor: 0 },
        'security/activity': { events: [], cursor: 0 },
        'conversations/cid-0/timeline': { items: messages, has_more: false, cursor: messages.length },
        assistant: state,
        conversations: {
          items: rows.slice(1).filter((c) => c.title.includes(u.searchParams.get('q') || '')),
          total: rows.length - 1
        }
      }
      if(mode==='quota-child'&&p==='conversations/cid-1/timeline'){
        answer[p].items.push({...messages.at(-1),conversation_id:'cid-1'})
        answer[p].cursor=answer[p].items.length
      }
      if (p in answer) return { status: 200, body: structuredClone(answer[p]) }
      console.debug('unhandled ' + p)
      return { status: 404, body: { error: '预览中没有这项数据' } }
    }
  }
}

async function run(b, caseId, scheme = 'light') {
  const width = 1280,
    height = 840
  const page = await b.newPage({
    viewport: { width, height },
    deviceScaleFactor: 1.5,
    locale: 'zh-CN',
    colorScheme: scheme,
    serviceWorkers: 'block',
    reducedMotion: 'reduce'
  })
  const errors = []
  page.on('pageerror', (err) => errors.push(err.message))
  page.setDefaultTimeout(12000)
  try {
    await page.route('**/*', async (r) => {
      const u = new URL(r.request().url())
      if (u.origin !== 'http://127.0.0.1:59014') return r.abort()
      const file = path.resolve(dir, '.' + (u.pathname === '/' ? '/index.html' : u.pathname))
      if (file.startsWith(dir + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile())
        return r.fulfill({ path: file })

      return r.fulfill({
        status: 200,
        json: { ok: true, profiles: [], sessions: [], platform: 'linux', version: '0.0.0' }
      })
    })
    await page.routeWebSocket('**/*', (ws) =>
      ws.onMessage((msg) => {
        const req = JSON.parse(msg)

        if (!req.id) return
        const result =
          {
            'session.list': { sessions: [] },
            'session.resume': {
              id: 's-1',
              session_id: 's-1',
              stored_session_id: 's-1',
              title: '下周的产品评审',
              revision: 1,
              execution_generation: 1,
              subscription_id: 'demo',
              message_count: caseId==='quota-child'?3:2,
              messages: [
                {
                  role: 'user',
                  content: '帮我整理下周产品评审的议程。',
                  row_id: 1,
                  message_uid: 'demo-1',
                  timestamp: Date.now() / 1000 - 121
                },
                {
                  role: 'assistant',
                  content:
                    '建议把 **45 分钟** 分成三段。\n\n1. **回顾反馈 · 10 分钟**　挑出上周最影响体验的三个问题，确认它们是否在本次范围内。\n2. **走查原型 · 20 分钟**　从用户第一次打开产品开始，走完两条最常见的操作路径。\n3. **确定下一步 · 15 分钟**　把每条结论写下来，确认负责人和交付时间。\n\n会前把原型链接和反馈摘要发给参会人，现场就能多留一点时间做决定。',
                  row_id: 2,
                  message_uid: 'demo-2',
                  timestamp: Date.now() / 1000 - 120
                },
                ...(caseId==='quota-child'?[{
                  role:'user',content:'请帮我整理下周评审要讨论的问题。',row_id:3,message_uid:'demo-3',
                  timestamp:Date.now()/1000-15
                }]:[])
              ]
            },
            'session.control.read': {
              control: { goal: null, loop: null, heartbeat: null, revision: '1', updated_at: Date.now() / 1000 }
            },
            'setup.status': { configured: true },
            'setup.runtime_check': { configured: true },
            'shared_metrics.status': { enabled: false, asked: true },
            'config.get': { config: {} },
            ping: { ok: true }
          }[req.method] || {}
        ws.send(JSON.stringify({ jsonrpc: '2.0', id: req.id, result }))
      })
    )
    await page.addInitScript(install, caseId)
    await page.goto('http://127.0.0.1:59014/#/personal-agent')

    await page.locator('.pa-chat [data-xt-grid]').waitFor()
    await page.waitForFunction(() => document.querySelector('.xt-account img')?.naturalWidth > 0)
    if (caseId !== 'empty') await page.locator('.pa-session-link').nth(2).waitFor()
    assert.equal(await page.locator('button[data-personal-agent-main-row]').count(), 1)
    await page.mouse.move(width - 10, height - 50)
    const shot = async (name) => {
      if (!out) return
      await page.evaluate(() => document.fonts.ready)
      await page.waitForTimeout(300)
      await page.screenshot({ path: path.join(out, name + '-' + scheme + '.png') })
    }
    if (caseId.startsWith('more')) {
      const more = page.getByRole('button',{name:'更多工具',exact:true})
      const pane = page.locator('[data-xt-tool]')
      const draft = page.locator('.pa-chat [data-slot="composer-rich-input"]').first()
      const tab = (label) => page.locator('.xt-more button').filter({hasText:label}).first()
      const open = async (label) => {
        if (await more.getAttribute('aria-expanded') !== 'true') await more.click()
        await tab(label).click()
        await pane.getByRole('heading',{name:label,exact:true}).waitFor()
        await page.waitForFunction(()=>!!document.querySelector('.xt-tools :is(.xt-tool-group,.xt-tool-empty,.xt-tool-problem,.xt-tool-row)') &&
          !document.querySelector('.xt-tools .pa-loading'))
        assert.equal(await tab(label).getAttribute('aria-current'),'page')
        assert.equal(await pane.locator('[role=alert]').count(),0)
        assert.equal(await pane.evaluate(p=>p.scrollWidth>p.clientWidth+1),false)
      }
      const check = async () => {
        assert.deepEqual(await page.evaluate(()=>window.xtBlockedNative),[])
        assert.deepEqual(await page.evaluate(()=>window.xtToolChanges),[])
        assert.equal(await page.getByText(/加载失败|加载定时任务失败|403 Forbidden/).count(),0)
      }
      if (caseId === 'more-split') {
        await more.click()
        await tab('定时任务').click({button:'right'})
        await page.getByText('在分屏中打开',{exact:true}).first().hover()
        await page.getByRole('menuitem',{name:'Right',exact:true}).click()
        await page.locator('[role="menu"]').first().waitFor({state:'hidden'})
        await page.mouse.move(width-6,height-6)
        await page.locator('[data-xt-tool="cron"] .pa-schedule').waitFor()
        await page.locator('.pa-chat [data-xt-grid]').waitFor()
        await shot('more-split')
        await pane.getByRole('button',{name:'新建提醒'}).click()
        await page.waitForFunction(()=>document.querySelector('.pa-chat [data-slot="composer-rich-input"]')?.innerText.includes('提醒我'))
        await draft.fill('')
        await check()
        return
      }
      await open('技能与工具')
      assert.equal(await pane.locator('button.xt-tool-row').count(),6)
      await shot('capabilities')
      await open('消息平台')
      await pane.getByText('站内邮件演练',{exact:true}).waitFor()
      await pane.getByText(/真实邮件发送未开放/).waitFor()
      await shot('messaging')
      await open('产物')
      await pane.getByText('产品评审会议纪要.md',{exact:true}).waitFor()
      assert.equal(await pane.getByText('原始记录.txt').count(),0)
      assert.deepEqual(await page.evaluate(()=>window.xtToolReads),[['tools/library',0],['tools/library',20]])
      await shot('artifacts')
      await open('定时任务')
      await pane.getByText('确认周会参加人').waitFor()
      assert.equal(await pane.getByText('准备产品评审材料').count(),0)
      await shot('cron')
      await check()
      if (caseId==='more-dark') {
        await page.setViewportSize({width:678,height:542})
        for (const label of ['产物','消息平台','技能与工具','定时任务']) await open(label)
        await shot('cron-small')
        await check()
        return
      }
      const back=page.locator('.xt-history button').first()
      await back.click()
      await pane.getByText('产品评审会议纪要.md',{exact:true}).waitFor()
      await page.locator('.xt-history button').last().click()
      await pane.getByText('确认周会参加人').waitFor()
      await pane.getByText('确认周会参加人').click()
      await page.locator('.pa-desk button[aria-expanded=true]').filter({hasText:'确认周会参加人'}).waitFor()
      await open('技能与工具')
      await pane.getByText('会议跟进',{exact:true}).click()
      await draft.waitFor()
      await page.waitForFunction(()=>document.querySelector('.pa-chat [data-slot="composer-rich-input"]')?.innerText.includes('会议跟进技能'))
      await draft.fill('还没有编辑完的内容')
      await open('技能与工具')
      await pane.getByText('表格核验',{exact:true}).click()
      await draft.waitFor()
      await page.getByText(/已保留主会话里的草稿/).waitFor()
      assert.equal(await draft.innerText(),'还没有编辑完的内容')
      await draft.fill('')
      for (const label of ['技能与工具','消息平台','产物','定时任务']) {
        await page.keyboard.press('Control+k')
        await page.getByRole('combobox',{name:'全局搜索'}).fill(label)
        await page.locator('.xt-find [data-xt-category="pages"]').filter({hasText:label}).first().click()
        await pane.getByRole('heading',{name:label,exact:true}).waitFor()
        await page.waitForFunction(()=>!!document.querySelector('.xt-tools .xt-tool-group'))
      }
      await pane.getByText('新建提醒',{exact:true}).click()
      await draft.waitFor()
      assert.match(await draft.innerText(),/提醒我/)
      await draft.fill('')
      await open('消息平台')
      await pane.getByText('站内邮件演练',{exact:true}).click()
      await pane.getByText('产品评审会议纪要.md',{exact:true}).waitFor()
      await pane.getByText('添加到主会话').first().click()
      await page.locator('.pa-chat .pa-file-confirm').getByText('产品评审会议纪要.md').waitFor()
      await page.getByRole('button',{name:'移除文件'}).click()
      await open('产物')
      const report = pane.locator('.xt-report').first()
      const [download] = await Promise.all([page.waitForEvent('download'), report.getByTitle('下载 产品评审会议纪要.md').click()])
      assert.equal(download.suggestedFilename(),'产品评审会议纪要.md')
      assert.equal(fs.readFileSync(await download.path(),'utf8'),'仅供本地验收的会议记录')
      await report.getByText('准备送审').click()
      await check()
      await report.getByText('站内邮件演练').click()
      await report.getByText(/等待确认/).waitFor()
      await open('定时任务')
      await pane.getByLabel('早报时间').selectOption('09:00')
      await page.locator('.pa-sidebar-nav button').filter({hasText:'提醒设置'}).click()
      await page.locator('.pa-reminder-settings').waitFor()
      assert.equal(await page.getByLabel('早报时间').inputValue(),'09:00')
      assert.deepEqual(await page.evaluate(()=>window.xtToolChanges),['security/proposals','assistant/commands'])
      await page.evaluate(()=>{window.xtUnavailable=true})
      await tab('产物').click()
      await pane.getByRole('alert').waitFor()
      assert.equal(await pane.getByText('还没有生成报告').count(),0)
      await page.evaluate(()=>{window.xtUnavailable=false})
      await pane.getByText('重试',{exact:true}).click()
      await pane.getByText('产品评审会议纪要.md',{exact:true}).waitFor()
      await page.evaluate(()=>{window.xtEmpty=true})
      await pane.getByRole('button',{name:'刷新产物'}).click()
      await pane.getByText('还没有生成报告').waitFor()
      await shot('artifacts-empty')
      await page.evaluate(()=>{window.xtPaused=true})
      await open('技能与工具')
      await pane.getByText('工具已暂停',{exact:true}).waitFor()
      assert.equal(await pane.getByText('表格核验',{exact:true}).count(),0)
      assert.deepEqual(await page.evaluate(()=>window.xtBlockedNative),[])
      return
    }
    if(caseId==='quota'||caseId==='quota-child'){
      const row=page.locator('[data-dispatch-id="d5-1"]')
      await row.waitFor()
      assert.equal(await page.locator('[role=alert]').filter({hasText:'模型额度不足'}).count(),0)
      await page.evaluate(()=>window.xtReject())
      const alert=page.locator('[role=alert]').filter({hasText:'模型额度不足'})
      await alert.first().waitFor()
      assert.equal(await alert.count(),1)
      assert.equal(await row.getAttribute('data-status'),'failed')
      assert.deepEqual(await page.evaluate(()=>window.xtRetries),[])
      if(caseId==='quota-child'){
        await page.locator('.pa-session-link').filter({hasText:'下周的产品评审'}).first().click()
        await page.getByRole('button',{name:'重试任务',exact:true}).waitFor()
        assert.equal(await alert.count(),1)
        await page.getByText('请帮我整理下周评审要讨论的问题。',{exact:true}).first().waitFor()
        await shot('quota-child')
        await page.getByRole('button',{name:'重试任务',exact:true}).click()
      }else{
        await shot('quota')
        await row.getByRole('button',{name:'重试',exact:true}).click()
        await row.getByText('已整理好评审议程。').waitFor()
      }
      await alert.first().waitFor({state:'detached'})
      assert.deepEqual(await page.evaluate(()=>window.xtRetries),[['dispatches/d5-1/retry',3]])
      return
    }
    if(caseId==='search'||caseId==='search-dark') {
      const trigger=page.getByRole('button',{name:'全局搜索',exact:true})
      const box=page.getByRole('combobox',{name:'全局搜索'})
      const dlg=page.getByRole('dialog',{name:'全局搜索'})
      const hit=(k)=>dlg.locator('[data-xt-category='+k+']')
      const open=async()=>{await trigger.click();await box.waitFor();assert.ok(await box.evaluate(x=>x===document.activeElement))}
      const shut=async()=>{await page.keyboard.press('Escape');await dlg.waitFor({state:'detached'})}
      const jump=async(q,k)=>{await open();await box.fill(q);await hit(k).first().click();await dlg.waitFor({state:'detached'})}
      assert.equal(await trigger.count(),1)
      assert.equal(await page.locator('.xt-sidebar-search').count(),0)
      const pos=await trigger.evaluate(el=>{
        const r=el.getBoundingClientRect(),panel=el.closest('[data-panel-header]').getBoundingClientRect()
        return [panel.right-r.right, r.top]
      })
      assert.ok(pos[0]>=0&&pos[0]<25&&pos[1]<66,JSON.stringify(pos))
      const draft=page.locator('.pa-chat [data-slot=composer-rich-input]').first()
      await draft.fill('我还没写完')
      await page.keyboard.press('Control+k')
      await box.waitFor()
      assert.ok(await hit('chats').count()>2)
      await shot('search-recent')
      await box.fill('评审')
      await hit('items').first().waitFor()
      await hit('files').first().waitFor()
      for(const group of ['chats','items','memories','briefs','files'])assert.ok(await hit(group).count()>0,group)
      await shot('search')
      await page.keyboard.press('ArrowDown')
      assert.equal(await dlg.locator('[role=option]').nth(1).getAttribute('aria-selected'),'true')
      await dlg.getByRole('button',{name:'记忆',exact:true}).click()
      assert.equal(await hit('chats').count(),0)
      assert.equal(await hit('memories').count(),1)
      await shut()
      assert.equal(await draft.textContent(),'我还没写完')
      if(caseId==='search-dark'){
        await page.setViewportSize({width:640,height:520})
        await open()
        await box.fill('评审')
        await hit('items').first().waitFor()
        assert.ok(await dlg.evaluate(el=>{const b=el.getBoundingClientRect();return b.right<=innerWidth&&b.bottom<=innerHeight&&b.left>=0}))
        await shot('search-small')
        return
      }
      await draft.fill('')
      await page.keyboard.press('Control+Shift+f')
      await box.waitFor()
      await box.fill('不会匹配这一项')
      await dlg.getByText('没有匹配的结果').waitFor()
      await box.fill('旧关键词')
      await page.waitForTimeout(245)
      await box.fill('午后读书')
      await page.waitForTimeout(720)
      assert.equal(await hit('chats').count(),0)
      await box.fill('评审')
      await dlg.getByRole('button',{name:'事项',exact:true}).click()
      await hit('items').first().waitFor()
      await page.keyboard.press('Enter')
      await page.locator('.pa-desk button[aria-expanded=true]').filter({hasText:'准备产品评审材料'}).waitFor()
      await jump('评审材料按','memories')
      await page.locator('.pa-desk button[aria-expanded=true]').filter({hasText:'评审材料按'}).waitFor()
      await jump('预算核准','briefs')
      await page.locator('.pa-brief-reader').getByText('预算核准', {exact:false}).first().waitFor()
      await jump('深色','pages')
      await page.getByText('开场标识',{exact:true}).first().waitFor()
      await page.keyboard.press('Escape')
      await page.locator('[data-overlay-surface]').first().waitFor({state:'hidden'})
      await open()
      await box.fill('评审清单')
      await hit('files').first().click()
      await dlg.getByRole('button',{name:'添加到主会话'}).click()
      await page.locator('.pa-chat .pa-file-confirm').getByText('产品评审清单.md').waitFor()
      await page.getByRole('button',{name:'移除文件'}).click()
      await jump('窗台前次记录','chats')
      await page.locator('[data-chat-surface]:not(.pa-chat) [data-role=assistant]').first().waitFor()
      await jump('我们聊的书房改造','chats')
      await page.locator('.pa-chat [data-message-id="user0"]').waitFor()
      assert.deepEqual(await page.evaluate(()=>window.xtSearchMutations),[])
      return
    }
    if (caseId === 'settings-route' || caseId === 'settings-no-account') {
      const account = page.getByRole('button', { name: '小团账号与安全', exact: true })
      if (caseId === 'settings-route') {
        const before = page.url()
        await account.click()
        assert.equal(await page.evaluate(() => window.xtAccountOpens), 1)
        assert.equal(page.url(), before)
      } else {
        assert.equal(await account.count(), 0)
        assert.equal(await page.locator('div.xt-account').innerText(), '小团')
      }
      await page.getByRole('button', { name: '小团设置', exact: true }).click()
      await page.getByText('开场标识', { exact: true }).first().waitFor()
      assert.equal(
        await page.evaluate(() => new URLSearchParams(location.hash.split('?')[1]).get('page')),
        'general'
      )
      await shot('appearance')
      await page.keyboard.press('Escape')
      await page.locator('.pa-chat [data-xt-grid]').waitFor()
      console.log('SETTINGS PASSED')
      return
    }
    if (caseId === 'layout') {
      const metrics = async (tag, w, h) => {
        await page.setViewportSize({ width: w, height: h })
        await page.waitForTimeout(320)
        const m = await page.evaluate(() => {
          const grid = document.querySelector('[data-chat-surface] [data-xt-grid]')
          const area = grid.closest('[data-slot=composer-surface]').getBoundingClientRect()
          const send = grid.querySelector('[data-xt-submit]').getBoundingClientRect()
          const field = grid.querySelector('[data-slot=composer-rich-input]').getBoundingClientRect()
          const controls = [
            ...grid.querySelectorAll('button, .pa-destination, .pa-file-confirm, .pa-source-picker')
          ]
            .map((elem) => ({
              b: elem.getBoundingClientRect(),
              label: elem.getAttribute('aria-label') || elem.tagName
            }))
            .filter((x) => x.b.width && x.b.height)
          const overflow = controls
            .filter(
              ({ b }) =>
                b.right > area.right + 1 ||
                b.left < area.left - 1 ||
                b.bottom > area.bottom + 1 ||
                b.top < area.top - 1
            )
            .map((x) => x.label)
          return {
            overflow,
            input: field.width > 130 && send.width >= 25 && send.top >= field.top,
            scroll: document.documentElement.scrollWidth - innerWidth,
            onscreen:
              area.left >= -1 && area.right <= innerWidth + 1 && area.bottom <= innerHeight && area.top > 0,
            box: [area.width, area.height].map(Math.round)
          }
        })
        console.log('layout', tag, w, h, m.box.join(' x '))
        assert.ok(m.overflow.length === 0 && m.input && m.scroll <= 1 && m.onscreen, JSON.stringify(m))
      }
      const input = page.locator('[data-slot=composer-rich-input]').first()
      await input.fill('周五前把评审材料发给我，提醒我确认参会人。')
      await page.getByRole('combobox', { name: '消息去向' }).selectOption('cid-3')
      const screens = [
        [1512, 960],
        [1024, 768],
        [870, 660],
        [770, 570],
        [680, 540],
        [560, 620]
      ]
      for (const viewport of screens) await metrics('target', ...viewport)
      await page.setViewportSize({ width: 1240, height: 800 })
      await page.getByRole('combobox', { name: '消息去向' }).selectOption('')
      await input.fill('')
      await page
        .locator('.pa-work-file input[type=file]')
        .first()
        .setInputFiles({ name: '产品评审纪要.md', mimeType: 'text/markdown', buffer: Buffer.from('测试文件') })
      await page.locator('.pa-file-confirm').waitFor()
      for (const viewport of screens) await metrics('file', ...viewport)
      console.log('LAYOUT PASSED')
      return
    }
    if (caseId === 'nav') {
      const back = page.getByRole('button', { name: '后退', exact: true }),
        forward = page.getByRole('button', { name: '前进', exact: true })
      const dest = page.locator('.pa-sidebar-nav')
      const current = async () => await dest.locator('button[aria-current]').textContent()
      const wait = async (x) => {
        await page
          .locator('.pa-sidebar-nav button[aria-current]')
          .filter({ hasText: x })
          .waitFor({ timeout: 3000 })
        assert.equal(await current(), x)
      }
      assert.ok(await back.isDisabled())
      await dest.getByText('事项与目标', { exact: true }).click()
      await wait('事项与目标')
      await dest.getByText('我的记忆', { exact: true }).click()
      await wait('我的记忆')
      await back.click()
      await wait('事项与目标')
      await forward.click()
      await wait('我的记忆')
      await back.click()
      await wait('事项与目标')
      await back.click()
      await wait('主会话')
      assert.ok(await back.isDisabled())
      await dest.getByText('审批与活动', { exact: true }).click()
      await wait('审批与活动')
      assert.ok(await forward.isDisabled())
      await back.click()
      await wait('主会话')
      await page.locator('.pa-session-link').nth(1).click()
      await page.locator('[data-chat-surface]:not(.pa-chat) [data-role=assistant]').first().waitFor()
      await back.click()
      await wait('主会话')
      await forward.click()
      await page.locator('[data-chat-surface]:not(.pa-chat) [data-role=assistant]').first().waitFor()
      await back.click()
      await wait('主会话')
      console.log('HISTORY PASSED')
      return
    }

    if (caseId === 'empty') {
      await page.getByText('今天有什么想交给小团？', { exact: true }).waitFor()
      await shot('empty')
      return
    }
    if (caseId === 'new') {
      await page.locator('[data-tour=sidebar-nav-new-session]').click()
      await page.locator('.xt-new-intro').waitFor()
      await shot('new')
      return
    }
    if (caseId === 'child') {
      await page.locator('.pa-session-link').nth(1).click()
      await page.locator('[data-chat-surface]:not(.pa-chat) [data-role=assistant]').first().waitFor()
      await page.getByText('确定下一步 · 15 分钟', { exact: true }).first().waitFor()
      await shot('child')
      return
    }
    assert.equal(caseId, 'main')
    await shot('main')
    const input = page.locator('[data-slot=composer-rich-input]').first()
    await input.fill('周五前把评审材料发给我，提醒我确认参会人。')
    await page.getByRole('combobox', { name: '消息去向' }).selectOption('cid-3')
    await page.locator('.pa-destination[data-targeted]').waitFor()
    await page.locator('[data-xt-submit=send]:enabled').first().waitFor()
    await shot('direct')
    await input.fill('')
    await page.getByRole('combobox', { name: '消息去向' }).selectOption('')
    const tools = page.getByRole('button', { name: '更多工具', exact: true })
    await tools.click()
    assert.ok((await page.locator('.xt-more li').count()) > 1)
    await shot('tools')
    await tools.click()
    for (const [key, label] of Object.entries({
      items: '事项与目标',
      memory: '我的记忆',
      brief: '简报与回顾',
      reminders: '提醒设置',
      security: '审批与活动',
      home: '主会话'
    })) {
      const item = page.locator('.pa-sidebar-nav button').filter({ hasText: label })
      await item.click()
      await page.locator('.pa-sidebar-nav button[aria-current]').filter({ hasText: label }).waitFor()
      if (key !== 'home') {
        await page.locator('.pa-desk h1').first().waitFor()
        await page.waitForFunction(() => !document.querySelector('.pa-desk .pa-loading'))
        assert.equal(await page.locator('.pa-desk .pa-issue').count(), 0)
        await shot(key)
      }
    }
  } finally {
    await page.close()
    assert.deepEqual(errors, [])
  }
}
;(async () => {
  const b = await chromium.launch({
    executablePath: process.env.XT_BROWSER || undefined,
    headless: true,
    args: ['--disable-background-networking', '--no-first-run', '--disable-sync']
  })
  try {
    for (const name of (process.env.XT_CASES || 'more,more-dark,more-split,search,search-dark,quota,quota-child,main,nav,settings-route,settings-no-account,layout,new,child,empty').split(',')) {
      await run(b, name, ['child', 'empty', 'search-dark','more-dark'].includes(name) ? 'dark' : 'light')
      console.log(name, 'passed')
    }
  } finally {
    await b.close()
  }
})().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
