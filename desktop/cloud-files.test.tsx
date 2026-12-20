// @vitest-environment jsdom
import { render, fireEvent, screen, cleanup, waitFor } from '@testing-library/react'
import { afterEach, it, expect, vi } from 'vitest'
import { atom } from 'nanostores'

const post = vi.hoisted(()=>vi.fn())
const update = vi.hoisted(()=>vi.fn())
vi.mock('@/store/session-states',()=>({sessionTileDelegate:()=>({updateSession:update})}))
vi.mock('./cloud-api',()=>({api:post}))
vi.mock('./cloud-inbox',()=>({$directory:atom({
  workspace:{main_id:'main',work_tools:true,work_capabilities:{library:true,sources:[{id:'doc',label:'开发文档',url:'https://example.com/',digest:'123'}]}},bindings:{child:'native-child',other:'other-child'}
}),refreshDirectory:vi.fn()}))
import { useNativeWorkFile, ReportFile } from './cloud-files'

function Example({sid='native-child'}:{sid?:string}) {
  const {controls,send}=useNativeWorkFile(sid,'runtime')
  return <div>{controls}<button disabled={!send} onClick={()=>void send?.('整理本周事项')}>确认发送</button></div>
}
afterEach(()=>{cleanup();post.mockReset();update.mockReset();vi.restoreAllMocks();vi.unstubAllGlobals()})

it('does not post a file before consent, and posts metadata only to the bound child',async()=>{
  const upload=vi.fn(async()=> 'a'.repeat(32))
  vi.stubGlobal('paTransfer',{upload})
  post.mockResolvedValue({})
  const {container}=render(<Example />)
  const input=container.querySelector('input')!
  fireEvent.change(input,{target:{files:[new File(['private note'],'周记.md')]}})
  expect(upload).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('确认发送'))
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('同意并上传'))
  await screen.findByLabelText('移除文件')
  fireEvent.click(screen.getByText('确认发送'))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('requests',expect.objectContaining({
    entry_id:'child',work:{file_id:'a'.repeat(32)},text:'整理本周事项'
  })))
  expect(JSON.stringify(post.mock.calls)).not.toContain('private note')
})

it('echoes in the bound native session only, retracts a failed insert and retries once',async()=>{
  let state={storedSessionId:'native-child',messages:[{id:'source'}]}
  const wrong={storedSessionId:'other-child',messages:[]}
  update.mockImplementation((runtime,apply)=>{
    expect(runtime).toBe('runtime')
    expect(apply(wrong)).toBe(wrong)
    state=apply(state)
  })
  let fail!:(err:Error)=>void
  post.mockReturnValueOnce(new Promise((_,reject)=>{fail=reject})).mockResolvedValue({})
  render(<Example />)
  const input=screen.getByLabelText('本次核对的公开资料') as HTMLSelectElement
  fireEvent.change(input,{target:{value:'123'}})
  fireEvent.click(screen.getByText('确认发送'))
  expect(state.messages).toHaveLength(2)
  expect(state.messages[1]).toMatchObject({role:'user',parts:[{text:'整理本周事项'}]})
  fail(Error('发送暂时失败'))
  await screen.findByText('发送暂时失败')
  expect(state.messages).toEqual([{id:'source'}])
  fireEvent.click(screen.getByText('确认发送'))
  await waitFor(()=>expect(input.value).toBe(''))
  expect(post).toHaveBeenCalledTimes(2)
  expect(post.mock.calls[1]![1].client_request_id).toEqual(post.mock.calls[0]![1].client_request_id)
  expect(state.messages).toHaveLength(2)
})

it('does not carry a draft across native session switches',()=>{
  const view=render(<Example/>)
  fireEvent.change(view.container.querySelector('input')!,{target:{files:[new File(['private'],'one.txt')]}})
  view.rerender(<Example sid="other-child"/>)
  expect(screen.queryByText('one.txt')).toBeNull()
  expect(screen.getByRole('button',{name:'确认发送'}).hasAttribute('disabled')).toBe(true)
})
it('binds one registered reference to the native child and clears it after success',async()=>{
  post.mockResolvedValue({})
  render(<Example />)
  const control=screen.getByLabelText('本次核对的公开资料') as HTMLSelectElement
  fireEvent.change(control,{target:{value:'123'}})
  fireEvent.click(screen.getByText('确认发送'))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('requests',expect.objectContaining({
    entry_id:'child',work:{source_id:'doc',source_digest:'123'}
  })))
  await waitFor(()=>expect(control.value).toBe(''))
})
it('reuses a selected report by digest without uploading it again',async()=>{
  const asset={id:'b'.repeat(32),sha256:'d'.repeat(64),name:'上周纪要.md',size:533}
  const choose=vi.fn().mockResolvedValue(asset)
  vi.stubGlobal('paTransfer',{choose})
  post.mockResolvedValue({})
  render(<Example />)
  fireEvent.click(screen.getByText('工作区'))
  await screen.findByText('上周纪要.md')
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('确认发送'))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('requests',expect.objectContaining({
    entry_id:'child',work:{file_id:asset.id,file_sha256:asset.sha256}
  })))
})
it('cancels an open picker when the user changes sessions',()=>{
  const choose=vi.fn(()=>new Promise(()=>{}))
  vi.stubGlobal('paTransfer',{choose})
  const r=render(<Example />)
  fireEvent.click(screen.getByText('工作区'))
  const [,signal]=choose.mock.calls[0] as unknown as [unknown,AbortSignal]
  r.rerender(<Example sid="other-child" />)
  expect(signal.aborted).toEqual(true)
})
it('downloads a report on an explicit click only',async()=>{
  const download=vi.fn()
  vi.stubGlobal('paTransfer',{download})
  const f={id:'a'.repeat(32),size:80,name:'结果.md',sha256:'a'.repeat(64)}
  render(<ReportFile file={f}/>)
  expect(download).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('结果.md'))
  await waitFor(()=>expect(download).toHaveBeenCalledWith(post,f))
})
