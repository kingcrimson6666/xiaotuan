"use strict";

if (new URLSearchParams(location.search).get("client") === "desktop") {
  document.documentElement.classList.add("hermes-desktop");
  document.getElementById("open-nav").textContent = "云端会话目录";
}

const $ = id => document.getElementById(id);
const stateNames = {
  clarify: "等待选择", queued: "排队中", running: "执行中", completed: "已完成",
  failed: "失败", unknown: "待人工核对", confirm_redirect: "等待确认改派"
};
const state = {
  workspace: null, current: null, stream: null, generation: 0, refreshNeeded: false,
  refreshTask: null, timelineLoad: 0, rows: [], drafts: new Map(), commandKeys: new Map(), focusSource: null,
  outbox: {items:[], sending:false, loaded:false}
};
const pathId = encodeURIComponent;
const admissionTimeoutMs = 30_000;
const timeFormat = new Intl.DateTimeFormat("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
function stamp(raw) {
  if (!raw) return "";
  const date = new Date(typeof raw === "number" && raw < 1e11 ? raw * 1000 : raw);
  return Number.isNaN(date.getTime()) ? "" : timeFormat.format(date);
}
const lookup = id => state.workspace?.conversations.find(c => c.id === id);
const current = () => lookup(state.current);
const active = () => state.workspace.conversations.filter(c => !c.archived && c.id !== state.workspace.main_id);
const draft = () => {
  if (!state.drafts.has(state.current)) state.drafts.set(state.current, {text:"", target:"", reply:null, pending:null, sending:false});
  return state.drafts.get(state.current);
};
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function button(label, action, cls) {
  const node = el("button", label, cls);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}
function notice(message = "") { $("notice").textContent = message; }
function link(text, href, action) {
  const node = el("a", text);
  node.href = href;
  if (action) node.addEventListener("click", event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    action();
  });
  return node;
}
function sourceLink(id, label) {
  return link(label, "#source=" + pathId(id), () => {
    if (location.hash === "#source=" + pathId(id)) void showSource();
    else location.hash = "source=" + pathId(id);
  });
}
function body(text, cls = "body-text") { return el("p", text, cls); }
function alertMessage(info, status) {
  const message = info?.message || info?.detail || info?.error;
  if (typeof message === "string") return message;
  if (status === 401) return "访问令牌无效或登录已过期，请重新登录。";
  if (status === 404) return "这条记录不存在，或当前账号无法访问。";
  if (status === 409) return "记录已在其他设备更新，请查看最新状态后重试。";
  return "操作失败（HTTP " + status + "），请重试。";
}
async function api(path, method = "GET", payload, signal) {
  const session = state.outbox;
  let response;
  try {
    response = await fetch("/v1/" + path, {
      method, credentials:"same-origin", cache:"no-store", signal,
      headers: payload === undefined ? {} : {"Content-Type":"application/json"},
      body: payload === undefined ? undefined : JSON.stringify(payload)
    });
  } catch { throw new Error("连接中断。网络恢复后可以重试。"); }
  const json = await response.json().catch(() => ({}));
  signal?.throwIfAborted();
  if (!response.ok) {
    const error = new Error(alertMessage(json, response.status));
    error.status = response.status;
    if (response.status === 401 && path !== "login" && session === state.outbox) showLogin();
    throw error;
  }
  return json;
}
function resetWorkspace() {
  closeAssistant();
  resetSecurity();
  assistantData = null;
  assistantWrites = null;
  assistantRequest++;
  pendingReads.clear();
  ++searchVersion;
  $("directory").open = false;
  $("search").value = "";
  $("matches").replaceChildren();
  $("more").hidden = true;
  ++state.generation;
  state.outbox = {items:[], sending:false, loaded:false};
  state.stream?.close();
  state.stream = null;
  workspacePicker?.abort();
  state.workspace = null;
  state.current = null;
  state.rows = [];
  state.drafts.clear();
  state.commandKeys.clear();
  state.focusSource = null;
  $("timeline").replaceChildren();
  $("source-panel").replaceChildren();
  $("source-panel").hidden = true;
  $("message").value = "";
  if ($("dialog").open) $("dialog").close();
  setNav(false);
  notice();
}
function showLogin() {
  resetWorkspace();
  $("startup").hidden = true;
  $("shell").hidden = true;
  $("login").hidden = false;
  $("token").focus();
}
async function boot() {
  const session = state.outbox;
  const ws = await api("workspace/open","POST",{});
  if (session !== state.outbox) return;
  await openWorkspace(ws);
}
async function openWorkspace(ws) {
  state.workspace = ws;
  state.current = ws.main_id;
  recoverDrafts();
  $("login").hidden = true;
  $("startup").hidden = true;
  $("shell").hidden = false;
  renderCatalog();
  renderComposer();
  void loadSecurity();
  await showLocation();
  if (state.workspace?.main_id === ws.main_id) connect(ws.cursor);
}
function connect(cursor) {
  state.stream?.close();
  const stream = new EventSource("/v1/events?after=" + pathId(cursor ?? 0));
  state.stream = stream;
  $("connection").textContent = "正在连接";
  $("connection").dataset.live = "false";
  stream.onopen = () => {
    $("connection").textContent = "已连接";
    $("connection").dataset.live = "true";
  };
  stream.onerror = () => {
    $("connection").textContent = "等待重连";
    $("connection").dataset.live = "false";
    void refresh();
  };
  stream.addEventListener("change", () => void refresh());
  stream.addEventListener("reset", () => void refresh());
}
async function refresh() {
  state.refreshNeeded = true;
  if (!state.refreshTask) state.refreshTask = refreshLoop();
  return state.refreshTask;
}
async function refreshLoop() {
  try {
    while (state.refreshNeeded && state.workspace) {
      state.refreshNeeded = false;
      const generation = state.generation;
      const ws = await api("workspace/open","POST",{});
      if (generation !== state.generation || !state.workspace) continue;
      if (ws.main_id !== state.workspace.main_id) {
        resetWorkspace();
        await openWorkspace(ws);
        continue;
      }
      const changed = JSON.stringify([state.workspace.conversations,state.workspace.pinned_ids,state.workspace.recent_ids]) !==
        JSON.stringify([ws.conversations,ws.pinned_ids,ws.recent_ids]);
      state.workspace = ws;
      if (changed) {
        renderCatalog();
        renderComposer();
      }
      await loadTimeline(false, changed);
    }
  } catch (e) { if (state.workspace) notice(e.message); }
  finally { state.refreshTask = null; }
}
function itemName(c) {
  return [c.title,c.summary?.slice(0,45),stamp(c.updated_at),c.id.slice(-6)].filter(Boolean).join(" · ");
}
function convoButton(c) {
  const b = button("", () => navigate(c.id), "convo");
  b.dataset.conversationId = c.id;
  b.append(el("strong",c.title));
  if (c.unread && (!pendingReads.has(c.id) || c.latest_result_seq > pendingReads.get(c.id))) {
    const dot = el("span",null,"unread-dot");
    dot.setAttribute("aria-label","未读回复");
    b.append(dot);
  }
  if (c.needs_attention) b.append(el("small","待处理"));
  if (c.id !== state.workspace.main_id && state.workspace.conversations.some(other => other.id !== c.id && other.title === c.title))
    b.append(el("small", [c.summary?.slice(0,32), c.id.slice(-6)].filter(Boolean).join(" · ")));
  b.title = itemName(c);
  if (c.id === state.current) b.setAttribute("aria-current","page");
  return b;
}
function renderCatalog() {
  const c = current();
  if (!c) return;
  for (const old of $("matches").querySelectorAll("button[data-conversation-id]")) {
    const item = lookup(old.dataset.conversationId);
    if (item) old.replaceWith(searchButton(item));
    else old.remove();
  }
  $("main-link").replaceChildren(convoButton(lookup(state.workspace.main_id)));
  const pinned = (state.workspace.pinned_ids || []).map(lookup).filter(c => c && !c.archived);
  const pinIds = new Set(pinned.map(c => c.id));
  const recent = state.workspace.recent_ids?.map(lookup).filter(Boolean) || active();
  $("pinned").hidden = !pinned.length;
  $("pinned-list").replaceChildren(...pinned.map(convoButton));
  $("active-list").replaceChildren(...recent.filter(c => c.id !== state.workspace.main_id && !c.archived && !pinIds.has(c.id)).map(convoButton));
  const archived = state.workspace.conversations.filter(c => c.archived);
  $("archive-list").replaceChildren(...archived.map(convoButton));
  const archivedUnread = archived.filter(c => c.unread).length;
  $("archive-count").textContent = String(archived.length) + (archivedUnread ? " · " + archivedUnread + " 未读" : "");
  if (c.archived) $("archives").open = true;
  $("title").textContent = c.title;
  document.title = c.title + " · Personal Agent";
  $("archived-tag").hidden = !c.archived;
  const manage = $("manage");
  manage.replaceChildren();
  if (c.id !== state.workspace.main_id) {
    if (!c.archived) manage.append(button(pinIds.has(c.id) ? "取消置顶" : "置顶", () => {
      const ids = pinned.map(item => item.id);
      void mutate("workspace/pins",{ids: pinIds.has(c.id) ? ids.filter(id => id !== c.id) : [...ids,c.id]});
    }));
    manage.append(button("改名",() => nameDialog(c)),button(c.archived ? "恢复" : "归档",() => archiveDialog(c)));
  }
}
let searchVersion = 0;
let searchOffset = 0;
function searchButton(c) {
  const row = convoButton(c);
  row.append(el("small",[stamp(c.last_reply_at || c.updated_at),c.summary?.slice(0,40),c.archived ? "已归档" : ""].filter(Boolean).join(" · ")));
  return row;
}
async function searchDirectory(append = false) {
  const version = ++searchVersion;
  if (!state.workspace || !$("directory").open) return;
  const offset = append ? searchOffset : 0;
  if (!append) $("matches").replaceChildren();
  $("more").hidden = true;
  try {
    const query = new URLSearchParams({q:$("search").value.trim(), offset:String(offset), limit:"25"});
    const page = await api("conversations/search?" + query);
    if (version !== searchVersion) return;
    for (const c of page.conversations) $("matches").append(searchButton(c));
    searchOffset = offset + page.conversations.length;
    if (!searchOffset) $("matches").append(el("small","没有匹配的会话"));
    $("more").hidden = searchOffset >= page.total;
  } catch (e) { if (version === searchVersion) notice(e.message); }
}
function setNav(open) {
  $("shell").classList.toggle("nav-open",open);
  $("open-nav").setAttribute("aria-expanded", String(open));
  $("backdrop").hidden = !open;
  $("content").inert = open;
  if (open) $("close-nav").focus();
  else if (current()) watchVisibleReplies();
}
function navigate(id) {
  const wasMobile = $("shell").classList.contains("nav-open");
  setNav(false);
  if (wasMobile) $("content").focus();
  if (location.hash) history.replaceState(null,"",location.pathname+location.search);
  void openConversation(id);
}
async function openConversation(id) {
  if (!lookup(id)) { notice("找不到该会话，或当前账号无法访问。"); return; }
  state.generation++;
  if (state.current!==id) workspacePicker?.abort();
  state.current = id;
  renderSecurityNotice();
  readObserver?.disconnect();
  state.rows = [];
  state.focusSource = null;
  $("source-panel").hidden = true;
  $("timeline").replaceChildren(el("p","正在读取会话…","hint"));
  notice();
  const target = current();
  if (target.unread && target.latest_result_seq && !document.hidden && document.hasFocus()) {
    acknowledge(target, target.latest_result_seq);
  }
  renderCatalog();
  renderComposer();
  try { await loadTimeline(true); }
  catch(e) { if (state.current === id) showTimelineError(e); }
}
function showTimelineError(e) {
  $("timeline").replaceChildren(body(e.message),button("重新读取",() => void openConversation(state.current)));
}
async function showSource() {
  const hash = location.hash;
  let id;
  try {
    id = decodeURIComponent(hash.slice(8));
    const s = await api("sources/" + pathId(id));
    if (location.hash !== hash || !state.workspace) return;
    await openConversation(s.conversation_id);
    if (location.hash !== hash || state.current !== s.conversation_id) return;
    state.focusSource = s.id;
    let found = Array.from($("timeline").querySelectorAll("[data-source]")).find(n => n.dataset.source === s.id);
    if (!found) {
      found = $("source-panel");
      found.hidden = false;
      found.replaceChildren(el("h2","来源原文"),el("small",[roleName(s.role),stamp(s.created_at)].filter(Boolean).join(" · ")),body(s.text));
    }
    found.classList.add("highlight");
    if (found.closest("details")) found.closest("details").open = true;
    found.tabIndex = -1;
    found.focus({preventScroll:true});
    found.scrollIntoView({block:"center"});
  } catch (e) {
    if (!state.workspace || location.hash !== hash) return;
    const message = "无法打开来源。" + e.message;
    await openConversation(state.current || state.workspace.main_id);
    notice(message);
  }
}
async function showLocation() {
  if (location.hash.startsWith("#source=")) return showSource();
  if (location.hash.startsWith("#conversation=")) {
    try { return openConversation(decodeURIComponent(location.hash.slice(14))); }
    catch { notice("会话链接无效。"); return; }
  }
  return openConversation(state.workspace.main_id);
}
async function loadTimeline(force = false, catalogChanged = false) {
  const gen = state.generation;
  const serial = ++state.timelineLoad;
  const id = state.current;
  let cursor = 0;
  const rows = [];
  while (true) {
    const page = await api("conversations/" + pathId(id) + "/timeline?after=" + pathId(cursor) + "&limit=100");
    if (state.generation !== gen || serial !== state.timelineLoad) return;
    rows.push(...page.items);
    if (!page.has_more) break;
    if (page.cursor === cursor || page.cursor == null) throw new Error("历史分页中断，请重新读取。");
    cursor = page.cursor;
  }
  let outboxChanged = false;
  if (id === state.workspace.main_id && !state.outbox.loaded) {
    recoverOutbox();
    outboxChanged = state.outbox.items.length > 0;
  }
  if (id === state.workspace.main_id && state.outbox.items.length) {
    const received = new Set(rows.filter(row => row.role === "user").map(row => row.request_id));
    const remaining = state.outbox.items.filter(item => !received.has(item.payload.client_request_id));
    if (remaining.length !== state.outbox.items.length) {
      state.outbox.items = remaining;
      persistOutbox();
      outboxChanged = true;
    }
  }
  if (!force && !catalogChanged && !outboxChanged && document.querySelector("#timeline .empty, #timeline .item") &&
      JSON.stringify(rows) === JSON.stringify(state.rows)) return;
  state.rows = rows;
  renderTimeline(force);
}
function roleName(role) {
  return {user:"你",assistant:"助理",dispatch:"分派",system:"系统"}[role] || "记录";
}
function renderTimeline(force) {
  const timeline = $("timeline");
  const scroller = $("history");
  const stick = force || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  const expanded = new Set(Array.from(timeline.querySelectorAll("details[open]"), d => d.dataset.key));
  const focusKey = timeline.contains(document.activeElement) && document.activeElement?.dataset.focusKey;
  const nodes = [];
  const outgoing = state.current === state.workspace.main_id ? state.outbox.items : [];
  if (state.rows.length === 0 && !outgoing.length) {
    const main = state.current === state.workspace.main_id;
    const empty = el("section",null,"empty");
    empty.append(el("h2",main ? "今天想处理什么？" : "开始这个话题"),
      body(main ? "在这里交代任务、追问进展，或回顾各个会话中的工作。" : (current().archived ? "这个会话还没有消息。" : "发送给这个会话的消息和答复都会保存在这里。"),"hint"));
    if (main) empty.append(button("回顾本周工作",() => {
      draft().text = "这周我都做了什么？"; renderComposer(); $("message").focus();
    }));
    nodes.push(empty);
  } else {
    const groups = new Map();
    const routes = new Map();
    if (state.current === state.workspace.main_id) {
      for (const row of state.rows) {
        if (!row.dispatch) continue;
        if (!routes.has(row.request_id)) routes.set(row.request_id, []);
        routes.get(row.request_id).push(row.dispatch);
      }
    }
    for (const row of state.rows) {
      const node = row.role === "dispatch" && row.dispatch ? dispatchCard(row) : messageRow(row);
      if (row.citation) {
        const note=el("small","核对资料 · "+row.citation.label+"  "+row.citation.url,"work-source-note");
        note.title="SHA-256 · "+row.citation.sha256;
        node.append(note);
      }
      if (row.artifact) {
        const file = row.artifact;
        const download = button("↓  " + file.name + "  ·  " + Math.ceil(file.size/1024) + " KB",async () => {
          download.disabled = true;
          try { await window.paTransfer.download(workApi,file); }
          catch(e) { notice(e.message); }
          finally { download.disabled=false; }
        },"work-artifact");
        node.append(download);
        const choices=state.workspace.work_capabilities?.deliveries||[];
        if (choices.length) {
          const actions=el("details",null,"work-delivery");
          actions.append(el("summary","准备送审"));
          for (const option of choices) {
            const info=window.paTransfer.delivery(option.id);
            if (!info) continue;
            actions.append(button(info.label,async()=>{
              showSecurityPanel();
              await writeSecurity("proposals",{connector:info.id,report_id:file.id},$("security-error"));
            }));
          }
          node.append(actions);
        }
      }
      node.dataset.row = row.id;
      if (row.result_seq && state.current !== state.workspace.main_id) {
        const content = node.querySelector(".reply-content, .body-text");
        if (content) content.dataset.resultSeq = String(row.result_seq);
      }
      node.dataset.source = row.id;
      if (row.id === state.focusSource) node.classList.add("highlight");
      const group = groups.get(row.request_id);
      if (group && row.role === "dispatch") group.append(node);
      else if (row.role === "user" && row.request_id) {
        if (state.current === state.workspace.main_id && row.kind !== "history")
          node.append(routeReceipt(routes.get(row.request_id) || []));
        const group = el("section");
        group.setAttribute("aria-label","请求与处理结果");
        group.append(node);
        groups.set(row.request_id, group);
        nodes.push(group);
      } else nodes.push(node);
    }
  }
  for (const item of outgoing) {
    const node = messageRow({role:"user", text:item.payload.text, created_at:item.createdAt});
    const status = el("div", null, "actions");
    const labels = {queued:"等待发送", sending:"正在发送", accepted:"已受理", failed:"发送失败"};
    status.append(el("span",labels[item.status],"state"));
    if (item.status === "failed") {
      if (item.error) status.append(el("span",item.error,"error"));
      const retry = button("重新发送",() => {
        if (item.status !== "failed" || !state.outbox.items.includes(item)) return;
        item.status = "queued";
        renderTimeline(false);
        void drainOutbox();
      });
      retry.dataset.focusKey = item.payload.client_request_id + "/resend";
      status.append(retry);
    }
    node.append(status);
    nodes.push(node);
  }
  timeline.replaceChildren(...nodes);
  for (const d of timeline.querySelectorAll("details")) d.open = expanded.has(d.dataset.key);
  if (focusKey) Array.from(timeline.querySelectorAll("[data-focus-key]")).find(n => n.dataset.focusKey === focusKey)?.focus({preventScroll:true});
  if (stick && !state.focusSource) scroller.scrollTop = scroller.scrollHeight;
  watchVisibleReplies();
}
let readObserver;
const pendingReads = new Map();
function acknowledge(c, seq) {
  if (seq <= Math.max(c.read_seq || 0, pendingReads.get(c.id) || 0)) return;
  const account = state.outbox;
  pendingReads.set(c.id, seq);
  void api("conversations/" + pathId(c.id) + "/read","POST",{result_seq:seq})
    .then(() => { if (state.outbox === account) return refresh(); })
    .catch(e => { if (state.outbox === account) notice(e.message); })
    .finally(() => {
      if (state.outbox !== account || pendingReads.get(c.id) !== seq) return;
      pendingReads.delete(c.id);
      if (state.workspace) renderCatalog();
    });
}
function watchVisibleReplies() {
  readObserver?.disconnect();
  const c = current();
  if (!c?.unread || document.hidden || !document.hasFocus() || $("dialog").open || $("assistant-panel").open || $("security-panel").open ||
      $("shell").classList.contains("nav-open") || c.id === state.workspace.main_id) return;
  const generation = state.generation;
  readObserver = new IntersectionObserver(entries => {
    if (generation !== state.generation || !state.workspace || state.current !== c.id ||
        document.hidden || !document.hasFocus() || $("dialog").open || $("assistant-panel").open || $("security-panel").open || $("shell").classList.contains("nav-open")) return;
    const visible = entries.filter(e => e.isIntersecting && e.intersectionRect.height > 0 && e.target.isConnected);
    const seq = Math.max(0,...visible.map(e => Number(e.target.dataset.resultSeq)));
    if (seq) acknowledge(current(),seq);
  },{root:$("history")});
  $("timeline").querySelectorAll("[data-result-seq]").forEach(node => readObserver.observe(node));
}
function routeReceipt(dispatches) {
  const receipt = el("div", null, "route-receipt");
  receipt.append(el("strong", "消息去向"));
  if (!dispatches.length) receipt.append(el("span", "正在判断会话…"));
  for (const d of dispatches) {
    const line = el("div", null, "route-line");
    if (dispatches.length > 1) line.append(el("span", d.text));
    if (d.status === "clarify") line.append(el("span", "等待你选择会话"));
    else if (d.target_id === state.workspace.main_id)
      line.append(el("span", d.action === "summary" ? "主会话 · 跨会话汇总" : "主会话直接回答"));
    else if (d.target_id) {
      const target = lookup(d.target_id);
      const a = link("二级会话 · " + (target?.title || "打开会话"), "#conversation=" + pathId(d.target_id), () => navigate(d.target_id));
      a.dataset.focusKey = d.id + "/route";
      line.append(a);
    }
    receipt.append(line);
  }
  return receipt;
}
function messageRow(row) {
  const node = el("article",null,"item " + (row.role === "user" ? "user" : "assistant"));
  const meta = el("div",null,"meta");
  meta.append(el("strong",roleName(row.role)),el("time",stamp(row.created_at)));
  if (row.kind === "superseded_result") meta.append(el("span","已改派 · 原回合答复","state"));
  node.append(meta,body(row.text));
  if (row.kind === "assistant_notice") {
    node.dataset.notice = row.id;
    const actions = el("div",null,"actions");
    node.append(actions);
    fillNotice(node);
    if (!assistantData?.deliveries?.some(d => d.id === row.id)) queueAssistantLoad();
  }
  return node;
}
function resultBody(text, sources) {
  const p = el("p",null,"body-text");
  const marker = /\[来源\s*(\d+)\]/g;
  let pos = 0;
  for (const match of text.matchAll(marker)) {
    const id = sources[Number(match[1]) - 1];
    if (!id) continue;
    p.append(document.createTextNode(text.slice(pos,match.index)),sourceLink(id,match[0]));
    pos = match.index + match[0].length;
  }
  p.append(document.createTextNode(text.slice(pos)));
  return p;
}
function dispatchCard(row) {
  const d = row.dispatch;
  const routed = state.current === state.workspace.main_id && d.target_id && d.target_id !== state.current;
  const node = el("article",null,"item card");
  if (routed) node.classList.add("routed");
  const head = el("div",null,"card-head");
  const target = lookup(d.target_id);
  if (routed && target) {
    head.append(link(target.title,"#conversation=" + pathId(target.id),() => navigate(target.id)));
  } else head.append(el("strong",d.status === "clarify" ? "需要确认" : "个人助理"));
  const status = el("span",stateNames[d.status] || d.status,"state");
  if (["clarify","failed","unknown","confirm_redirect"].includes(d.status)) status.classList.add("attention");
  head.append(status,el("time",stamp(row.created_at),"stamp"));
  node.append(head);
  if (d.error) node.append(body(d.error,"error body-text"));
  if (d.result) {
    if (routed) {
      const chars = Array.from(d.result.trim().replace(/\s+/g," "));
      node.append(body(chars.slice(0,88).join("") + (chars.length > 88 ? "…" : ""),"body-text preview"));
    } else if (Array.isArray(d.topics)) {
        const report = el("section",null,"reply-content");
        if (d.result_id) report.dataset.source = d.result_id;
        report.append(body(d.result.split("\n",1)[0]));
        node.append(report);
        for (const item of d.topics) {
          report.append(el("strong",item.title),body(item.outcome));
          const evidence = el("details");
          evidence.append(el("summary",item.refs.length + " 条依据"));
          for (const n of item.refs) evidence.append(sourceLink(d.sources[n-1],"来源 " + n));
          report.append(evidence);
        }
        const note = d.result.split("\n").find(line => line.startsWith("未覆盖或未能核实的记录："));
        if (note) report.append(body(note));
        if (!d.topics.length) report.append(body("这段时间没有可归纳的工作事项。"));
        if (d.sources.length) {
          const details = el("details");
          details.append(el("summary","查看全部 " + d.sources.length + " 条记录"),resultBody(d.result,d.sources));
          node.append(details);
        }
    } else {
      const content = resultBody(d.result,d.sources || []);
      if (d.result_id) content.dataset.source = d.result_id;
      if (d.result_id === state.focusSource) content.classList.add("highlight");
      node.append(content);
    }
  }
  const refs = el("div",null,"refs");
  if (routed && d.result_id) refs.append(sourceLink(d.result_id,"进入会话读全文"));
  if (!routed) (d.sources || []).forEach((id,idx) => {
    if (!d.result?.includes("[来源 " + (idx+1) + "]")) refs.append(sourceLink(id,"来源 " + (idx+1)));
  });
  if (refs.childElementCount) node.append(refs);
  const actions = el("div",null,"actions");
  const add = (label,fn) => {
    const b = button(label,fn);
    b.dataset.focusKey = d.id + "/" + label;
    actions.append(b);
  };
  if (d.status === "clarify") {
    for (const cid of d.candidates || []) {
      const c = lookup(cid);
      if (!c) continue;
      const b = button((c.archived ? "恢复并继续 · " : "选择 ") + itemName(c),
        () => choice(row,c.archived ? {target_id:c.id,restore:true} : {target_id:c.id}));
      b.dataset.focusKey = d.id + "/choice/" + c.id;
      actions.append(b);
    }
    add("为此任务新建二级会话",() => promptChoice(row,"title"));
    add("补充说明",() => promptChoice(row,"detail"));
  }
  if (d.result_id && target && !target.archived && !current().archived) {
    add("在此继续",() => {
      draft().reply = {id:d.result_id,target:target.id,title:target.title};
      draft().target = ""; draft().pending = null;
      renderComposer(); $("message").focus();
    });
  }
  if (["queued","running","completed","unknown","failed"].includes(d.status) && active().some(c => c.id !== d.target_id))
    add("改派",() => redirectDialog(d));
  if (d.status === "confirm_redirect") {
    const pending = lookup(d.pending_target_id);
    node.append(body("原回合可能已产生结果。请先核对已有输出，再决定是否在“" + (pending?.title || "目标会话") + "”续办。","hint"));
    add("确认续办",() => mutate("dispatches/" + pathId(d.id) + "/redirect", {target_id:d.pending_target_id,expected_version:d.version,confirm:true}));
  }
  if (["failed","unknown"].includes(d.status)) {
    add("重试",() => {
      const retry = () => mutate("dispatches/" + pathId(d.id) + "/retry",{expected_version:d.version});
      if (d.status === "unknown" || d.error_code === "turn_interrupted") {
        simpleDialog("确认重试","上次执行的结果尚未确定。请先核对是否已经产生外部操作，重试可能重复执行。","确认重试",retry);
      } else retry();
    });
  }
  if (actions.childElementCount) node.append(actions);
  return node;
}
async function mutate(path,payload,method="POST") {
  let key;
  if (method === "POST") {
    key = JSON.stringify([path,payload]);
    if (!state.commandKeys.has(key)) state.commandKeys.set(key,crypto.randomUUID());
    payload = {...payload,idempotency_key:state.commandKeys.get(key)};
  }
  try {
    await api(path,method,payload);
    if (key) state.commandKeys.delete(key);
    await refresh();
    return true;
  } catch(e) {
    if (e.status === 409) {
      if (key) state.commandKeys.delete(key);
      await refresh();
    }
    if (state.workspace) notice(e.message);
    return false;
  }
}
function choice(row,extra) {
  return mutate("requests/" + pathId(row.request_id) + "/choice", {dispatch_id:row.dispatch.id,expected_version:row.dispatch.version,...extra});
}
function field(label,control) {
  control.id = "action-value";
  const lab = el("label",label);
  lab.htmlFor = control.id;
  return [lab,control];
}
let submitDialog;
function dialog(title,nodes,save,action) {
  $("dialog-title").textContent = title;
  $("fields").replaceChildren(...nodes);
  $("save").textContent = save;
  $("dialog-error").textContent = "";
  submitDialog = action;
  $("dialog").showModal();
}
function simpleDialog(title,text,save,action) {
  dialog(title,[body(text)],save,action);
}
function nameInput(initial = "") {
  const input = el("input");
  input.required = true;
  input.value = initial;
  return input;
}
function nameDialog(c) {
  const input = nameInput(c?.title);
  dialog(c ? "会话改名" : "新建二级会话",field("会话名称",input),c ? "保存" : "创建",async () => {
    const title = input.value.trim();
    if (!title) throw new Error("请输入会话名称。");
    const saved = c
      ? await api("conversations/" + pathId(c.id),"PATCH",{title,expected_version:c.version})
      : await api("conversations","POST",{title});
    await refresh();
    if (!c) navigate(saved.id);
    return true;
  });
}
function archiveDialog(c) {
  const action = c.archived ? "恢复" : "归档";
  simpleDialog(action + "会话",action + "“" + c.title + "”？" + (c.archived ? "恢复后可以继续对话。" : "历史仍可查看，已受理的任务会继续执行。"),action,
    () => mutate("conversations/" + pathId(c.id),{archived:!c.archived,expected_version:c.version},"PATCH"));
}
function promptChoice(row,key) {
  const input = key === "title" ? nameInput() : el("textarea");
  input.required = true;
  dialog(key === "title" ? "为这项任务新建会话" : "补充分派说明",field(key === "title" ? "会话名称" : "希望如何处理？",input),"提交",() => {
    const value = input.value.trim();
    if (!value) throw new Error("请输入内容。");
    return choice(row,{[key]:value});
  });
}
function redirectDialog(d) {
  const select = el("select");
  for (const c of active().filter(c => c.id !== d.target_id)) select.append(new Option(itemName(c),c.id));
  const nodes = field("目标会话",select);
  if (d.status === "completed") nodes.push(body("已完成的答复将关联到所选会话。","hint"));
  dialog("改派任务",nodes,"改派",() => mutate("dispatches/" + pathId(d.id) + "/redirect",{target_id:select.value,expected_version:d.version}));
}
const workApi = (path,body) => body ? api(path,"POST",body) : api(path);
$("work-choose").onclick = () => $("work-file").click();
$("work-file").onchange = event => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file || !state.workspace?.work_tools) return;
  draft().attachment = {file};
  draft().pending = null;
  renderComposer();
};
let workspacePicker=null;
$("work-library").onclick = async () => {
  const owner=draft();
  const controller=new AbortController();
  workspacePicker?.abort();
  workspacePicker=controller;
  const f=await window.paTransfer.choose(workApi,controller.signal);
  if (!f || controller.signal.aborted || !state.workspace || draft()!==owner) return;
  owner.attachment={file:{name:f.name},id:f.id,sha256:f.sha256};
  owner.pending=null;
  renderComposer();
  $("message").focus();
};
$("work-source").onchange = event => {
  draft().source = event.target.value;
  draft().page="";
  draft().pending = null;
  renderComposer();
};
$("work-page").oninput=event=>{
  draft().page=event.target.value;
  draft().pending=null;
};
$("work-page").onkeydown=event=>{
  if(event.key==="Enter") event.preventDefault();
  event.stopPropagation();
};
function selectedSource(data) {
  return state.workspace.work_capabilities?.sources?.find(s=>s.digest===data.source);
}
function renderAttachment(data) {
  const box=$("work-choice"), a=data.attachment;
  const allowed=state.workspace.work_tools===true;
  const select=$("work-source"), entries=state.workspace.work_capabilities?.sources||[];
  select.hidden=!allowed || !(entries.length || data.source);
  const current=selectedSource(data);
  const field=$("work-page");
  field.hidden=!allowed || !current?.prefix;
  if (!field.hidden) {
    field.placeholder=current.url;
    field.title="仅限 "+new URL(current.url).origin+current.prefix+" 下的资料页，留空使用默认页";
    if (field.value!==(data.page||"")) field.value=data.page||"";
  }
  const version=JSON.stringify([entries, data.source || ""]);
  if (select.dataset.version!==version) {
    select.dataset.version=version;
    select.replaceChildren(new Option("公开资料",""));
    if (data.source && !current) {
      const stale=new Option("重新选择资料",data.source);
      stale.disabled=true;
      select.append(stale);
    }
    for (const item of entries) select.append(new Option(item.label,item.digest));
    select.value=data.source||"";
    select.title=current?.url || "仅访问指定公开资料，不附带你的文件或提问";
  }
  $("work-choose").hidden=!allowed || !!a;
  $("work-library").hidden=!allowed || !!a || !state.workspace.work_capabilities?.library;
  box.hidden=!allowed || !a;
  box.replaceChildren();
  if (box.hidden) return;
  box.append(el("strong",a.file.name));
  if (!a.id && !a.uploading) {
    box.append(button("同意并上传",async ()=>{
      a.uploading=true;
      a.progress=0;
      const draw=()=>{ if (state.workspace && data===draft()) renderComposer(); };
      draw();
      try {
        a.id=await window.paTransfer.upload(workApi,a.file,n=>{a.progress=n;draw();});
        notice();
      } catch(e) { if (state.workspace && data===draft()) notice(e.message); }
      finally { a.uploading=false; draw(); }
    }));
  } else box.append(el("span",a.id?"已就绪":a.progress+"%"));
  if (!a.uploading) box.append(button("移除",()=>{data.attachment=null;data.pending=null;renderComposer();}));
  if (!a.id) box.append(el("small","本次任务需要的内容将传给云端模型。支持 UTF-8 文本、Markdown 或 CSV，最大 1 MiB。"));
}

function renderComposer() {
  const c = current();
  if (!c) return;
  const data = draft();
  const main = c.id === state.workspace.main_id;
  $("composer").hidden = !!c.archived;
  $("readonly").hidden = !c.archived;
  if ($("message").value !== data.text) $("message").value = data.text;
  renderAttachment(data);
  $("send").disabled = data.sending || !!(data.attachment && !data.attachment.id);
  $("destination").replaceChildren();
  if (data.reply) $("destination").append(document.createTextNode("追问「" + (lookup(data.reply.target)?.title || data.reply.title) + "」的答复"),
    button("取消追问",() => { data.reply = null; data.pending = null; renderComposer(); }));
  const delivery = $("delivery");
  delivery.replaceChildren();
  if (main && !data.reply) {
    const label = el("label","发送到 ");
    const select = el("select");
    select.append(new Option("自动分派",""));
    for (const c of active()) select.append(new Option(itemName(c),c.id));
    if (data.target && !active().some(c => c.id === data.target)) {
      const missing = new Option("目标已归档，请重新选择", data.target);
      select.append(missing);
    }
    select.value = data.target;
    select.addEventListener("change",() => { data.target = select.value; data.pending = null; });
    label.append(select);
    delivery.append(label);
  } else delivery.textContent = data.reply ? "按原答复的会话续接" : "发送到当前会话";
}
function pendingKey(entry) { return "pa.pending." + state.workspace.main_id + "." + entry; }
function savePending(key,value) {
  try {
    if (value) sessionStorage.setItem(key,JSON.stringify(value));
    else sessionStorage.removeItem(key);
    return true;
  } catch { return false; }
}
function recoverOutbox() {
  if (state.outbox.loaded) return true;
  const main = state.workspace.main_id;
  let raw;
  try { raw = sessionStorage.getItem(pendingKey(main)); }
  catch { return false; }
  let saved;
  try { saved = JSON.parse(raw); }
  catch { /* Ignore malformed storage, as with individual drafts. */ }
  // Earlier versions stored a single unconfirmed request in this slot.
  const items = Array.isArray(saved) ? saved : [{payload:saved}];
  const seen = new Set(state.current === main ? state.rows.filter(r => r.role === "user").map(r => r.request_id) : []);
  for (const item of items) {
    const payload = item?.payload;
    if (payload?.entry_id !== main || typeof payload.text !== "string" || !payload.client_request_id || seen.has(payload.client_request_id)) continue;
    state.outbox.items.push({...item, status:item.status === "accepted" ? "accepted" : "failed",
      error:item.error || "上次发送尚未确认。"});
    seen.add(payload.client_request_id);
  }
  state.outbox.loaded = true;
  return true;
}
function recoverDrafts() {
  recoverOutbox();
  for (const c of state.workspace.conversations) {
    if (c.id === state.workspace.main_id) continue;
    try {
      const pending = JSON.parse(sessionStorage.getItem(pendingKey(c.id)));
      if (pending?.entry_id !== c.id || typeof pending?.text !== "string" || !pending?.client_request_id) continue;
      state.drafts.set(c.id,{text:pending.text,target:"",
        reply:pending.reply_to ? {id:pending.reply_to,title:"原会话"} : null, pending,sending:false});
    } catch { /* A malformed or expired draft has no effect on the workspace. */ }
  }
}
function persistOutbox(items = state.outbox.items) {
  return savePending(pendingKey(state.workspace.main_id),items.length ? items : null);
}
async function drainOutbox() {
  const outbox = state.outbox;
  if (outbox.sending) return;
  outbox.sending = true;
  try {
    while (state.outbox === outbox) {
      const item = outbox.items.find(next => next.status === "queued");
      if (!item) break;
      item.status = "sending";
      if (state.current === item.payload.entry_id) renderTimeline(false);
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(),admissionTimeoutMs);
      try {
        await api("requests","POST",item.payload,controller.signal);
        if (state.outbox !== outbox) return;
        item.status = "accepted";
        if (state.current === item.payload.entry_id) notice("消息已受理。");
      } catch (e) {
        if (state.outbox !== outbox) return;
        item.status = "failed";
        item.error = controller.signal.aborted ? "受理确认超时，可用原请求编号重新发送。" : e.message;
      } finally { clearTimeout(timer); }
      persistOutbox();
      if (state.current === item.payload.entry_id) renderTimeline(false);
      void refresh();
    }
  } finally { outbox.sending = false; }
}
async function sendMessage(event) {
  event.preventDefault();
  const data = draft();
  const c = current();
  const text = $("message").value.trim();
  if (!text || data.sending || c.archived) return;
  if (data.attachment && !data.attachment.id) { notice("请先确认上传，或移除文件。"); return; }
  if (data.target && lookup(data.target)?.archived) { notice("目标会话已归档，请重新选择。"); return; }
  const payload = {
    entry_id:c.id,text,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"
  };
  if (data.attachment) payload.work = {file_id:data.attachment.id,
    ...(data.attachment.sha256 && {file_sha256:data.attachment.sha256})};
  if (data.source) {
    const source=selectedSource(data);
    if (!source) { notice("资料地址发生变化，请重新选择。"); return; }
    const page=(data.page||"").trim();
    if (page && !window.paTransfer.validPage(source,page)) { notice("请使用已选站点目录内的公开页面，不带查询参数。"); return; }
    payload.work = {...payload.work,source_id:source.id,source_digest:source.digest,...(page && {source_url:page})};
  }
  if (data.reply) payload.reply_to = data.reply.id;
  else if (c.id === state.workspace.main_id && data.target) payload.target_id = data.target;
  const prev = data.pending;
  const same = prev && prev.work?.file_id===payload.work?.file_id && prev.work?.file_sha256===payload.work?.file_sha256 && prev.work?.source_digest===payload.work?.source_digest && prev.work?.source_url===payload.work?.source_url &&
    ["entry_id","text","reply_to","target_id","timezone"].every(k => prev[k] === payload[k]);
  payload.client_request_id = same ? prev.client_request_id : crypto.randomUUID();
  if (c.id === state.workspace.main_id) {
    if (!state.outbox.loaded) {
      if (!recoverOutbox()) {
        notice("暂时无法读取已保存的消息。请保留此页面，可继续编辑草稿，稍后重试。");
        return;
      }
      renderTimeline(false);
    }
    const items = [...state.outbox.items,{payload,status:"queued",createdAt:Date.now()}];
    if (!persistOutbox(items)) {
      notice("浏览器存储空间不足或不可用，消息尚未发送。请保留此页面，待存储恢复后重试。");
      return;
    }
    state.outbox.items = items;
    data.attachment = null;
    data.source = ""; data.page="";
    data.text = "";
    data.reply = null;
    data.pending = null;
    renderComposer();
    $("message").focus();
    notice();
    renderTimeline(true);
    void drainOutbox();
    return;
  }
  const storageKey = pendingKey(c.id);
  data.pending = payload;
  savePending(storageKey,payload);
  data.sending = true;
  renderComposer();
  notice();
  try {
    await api("requests","POST",payload);
    savePending(storageKey,null);
    if (data.source===payload.work?.source_digest && (data.page||"").trim()===(payload.work?.source_url||"")) { data.source="";data.page=""; }
    if (data.attachment?.id===payload.work?.file_id) data.attachment=null;
    data.pending = null;
    if (data.text.trim() === text) data.text = "";
    if (data.reply?.id === payload.reply_to) data.reply = null;
    if (state.current === c.id) notice("消息已受理。");
    await refresh();
  } catch(e) {
    if (state.workspace && state.current === c.id) notice(e.message);
  } finally {
    data.sending = false;
    if (state.workspace && state.current === c.id) renderComposer();
  }
}
$("action-form").addEventListener("submit",async event => {
  event.preventDefault();
  const action = submitDialog;
  $("save").disabled = true;
  try {
    const ok = await action();
    if (ok !== false && $("dialog").open) $("dialog").close();
    else if ($("dialog").open) $("dialog-error").textContent = $("dialog-error").textContent || $("notice").textContent || "操作失败，请重试。";
  } catch(e) {
    if (e.status === 409) await refresh();
    $("dialog-error").textContent = e.message;
  } finally { $("save").disabled = false; }
});
$("login-form").addEventListener("submit",async event => {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  $("login-error").textContent = "";
  try {
    const initial = await api("login","POST",{token:$("token").value});
    $("token").value = "";
    if (initial?.main_id && Array.isArray(initial.conversations)) await openWorkspace(initial);
    else await boot();
  } catch(e) { $("login-error").textContent = e.message; }
  finally { submit.disabled = false; }
});
$("logout").addEventListener("click", async () => {
  try {
    await api("logout","POST",{});
    for (const c of state.workspace.conversations) savePending(pendingKey(c.id),null);
    if (location.hash) history.replaceState(null,"",location.pathname+location.search);
    showLogin();
  } catch(e) { notice(e.message); }
});
$("create").addEventListener("click",() => nameDialog(null));
$("restore").addEventListener("click",() => archiveDialog(current()));
$("open-nav").addEventListener("click",() => setNav(true));
$("directory").addEventListener("toggle",() => { void searchDirectory(); });
$("search").addEventListener("input",() => { void searchDirectory(); });
$("more").addEventListener("click",() => { void searchDirectory(true); });
window.addEventListener("focus",watchVisibleReplies);
document.addEventListener("visibilitychange",watchVisibleReplies);
$("dialog").addEventListener("close",watchVisibleReplies);
function closeMobile() { setNav(false); $("open-nav").focus(); }
$("close-nav").addEventListener("click",closeMobile);
$("backdrop").addEventListener("click",closeMobile);
window.matchMedia("(max-width:720px)").addEventListener("change",event => { if (!event.matches) setNav(false); });
document.addEventListener("keydown",event => {
  if (event.key === "Escape" && !$("dialog").open && $("shell").classList.contains("nav-open")) closeMobile();
  if (event.key === "Tab" && !$("dialog").open && $("shell").classList.contains("nav-open")) {
    const elements = Array.from($("sidebar").querySelectorAll("button,summary")).filter(n => n.offsetParent !== null);
    if (event.shiftKey && document.activeElement === elements[0]) { event.preventDefault();elements.at(-1)?.focus(); }
    if (!event.shiftKey && document.activeElement === elements.at(-1)) { event.preventDefault();elements[0]?.focus(); }
  }
});
$("cancel").addEventListener("click",() => $("dialog").close());
$("message").addEventListener("input",() => { draft().text = $("message").value; });
$("message").addEventListener("keydown",event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});
$("composer").addEventListener("submit",sendMessage);
window.addEventListener("hashchange",() => { if (state.workspace) void showLocation(); });
let assistantData, assistantWrites = null, assistantRequest = 0, loadScheduled = false;
const itemLabels = {pending:"待确认",needs_time:"待补时间",active:"跟进中",waiting:"等待中",paused:"已暂停",
  completed:"已完成",stopped:"已停止",rejected:"已拒绝",expired:"已过期",cancelled:"已取消"};
const scopeLabels = {follow:"持续跟进",remind:"提醒",ask_once:"询问一次",draft:"准备草稿",study_plan:"学习计划"};
function closeAssistant() {

  $("assistant-panel").close();
  $("assistant-list").replaceChildren();
  $("assistant-error").textContent="";
}
function assistantSource(id) {
  const a = sourceLink(id,"查看依据");
  a.addEventListener("click",closeAssistant);
  return a;
}
function itemActions(item) {
  const actions = el("div",null,"actions");
  const add = (label,action,payload) => actions.append(button(label,() => void assistantAct(action,item,payload)));
  actions.append(el("span",itemLabels[item.status] || item.status));
  if (item.status==="pending") {add("同意","accept");add("拒绝","reject")}
  if (["active","waiting","paused","needs_time"].includes(item.status)) {
    add("完成","complete");
    if (item.status==="paused") add("恢复跟进","resume");
    else if (item.status!=="needs_time") {
      add("暂停","pause");
      if (item.kind!=="constraint") add("延后两小时","snooze",{minutes:120});
    }
    add("停止跟进","stop");
  }
  return actions;
}
function fillNotice(node) {
  const delivery = assistantData?.deliveries?.find(d => d.id===node.dataset.notice && d.cid===state.current);
  const item = assistantData?.items?.find(i => i.id===delivery?.item_id);
  const actions = node.querySelector(".actions");
  actions.replaceChildren();
  if (item) {
    actions.append(...itemActions(item).childNodes);
    if (item.source_id) actions.append(assistantSource(item.source_id));
  }
}
function renderAssistant() {
  $("timeline").querySelectorAll("[data-notice]").forEach(fillNotice);
  if (!$("assistant-panel").open || !assistantData) return;
  const tab = $("assistant-title").textContent, list = $("assistant-list");
  list.replaceChildren();
  const data = assistantData;
  if (tab==="今日简报") {
    const bar=el("div",null,"actions");
    for (const [period,label] of [["day","今日"],["week","本周"],["month","本月"],["quarter","本季"],["year","年度"]])
      bar.append(button("生成"+label+"简报",()=>void assistantAct("brief",null,{period})));
    const mode=el("select");
    mode.setAttribute("aria-label","提醒频率");
    for (const [id,label] of [["quiet","安静"],["secretary","秘书"],["active","主动"]]) mode.append(new Option(label,id));
    mode.value=data.settings.mode;
    mode.onchange=()=>void assistantAct("settings",null,{mode:mode.value});
    bar.append("提醒频率",mode);list.append(bar);
    const schedule=el("div",null,"actions");
    for (const [key,label,times] of [["day","早报时间",["08:00","09:00","10:00"]],["evening","晚报时间",["17:00","18:00","19:00"]]]) {
      const select=el("select"), current=data.schedule?.[key] || "";
      select.setAttribute("aria-label",label);
      select.append(new Option("关闭",""));
      for (const t of new Set([...times,current])) if(t) select.append(new Option(t,t));
      select.value=current;
      select.onchange=()=>void assistantAct("settings",null,{[key]:select.value});
      schedule.append(label,select);
    }
    schedule.append(el("small","北京时间 · 仅在站内生成"));list.append(schedule);
    if(data.usage) list.append(el("small","今日后台用量 "+data.usage.tokens+" / "+data.usage.limit+" tokens"+(data.usage.cost_micros===null?" · 费用未知":"")));
  }
  const rows = tab==="我的记忆" ? data.memories : tab==="事项与目标" ? data.items : data.briefs;
  if (!rows.length) list.append(body("暂无记录","hint"));
  for (const row of rows) {
    const node = el("article"), actions=el("div",null,"actions");
    if (tab==="我的记忆") {
      node.append(body(row.text));
      if (row.at) node.append(el("small","记录于 "+stamp(row.at)));
      actions.append(button("纠正",()=>{
        const input=nameInput(row.text);
        dialog("纠正记忆",field("纠正内容",input),"保存纠正",()=>assistantAct("correct",row,{text:input.value.trim()}));
      }),button("遗忘",()=>simpleDialog("遗忘这条记忆？","原始聊天仍会保留。","确认遗忘",()=>assistantAct("forget",row))));
      if (row.cid) actions.append(button("不再记忆此会话",()=>void assistantAct("disable_source",{id:row.cid})));
    } else if (tab==="事项与目标") {
      node.append(el("strong",row.title),body([row.project,row.owner && "负责人 "+row.owner,row.recipient && "交付给 "+row.recipient,
        row.due_at && "截止 "+stamp(row.due_at),row.remind_at && "提醒 "+stamp(row.remind_at)].filter(Boolean).join(" · "),"hint"));
      if (row.scope?.length) node.append(body("授权范围 · "+row.scope.map(k=>scopeLabels[k] || k).join("、"),"hint"));
      for (const line of [row.reason,row.draft,...(row.plan || [])]) if (line) node.append(body(line));
      if (row.notice) node.append(el("small","归档会话提醒 · "+stamp(row.notice_at)),body(row.notice));
      node.append(itemActions(row));
      for (const d of data.deliveries.filter(d=>d.item_id===row.id)) {
        const a=sourceLink(d.id,"查看提醒 · "+stamp(d.at));
        a.addEventListener("click",closeAssistant);
        actions.append(a);
      }
    } else node.append(el("small",stamp(row.at)),body(row.text));
    const refs = [row.source_id,...(row.sources || row.source_ids || []),...(row.history || []).map(h=>h.source_id)];
    for (const id of new Set(refs.filter(Boolean))) actions.append(assistantSource(id));
    node.append(actions);list.append(node);
  }
}
function assistantError(message) {
  if ($("assistant-panel").open) $("assistant-error").textContent=message;
  else notice(message);
  if ($("dialog").open) $("dialog-error").textContent=message;
}
async function loadAssistant(force = false) {
  if ((assistantWrites && !force) || !state.workspace) return;
  const version=++assistantRequest;
  try {
    const next=await api("assistant");
    if (version!==assistantRequest) return;
    if (JSON.stringify(next)!==JSON.stringify(assistantData)) {assistantData=next;renderAssistant()}
  } catch(e) {if (version===assistantRequest) assistantError(e.message)}
}
function queueAssistantLoad() {
  if (loadScheduled) return;
  loadScheduled=true;
  queueMicrotask(()=>{loadScheduled=false;void loadAssistant()});
}
function assistantAct(action,entry,payload={}) {
  const command={action,target_id:entry?.id || "",expected_revision:entry?.revision,payload};
  const key=JSON.stringify(command), session=state.outbox;
  // Coalesce consecutive double clicks. Preserve different intents and their order,
  // e.g. changing a schedule and immediately generating a brief.
  if (assistantWrites?.key === key) return assistantWrites.done;
  const previous = assistantWrites?.done ?? Promise.resolve();
  const job = {key, done:null};
  job.done = previous.then(() => sendAssistantCommand(command,key,session)).finally(() => {
    if (assistantWrites === job) assistantWrites = null;
  });
  assistantWrites = job;
  return job.done;
}
async function sendAssistantCommand(command,key,session) {
  if (session!==state.outbox || !state.workspace) return false;
  if (!state.commandKeys.has(key)) state.commandKeys.set(key,crypto.randomUUID());
  ++assistantRequest;
  $("assistant-error").textContent="";
  try {
    const next=await api("assistant/commands","POST",{...command,command_id:state.commandKeys.get(key)});
    if (session!==state.outbox) return false;
    state.commandKeys.delete(key);
    assistantData=next;renderAssistant();return true;
  } catch(e) {
    if (session!==state.outbox) return false;
    if (e.status===409) {
      state.commandKeys.delete(key);
      await loadAssistant(true);
    }
    assistantError(e.message);return false;
  }
}
for (const b of $("assistant-nav").children) b.onclick=()=>{
  setNav(false);
  $("assistant-title").textContent=b.textContent;
  $("assistant-error").textContent="";
  $("assistant-panel").showModal();
  $("assistant-list").replaceChildren(body("正在读取…","hint"));
  renderAssistant();void loadAssistant();
};
$("assistant-close").onclick=closeAssistant;
$("assistant-panel").addEventListener("close",watchVisibleReplies);
setInterval(()=>{
  if (!document.hidden && ($("assistant-panel").open || $("timeline").querySelector("[data-notice]"))) void loadAssistant();
},4000);

const approvalLabels = {
  pending:"待审批", approved:"已批准", submitted:"已提交", executing:"执行中", completed:"已完成", rejected:"已拒绝",
  accepted:"已受理 · 待核实送达", expired:"已过期", invalidated:"已失效", revoked:"已撤销", superseded:"已被新版替代", unknown:"待核对", failed:"执行失败"
};
const approvalEventLabels = {
  accepted:"微软已受理", link_outlook:"启动邮箱授权", unlink_outlook:"断开测试邮箱",
  work_prepared:"准备处理资料", work_tool:"处理任务文件", reference_requested:"请求公开资料",
  reference_verified:"已核对资料", compute_started:"开始计算", compute_complete:"计算完成",
  proposed:"发起审批", approved:"批准", rejected:"拒绝", invalidated:"审批失效", submitted:"提交执行",
  completed:"记录回执", failed:"执行失败", unknown:"待核对", paused:"暂停外部动作", resumed:"恢复外部动作",
  device_revoked:"撤销设备", connector_revoked:"撤销连接器"
};
const invalidationLabels = {
  source_changed:"关联事项已变更或不可用。", replaced:"原草稿已被修订版替代。", expired:"审批有效期已结束。",
  paused:"外部动作已暂停。", connector_revoked:"连接器已断开。", delivery_changed:"报告、目标或连接状态变化，请重新送审。", device_revoked:"授权设备已撤销。",
  cancelled:"动作已取消。", authority_changed:"执行权限已变更。", invalid_intent:"已审阅的内容无法验证。"
};
const securityPageSize = 100;
const mailFields = ["recipient", "subject", "body", "purpose"];
$("security-proposal").querySelector(".security-mail-fields").append($("security-mail-fields").content.cloneNode(true));
function mailValues(form) {
  const data = new FormData(form);
  return Object.fromEntries(mailFields.map(key => [key, data.get(key).trim()]));
}
function canEditDraft(row) {
  return row?.status === "pending" || row?.status === "approved";
}
function emptySecurity() {
  return { capability:null, rows:[], events:[], extraRows:[], extraEvents:[], firstRows:0, firstEvents:0,
    nextRows:null, nextEvents:null, paging:false, shownRows:null, shownEvents:null, shownAccess:null, detail:null, control:null,
    detailStale:false, editing:false, sourceReading:null, reading:null, writing:false, decisionVersion:0,
    revision:0, historyVersion:0, operations:new Map() };
}
let security = emptySecurity();
function resetSecurity() {
  security = emptySecurity();
  for (const id of ["security-detail", "security-control", "security-panel"]) if ($(id).open) $(id).close();
  $("security-proposal").reset();
  $("security-revision").reset();
  $("security-draft").open = false;
  $("security-source").options.length = 1;
  $("security-source").disabled = false;
  $("security-source-status").hidden = true;
  $("security-source-retry").hidden = true;
  $("security-list").replaceChildren();
  $("security-activity").replaceChildren();
  $("security-access-list").replaceChildren();
  $("security-access").hidden = true;
  $("security-preview").replaceChildren();
  $("security-error").textContent = "";
  $("security-detail-error").textContent = "";
  $("security-control-error").textContent = "";
  renderSecurityNotice();
}
function uniqueSecurityRows(rows) {
  const seen = new Set();
  return rows.filter(row => {
    const key = row.id ?? row.sequence;
    if (key === undefined) return true;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
function renderSecurityNotice() {
  const total = security.capability?.pending_count ?? uniqueSecurityRows([...security.rows,...security.extraRows]).filter(row => row.status === "pending").length;
  $("security-open").hidden = security.capability?.enabled !== true;
  $("security-open").textContent = total ? "审批与活动（" + total + "）" : "审批与活动";
  $("security-notice").hidden = !total || !state.workspace || state.current !== state.workspace.main_id;
  $("security-count").textContent = total ? "有 " + total + " 个动作等待批准" : "";
}
function receiptLabel(receipt) {
  return typeof receipt === "string" ? receipt : receipt?.id || receipt?.execution_id || receipt?.message_id || "";
}
function reconcileSecurityDecision(session, outcome) {
  const {id, status, receipt, invalidation_reason, approval_expires_at} = outcome;
  const before = session.rows.find(row => row.id === id) || session.extraRows.find(row => row.id === id) || session.detail;
  const apply = row => row.id === id ? {...row, status, receipt, invalidation_reason, approval_expires_at} : row;
  session.rows = session.rows.map(apply);
  session.extraRows = session.extraRows.map(apply);
  const count = session.capability?.pending_count;
  if (typeof count === "number" && before?.id === id && before.status === "pending" && status !== "pending") {
    session.capability = {...session.capability, pending_count:Math.max(0, count - 1)};
  }
  session.decisionVersion++;
}
async function loadSecuritySources() {
  const session = security;
  if (!state.workspace || session.sourceReading) return;
  const source = $("security-source"), status = $("security-source-status"), retry = $("security-source-retry");
  if (source.value) return;
  source.disabled = true;
  retry.hidden = true;
  status.textContent = "正在读取个人事项…";
  status.hidden = false;
  const request = api("assistant");
  session.sourceReading = request;
  try {
    const {items} = await request;
    if (security !== session) return;
    const current = (items || []).filter(item => ["active", "waiting"].includes(item.status));
    source.options.length = 1;
    for (const item of current) source.add(new Option(item.title + " · 第 " + item.revision + " 版", item.id));
    status.textContent = current.length ? "" : "暂无可关联的个人事项。";
  } catch {
    if (security !== session) return;
    source.options.length = 1;
    status.textContent = "无法读取个人事项，可继续起草独立邮件。";
    retry.hidden = false;
  } finally {
    session.sourceReading = null;
    if (security === session) {
      source.disabled = false;
      status.hidden = !status.textContent;
    }
  }
}
function renderSecurityPanel() {
  renderSecurityNotice();
  if (!$("security-panel").open) return;
  const combinedRows = uniqueSecurityRows([...security.rows, ...security.extraRows])
    .sort((a,b) => Number(b.status === "pending") - Number(a.status === "pending"));
  const combinedEvents = uniqueSecurityRows([...security.events, ...security.extraEvents]);
  if ($("security-detail").open && canEditDraft(security.detail)) {
    const latest = combinedRows.find(row => row.id === security.detail.id);
    if (!latest || latest.status !== security.detail.status || latest.intent_hash !== security.detail.intent_hash) {
      security.detailStale = true;
      $("security-detail-error").textContent = invalidationLabels[latest?.invalidation_reason] || "此动作已更新，请返回审批记录查看最新状态。";
      if (!latest || latest.invalidation_reason === "source_changed") {
        const linked = $("security-preview").querySelector("[data-linked-source]");
        if (linked) linked.textContent = approvalSourceLabel({...security.detail, source_item_title:null});
      }
      renderSecurityDetailControls();
    }
  }
  if (JSON.stringify(combinedRows) !== JSON.stringify(security.shownRows)) {
    const focus = document.activeElement?.dataset.approval;
    const rows = combinedRows.map(row => {
      const article = el("article", null, "security-card");
      const status = approvalLabels[row.status] || "状态待核对";
      const version = row.task_revision ? `第 ${row.task_revision} 版` : "";
      const label=row.connector && row.connector!=="mock_mail" ? window.paTransfer.delivery(row.connector)?.label : "";
      // Expiry is a deadline, not the timestamp of a completed action.
      const deadline = row.status === "pending" && row.expires_at ? "审批截止 " + stamp(row.expires_at)
        : row.status === "approved" && row.approval_expires_at ? "批准有效至 " + stamp(row.approval_expires_at) : "";
      article.append(el("strong", row.subject), body([status, label, version, deadline].filter(Boolean).join(" · "), "hint"));
      if (invalidationLabels[row.invalidation_reason]) article.append(body(invalidationLabels[row.invalidation_reason], "hint"));
      const receipt = receiptLabel(row.receipt);
      if (receipt) {
        const summary=el("details");
        summary.append(el("summary",label?"执行编号":"模拟回执"),body(receipt));
        article.append(summary);
      }
      const open = button(row.status === "pending" ? "审阅" : "查看详情", () => void viewSecurityDetail(row.id));
      open.setAttribute("aria-label","查看审批：" + row.subject + (version ? `（${status}，${version}）` : ""));
      open.dataset.approval = row.id;
      article.append(open);
      return article;
    });
    $("security-list").replaceChildren(...(rows.length ? rows : [body("暂无审批记录。", "hint")]));
    if (focus) Array.from($("security-list").querySelectorAll("button")).find(b => b.dataset.approval === focus)?.focus();
    security.shownRows = combinedRows;
  }
  if (JSON.stringify(combinedEvents) !== JSON.stringify(security.shownEvents)) {
    const events = combinedEvents.map(event => {
      const kind = event.kind || event.event || event.action;
      const label = approvalLabels[event.status] || approvalEventLabels[kind] || "活动";
      const entry = el("div", null, "security-event");
      entry.append(body([label, stamp(event.at || event.created_at), event.device && "设备 " + event.device,
        event.execution_id && "执行 " + event.execution_id.slice(-8), invalidationLabels[event.reason]]
        .filter(Boolean).join(" · ")));
      if (event.action_id) entry.append(button("查看动作 " + event.action_id.slice(-8), () => void viewSecurityDetail(event.action_id)));
      return entry;
    });
    $("security-activity").replaceChildren(...(events.length ? events : [body("暂无活动记录。", "hint")]));
    security.shownEvents = combinedEvents;
  }
  $("security-more-approvals").hidden = !(security.nextRows ?? security.firstRows);
  $("security-more-activity").hidden = !(security.nextEvents ?? security.firstEvents);
  $("security-more-approvals").disabled = security.paging;
  $("security-more-activity").disabled = security.paging;
  $("security-toggle").hidden = typeof security.capability?.paused !== "boolean";
  $("security-toggle").textContent = security.capability?.paused ? "恢复外部动作" : "暂停外部动作";
  renderSecurityAccess();
}
function canRevoke(action) {
  const capability = security.capability;
  return action.action === "revoke_device"
    ? capability?.devices?.some(device => device.id === action.target_id && device.active)
    : capability?.connector_enabled === true;
}
function renderSecurityAccess() {
  const capability = security.capability;
  const devices = capability?.devices || [];
  const connector = capability?.connector_enabled;
  const fields = [devices, capability?.device_id, connector,capability?.outlook,capability?.report_connectors];
  $("security-access").hidden = !devices.length && typeof connector !== "boolean";
  $("security-proposal").querySelector("[type=submit]").disabled = connector === false;
  if ($("security-control").open && security.control && !canRevoke(security.control)) {
    $("security-control-confirm").disabled = true;
    $("security-control-error").textContent = "权限已更新，请查看最新状态。";
  }
  if (JSON.stringify(fields) === JSON.stringify(security.shownAccess)) return;
  const rows = devices.map(device => {
    const row = el("div", null, "security-access-row");
    row.append(el("span", "设备 " + device.id + (device.id === capability.device_id ? "（本设备）" : "")));
    row.append(device.active ? button("撤销设备：" + device.id, () => showSecurityControl("revoke_device", device.id)) : el("span", "已撤销", "hint"));
    return row;
  });
  if (typeof connector === "boolean") {
    const row = el("div", null, "security-access-row");
    row.append(el("span", capability?.report_connectors?"全部外部操作":"模拟邮件"));
    row.append(connector ? button(capability?.report_connectors?"关闭所有外发":"断开模拟邮件连接器", () => showSecurityControl("revoke_connector", "mock_mail")) : el("span", "已断开", "hint"));
    rows.push(row);
  }
  const mail=capability?.outlook;
  if (mail) {
    const row=el("div",null,"security-access-row");
    row.append(el("span","Outlook 测试邮箱"),el("small",mail.address||"仅限个人测试账号","hint"));
    if (mail.offline) row.append(el("span","暂不可用","hint"));
    else if (mail.linked) {
      row.append(el("small",mail.consumed?"本次试用已使用":mail.can_send?"批准后仅寄给自己":"真实外发已关闭","hint"));
      row.append(button("断开测试邮箱",()=>simpleDialog("断开测试邮箱？","将清除本地授权，原待发送审批将失效。","确认断开",
        ()=>writeSecurity("controls",{action:"unlink_outlook"},$("security-error")))));
    } else {
      const start=button("连接",async()=>{
        const session=security;
        start.disabled=true;
        try {
          const result=await api("security/controls","POST",{action:"link_outlook",operation_id:crypto.randomUUID()});
          if (session!==security || !row.isConnected) return;
          const link=el("a","前往 Microsoft 核对权限");
          link.href=window.paTransfer.loginLink(result.url);
          link.target="_blank"; link.rel="noreferrer noopener";
          start.replaceWith(link);
        } catch(e) { start.disabled=false; $("security-error").textContent=e.message; }
      });
      row.append(start);
    }
    rows.unshift(row);
  }
  $("security-access-list").replaceChildren(...rows);
  security.shownAccess = fields;
}
function showSecurityControl(action, target_id) {
  const command = {action, target_id};
  if (security.writing || !canRevoke(command)) return;
  const device = action === "revoke_device";
  security.control = command;
  $("security-control-title").textContent = device ? "撤销设备" : security.capability?.report_connectors?"关闭所有外发":"断开模拟邮件连接器";
  $("security-control-description").textContent = device
    ? "撤销设备 " + target_id + " 会结束它的会话，并停止使用该设备授权的待执行动作。"
    : security.capability?.report_connectors?"关闭后，所有待审和已批准但尚未执行的外发都会失效。请另行断开已连接的邮箱。"
    : "断开连接器会使待执行的模拟邮件审批失效。已完成的动作保留在活动记录中。";
  $("security-control-confirm").textContent = device ? "确认撤销设备" : "确认断开连接器";
  $("security-control-confirm").disabled = false;
  $("security-control-error").textContent = "";
  $("security-control").showModal();
}
async function loadSecurity() {
  const session = security;
  if (!state.workspace || session.capability === false) return;
  if (session.reading) return session.reading;
  const version = session.decisionVersion;
  session.reading = (async () => {
    try {
      const capability = await api("security/status");
      if (security !== session || version !== session.decisionVersion) return;
      if (capability.enabled !== true) { session.capability = false; session.rows = []; renderSecurityNotice(); return; }
      const requests = [api("security/approvals?before=0")];
      if ($("security-panel").open) requests.push(api("security/activity?before=0"));
      const [list, activity] = await Promise.all(requests);
      if (security !== session || version !== session.decisionVersion) return;
      session.capability = {...capability, pending_count:list.pending_count ?? capability.pending_count};
      session.rows = [...(list.approvals || []), ...(list.pending || []), ...(list.updates || [])];
      if (session.revision && session.revision < list.updates_since) {
        session.extraRows = [];
        session.nextRows = null;
        session.historyVersion++;
      } else if (session.extraRows.length && list.revision !== session.revision) {
        const current = new Map(session.rows.map(row => [row.id, row]));
        session.extraRows = session.extraRows.map(row => current.get(row.id) || row);
      }
      session.revision = list.revision ?? 0;
      session.firstRows = list.cursor || 0;
      if (activity) {
        session.events = activity.events || [];
        session.firstEvents = activity.cursor || 0;
      }
      renderSecurityPanel();
    } catch (e) {
      if (security !== session || version !== session.decisionVersion) return;
      if (e.status === 404 && !session.capability) { session.capability = false; return; }
      if ($("security-panel").open) $("security-error").textContent = e.message;
    } finally { session.reading = null; }
  })();
  return session.reading;
}
async function loadMoreSecurity(activity = false) {
  const session = security;
  const historyVersion = session.historyVersion;
  const before = activity ? (session.nextEvents ?? session.firstEvents) : (session.nextRows ?? session.firstRows);
  if (session.paging || !Number.isSafeInteger(before) || before <= 0) return;
  session.paging = true;
  const version = session.decisionVersion;
  renderSecurityPanel();
  try {
    const route = activity ? "activity" : "approvals";
    const page = await api(`security/${route}?before=${before}&limit=${securityPageSize}`);
    if (security !== session || (!activity && (version !== session.decisionVersion || historyVersion !== session.historyVersion))) return;
    const incoming = activity ? page.events || [] : page.approvals || [];
    const next = Number.isSafeInteger(page.cursor) && page.cursor > 0 && page.cursor < before ? page.cursor : 0;
    if (activity) {
      session.extraEvents = uniqueSecurityRows([...session.events,...session.extraEvents,...incoming]);
      session.nextEvents = next;
    } else {
      session.extraRows = uniqueSecurityRows([...session.rows,...session.extraRows,...incoming]);
      session.nextRows = next;
    }
  } catch (error) { if (security === session) $("security-error").textContent = error.message; }
  finally { session.paging = false; if (security === session) renderSecurityPanel(); }
}
function showSecurityPanel() {
  if (security.capability?.enabled !== true) return;
  setNav(false);
  $("security-error").textContent = "";
  if (!$("security-panel").open) $("security-panel").showModal();
  renderSecurityPanel();
  if ($("security-draft").open) void loadSecuritySources();
  void Promise.resolve(security.reading).then(loadSecurity);
}
async function viewSecurityDetail(id) {
  const session = security;
  $("security-error").textContent = "";
  try {
    const row = await api("security/approvals/" + pathId(id));
    if (security !== session || !$("security-panel").open || $("security-detail").open) return;
    session.detail = row;
    session.detailStale = false;
    session.editing = false;
    const fields = el("dl", null, "security-preview");
    const add = (label, value) => {
      const entry = el("dd", value || "无");
      fields.append(el("dt", label), entry);
      return entry;
    };
    add("状态", approvalLabels[row.status] || "状态待核对");
    const action=window.paTransfer.delivery(row.connector);
    const form=row.connector==="form_trial";
    $("security-detail-title").textContent="审阅"+(action?.label||"未知操作");
    $("security-approve").textContent=action?.confirm||"暂不可用";
    $("security-approve").disabled=!action;
    add("操作说明",action?.hint);
    add(form?"提交身份":"发件账号", row.sender_address||row.sender_account);
    add(form?"提交目标":"收件人", row.recipient);
    add(form?"标题":"主题", row.subject);
    add(form?"摘要":"正文", row.body);
    if (row.report_id && row.report_size && row.attachments?.length===1) {
      const attachment=row.attachments[0];
      const entry=add("附件","");
      const review=button("↓  "+attachment.name,async()=>{
        review.disabled=true;
        try { await window.paTransfer.download(workApi,{...attachment,id:row.report_id,size:row.report_size}); }
        catch(e) { $("security-detail-error").textContent=e.message; }
        finally { review.disabled=false; }
      },"work-review-file");
      const hash=el("details",null,"work-digest");
      hash.append(el("summary","文件校验值"),el("code",attachment.sha256));
      entry.replaceChildren(review,hash);
    } else if (!form) add("附件",row.attachments?.map(file=>[file.name,file.sha256].filter(Boolean).join(" · ")).join("\n"));
    if (!row.report_id) {
      add("用途", row.purpose);
      if (row.task_revision) add("草稿版本", row.task_revision);
    }
    if (row.source_item_id) add("关联个人事项", approvalSourceLabel(row)).dataset.linkedSource = "";
    if (invalidationLabels[row.invalidation_reason]) add("失效原因", invalidationLabels[row.invalidation_reason]);
    add("有效期", stamp(row.approval_expires_at || row.expires_at));
    $("security-preview").replaceChildren(fields);
    $("security-detail-error").textContent = "";
    renderSecurityDetailControls();
    $("security-detail").showModal();
  } catch (e) { if (security === session) $("security-error").textContent = e.message; }
}
function approvalSourceLabel(row) {
  return [row.source_item_title || row.source_item_id,
    row.source_item_revision && "第 " + row.source_item_revision + " 版"].filter(Boolean).join(" · ");
}
function renderSecurityDetailControls() {
  const {detail, detailStale, editing} = security;
  $("security-preview").hidden = editing;
  $("security-edit").hidden = detailStale || editing || !canEditDraft(detail) || !!(detail?.connector && detail.connector!=="mock_mail");
  $("security-decision").hidden = detailStale || editing || detail?.status !== "pending" || !detail.intent_hash;
  $("security-revision").hidden = !editing;
  if (!editing) $("security-revision").querySelector(".security-mail-fields").replaceChildren();
  $("security-revision").querySelector("[type=submit]").disabled = detailStale;
}
function editSecurityDraft() {
  if (security.writing || security.detailStale || !canEditDraft(security.detail)) return;
  const form = $("security-revision");
  form.querySelector(".security-mail-fields").append($("security-mail-fields").content.cloneNode(true));
  for (const key of mailFields) form.elements.namedItem(key).value = security.detail[key];
  security.editing = true;
  renderSecurityDetailControls();
  form.elements.namedItem("recipient").focus();
}
async function writeSecurity(endpoint, payload, errorNode, success) {
  const session = security;
  if (session.writing) return;
  const key = JSON.stringify([endpoint, payload]);
  if (!session.operations.has(key)) session.operations.set(key, crypto.randomUUID());
  session.writing = true;
  errorNode.textContent = "";
  try {
    const outcome = await api("security/" + endpoint, "POST", { ...payload, operation_id:session.operations.get(key) });
    session.operations.delete(key);
    if (security === session) {
      if (endpoint.endsWith("/decision") && outcome?.id) {
        reconcileSecurityDecision(session, outcome);
        success?.();
        renderSecurityPanel();
        void Promise.resolve(session.reading).then(() => { if (security === session) return loadSecurity(); });
        return;
      }
      if (outcome?.id) session.extraRows = session.extraRows.map(row => row.id === outcome.id ? outcome : row);
      success?.();
      await Promise.resolve(session.reading);
      await loadSecurity();
    }
  } catch (e) {
    if (security !== session) return;
    errorNode.textContent = e.message;
    if (errorNode === $("security-detail-error") && [404,409,410].includes(e.status)) {
      security.detailStale = true;
      renderSecurityDetailControls();
      await loadSecurity();
    }
  } finally { session.writing = false; }
}
function decideSecurity(decision) {
  const row = security.detail;
  if (!row || $("security-decision").hidden) return;
  void writeSecurity("approvals/" + pathId(row.id) + "/decision", { decision, intent_hash:row.intent_hash,
    ...(decision==="approve" && row.connector && row.connector!=="mock_mail" && {confirm_connector:row.connector}) },
    $("security-detail-error"), () => $("security-detail").close());
}
$("security-open").onclick = showSecurityPanel;
$("security-review").onclick = showSecurityPanel;
$("security-close").onclick = () => $("security-panel").close();
$("security-return").onclick = () => $("security-detail").close();
$("security-edit").onclick = editSecurityDraft;
$("security-edit-cancel").onclick = () => {
  security.editing = false;
  renderSecurityDetailControls();
  ($("security-edit").hidden ? $("security-return") : $("security-edit")).focus();
};
$("security-approve").onclick = () => decideSecurity("approve");
$("security-reject").onclick = () => decideSecurity("reject");
$("security-toggle").onclick = () => void writeSecurity("controls", {action:security.capability?.paused ? "resume" : "pause"}, $("security-error"));
$("security-more-approvals").onclick = () => void loadMoreSecurity();
$("security-more-activity").onclick = () => void loadMoreSecurity(true);
$("security-control-cancel").onclick = () => $("security-control").close();
$("security-control-confirm").onclick = () => {
  if (security.control && canRevoke(security.control)) {
    void writeSecurity("controls", security.control, $("security-control-error"), () => $("security-control").close());
  }
};
$("security-panel").addEventListener("close", watchVisibleReplies);
$("security-detail").addEventListener("close", () => {
  if (!$("security-detail").open) {
    security.detail = null;
    security.editing = false;
    $("security-preview").replaceChildren();
    $("security-revision").reset();
    $("security-detail-error").textContent = "";
    renderSecurityDetailControls();
  }
});
$("security-control").addEventListener("close", () => { security.control = null; });
$("security-draft").addEventListener("toggle", () => { if ($("security-draft").open) void loadSecuritySources(); });
$("security-source-retry").onclick = () => void loadSecuritySources();
$("security-proposal").onsubmit = event => {
  event.preventDefault();
  const source = $("security-source").value;
  void writeSecurity("proposals", {...mailValues(event.currentTarget), attachments:[], ...(source && {source_item_id:source})},
    $("security-error"), () => $("security-proposal").reset());
};
$("security-revision").onsubmit = event => {
  event.preventDefault();
  const {detail, detailStale, editing} = security;
  if (detailStale || !editing || !canEditDraft(detail)) return;
  void writeSecurity("proposals", {...mailValues(event.currentTarget), attachments:detail.attachments || [], replace_id:detail.id},
    $("security-detail-error"), () => $("security-detail").close());
};
setInterval(() => { if (!document.hidden) void loadSecurity(); }, 4500);

boot().catch(e => {
  if (e.status === 401) return;
  $("startup").hidden = false;
  $("startup").replaceChildren(body(e.message),button("重新打开",() => location.reload()));
});
