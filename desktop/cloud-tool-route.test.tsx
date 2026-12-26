// @vitest-environment jsdom
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import {afterEach, beforeEach, expect, it, vi} from 'vitest'
import {CloudToolRoute} from './cloud-tool-route'
import {NativeRequests, $nativeRequests} from './cloud-native-requests'

vi.mock('./cloud-tools',()=>({default:({name}:{name:string})=><p>assistant {name}</p>}))
vi.mock('./cloud-cron',()=>({default:()=> <p>stock cron</p>}))
vi.mock('@/store/notifications',()=>({notify:vi.fn(),dismissNotification:vi.fn()}))
const api = vi.fn()
function role(restrictedRelay:boolean,nativeManagement:boolean){
  vi.stubGlobal('personalAgentCloud',{restrictedRelay,nativeManagement})
}
beforeEach(()=>{
  vi.stubGlobal('hermesDesktop',{api})
  role(true,true)
})
afterEach(()=>{
  cleanup()
  $nativeRequests.set({pending:[],history:[]})
  vi.unstubAllGlobals()
  api.mockReset()
})

it('keeps a native surface on local desktop and only assistant controls on non-owner devices',async()=>{
  role(false,false)
  const {unmount}=render(<CloudToolRoute name="capabilities"><p>native</p></CloudToolRoute>)
  expect(screen.getByText('native')).toBeTruthy()
  expect(screen.queryByText('云端工作区')).toBeNull()
  unmount()
  role(true,false)
  render(<CloudToolRoute name="capabilities"><p>native</p></CloudToolRoute>)
  expect(await screen.findByText('assistant capabilities')).toBeTruthy()
  expect(screen.queryByText('native')).toBeNull()
  expect(api).not.toHaveBeenCalled()
})

it('opens the native view first, keeps secondary tools and loads the actual workspace only on demand',async()=>{
  api.mockResolvedValue({entries:[{name:'notes.txt',path:'/workspace/notes.txt',isDirectory:false}]})
  render(<CloudToolRoute name="capabilities"><p>native</p></CloudToolRoute>)
  expect(screen.getByText('native')).toBeTruthy()
  fireEvent.click(screen.getByText('常用工具'))
  expect(await screen.findByText('assistant capabilities')).toBeTruthy()
  expect(api).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'云端工作区'}))
  expect(await screen.findByText('notes.txt',{}, {timeout:4000})).toBeTruthy()
  expect(api).toHaveBeenCalledWith({path:'/api/fs/list?path=%2Fworkspace'})
  api.mockResolvedValueOnce({text:'••••',path:'/workspace/notes.txt',stamp:'a',truncated:true,redacted:true})
  fireEvent.click(screen.getByText('notes.txt'))
  const editor=await screen.findByLabelText('文件正文')
  expect((editor as HTMLTextAreaElement).readOnly).toBe(true)
  expect(api).toHaveBeenCalledTimes(2)
})

it('mounts the real cron view and retains the original reminders',async()=>{
  render(<CloudToolRoute name="cron"/>)
  expect(await screen.findByText('stock cron')).toBeTruthy()
  fireEvent.click(screen.getByText('提醒与简报'))
  expect(await screen.findByText('assistant cron')).toBeTruthy()
})

it('displays a proposal as inert text and submits the exact signed decision, never the command',async()=>{
  const proposal={id:'a12',title:'执行云端命令',preview:'<b>echo example</b>',digest:'1'.repeat(64),remaining:30}
  $nativeRequests.set({pending:[proposal],history:[]})
  api.mockResolvedValue({ok:true})
  render(<NativeRequests/>)
  expect(screen.getByText(proposal.preview).tagName).toBe('PRE')
  expect(api).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('核对并允许一次'))
  await waitFor(()=>expect(api).toHaveBeenCalledExactlyOnceWith({path:'/api/native/requests/a12/approve',
    method:'POST',body:{preview:proposal.preview,digest:proposal.digest}}))
})
