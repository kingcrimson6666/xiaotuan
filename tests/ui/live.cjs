/* Browser smoke against a running service. PA_TEST_URL and PA_TEST_TOKEN must name a test workspace.
   Creates a uniquely named child conversation, sends one message, follows its source, and archives it.
   PA_BROWSER optionally selects Chromium. No HTTP stubs or network interception. */
"use strict";
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const {randomUUID} = require("node:crypto");

async function run() {
  const origin = process.env.PA_TEST_URL;
  const token = process.env.PA_TEST_TOKEN;
  assert.ok(origin && token,"Set PA_TEST_URL and PA_TEST_TOKEN for a disposable test workspace.");
  const url = new URL(origin);
  assert.ok(url.protocol === "https:" || (url.protocol === "http:" && ["localhost","127.0.0.1","[::1]"].includes(url.hostname)),"Use HTTPS or a loopback test service.");
  const fixture = process.env.PA_FIXTURE === "1";
  const browser = await chromium.launch({headless:true,executablePath:process.env.PA_BROWSER || undefined});
  const errors = [];
  async function open(token, size) {
    const context = await browser.newContext({viewport:size});
    const page = await context.newPage();
    page.setDefaultTimeout(30000);
    page.on("pageerror",e => errors.push(e.message));
    await page.goto(origin);
    await page.getByLabel("访问令牌").fill(token);
    await page.getByRole("button",{name:"登录",exact:true}).click();
    await page.getByRole("heading",{name:"主会话",exact:true}).waitFor();
    return page;
  }
  async function send(page,text) {
    await page.getByLabel("消息正文").fill(text);
    await page.locator("#send").click();
    await page.getByText("消息已受理。",{exact:true}).waitFor();
  }
  async function openMobileDirectory(page) {
    await page.getByRole("button",{name:"会话目录",exact:true}).click();
  }
  try {
    const [desktop, mobile] = await Promise.all([
      open(token,{width:1260,height:800}), open(token,{width:375,height:700})
    ]);
    const title = "浏览器验收 " + randomUUID().slice(0,8);
    await desktop.getByRole("button",{name:"新建二级会话",exact:true}).click();
    await desktop.getByLabel("会话名称").fill(title);
    await desktop.getByRole("button",{name:"创建",exact:true}).click();
    await desktop.getByRole("heading",{name:title,exact:true}).waitFor();
    await openMobileDirectory(mobile);
    await mobile.getByRole("button",{name:new RegExp(title)}).click();
    await mobile.getByRole("heading",{name:title,exact:true}).waitFor();
    await send(desktop,fixture ? "等待整理" : "请只回复一句你好。");
    if (fixture) {
      await desktop.getByText("执行中",{exact:true}).waitFor();
      await openMobileDirectory(mobile);
      await mobile.getByRole("button",{name:"主会话",exact:true}).click();
      await send(mobile,"你好");
      await mobile.locator(".route-receipt").getByRole("link",{name:"二级会话 · 其他",exact:true}).waitFor();
      const other = mobile.locator("#timeline .card.routed").filter({hasText:"已收到：你好"});
      await other.getByRole("link",{name:"进入会话读全文"}).waitFor();
      assert.equal(await mobile.getByText("主会话直接回答").count(),0);
    }
    await desktop.locator("#timeline .card").filter({hasText:"已完成"}).waitFor();
    assert.equal(await desktop.getByRole("link",{name:"查看答复原文"}).count(),0);
    await desktop.getByRole("button",{name:"主会话",exact:true}).click();
    const target = await desktop.locator("#delivery option").filter({hasText:title}).getAttribute("value");
    await desktop.getByLabel("发送到").selectOption(target);
    await send(desktop,fixture ? "核对长回复的阅读路径" : "请只回复一句你好。");
    const routed = desktop.locator(".card.routed").filter({hasText:title});
    await routed.getByRole("link",{name:"进入会话读全文"}).waitFor();
    if (fixture) {
      assert.ok((await routed.locator(".preview").innerText()).endsWith("…"));
      assert.ok(!(await routed.innerText()).includes("全文结束"));
    }
    await routed.getByRole("link",{name:"进入会话读全文"}).click();
    await desktop.locator("#timeline .highlight, #source-panel.highlight:not([hidden])").first().waitFor();
    const source = desktop.url();
    assert.ok(new URL(source).hash.startsWith("#source="));
    await desktop.reload();
    await desktop.getByRole("heading",{name:title,exact:true}).waitFor();
    await desktop.locator(".highlight").first().waitFor();
    if (fixture) {
      const full = desktop.locator(".highlight").filter({hasText:"全文结束"});
      await full.waitFor();
      assert.ok((await full.innerText()).length > 1500);
      assert.equal(await desktop.getByText("展开完整答复",{exact:true}).count(),0);
      assert.equal(await desktop.getByRole("link",{name:"查看答复原文"}).count(),0);
    }
    if (fixture) {
      await desktop.getByRole("button",{name:"在此继续",exact:true}).first().click();
      await send(desktop,"我已经把预算表发给小林");
      await desktop.getByText("已收到：我已经把预算表发给小林",{exact:true}).waitFor();
      await send(mobile,"这周我都做了什么？");
      await mobile.locator(".route-receipt").getByRole("link",{name:"二级会话 · 工作回顾",exact:true}).waitFor();
      const recap = mobile.locator(".card.routed").filter({hasText:"工作回顾"});
      await recap.getByRole("link",{name:"进入会话读全文"}).click();
      await mobile.getByRole("heading",{name:"工作回顾",exact:true}).waitFor();
      const report = mobile.locator(".card .reply-content").filter({hasText:"预算"});
      await report.waitFor();
      assert.doesNotMatch(await report.innerText(), /已收到：|等待整理/)
      await report.locator("summary").filter({hasText:"条依据"}).first().click();
      await report.getByRole("link",{name:/^来源 \d+$/}).first().click();
      await mobile.getByRole("heading",{name:title,exact:true}).waitFor();
      await mobile.locator(".highlight").first().waitFor();
      assert.match(await mobile.locator(".highlight").first().innerText(), /预算表/);
      const foreign = await open(process.env.PA_SECOND_TOKEN,{width:1024,height:768});
      await foreign.goto(source);
      await foreign.getByText(/无法打开来源/).waitFor();
      assert.equal(await foreign.getByText(title,{exact:true}).count(),0);
    }
    await desktop.getByRole("button",{name:"归档",exact:true}).click();
    await desktop.getByRole("dialog").getByRole("button",{name:"归档",exact:true}).click();
    await desktop.getByRole("button",{name:"恢复会话"}).waitFor();
    await desktop.goto(origin);
    await desktop.getByRole("heading",{name:"主会话",exact:true}).waitFor();
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
    assert.deepEqual(errors,[]);
    console.log(fixture ?
      "Live browser passed: two devices, SSE, isolated accounts, concurrent main/child turns, follow-up, weekly evidence deep link, reload and archive." :
      "Live browser passed: login from two clients, synced child conversation, completed answer, source deep link, archive and cold start.");
  } finally { await browser.close(); }
}
run().catch(e => { console.error(e); process.exitCode=1; });
