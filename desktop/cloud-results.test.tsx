// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useRef } from 'react'
import { stubThreadEnvironment, ThreadRuntime } from '@/components/assistant-ui/test-utils'
import { Thread } from '@/components/assistant-ui/thread'
import { toRuntimeMessage } from '@/lib/chat-runtime'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'

import { $directory, $resultAnchor } from './cloud-inbox'
import { ChildFiles, ChildResults, observeVisibleResults } from './cloud-results'

const openSession = vi.hoisted(() => vi.fn())
vi.mock('@/app/open-session', async (original) => ({
  ...(await original<typeof import('@/app/open-session')>()),
  openSession
}))

afterEach(() => {
  cleanup()
  $directory.set(null)
  $resultAnchor.set(null)
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function Transcript({ historyEmpty = false }: { historyEmpty?: boolean }) {
  const viewport = useRef<HTMLDivElement>(null)
  return (
    <div ref={viewport}>
      <ChildResults viewport={viewport} cid="review" latest={12} lastRead={12} historyEmpty={historyEmpty} />
    </div>
  )
}

function turn(id: string, status: string, error?: string, error_code?: string) {
  return {id, conversation_id:'review', request_id:id, role:'dispatch', kind:'message',
    created_at:'2026-12-18T10:00:00Z', dispatch:{id, text:'原任务 ' + id, target_id:'review',
      action:'route', status, error, error_code, version:1}}
}

function showTurns(items: unknown[]) {
  const request = vi.fn(async () => ({status:200, body:{items, has_more:false, cursor:items.length}}))
  Object.defineProperty(window, 'personalAgentCloud', {configurable:true, value:{request}})
  render(<Transcript />)
  return request
}

it('keeps a past quota failure in dated history without attaching it to a later answer', async () => {
  showTurns([turn('old','failed','旧模型额度不足'), turn('now','completed')])
  const history = await screen.findByRole('button', {name:'查看历史未完成任务（1）'})
  expect(screen.queryByText(/额度不足/)).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
  fireEvent.click(history)
  expect(screen.getByText(/原任务 old/)).toBeTruthy()
  expect(screen.getByText(/旧模型额度不足/)).toBeTruthy()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('keeps a real new quota error visible even with an earlier failure and status rows', async () => {
  showTurns([turn('old','failed','旧错误'), turn('now','failed','当前额度不足'),
    {id:'system', conversation_id:'review', role:'system',kind:'status'}])
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toContain('当前额度不足')
  expect(alert.textContent).not.toContain('旧错误')
})

it('explains the FIFO barrier and prevents an unconfirmed retry of an interrupted turn', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  const request = showTurns([turn('old','failed','已中断','turn_interrupted'),
    turn('unknown','unknown','待核对'), turn('new','queued')])
  expect((await screen.findByRole('status')).textContent).toContain('后续消息正在排队')
  fireEvent.click(screen.getByRole('button', {name:/查看历史/}))
  for (const button of screen.getAllByRole('button', {name:'重试任务'})) fireEvent.click(button)
  expect(confirm).toHaveBeenCalledTimes(2)
  expect(request).toHaveBeenCalledTimes(1)
})

it('opens a dispatched recap by its result ID and follows a citation to the exact record in the original native session', async () => {
  const record = {
    id: 'card-9',
    role: 'dispatch',
    kind: 'dispatch',
    conversation_id: 'review',
    created_at: '2026-12-09',
    request_id: 'req-9',
    result_seq: 12,
    text: '回顾',
    dispatch: {
      id: 'd',
      target_id: 'review',
      action: 'summary',
      result_id: 'final-9',
      result: [
        '会话回顾 · 2026-12-07 至 2026-12-09 12:00（Asia/Shanghai）',
        '助理产出',
        '- 12-08 10:05 · 助理：联调编号 QA-901，预算已提交财务 [来源 1]',
        '未覆盖或未能核实的记录：离线历史。可以重试回顾以补齐。'
      ].join('\n'),
      sources: ['evidence-1'],
      topics: [{ title: '杭州出差', outcome: '预算已提交', refs: [1] }]
    }
  }
  const request = vi.fn(async (url: string) => {
    if (url.includes('/timeline?')) return { status: 200, body: { items: [record], has_more: false, cursor: 1 } }
    if (url.endsWith('/sources/evidence-1'))
      return {
        status: 200,
        body: { id: 'evidence-1', conversation_id: 'trip', native_row_id: 42, text: '预算已提交财务' }
      }
    throw Error(url)
  })
  Object.defineProperty(window, 'personalAgentCloud', { configurable: true, value: { request } })
  const scroll = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll })
  $directory.set({
    workspace: {
      main_id: 'm',
      cursor: 5,
      conversations: [{ id: 'trip', archived: true, title: '旧预算', summary: '' }]
    },
    bindings: { trip: 'native-trip', review: 'native-review' }
  })
  $resultAnchor.set({ cid: 'review', recordId: 'final-9' })
  render(
    <MemoryRouter>
      <Transcript />
    </MemoryRouter>
  )
  expect(await screen.findByText('预算已提交')).toBeTruthy()
  expect(screen.getByText('杭州出差')).toBeTruthy()
  expect(screen.getByText('2026-12-07 至 2026-12-09 12:00（Asia/Shanghai）')).toBeTruthy()
  expect(screen.getByText(/未覆盖或未能核实的记录：离线历史/)).toBeTruthy()
  expect(screen.queryByText(/QA-901/)).toBeNull()
  expect(request.mock.calls.some(([url]) => url.includes('/sources/'))).toBe(false)
  fireEvent.click(screen.getByText('查看 1 条来源'))
  expect(await screen.findByText(/QA-901/)).toBeTruthy()
  fireEvent.click(screen.getByText('查看 1 条来源'))
  await waitFor(() => expect(screen.queryByText(/QA-901/)).toBeNull())
  expect(document.querySelector('[data-pa-record="final-9"]')).toBeTruthy()
  await waitFor(() => expect(scroll).toHaveBeenCalled())
  expect($resultAnchor.get()).toBeNull()
  fireEvent.click(screen.getByText('1 条依据'))
  fireEvent.click(screen.getAllByText('来源 1')[0]!)
  fireEvent.click(await screen.findByText('旧预算 ↗'))
  expect(openSession).toHaveBeenCalledWith('native-trip', expect.any(Function), 'main')
  expect($resultAnchor.get()).toEqual({ cid: 'trip', recordId: 'evidence-1' })
})

it('acknowledges only intersecting final rows of the visible transcript when the window has focus', () => {
  const viewport = document.createElement('section')
  viewport.innerHTML =
    '<div data-role="assistant" data-native-row-id="11"></div><div data-role="assistant" data-native-row-id="12"></div><div data-role="user" data-native-row-id="14"></div>'
  const observe = vi.fn()
  let deliver!: (entries: Partial<IntersectionObserverEntry>[]) => void
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: typeof deliver) {
        deliver = callback
      }
      observe = observe
      disconnect = vi.fn()
      unobserve = vi.fn()
    }
  )
  const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(false)
  const read = vi.fn()
  const stop = observeVisibleResults(
    viewport,
    new Map([
      ['11', 31],
      ['12', 35],
      ['14', 46]
    ]),
    read
  )
  expect(observe.mock.calls.map(([el]) => el.dataset.nativeRowId)).toEqual(['11', '12'])
  const entry = (index: number, shown: boolean) => ({
    target: viewport.children[index]!,
    isIntersecting: shown,
    intersectionRect: DOMRect.fromRect({ width: 80, height: shown ? 10 : 0 })
  })
  act(() => deliver([entry(0, true), entry(1, false)]))
  expect(read).not.toHaveBeenCalled()
  focus.mockReturnValue(true)
  fireEvent.focus(window)
  expect(read).toHaveBeenLastCalledWith(31)
  act(() => deliver([entry(0, false), entry(1, true)]))
  expect(read).toHaveBeenLastCalledWith(35)
  stop()
})

it('waits for a reconnecting native transcript and handles a late text commit after a failed page reveal', async () => {
  const item = { id: 'answer', native_row_id: 49, role: 'assistant', result_seq: 12,
    conversation_id: 'review', text: '核对完成', created_at: '2026-12-17' }
  const request = vi.fn(async () => ({ status: 200, body: { items: [item], has_more: false, cursor: 2 } }))
  Object.defineProperty(window, 'personalAgentCloud', { configurable: true, value: { request } })
  const scroll = vi.fn()
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll })
  $resultAnchor.set({ cid: 'review', recordId: 'answer' })
  const { container, rerender } = render(<Transcript historyEmpty />)
  const viewport = container.firstElementChild!
  const revealed = vi.fn((event: Event) => (event as CustomEvent).detail.complete(false))
  viewport.addEventListener('hermes:timeline-reveal', revealed)
  await waitFor(() => expect(request).toHaveBeenCalled())
  await act(async () => {})
  expect(revealed).not.toHaveBeenCalled()
  rerender(<Transcript />)
  await waitFor(() => expect(revealed).toHaveBeenCalledTimes(1))
  expect((revealed.mock.calls[0][0] as CustomEvent).detail).toMatchObject({ rowId: 49, answerRow: true })
  expect(screen.queryByRole('alert')).toBeNull()
  const part = document.createElement('span')
  part.dataset.nativeRowId = '49'
  part.textContent = '核对完成'
  await act(async () => { viewport.appendChild(part) })
  await waitFor(() => expect(scroll).toHaveBeenCalledTimes(1))
  expect($resultAnchor.get()).toBeNull()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('places files next to their own text after folded rows attach or remount', async () => {
  const rows=[41,49].map(n=>({id:'answer-'+n,native_row_id:n,role:'assistant' as const,kind:'result',
    text:'完成',conversation_id:'review',request_id:'q-'+n,created_at:'2026-12-17',
    artifact:{id:'file-'+n,name:n+'.md',size:51,sha256:'a'.repeat(64)}}))
  function Attachments(){
    const viewport=useRef<HTMLDivElement>(null)
    return <div ref={viewport}><div data-role="assistant" data-native-row-id="41">
      <div data-role="assistant-text" data-native-row-id="41" />
      <div data-role="assistant-text" data-native-row-id="49" />
    </div><ChildFiles rows={rows} viewport={viewport}/></div>
  }
  const {container}=render(<Attachments/>)
  const hosts=container.querySelectorAll('[data-role="assistant-text"]')
  expect(hosts[0]!.textContent).toContain('41.md')
  expect(hosts[1]!.textContent).toContain('49.md')
  await act(async()=>{hosts[1]!.setAttribute('data-native-row-id','50')})
  await waitFor(()=>expect(hosts[1]!.textContent).not.toContain('49.md'))
  await act(async()=>{hosts[1]!.setAttribute('data-native-row-id','49')})
  await waitFor(()=>expect(hosts[1]!.textContent).toContain('49.md'))
  expect(container.querySelectorAll('.pa-output')).toHaveLength(2)
})

it('preserves the final text row inside a native multi-row tool response', async () => {
  stubThreadEnvironment()
  // The native sticky prompt observes visibility even in a static transcript.
  vi.stubGlobal('IntersectionObserver', class {
    observe = vi.fn()
    unobserve = vi.fn()
    disconnect = vi.fn()
  })
  const message = toRuntimeMessage({
    id: 'folded-tool-response',
    role: 'assistant',
    rowId: 41,
    parts: [
      { type: 'text', text: '准备中', sourceRowId: 41 },
      { type: 'text', text: '核对完成', sourceRowId: 49 }
    ]
  })
  const { container } = render(
    <ThreadRuntime messages={[message]}>
      <Thread />
    </ThreadRuntime>
  )
  await waitFor(() => expect(container.querySelector('[data-native-row-id="49"]')?.textContent).toContain('核对完成'))
})

it('shows a clear empty recap and keeps prior free-form reports readable', async () => {
  const result = '会话回顾 · 本周\n\n讨论、计划与更正\n- 12-08 11:30 · 用户：只回复收到 [来源 1]'
  const record = {
    role: 'dispatch',
    kind: 'dispatch',
    conversation_id: 'review',
    created_at: '2026-12-08T20:00:00Z',
    request_id: 'q',
    text: '这周'
  }
  const dispatch = { target_id: 'review', action: 'summary', result_id: 'empty', sources: ['one'], topics: [], result }
  const legacy = {
    target_id: 'review',
    action: 'summary',
    result_id: 'old',
    sources: [],
    result: '旧版周报正文仍可阅读。'
  }
  const items = [
    { ...record, id: 'one', dispatch },
    { ...record, id: 'two', dispatch: legacy }
  ]
  const request = vi.fn(async () => ({ status: 200, body: { items, has_more: false, cursor: 2 } }))
  Object.defineProperty(window, 'personalAgentCloud', { configurable: true, value: { request } })
  render(
    <MemoryRouter>
      <Transcript />
    </MemoryRouter>
  )
  expect(await screen.findByText('这段时间没有可归纳的工作事项。')).toBeTruthy()
  expect(screen.queryByText(/只回复收到/)).toBeNull()
  expect(screen.getByText('旧版周报正文仍可阅读。')).toBeTruthy()
})

it('deduplicates a paged assistant notice and keeps its full text and controls in the bound session', async () => {
  const notice = {id:'r2', role:'assistant', conversation_id:'review', result_seq:12, kind:'assistant_notice',
    text:'今天交付，草稿已就绪。', created_at:'2026-12-08T04:00:00Z'}
  const request = vi.fn(async (url: string) => {
    if (url.endsWith('/assistant')) return { status: 200, body: {
      items: [{ id:'item', revision:3, status:'active', title:'核算',cid:'review' }],
      deliveries: [{id:'r2', item_id:'item', cid:'review'}] } }
    return {status:200,body:{items:[notice],cursor:1,has_more:url.includes('after=0&')}}
  })
  Object.defineProperty(window, 'personalAgentCloud', { configurable:true, value:{request} })
  render(<MemoryRouter><Transcript /></MemoryRouter>)
  expect(await screen.findByText('延后两小时')).toBeTruthy()
  expect(screen.getAllByText(notice.text)).toHaveLength(1)
  expect(document.querySelectorAll('[data-pa-record="r2"]')).toHaveLength(1)
})
