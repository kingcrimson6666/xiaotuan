/* Run with Node, Playwright, and a Chromium install. Set PA_BROWSER when using a system browser. */
"use strict";
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const files = path.resolve(__dirname,"../../static");
const origin = "https://agent.test";
const at = "2026-12-08T09:00:00Z";

async function run() {
  const browser = await chromium.launch({headless:true, executablePath:process.env.PA_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport:{width:1200,height:800}});
    const jsErrors = [];
    page.on("pageerror",e => jsErrors.push(e.message));
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() { super(); window.testStream = this; queueMicrotask(() => this.onopen?.()); }
        close() {}
      };
    });
    const conv = (id,title,kind="child") => ({id,title,kind,archived:false,version:1,summary:"",updated_at:at});
    const conversations = [conv("main","主会话","main"),conv("budget","预算评审"),conv("reading","读书笔记")];
    const report = {id:"d",request_id:"r",target_id:"budget",status:"completed",version:1,
      text:"预算进展",result:"已发送预算表 [来源 1]",result_id:"answer",sources:["evidence"]};
    const needsChoice = {id:"choice",target_id:null,status:"clarify",version:1,
      text:"继续做材料",candidates:["budget","reading"]};
    const row = (id,role,text,request_id,dispatch) => ({id,role,text,request_id,created_at:at,dispatch});
    const entries = {main:[row("u","user","预算进展","r"),row("card","dispatch","","r",report),
      row("amb","user","继续做材料","r2"),row("c","dispatch","","r2",needsChoice)],
      budget:[row("evidence","user","预算表发给小林了","old")],reading:[],other:[]};
    const submissions = [];
    let pins = [];
    const seen = [];
    let releaseRead;
    const readGate = new Promise(resolve => { releaseRead = resolve; });
    let requestsUntilOnline = 1, signedIn = false, mainId = "main";
    let delaySubmission;
    await page.route(origin + "/**", async route => {
      const req = route.request(), url = new URL(req.url()), endpoint = url.pathname;
      let body, status = 200;
      if (endpoint === "/" || endpoint.startsWith("/static/")) {
        const name = endpoint === "/" ? "index.html" : endpoint.slice(8);
        const contentType = {"index.html":"text/html","app.js":"text/javascript","style.css":"text/css"}[name];
        return route.fulfill({contentType,body:fs.readFileSync(path.join(files,name))});
      }
      const data = req.postDataJSON() || {};
      if (endpoint === "/v1/login") {
        signedIn = ["test","other"].includes(data.token);
        mainId = data.token === "other" ? "other" : "main";
        status = signedIn ? 200 : 401; body = {};
      }
      else if (!signedIn) { status = 401; body = {}; }
      else if (endpoint === "/v1/workspace/open") body = {main_id:mainId,
        conversations:mainId === "main" ? conversations : [conv("other","另一账号主会话","main")],pinned_ids:pins,
        recent_ids:conversations.filter(c => c.kind === "child" && !c.archived).sort((a,b)=>(b.latest_result_seq||0)-(a.latest_result_seq||0)).map(c=>c.id),cursor:10};
      else if (endpoint === "/v1/workspace/pins") { pins = data.ids; body={pinned_ids:pins}; }
      else if (endpoint === "/v1/conversations/search") {
        const found=conversations.filter(c=>c.kind==="child" && (c.title.includes(url.searchParams.get("q")) ||
          entries[c.id]?.some(r=>r.text.includes(url.searchParams.get("q")))));
        body={conversations:found,total:found.length};
      }
      else if (endpoint.endsWith("/read")) {
        const c=conversations.find(c=>c.id===endpoint.split("/")[3]);
        seen.push([c.id,data.result_seq]);
        await readGate;
        c.read_seq=Math.max(c.read_seq||0,data.result_seq);
        c.unread=c.read_seq<c.latest_result_seq; body=c;
      }
      else if (endpoint === "/v1/logout") { signedIn = false; body = {}; }
      else if (endpoint === "/v1/conversations") {
        body = conv("manual",data.title); conversations.push(body); entries.manual = [];
      } else if (/\/timeline$/.test(endpoint)) {
        body = {items:entries[endpoint.split("/")[3]],cursor:9,has_more:false};
      } else if (endpoint === "/v1/conversations/manual") {
        body = conversations.at(-1); assert.equal(data.expected_version,body.version);
        if ("archived" in data) body.archived = data.archived;
        if ("title" in data) body.title = data.title;
        body.version++;
      } else if (endpoint === "/v1/requests") {
        submissions.push(data);
        if (requestsUntilOnline-- > 0) return route.abort("internetdisconnected");
        if (delaySubmission) {
          const delay = delaySubmission;
          delaySubmission = null;
          const status = await delay;
          if (status !== 200) return route.fulfill({status,json:{}});
        }
        entries[data.entry_id].push(row("u" + submissions.length,"user",data.text,data.client_request_id));
        body = {id:data.client_request_id};
      } else if (endpoint === "/v1/requests/r2/choice") {
        assert.equal(data.dispatch_id,"choice"); assert.equal(data.target_id,"reading"); assert.ok(data.idempotency_key);
        Object.assign(needsChoice,{target_id:"reading",status:"queued",version:2}); body = {};
      } else if (endpoint === "/v1/dispatches/d/redirect") {
        assert.equal(data.target_id,"reading"); assert.equal(data.expected_version,report.version);
        Object.assign(report,{target_id:"reading",version:report.version+1}); body = {};
      } else if (endpoint === "/v1/dispatches/choice/retry") {
        assert.equal(data.expected_version,needsChoice.version); needsChoice.status="queued"; needsChoice.version++; body={};
      } else if (endpoint === "/v1/sources/evidence") {
        body = {...entries.budget[0],conversation_id:"budget"};
      } else { status=404; body={error:"来源不存在"}; }
      return route.fulfill({status,json:body});
    });
    await page.goto(origin);
    await page.getByLabel("访问令牌").fill("test");
    await page.getByRole("button",{name:"登录",exact:true}).click();
    await page.getByRole("heading",{name:"主会话",exact:true}).waitFor();
    const receipt = id => page.locator('[data-row="' + id + '"] .route-receipt');
    Object.assign(conversations[1],{unread:true,read_seq:0,latest_result_seq:3});
    Object.assign(conversations[2],{unread:true,read_seq:0,latest_result_seq:4});
    entries.budget.push({...row("budget-final","assistant","预算最终答复","budget-result"),result_seq:3});
    entries.reading.push({...row("book-final","assistant","古籍题记","reading-result"),result_seq:4});
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    await page.locator("#active-list .unread-dot").nth(1).waitFor();
    assert.equal(await page.locator("#active-list .unread-dot").first().evaluate(n=>getComputedStyle(n).backgroundColor),"rgb(0, 0, 0)");
    assert.deepEqual(await page.locator("#active-list strong").allTextContents(),["读书笔记","预算评审"]);
    assert.deepEqual(seen,[]);
    await page.locator("#directory summary").click();
    await page.getByRole("searchbox").fill("古籍");
    await page.locator("#matches .convo").filter({hasText:"读书笔记"}).waitFor();
    await page.locator("#directory summary").click();
    await receipt("amb").getByText("等待你选择会话").waitFor();
    const readStarted = page.waitForRequest(req=>req.url().endsWith("/read"));
    await receipt("u").getByRole("link",{name:"二级会话 · 预算评审"}).click();
    await page.getByRole("heading",{name:"预算评审"}).waitFor();
    assert.equal(await page.locator('#active-list [aria-current="page"] .unread-dot').count(),0);
    await readStarted;
    releaseRead();
    assert.deepEqual(seen,[["budget",3]]);
    assert.equal(await page.locator("#active-list .unread-dot").count(),1);
    await page.getByRole("button",{name:"置顶",exact:true}).click();
    await page.locator("#pinned-list .convo").filter({hasText:"预算评审"}).waitFor();
    // Keep the user at the top of a long transcript when the next answer arrives.
    entries.budget.push(...Array.from({length:25},(_,i)=>row("older-"+i,"user","历史记录 "+i,"old-"+i)));
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    await page.locator('[data-row="older-24"]').waitFor({state:"attached"});
    await page.locator("#history").evaluate(el=>{el.scrollTop=0;});
    Object.assign(conversations[1],{unread:true,latest_result_seq:5});
    entries.budget.push({...row("later-final","assistant","预算补充答复","next"),result_seq:5});
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    await page.locator('[data-row="later-final"]').waitFor({state:"attached"});
    await page.locator("#pinned-list .unread-dot").waitFor();
    assert.deepEqual(seen,[["budget",3]]);
    await page.locator('[data-row="later-final"]').scrollIntoViewIfNeeded();
    await page.locator("#pinned-list .unread-dot").waitFor({state:"detached"});
    assert.deepEqual(seen,[["budget",3],["budget",5]]);
    await page.locator("#main-link button").click();
    const send = () => page.getByRole("button",{name:"发送",exact:false}).click();
    await page.getByRole("button",{name:"在此继续"}).click();
    await page.getByLabel("消息正文").fill("换成新版报价");
    await send();
    await page.getByText("连接中断。网络恢复后可以重试。").waitFor();
    await page.reload();
    assert.equal(await page.getByLabel("消息正文").inputValue(),"");
    await page.locator(".item").filter({hasText:"换成新版报价"}).getByRole("button",{name:"重新发送"}).click();
    await page.getByText("消息已受理。").waitFor();
    await receipt("u2").getByText("正在判断会话…").waitFor();
    const retriedId = submissions[1].client_request_id;
    entries.main.push(row("d3","dispatch","",retriedId,{id:"multi1",status:"queued",text:"报价",target_id:"budget"}),
                      row("d4","dispatch","",retriedId,{id:"multi2",status:"queued",text:"整理笔记",target_id:"reading"}));
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    await receipt("u2").getByRole("link",{name:"二级会话 · 读书笔记"}).waitFor();
    assert.equal(await receipt("u2").getByRole("link").count(),2);
    assert.equal(submissions[0].client_request_id,submissions[1].client_request_id);
    assert.equal(submissions[1].reply_to,"answer");
    await page.getByRole("button",{name:/选择 读书笔记/}).click();
    await receipt("amb").getByRole("link",{name:"二级会话 · 读书笔记"}).waitFor();
    needsChoice.status="failed"; needsChoice.error="读取失败"; needsChoice.version++;
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    await page.getByRole("button",{name:"重试",exact:true}).click();
    await page.locator('[data-row="c"]').getByText("排队中",{exact:true}).waitFor();
    needsChoice.status="failed"; needsChoice.error="任务已中断"; needsChoice.error_code="turn_interrupted"; needsChoice.version++;
    await page.evaluate(() => window.testStream.dispatchEvent(new Event("change")));
    const interruptedRow = page.locator('[data-row="c"]');
    await interruptedRow.getByText("任务已中断",{exact:true}).waitFor();
    await interruptedRow.getByRole("button",{name:"重试",exact:true}).click();
    const retryDialog = page.getByRole("dialog",{name:"确认重试"});
    await retryDialog.getByRole("button",{name:"取消",exact:true}).click();
    await retryDialog.waitFor({state:"hidden"});
    assert.equal(needsChoice.status,"failed");
    await interruptedRow.getByRole("button",{name:"重试",exact:true}).click();
    await retryDialog.getByRole("button",{name:"确认重试",exact:true}).click();
    await interruptedRow.getByText("排队中",{exact:true}).waitFor();
    assert.equal(needsChoice.status,"queued");
    delete needsChoice.error_code; delete needsChoice.error;
    await page.locator(".card").filter({hasText:"已完成"}).getByRole("button",{name:"改派"}).click();
    await page.getByLabel("目标会话").selectOption("reading");
    await page.getByRole("dialog").getByRole("button",{name:"改派",exact:true}).click();
    await page.getByRole("dialog").waitFor({state:"hidden"});
    assert.equal(report.target_id,"reading");
    await receipt("u").getByRole("link",{name:"二级会话 · 读书笔记"}).waitFor();
    entries.reading.push(row("redirected","dispatch","","r",report));
    await receipt("u").getByRole("link",{name:"二级会话 · 读书笔记"}).click();
    await page.getByRole("link",{name:"[来源 1]",exact:true}).click();
    await page.locator(".highlight").getByText("预算表发给小林了",{exact:true}).waitFor();
    assert.equal(await page.locator("#title").innerText(),"预算评审");
    await page.setViewportSize({width:375,height:700});
    await page.getByRole("button",{name:"会话目录",exact:true}).click();
    await page.getByRole("button",{name:"新建二级会话",exact:true}).click();
    await page.getByLabel("会话名称").fill("手动整理"); await page.getByRole("button",{name:"创建",exact:true}).click();
    await page.getByRole("heading",{name:"手动整理",exact:true}).waitFor();
    await page.getByRole("button",{name:"改名",exact:true}).click();
    await page.getByLabel("会话名称").fill("手动笔记"); await page.getByRole("button",{name:"保存",exact:true}).click();
    await page.getByRole("heading",{name:"手动笔记",exact:true}).waitFor();
    await page.getByLabel("消息正文").fill("写预算"); await send();
    await page.getByText("消息已受理。").waitFor();
    assert.equal(submissions.at(-1).entry_id,"manual");
    await page.getByRole("button",{name:"归档",exact:true}).click();
    await page.getByRole("dialog").getByRole("button",{name:"归档",exact:true}).click();
    await page.getByRole("button",{name:"恢复会话",exact:true}).click();
    await page.getByRole("dialog").getByRole("button",{name:"恢复",exact:true}).click();
    await page.getByLabel("消息正文").waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole("button",{name:"会话目录",exact:true}).click();
    await page.keyboard.press("Escape");
    assert.equal(await page.getByRole("button",{name:"会话目录",exact:true}).getAttribute("aria-expanded"),"false");
    await page.goto(origin + "/#source=unavailable");
    await page.getByText(/无法打开来源/).waitFor();
    await page.setViewportSize({width:1200,height:800});
    await page.locator("#main-link button").click();
    const message = page.getByLabel("消息正文");
    async function enter(text) {
      await message.fill(text);
      await message.press("Enter");
      assert.equal(await message.inputValue(),"");
      assert.equal(await page.locator("#send").isEnabled(),true);
    }
    const sentBefore = submissions.length;
    let release;
    delaySubmission = new Promise(resolve => { release = resolve; });
    await enter("连续第一条");
    await page.getByLabel("发送到").selectOption("reading");
    await enter("连续第二条");
    await page.getByRole("button",{name:"在此继续"}).first().click();
    await enter("连续第三条");
    await message.fill("连续第一条");
    const pending = text => page.locator("#timeline .item.user").filter({hasText:text});
    await pending("连续第二条").getByText("等待发送").waitFor();
    await pending("连续第三条").getByText("等待发送").waitFor();
    assert.deepEqual(submissions.slice(sentBefore).map(s => s.text),["连续第一条"]);
    release(503);
    await pending("连续第一条").getByRole("button",{name:"重新发送"}).waitFor();
    await pending("连续第三条").locator(".route-receipt").waitFor();
    assert.deepEqual(submissions.slice(sentBefore).map(s => s.text),["连续第一条","连续第二条","连续第三条"]);
    assert.equal(submissions[sentBefore+1].target_id,"reading");
    assert.equal(submissions[sentBefore+2].reply_to,"answer");
    await pending("连续第一条").getByRole("button",{name:"重新发送"}).click();
    await pending("连续第一条").locator(".route-receipt").waitFor();
    assert.deepEqual(submissions.at(-1),submissions[sentBefore]);
    assert.equal(await pending("连续第一条").count(),1);
    assert.equal(await message.inputValue(),"连续第一条");

    for (const blocked of ["quota","unavailable"]) {
      const draftText = "保存失败后保留 " + blocked;
      if (blocked === "quota") await page.getByLabel("发送到").selectOption("reading");
      else await page.getByRole("button",{name:"在此继续"}).first().click();
      await message.fill(draftText);
      await page.evaluate(mode => {
        if (mode === "quota") {
          const setItem = Storage.prototype.setItem;
          Storage.prototype.setItem = () => { throw new DOMException("Full","QuotaExceededError"); };
          window.restoreStorage = () => { Storage.prototype.setItem = setItem; };
        } else {
          const previous = Object.getOwnPropertyDescriptor(window,"sessionStorage");
          Object.defineProperty(window,"sessionStorage",{configurable:true,get() { throw new DOMException("Blocked","SecurityError"); }});
          window.restoreStorage = () => Object.defineProperty(window,"sessionStorage",previous);
        }
      },blocked);
      const beforeBlocked = submissions.length;
      await message.press("Enter");
      assert.equal(await message.inputValue(),draftText);
      await page.locator("#notice").getByText(/浏览器存储/).waitFor();
      assert.equal(await pending(draftText).count(),0);
      assert.equal(submissions.length,beforeBlocked);
      if (blocked === "quota") assert.equal(await page.getByLabel("发送到").inputValue(),"reading");
      else await page.getByRole("button",{name:"取消追问"}).waitFor();
      await page.evaluate(() => window.restoreStorage());
      await message.press("Enter");
      await pending(draftText).locator(".route-receipt").waitFor();
      assert.equal(await message.inputValue(),"");
      assert.equal(submissions.length,beforeBlocked + 1);
      if (blocked === "quota") assert.equal(submissions.at(-1).target_id,"reading");
      else assert.equal(submissions.at(-1).reply_to,"answer");
    }

    requestsUntilOnline = 1;
    await enter("刷新前尚未发送的消息");
    await pending("刷新前尚未发送的消息").getByRole("button",{name:"重新发送"}).waitFor();
    const oldRequest = submissions.at(-1);
    await page.addInitScript(() => {
      const get = Storage.prototype.getItem;
      window.blockOutboxRead = true;
      Storage.prototype.getItem = function(key) {
        if (window.blockOutboxRead && key === "pa.pending.main.main") throw new DOMException("Blocked","SecurityError");
        return get.call(this,key);
      };
      window.inspectSavedQueue = () => JSON.parse(get.call(sessionStorage,"pa.pending.main.main"));
    });
    await page.reload();
    await page.locator("#timeline .route-receipt").first().waitFor();
    const beforeRecovery = submissions.length;
    await message.fill("读取受阻期间编辑草稿");
    await message.press("Enter");
    assert.equal(await message.inputValue(),"读取受阻期间编辑草稿");
    assert.equal(submissions.length,beforeRecovery);
    assert.deepEqual(await page.evaluate(() => window.inspectSavedQueue().map(i => i.payload)),[oldRequest]);
    await page.locator("#notice").getByText(/读取/).waitFor();
    await message.fill("恢复读取后发送编辑过的草稿");
    await page.getByLabel("发送到").selectOption("reading");
    await page.evaluate(() => { window.blockOutboxRead = false; });
    delaySubmission = new Promise(resolve => { release = resolve; });
    await message.press("Enter");
    await pending("恢复读取后发送编辑过的草稿").getByText("正在发送").waitFor();
    await pending("刷新前尚未发送的消息").getByRole("button",{name:"重新发送"}).waitFor();
    const merged = await page.evaluate(() => window.inspectSavedQueue().map(i => i.payload));
    assert.deepEqual(merged[0],oldRequest);
    assert.equal(merged.length,2);
    assert.equal(merged[1].text,"恢复读取后发送编辑过的草稿");
    assert.equal(merged[1].target_id,"reading");
    release(200);
    await pending("恢复读取后发送编辑过的草稿").locator(".route-receipt").waitFor();
    await pending("刷新前尚未发送的消息").getByRole("button",{name:"重新发送"}).click();
    await pending("刷新前尚未发送的消息").locator(".route-receipt").waitFor();
    assert.deepEqual(submissions.at(-1),oldRequest);
    assert.equal(submissions.length,beforeRecovery + 2);

    await page.clock.install();
    const beforeTimeout = submissions.length;
    delaySubmission = new Promise(() => {});
    await enter("始终没有收到确认");
    await enter("超时之后继续发送");
    await pending("超时之后继续发送").getByText("等待发送").waitFor();
    assert.equal(submissions.length,beforeTimeout + 1);
    await page.clock.fastForward(30_001);
    await pending("始终没有收到确认").getByText(/确认超时/).waitFor({timeout:3000});
    await pending("超时之后继续发送").locator(".route-receipt").waitFor();
    await pending("始终没有收到确认").getByRole("button",{name:"重新发送"}).click();
    await pending("始终没有收到确认").locator(".route-receipt").waitFor();
    assert.deepEqual(submissions.slice(beforeTimeout).map(s => s.text),
      ["始终没有收到确认","超时之后继续发送","始终没有收到确认"]);
    assert.deepEqual(submissions.at(-1),submissions[beforeTimeout]);

    delaySubmission = new Promise(resolve => { release = resolve; });
    await enter("旧账号正在发送");
    await enter("旧账号队列");
    await page.getByRole("button",{name:"退出登录"}).click();
    await page.getByLabel("访问令牌").fill("other");
    await page.getByRole("button",{name:"登录",exact:true}).click();
    await page.getByRole("heading",{name:"另一账号主会话"}).waitFor();
    const staleResponse = page.waitForResponse(r => r.url().endsWith("/v1/requests") && r.status() === 401);
    release(401);
    await staleResponse;
    await enter("新账号的消息");
    await pending("新账号的消息").locator(".route-receipt").waitFor();
    assert.equal(await pending("旧账号").count(),0);
    assert.equal(submissions.some(s => s.text === "旧账号队列"),false);
    assert.equal(submissions.at(-1).entry_id,"other");
    assert.deepEqual(jsErrors,[]);
    console.log("Browser flows passed: ordered continuous send, independent retry, preserved draft and routing, account isolation, login, reload, clarification, redirect, sources and mobile management.");
  } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
