import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'

import { hermesApi } from '@/api/client'
import { LocalTest, localTurns } from './cloud-local'

vi.mock('@/api/client',()=>({hermesApi:vi.fn()}))
describe('local-only trial',()=>{
  it('uses local state, retains denied drafts, clears input on reply and sends only local history',async()=>{
    const api=vi.mocked(hermesApi)
    api.mockRejectedValueOnce(Error('已取消')).mockResolvedValueOnce({text:'本机答复'})
    const ui=render(<LocalTest model="my-model" />)
    const input=screen.getByRole('textbox') as HTMLTextAreaElement
    fireEvent.change(input,{target:{value:'请测试'}})
    fireEvent.click(screen.getByText('发送'))
    await screen.findByText('已取消，草稿已保留。')
    expect(input.value).toEqual('请测试')
    fireEvent.click(screen.getByText('发送'))
    await screen.findByText('本机答复')
    await waitFor(()=>expect(input.value).toEqual(''))
    expect(api).toHaveBeenLastCalledWith({path:'/api/local-models/preview',method:'POST',
      body:{model:'my-model',messages:[{role:'user',content:'请测试'}]}})
    fireEvent.click(screen.getByText('清空'))
    expect(screen.queryByText('本机答复')).toBeNull()
    ui.unmount()
  })
  it('retains complete recent pairs only',()=>{
    const history=Array.from({length:18},(_,i)=>({role:i%2?'assistant' as const:'user' as const,content:String(i)}))
    expect(localTurns(history,'last').map(t=>t.content)).toEqual(['10','11','12','13','14','15','16','17','last'])
    const turns=localTurns(history.map(t=>({...t,content:'x'.repeat(4000)})),'y')
    expect(turns).toHaveLength(3)
    expect(turns[0].role).toEqual('user')
  })
})
