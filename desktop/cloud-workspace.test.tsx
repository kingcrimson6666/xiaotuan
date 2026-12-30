// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { I18nProvider } from '@/i18n'
import { CloudModelPicker } from './cloud-model-picker'
import { ChatSidebar } from '@/app/chat/sidebar'
import { SidebarProvider } from '@/components/ui/sidebar'
import { chatMessageText } from '@/lib/chat-messages'
import { queryClient } from '@/lib/query-client'
import { $connection, $gatewayState, $sessions } from '@/store/session'
import { $activeProfile } from '@/store/profile'
import * as sessionControl from '@/store/session-control'
import { $sessionsChangeTick } from '@/store/live-sync'
import { $privateMainSessionId } from '@/store/personal-agent-main'
import { makeSessionInfo } from '@/test/session-info'
import { InertResizeObserver, stubResizeObserver } from '@/test/jsdom'
import { CloudWorkspace, mainChatMessages, parseRecap, readMainTimeline, registerCloudWorkspace } from './cloud-workspace'
import { $directory, cancelPendingOpen, openCloudConversation, publishDirectory, resetCloudDirectory } from './cloud-inbox'

const openSession = vi.hoisted(() => vi.fn())
vi.mock('@/app/open-session', async importOriginal => ({ ...await importOriginal<typeof import('@/app/open-session')>(), openSession }))
vi.mock('@/app/chat/sidebar/use-server-session-search', () => ({ useServerSessionSearch: (query: string) => ({
  searchPending: false, serverMatches: query ? [
    { session_id: 'gateway-history', lineage_root: 'private-gateway-main', title: '执行主会话的历史', snippet: '摘要' },
    { session_id: 'public-child', title: '主会话', snippet: '摘要' }
  ] : []
}) }))

const user = { id: 'user1', role: 'user' as const, text: '写简报', created_at: '2026-12-01T08:00:00Z',
  conversation_id: 'main', request_id: 'r1', kind: 'message' }
const task = { ...user, id: 'dispatch1', role: 'dispatch' as const, dispatch: {
  id: 'd1', text: '写简报', action: 'route', target_id: 'p-work', pending_target_id: null,
  status: 'completed', version: 1, result_id: 'res-1', result: '全文'.repeat(100),
  candidates: [], sources: [], error: null
} }
const workspace = { main_id: 'main', cursor: 2, conversations: [
  { id: 'main', title: '主会话', archived: false }, { id: 'p-work', title: '周报', archived: false }
] }
const request = vi.fn()

beforeEach(() => {
  stubResizeObserver()
  vi.stubGlobal('IntersectionObserver', InertResizeObserver)
  sessionStorage.clear()
  localStorage.clear()
  request.mockReset()
  openSession.mockClear()
  Object.defineProperty(window, 'personalAgentCloud', { value: { request }, configurable: true })
})
afterEach(() => { cleanup(); $connection.set(null); vi.unstubAllGlobals(); $privateMainSessionId.set(null); $sessions.set([]) })

it('keeps late route receipts with their request, previews child replies, and keeps summaries complete', () => {
  const second = { ...user, id: 'user2', request_id: 'r2' }
  const summary = { ...task, id: 'summary', request_id: 'r2', dispatch: { ...task.dispatch, target_id: 'main', action: 'summary' } }
  const messages = mainChatMessages([user, second, task, summary], 'main')
  expect(messages.map(m => m.id)).toEqual(['user1', 'dispatch1', 'user2', 'summary'])
  const appended = mainChatMessages([user, second, task, summary, { ...user, id: 'user3', request_id: 'r3' }], 'main', messages)
  expect(appended[0]).toBe(messages[0])
  expect(appended[1]).toBe(messages[1])
  expect(mainChatMessages([{ ...user, text: '更新简报' }], 'main', messages)[0]).not.toBe(messages[0])
  expect(chatMessageText(messages[1]!)).toBe('全文'.repeat(44) + '…')
  expect(chatMessageText(messages[3]!)).toBe('全文'.repeat(100))
  const previewOnly = {...task,dispatch:{...task.dispatch,action:'summary',result:null,result_preview:'预算已提交。'}}
  expect(chatMessageText(mainChatMessages([user,previewOnly],'main')[1]!)).toBe('预算已提交。')

})

it('does not announce old quota failures on every load, but keeps them attached to their original request', async () => {
  const rows = [user, {...task, dispatch:{...task.dispatch, result:null, result_id:null,
    status:'failed', error:'旧的额度错误', error_code:'insufficient_quota'}},
    {...user, id:'user2', request_id:'r2', text:'另一项任务'},
    {...task, id:'dispatch2', request_id:'r2', dispatch:{...task.dispatch, id:'d2',
      result:null, result_id:null, status:'failed', error:'本次已中断', error_code:'turn_interrupted'}}]
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return {status:200, body:workspace}
    if (url.includes('/timeline?')) return {status:200, body:{items:rows,cursor:4,has_more:false}}
    if (url.endsWith('/native/bindings')) return {status:200, body:{bindings:{}}}
    throw Error('Unexpected route')
  })
  render(mainUi)
  const old = (await screen.findByText('旧的额度错误')).closest('details')
  expect(old?.open).toBe(false)
  expect(old?.closest('article')?.dataset.requestId).toBe('r1')
  const live = screen.getByText('本次已中断')
  expect(live.getAttribute('role')).toBe('alert')
  expect(live.closest('article')?.dataset.requestId).toBe('r2')
  fireEvent.click(within(live.closest('article')!).getByRole('button',{name:'重试'}))
  expect(screen.getByText(/重试可能重复执行/)).toBeTruthy()
  expect(request.mock.calls.some(([url])=>url.endsWith('/retry'))).toBe(false)
})

it('shows a compact historical recap and resolves an expanded citation in place', async () => {
  const sources = Array.from({ length: 31 }, (_, i) => 's' + (i + 1))
  const result = ['会话回顾 · 本周', '', '助理产出', ...sources.map((_, i) =>
    '- 12-08 11:00 · 助理：事项 ' + (i + 1) + '\n第二行 [来源 ' + (i + 1) + ']'),
    '', '未覆盖或未能核实的记录：旧会话。'].join('\n')
  const dispatch = { ...task.dispatch, target_id: 'main', action: 'summary', sources, result,
    topics: [{title:'苗圃盘点', outcome:'完成幼苗编号登记，整理出一份盘点清单。', refs:[31, 1]}] }
  expect(parseRecap(result, sources.slice(1))).toBeNull()
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return { status: 200, body: workspace }
    if (url.includes('/timeline?')) return { status: 200, body: { items: [user, { ...task, dispatch }], cursor: 2, has_more: false } }
    if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: {} } }
    if (url.endsWith('/sources/s31')) return { status: 200, body: { ...user, conversation_id: 'p-work', text: '引用完整内容' } }
    throw new Error('Unexpected request ' + url)
  })
  render(<MemoryRouter><I18nProvider initialLocale="en" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>)
  const recap = within(await screen.findByRole('region', { name: '会话回顾' }))
  expect(recap.getByRole('heading', { name: '苗圃盘点' })).toBeTruthy()
  expect(recap.getByText('完成幼苗编号登记，整理出一份盘点清单。')).toBeTruthy()
  expect(recap.queryByText(/事项 31/)).toBeNull()
  expect(recap.getByText(/未覆盖或未能核实/)).toBeTruthy()
  expect(request.mock.calls.some(([url]) => url.includes('/sources/'))).toBe(false)
  fireEvent.click(recap.getByText('2 条依据'))
  fireEvent.click(recap.getAllByRole('button', { name: /查看原文/ })[0]!)
  expect(await recap.findByText('引用完整内容')).toBeTruthy()
  expect(recap.getByRole('button', { name: '周报' })).toBeTruthy()
  fireEvent.click(recap.getByRole('button', { name: '收起原文' }))
  fireEvent.click(recap.getByText('2 条依据'))
  fireEvent.click(recap.getByRole('button', { name: '查看全部 31 条记录' }))
  expect(within(recap.getByRole('region', { name:'全部回顾记录' })).getAllByRole('button', { name: /查看原文/ })).toHaveLength(31)
  fireEvent.click(recap.getByRole('button', { name: '收起记录' }))
  expect(recap.queryByText(/事项 31/)).toBeNull()
})

it('reads beyond the first history page and rejects a repeated cursor', async () => {
  const page = (items: unknown[], cursor: number, has_more: boolean) => ({ status: 200, body: { items, cursor, has_more } })
  request.mockResolvedValueOnce(page([user], 19, true)).mockResolvedValueOnce(page([task], 36, false))
  expect(await readMainTimeline('m/1')).toEqual([user, task])
  expect(request).toHaveBeenNthCalledWith(2, 'pa-cloud://api/v1/conversations/m%2F1/timeline?after=19&limit=500', { method: 'GET' })
  request.mockResolvedValueOnce(page([], 0, true))
  await expect(readMainTimeline('main')).rejects.toThrow('历史分页中断')
})

it('keeps one fixed entry, hides the private execution lineage from pins and search, and keeps identically named children', async () => {
  let finish!: (value: unknown) => void
  request.mockImplementation(async (url: string) => url.endsWith('/workspace/open') ? { status: 200, body: workspace } :
    url.endsWith('/security/status') ? { status: 404, body: {} } : new Promise(resolve => { finish = resolve }))
  $sessions.set([
    makeSessionInfo({ id: 'native-tip', _lineage_root_id: 'private-gateway-main', pinned: true, title: '内部执行记录' }),
    makeSessionInfo({ id: 'public-child', title: '主会话' })
  ])
  const dispose = registerCloudWorkspace()
  const originalTick = $sessionsChangeTick.get()
  try {
    const noop = vi.fn()
    render(<MemoryRouter initialEntries={['/public-child']}><SidebarProvider><ChatSidebar currentView="chat"
      onArchiveSession={noop} onBranchSession={noop} onDeleteSession={noop} onLoadMoreSessions={noop}
      onManageCronJob={noop} onNavigate={noop} onNewSessionInWorkspace={noop} onNewSessionSplit={noop}
      onResumeSession={noop} onRetrySessions={noop} onTriggerCronJob={noop} /></SidebarProvider></MemoryRouter>)
    expect(document.querySelectorAll('[data-personal-agent-main-row]')).toHaveLength(1)
    const assistantNav = within(screen.getByRole('navigation', { name: '个人助理' }))
    expect(assistantNav.getAllByRole('button').map(button => button.textContent)).toEqual([
      '主会话', '事项与目标', '简报与回顾', '我的记忆', '提醒设置'
    ])
    expect(screen.queryByText('内部执行记录')).toBeNull()
    await waitFor(() => expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/native/bindings', { method: 'GET' }))
    await act(async () => finish({ status: 200, body: { bindings: { main: 'private-gateway-main' } } }))
    expect($sessionsChangeTick.get()).toBeGreaterThan(originalTick)
    await waitFor(() => expect(screen.getAllByText('主会话')).toHaveLength(2))
    expect(screen.queryByText('内部执行记录')).toBeNull()
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '主会话' } })
    expect(screen.queryByText('执行主会话的历史')).toBeNull()
    expect(screen.getAllByText('主会话')).toHaveLength(2)
    fireEvent.click(assistantNav.getByRole('button', { name: '我的记忆' }))
    expect(assistantNav.getByRole('button', { name: '我的记忆' }).getAttribute('aria-current')).toBe('page')
  } finally { cleanup(); dispose() }
})

it('keeps cloud tools discoverable and preserves the main draft while changing the destination', async () => {
  Object.defineProperty(window, 'personalAgentCloud', { value: { request, restrictedRelay: true }, configurable: true })
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return { status: 200, body: { ...workspace, work_tools: true, work_capabilities: { library: true } } }
    if (url.includes('/timeline?')) return { status: 200, body: { items: [], cursor: 0, has_more: false } }
    if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: { 'p-work': 'gateway-1' } } }
    return { status: 404, body: {} }
  })
  render(<MemoryRouter><I18nProvider initialLocale="zh" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>)
  const composer = await screen.findByRole('region', { name: '主会话消息输入' })
  const draft = composer.querySelector('[contenteditable="true"]') as HTMLElement
  expect(document.querySelector('.pa-empty img')?.getAttribute('src')).toBe('./xiaotuan.png')
  expect(composer.querySelector('[data-xt-submit]')?.hasAttribute('disabled')).toBe(true)
  expect(within(composer).getByRole('button', {name: '添加任务文件'})).toBeTruthy()
  expect(within(composer).getByRole('button', {name: '工作区'})).toBeTruthy()
  expect(within(composer).queryByRole('group', {name: '云端默认模型'})).toBeNull()
  draft.textContent = '保留这段草稿'
  fireEvent.input(draft)
  const route = within(composer).getByRole('combobox', {name: '消息去向'}) as HTMLSelectElement
  fireEvent.change(route, {target:{value:'p-work'}})
  expect(route.value).toBe('p-work')
  expect(draft.textContent).toBe('保留这段草稿')
  fireEvent.click(within(composer).getByRole('button', {name:'切回自动分派'}))
  expect(route.value).toBe('')
  expect(composer.querySelector('[contenteditable="true"]')).toBe(draft)
  expect(request.mock.calls.some(([url]) => url.includes('/messages'))).toBe(false)
})

function managedComposer(initial = 'baseline') {
  Object.defineProperty(window, 'personalAgentCloud', { value: { request, restrictedRelay: true, nativeManagement: true }, configurable: true })
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return {status:200, body:workspace}
    if (url.includes('/timeline?')) return {status:200, body:{items:[],cursor:0,has_more:false}}
    if (url.endsWith('/native/bindings')) return {status:200, body:{bindings:{}}}
    return {status:404, body:{}}
  })
  const catalog = {
    provider:'xiaotuan-default', model:initial, providers:[
      {slug:'xiaotuan-default', name:'小团默认', authenticated:true, models:[initial]},
      {slug:'example', name:'示例服务', authenticated:true, models:[initial,'saved-model']},
      {slug:'missing', name:'未配置', authenticated:false, models:['unavailable']}
    ]
  }
  const save = vi.fn(async (body: {provider:string; model:string}) => {
    catalog.provider = body.provider
    catalog.model = body.model
    return {ok:true, ...body}
  })
  const read = vi.fn(async () => ({...catalog}))
  const api = vi.fn(async ({path,method,body}) => {
    if (path.startsWith('/api/model/options') && (!method || method === 'GET')) return read()
    if (path === '/api/model/set' && method === 'POST') return save(body)
    throw Error('Unexpected management request')
  })
  vi.stubGlobal('hermesDesktop',{...window.hermesDesktop,api})
  queryClient.removeQueries({queryKey:['model-options']})
  const mount = () => render(<MemoryRouter><I18nProvider initialLocale="zh" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>)
  const open = async () => {
    const group = await screen.findByRole('group',{name:'云端默认模型'})
    fireEvent.keyDown(within(group).getByRole('button'),{key:'Enter'})
    await screen.findByRole('menu')
  }
  return {catalog,save,read,api,mount,open}
}

it.each([true, false])('shares cloud assignment across main, child, changes and lost reads (managed recents %s)', async (recents) => {
  const {catalog, read, save} = managedComposer('gpt-test')
  resetCloudDirectory()
  publishDirectory({...workspace, recent_ids:recents ? ['p-work'] : undefined,
    conversations: workspace.conversations.map(c => ({...c, summary:''}))}, {})
  expect($directory.get()?.workspace.main_id).toBe(recents ? 'main' : undefined)
  render(<MemoryRouter><I18nProvider initialLocale="zh" configClient={null}>
    <CloudModelPicker mainId="main" /><CloudModelPicker />
  </I18nProvider></MemoryRouter>)
  const groups = screen.getAllByRole('group', {name:'云端默认模型'})
  expect(groups.map(g => g.dataset.xtModelSurface)).toEqual(['main', 'child'])
  const displayed = async (label: string) => waitFor(() => {
    for (const group of groups) expect(group.textContent?.toLowerCase()).toContain(label)
  })
  await displayed('gpt-test')
  expect(queryClient.getQueriesData({queryKey:['model-options','cloud-default']})).toHaveLength(1)
  catalog.model = 'saved-model'
  catalog.provider = 'example'
  await act(async () => { await queryClient.invalidateQueries({queryKey:['model-options']}) })
  await displayed('saved model')
  read.mockRejectedValueOnce(new Error('offline'))
  await act(async () => { await queryClient.invalidateQueries({queryKey:['model-options']}) })
  await displayed('模型未同步')
  await act(async () => { await queryClient.invalidateQueries({queryKey:['model-options']}) })
  await displayed('saved model')
  expect(save).not.toHaveBeenCalled()
  cleanup()
  resetCloudDirectory()
})

it('switches the cloud default from the main composer without changing the draft or destination, and follows Settings', async () => {
  const {catalog,save,mount,open} = managedComposer()
  mount()
  const composer = await screen.findByRole('region',{name:'主会话消息输入'})
  const draft = composer.querySelector('[contenteditable="true"]') as HTMLElement
  const target = within(composer).getByRole('combobox',{name:'消息去向'}) as HTMLSelectElement
  draft.textContent = '保留我的草稿'
  fireEvent.input(draft)
  fireEvent.change(target,{target:{value:'p-work'}})
  const group = await screen.findByRole('group',{name:'云端默认模型'})
  await waitFor(()=>expect(group.textContent?.toLowerCase()).toContain('baseline'))
  await open()
  expect(screen.queryByText('unavailable')).toBeNull()
  const rows = await screen.findAllByRole('menuitemradio',{name:'baseline'})
  expect(rows.map(r=>r.getAttribute('aria-checked'))).toEqual(['true','false'])
  fireEvent.click(screen.getByRole('menuitemradio',{name:'saved-model'}))
  await waitFor(()=>expect(save).toHaveBeenCalledWith({provider:'example',model:'saved-model',scope:'main'}))
  await waitFor(()=>expect(group.textContent?.toLowerCase()).toContain('saved model'))
  expect(save).toHaveBeenCalledTimes(1)
  expect(composer.querySelector('[contenteditable="true"]')).toBe(draft)
  expect(draft.textContent).toBe('保留我的草稿')
  expect(target.value).toBe('p-work')
  expect(request.mock.calls.some(([url])=>url.endsWith('/requests'))).toBe(false)
  catalog.provider = 'xiaotuan-default'
  catalog.model = 'baseline'
  await act(async()=>{await queryClient.invalidateQueries({queryKey:['model-options']})})
  await waitFor(()=>expect(group.textContent?.toLowerCase()).toContain('baseline'))
  expect(save).toHaveBeenCalledTimes(1)
})

it('reconciles a lost cloud default reply without a second write, even after leaving the main chat', async () => {
  const {catalog,save,mount,open} = managedComposer()
  let finish!: () => void
  save.mockImplementationOnce(async choice => {
    await new Promise<void>(resolve => { finish = resolve })
    Object.assign(catalog, choice)
    throw Error('reply lost')
  })
  const first = mount()
  await open()
  fireEvent.click(await screen.findByRole('menuitemradio',{name:'saved-model'}))
  const group = await screen.findByRole('group',{name:'云端默认模型'})
  await waitFor(()=>expect(within(group).getByRole('button').hasAttribute('disabled')).toBe(true))
  expect(group.textContent?.toLowerCase()).toContain('baseline')
  first.unmount()
  mount()
  const next = await screen.findByRole('group',{name:'云端默认模型'})
  expect(within(next).getByRole('button').hasAttribute('disabled')).toBe(true)
  await act(async()=>finish())
  await waitFor(()=>expect(next.textContent?.toLowerCase()).toContain('saved model'))
  await waitFor(()=>expect(within(next).getByRole('button').hasAttribute('disabled')).toBe(false))
  expect(save).toHaveBeenCalledTimes(1)
})

it('keeps the old model on cancellation and retries a catalog read without resubmitting a switch', async () => {
  const {save,read,mount,open} = managedComposer()
  read.mockRejectedValueOnce(Error('unavailable'))
  save.mockRejectedValueOnce(Error('已取消'))
  mount()
  const group = await screen.findByRole('group',{name:'云端默认模型'})
  await waitFor(()=>expect(group.textContent).toContain('模型未同步'))
  await open()
  fireEvent.click(await screen.findByRole('menuitemradio',{name:'saved-model'}))
  await waitFor(()=>expect(save).toHaveBeenCalledTimes(1))
  await waitFor(()=>expect(group.textContent?.toLowerCase()).toContain('baseline'))
  await open()
  expect((await screen.findByRole('menuitemradio',{name:'saved-model'})).getAttribute('aria-checked')).toBe('false')
  fireEvent.click(screen.getAllByRole('menuitemradio',{name:'baseline'})[0]!)
  expect(save).toHaveBeenCalledTimes(1)
})

it('shows the routed result in the native thread and opens its freshly-resolved stored session', async () => {
  let currentId = 'gateway-old'
  const controlReads = vi.spyOn(sessionControl, 'refreshSessionControl')
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return { status: 200, body: workspace }
    if (url.includes('/timeline?')) return { status: 200, body: { items: [user, task], cursor: 2, has_more: false } }
    if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: { 'p-work': currentId } } }
    throw new Error('Unexpected request ' + url)
  })
  render(<MemoryRouter><I18nProvider initialLocale="en" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>)
  const preview = await screen.findByRole('button', { name: '周报' })
  expect(preview.getAttribute('data-native-session-id')).toBe('gateway-old')
  expect(preview.closest('article')?.querySelectorAll('[data-native-session-id]')).toHaveLength(1)
  expect(screen.queryByText('已完成')).toBeNull()
  expect(screen.queryByText('···')).toBeNull()
  expect(screen.getByRole('button',{name:'追问此答复'})).toBeTruthy()
  expect(within(screen.getByRole('region', {name: '主会话消息输入'})).getByRole('combobox', {name:'消息去向'})).toBeTruthy()
  expect(screen.getByRole('region', { name: '主会话消息输入' }).querySelector('[contenteditable="true"]')).toBeTruthy()
  expect(document.querySelector('[data-slot="aui_thread-viewport"]')).toBeTruthy()
  expect(controlReads.mock.calls.map(([id]) => id)).not.toContain('main')
  controlReads.mockRestore()
  expect(document.querySelector('webview,iframe')).toBeNull()
  currentId = 'gateway-tip'
  fireEvent.click(preview)
  await waitFor(() => expect(openSession).toHaveBeenCalledWith('gateway-tip', expect.any(Function), 'main'))
})

it('restores the previous timeline before the return request and skips unchanged history', async () => {
  let resumed = false
  let confirm!: () => void
  let reads = 0
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) {
      if (resumed) await new Promise<void>(resolve => { confirm = resolve })
      return {status:200, body:workspace}
    }
    if (url.includes('/timeline?')) { reads++; return {status:200, body:{items:[user,task],cursor:2,has_more:false}} }
    return {status:200,body:{bindings:{}}}
  })
  const ui = <MemoryRouter><I18nProvider initialLocale="en" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>
  const first = render(ui)
  await screen.findByRole('button',{name:'周报'})
  first.unmount()
  resumed = true
  render(ui)
  expect(screen.getByRole('button',{name:'周报'})).toBeTruthy()
  expect(screen.queryByText('正在读取主会话…')).toBeNull()
  await act(async () => confirm())
  expect(reads).toBe(1)
})

function mockDelayedReceipts() {
  const posts: Record<string, string>[] = []
  const committed: typeof user[] = []
  const receipts: ((ok: boolean) => void)[] = []
  request.mockImplementation(async (url: string, options: { body?: Record<string, string> }) => {
    if (url.endsWith('/requests')) {
      const body = options.body!
      posts.push(body)
      const ok = await new Promise<boolean>(resolve => { receipts.push(resolve) })
      if (!ok) return { status: 503, body: { error: 'network' } }
      committed.push({ ...user, id: 'stored-' + body.client_request_id, request_id: body.client_request_id!, text: body.text! })
      return { status: 202, body: {} }
    }
    if (url.endsWith('/workspace/open')) return { status: 200, body: { ...workspace, cursor: committed.length } }
    if (url.includes('/timeline?')) return { status: 200, body: { items: committed.slice(), cursor: committed.length, has_more: false } }
    return { status: 200, body: { bindings: {} } }
  })
  return { posts, committed, finish: (ok: boolean, index = receipts.length - 1) => act(async () => receipts[index]!(ok)) }
}

const mainUi = <MemoryRouter><I18nProvider initialLocale="en" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>

it('defers a main preview clicked offline and resolves a fresh child only once', async () => {
  let native = 'old-session'
  const before = $gatewayState.get()
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return { status: 200, body: workspace }
    if (url.includes('/timeline?')) return { status: 200, body: { items: [user, task], cursor: 2, has_more: false } }
    if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: { 'p-work': native } } }
    throw new Error('Unexpected route')
  })
  try {
    document.documentElement.dataset.paEvents = 'offline'
    $gatewayState.set('closed')
    render(mainUi)
    const preview = await screen.findByRole('button', { name:'周报' })
    const beforeClick = request.mock.calls.length
    fireEvent.click(preview)
    fireEvent.click(preview)
    expect(request.mock.calls.length).toBe(beforeClick)
    expect(openSession).not.toHaveBeenCalled()
    native = 'fresh-session'
    await act(async () => { $gatewayState.set('open') })
    await waitFor(() => expect(openSession).toHaveBeenCalledWith('fresh-session', expect.any(Function), 'main'))
    expect(openSession).toHaveBeenCalledTimes(1)
  } finally {
    cleanup()
    resetCloudDirectory()
    $gatewayState.set(before)
    delete document.documentElement.dataset.paEvents
  }
})

it('does not let a delayed binding steal navigation or reopen after cancellation', async () => {
  let release!: () => void
  const navigate = vi.fn()
  request.mockImplementationOnce(async () => {
    await new Promise<void>(r => { release = r })
    return { status: 200, body: { bindings: { first:'late-id' } } }
  }).mockResolvedValue({ status: 200, body: { bindings: { second:'chosen-id' } } })
  const stale = openCloudConversation(navigate, 'first')
  await openCloudConversation(navigate, 'second')
  release()
  await stale
  expect(openSession).toHaveBeenCalledTimes(1)
  expect(openSession).toHaveBeenCalledWith('chosen-id',navigate,'main')
  const another = openCloudConversation(navigate,'second')
  cancelPendingOpen()
  await another
  expect(openSession).toHaveBeenCalledTimes(1)
})

it('accepts a restored lower directory cursor and discards the old in-flight reply', async () => {
  let release: (() => void) | undefined
  let hold = false
  let cursor = 70
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/security/status')) return { status:404,body:{} }
    if (url.endsWith('/workspace/open')) {
      const sent = cursor
      if (hold) { hold = false; await new Promise<void>(r => { release = r }) }
      return {status:200,body:{...workspace,cursor:sent,recent_ids:['p-work']}}
    }
    return {status:200,body:{bindings:{'p-work':'work'}}}
  })
  const dispose = registerCloudWorkspace()
  try {
    await waitFor(() => expect($directory.get()?.workspace.cursor).toBe(70))
    hold = true
    window.dispatchEvent(new CustomEvent('pa-platform-change'))
    await waitFor(() => expect(release).toBeDefined())
    cursor = 4
    window.dispatchEvent(new CustomEvent('pa-platform-change',{detail:{reset:true}}))
    expect($directory.get()).toBeNull()
    release!()
    await waitFor(() => expect($directory.get()?.workspace.cursor).toBe(4))
  } finally { dispose() }
})

it('reconciles an ambiguous acknowledgement using the original ID without a second submission', async () => {
  const sent: Record<string, string>[] = []
  let reconciled = false
  request.mockImplementation(async (url: string, options: { body?: Record<string, string> }) => {
    if (url.endsWith('/requests')) {
      sent.push(options.body!)
      return { status: 504, body: { error: 'result_unknown' } }
    }
    if (url.endsWith('/requests/' + sent[0]?.client_request_id)) {
      reconciled = true
      return { status: 200, body: { ...sent[0], id: sent[0]!.client_request_id } }
    }
    if (url.endsWith('/workspace/open')) return { status: 200, body: { ...workspace, cursor: reconciled ? 5 : 0 } }
    if (url.includes('/timeline?')) return { status: 200, body: { items: reconciled ?
      [{ ...user, text: '掉线后核对', request_id: sent[0]!.client_request_id }] : [], cursor: 1, has_more: false } }
    return { status: 200, body: { bindings: {} } }
  })
  render(mainUi)
  await typeMessage(await mainEditor(), '掉线后核对')
  await waitFor(() => expect(reconciled).toBe(true))
  await waitFor(() => expect(screen.getAllByText('掉线后核对')).toHaveLength(1))
  expect(screen.queryByText('重新发送')).toBeNull()
  expect(sent).toHaveLength(1)
})

it('coalesces push bursts without cancelling the read and rebuilds on cursor reset', async () => {
  let release!: () => void
  let count = 0
  let reads = 0
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) {
      if (++count === 2) await new Promise<void>(r => { release = r })
      return { status: 200, body: workspace }
    }
    if (url.includes('/timeline?')) {
      ++reads
      return { status: 200, body: { items: [user], cursor: 1, has_more: false } }
    }
    return { status: 200, body: { bindings: {} } }
  })
  render(mainUi)
  await mainEditor()
  await act(async () => {
    for (let i = 0; i < 50; i++) window.dispatchEvent(new CustomEvent('pa-platform-change', { detail: { reset:i === 10 } }))
  })
  expect(count).toBe(2)
  await act(async () => release())
  await waitFor(() => expect(reads).toBe(2))
  expect(count).toBe(3)
})

async function mainEditor() {
  const composer = await screen.findByRole('region', { name: '主会话消息输入' })
  return composer.querySelector<HTMLElement>('[contenteditable="true"]')!
}

async function typeMessage(editor: HTMLElement, text: string, submit = true) {
  await act(async () => {
    editor.textContent = text
    fireEvent.input(editor)
    if (submit) fireEvent.keyDown(editor, { key: 'Enter' })
  })
}

it('clears three consecutive submits before any receipt and posts each intent in order', async () => {
  const { posts, finish } = mockDelayedReceipts()
  render(mainUi)
  const editor = await mainEditor()
  for (const text of ['第一条', '重复', '重复']) {
    await typeMessage(editor, text)
    expect(editor.textContent).toBe('')
  }
  expect(document.querySelectorAll('[data-main-user-request]')).toHaveLength(3)
  expect(posts.map(p => p.text)).toEqual(['第一条'])
  await finish(true)
  expect(posts.map(p => p.text)).toEqual(['第一条', '重复'])
  await finish(true)
  expect(posts.map(p => p.text)).toEqual(['第一条', '重复', '重复'])
  expect(new Set(posts.map(p => p.client_request_id)).size).toBe(3)
  await finish(true)
  await waitFor(() => expect(screen.getAllByText('正在判断会话…')).toHaveLength(3))
  expect(document.querySelectorAll('[data-main-user-request]')).toHaveLength(3)
  expect(document.querySelectorAll('[data-main-user-request] .checkpoint-container')).toHaveLength(0)
})

it('retries only the failed entry with its original target and id after reopening', async () => {
  const { posts, finish } = mockDelayedReceipts()
  const page = render(mainUi)
  const editor = await mainEditor()
  fireEvent.change(screen.getByRole('combobox', { name: '消息去向' }), { target: { value: 'p-work' } })
  await typeMessage(editor, '周报重新发送')
  fireEvent.change(screen.getByRole('combobox', { name: '消息去向' }), { target: { value: '' } })
  await typeMessage(editor, '独立消息')
  await typeMessage(editor, '仍在编辑', false)
  await finish(false)
  expect(await screen.findByRole('button', { name: '重新发送' })).toBeTruthy()
  expect(editor.textContent).toBe('仍在编辑')
  expect(posts.map(p => p.text)).toEqual(['周报重新发送', '独立消息'])
  await finish(true)
  page.unmount()
  // A new renderer gets a new bridge and an empty sessionStorage.
  sessionStorage.clear()
  Object.defineProperty(window, 'personalAgentCloud', { value: { request }, configurable: true })
  render(mainUi)
  const retry = await screen.findByRole('button', { name: '重新发送' })
  const reopened = await mainEditor()
  await typeMessage(reopened, '新草稿', false)
  await act(async () => { fireEvent.click(retry) })
  expect(posts).toHaveLength(3)
  expect(posts[2]).toEqual(posts[0])
  expect(posts[2]?.target_id).toBe('p-work')
  await finish(true)
  expect(reopened.textContent).toBe('新草稿')
  await waitFor(() => expect(screen.getAllByText('正在判断会话…')).toHaveLength(2))
  expect(document.querySelectorAll('[data-main-user-request]')).toHaveLength(2)
  expect(document.querySelectorAll('[data-main-user-request] .checkpoint-container')).toHaveLength(0)
})

function setNativeForward(port: number, host = 'cloud.example') {
  $connection.set({ authMode: 'native', mode: 'remote', source: 'env', remoteHost: host, nativeOverlayWidth: 0,
    isFullscreen: false, token: '', logs: [], windowButtonPosition: null,
    baseUrl: 'http://127.0.0.1:' + port, wsUrl: 'ws://127.0.0.1:' + port })
}

it('recovers across a new window and SSH port, without delivering another host’s queue', async () => {
  setNativeForward(51001)
  const { posts, committed, finish } = mockDelayedReceipts()
  const page = render(mainUi)
  const editor = await mainEditor()
  await typeMessage(editor, '回执遗失')
  fireEvent.change(screen.getByRole('combobox', { name: '消息去向' }), { target: { value: 'p-work' } })
  await typeMessage(editor, '尚待发送')
  const ids = Array.from(document.querySelectorAll('[data-main-user-request]'), el => el.getAttribute('data-main-user-request'))
  expect(posts).toHaveLength(1)
  // The first POST reached the server but its receipt never reached this renderer.
  committed.push({ ...user, request_id: ids[0]!, text: '回执遗失' })
  page.unmount()
  sessionStorage.clear()
  Object.defineProperty(window, 'personalAgentCloud', { value: { request }, configurable: true })
  setNativeForward(51002, 'different.example')
  const other = render(mainUi)
  await mainEditor()
  expect(posts).toHaveLength(1)
  expect(screen.queryByText('尚待发送')).toBeNull()
  other.unmount()
  setNativeForward(51003)
  render(mainUi)
  await waitFor(() => expect(posts).toHaveLength(2))
  expect(posts.map(p => p.client_request_id)).toEqual(ids)
  expect(posts[1]).toMatchObject({ text: '尚待发送', target_id: 'p-work' })
  await finish(true)
  await waitFor(() => expect(screen.getAllByText('正在判断会话…')).toHaveLength(2))
  expect(document.querySelectorAll('[data-main-user-request]')).toHaveLength(2)
})

it('adopts pending sends from the earlier per-window outbox with the same IDs', async () => {
  const legacyScope = JSON.stringify([null, null, $activeProfile.get()])
  const key = 'personal-agent.outbox.v1.' + JSON.stringify([legacyScope, 'main'])
  sessionStorage.setItem(key, JSON.stringify([{ payload: { entry_id: 'main', client_request_id: 'old-id',
    text: '升级前的消息', timezone: 'UTC', target_id: 'p-work' }, status: 'sending', createdAt: new Date().toISOString() }]))
  const { posts, finish } = mockDelayedReceipts()
  render(mainUi)
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0]).toMatchObject({ client_request_id: 'old-id', text: '升级前的消息', target_id: 'p-work' })
  expect(sessionStorage.getItem(key)).toBeNull()
  await finish(true)
})

it('keeps a failed send retryable and posts its successor when the failure marker cannot be saved', async () => {
  const { posts, finish } = mockDelayedReceipts()
  render(mainUi)
  const editor = await mainEditor()
  await typeMessage(editor, '失败')
  await typeMessage(editor, '继续')
  const write = Storage.prototype.setItem
  const fault = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key, value) {
    if (key.includes('.failed.')) throw new Error('quota')
    return write.call(this, key, value)
  })
  try {
    await finish(false)
    expect(await screen.findByRole('button', { name: '重新发送' })).toBeTruthy()
    expect(posts.map(p => p.text)).toEqual(['失败', '继续'])
  } finally { fault.mockRestore() }
  await finish(true)
})

it('retains another window’s queued entry after a late failure and a temporary read error', async () => {
  const { posts, finish } = mockDelayedReceipts()
  const first = render(mainUi)
  await typeMessage(await mainEditor(), '先发送')
  first.unmount()
  Object.defineProperty(window, 'personalAgentCloud', { value: { request }, configurable: true })
  const second = render(mainUi)
  const editor = await mainEditor()
  await typeMessage(editor, '另一窗口输入')
  await finish(true, 1)
  expect(posts[2]?.text).toBe('另一窗口输入')
  await finish(false, 0)
  second.unmount()
  sessionStorage.clear()
  const read = Storage.prototype.getItem
  const fault = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, key) {
    if (key.includes('.message.')) throw new Error('暂时无法读取队列')
    return read.call(this, key)
  })
  Object.defineProperty(window, 'personalAgentCloud', { value: { request }, configurable: true })
  try {
    render(mainUi)
    expect((await screen.findByRole('alert')).textContent).toContain('暂时无法读取队列')
    expect(posts).toHaveLength(3)
  } finally { fault.mockRestore() }
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  await waitFor(() => expect(posts).toHaveLength(4))
  expect(posts[3]).toEqual(posts[2])
  await finish(true)
  await waitFor(() => expect(screen.getAllByText('正在判断会话…')).toHaveLength(2))
})

it('submits through the native composer and confirms a clarification against the displayed version', async () => {
  const pending = { ...task, dispatch: { ...task.dispatch, status: 'clarify', result: null, target_id: null,
    result_id: null, version: 7, candidates: ['p-work'] } }
  request.mockImplementation(async (url: string) => {
    if (url.endsWith('/workspace/open')) return { status: 200, body: workspace }
    if (url.includes('/timeline?')) return { status: 200, body: { items: [user, pending], cursor: 2, has_more: false } }
    if (url.endsWith('/native/bindings')) return { status: 200, body: { bindings: {} } }
    return { status: 202, body: {} }
  })
  render(<MemoryRouter><I18nProvider initialLocale="en" configClient={null}><CloudWorkspace /></I18nProvider></MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', { name: '选择 周报' }))
  await waitFor(() => expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/requests/r1/choice', {
    method: 'POST', body: { dispatch_id: 'd1', target_id: 'p-work', expected_version: 7, idempotency_key: expect.any(String) }
  }))
  fireEvent.change(screen.getByRole('combobox', { name: '消息去向' }), { target: { value: 'p-work' } })
  const editor = within(screen.getByRole('region', { name: '主会话消息输入' })).getAllByRole('textbox')
    .find(node => node.getAttribute('contenteditable') === 'true')!
  await act(async () => {
    editor.textContent = '继续整理周报'
    fireEvent.input(editor)
    fireEvent.keyDown(editor, { key: 'Enter' })
  })
  await waitFor(() => expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/requests', {
    method: 'POST', body: { entry_id: 'main', text: '继续整理周报', target_id: 'p-work',
      timezone: expect.any(String), client_request_id: expect.any(String) }
  }))
})
it('renders the server pin order and unread result on native rows, then searches archived messages by keyword', async () => {
  const conversations = [
    {id:'main',title:'主会话',archived:false},
    {id:'b',title:'差旅预算',archived:false,result_record_id:'budget-final'},
    {id:'a',title:'桌游邀请',archived:false,unread:true,latest_result_seq:7,result_record_id:'invite-final'},
    {id:'old',title:'旧项目',archived:true,summary:'杭州住宿',unread:true,version:4}
  ]
  const state = { ...workspace,conversations,pins_initialized:true,pinned_ids:['b'],recent_ids:['main','b','a'] }
  const bindings = {main:'private-main',b:'n-budget',a:'n-invite',old:'n-archived'}
  request.mockImplementation(async (url:string) => {
    if (url.endsWith('/workspace/open')) return {status:200,body:state}
    if (url.endsWith('/native/bindings')) return {status:200,body:{bindings}}
    if (url.endsWith('/workspace/pins')) return {status:200,body:{pinned_ids:['b','a']}}
    if (url.endsWith('/conversations/a/read')) return new Promise(() => {})
    if (url.includes('/conversations/search?')) return {status:200,body:{total:1,conversations:[conversations[3]]}}
    if (url.endsWith('/conversations/old')) return {status:200,body:{}}
    throw Error(url)
  })
  const dispose = registerCloudWorkspace()
  const noop = vi.fn()
  const resume = vi.fn()
  try {
    render(<MemoryRouter><SidebarProvider><ChatSidebar currentView="chat"
      onArchiveSession={noop} onBranchSession={noop} onDeleteSession={noop} onLoadMoreSessions={noop}
      onManageCronJob={noop} onNavigate={noop} onNewSessionInWorkspace={noop} onNewSessionSplit={noop}
      onResumeSession={resume} onRetrySessions={noop} onTriggerCronJob={noop} /></SidebarProvider></MemoryRouter>)
    const invite = await screen.findByText('桌游邀请')
    expect(screen.getByText('差旅预算').compareDocumentPosition(invite) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getAllByLabelText('有未读答复')).toHaveLength(1)
    expect(screen.getByLabelText('有未读答复').classList.contains('bg-black')).toBe(true)
    expect(screen.queryByText('旧项目')).toBeNull()
    fireEvent.click(invite)
    expect(resume).toHaveBeenCalledWith('n-invite',expect.objectContaining({title:'桌游邀请'}))
    expect(screen.queryByLabelText('有未读答复')).toBeNull()
    expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/conversations/a/read',
      {method:'POST',body:{result_seq:7}})
    const directory = { ...state, conversations: conversations.map(row => ({ summary:'', ...row })) }
    act(() => publishDirectory(directory,bindings))
    expect(screen.queryByLabelText('有未读答复')).toBeNull()
    act(() => publishDirectory({...directory, cursor:3, conversations:directory.conversations.map(
      row => row.id === 'a' ? {...row, latest_result_seq:8,read_seq:7} : row)},bindings))
    expect(screen.getByLabelText('有未读答复')).toBeTruthy()
    fireEvent.click(invite,{shiftKey:true})
    await waitFor(()=>expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/workspace/pins',
      {method:'POST',body:{ids:['b','a']}}))
    fireEvent.change(screen.getByRole('textbox'),{target:{value:'住宿'}})
    fireEvent.click(await screen.findByText('恢复'))
    await waitFor(()=>expect(request).toHaveBeenCalledWith('pa-cloud://api/v1/conversations/old',
      {method:'PATCH',body:{archived:false,expected_version:4}}))
    expect(request.mock.calls.some(([url])=>url.includes('/conversations/search?') && new URL(url).searchParams.get('q')==='住宿')).toBe(true)
  } finally { cleanup(); dispose() }
})
