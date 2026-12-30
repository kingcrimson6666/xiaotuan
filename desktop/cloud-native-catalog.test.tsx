import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SavedProvider, cloudToolState } from './cloud-native-catalog'

const mocks=vi.hoisted(()=>({assign:vi.fn(),cache:vi.fn()}))
vi.mock('@/store/model-assignment',()=>({setMainModelAssignment:mocks.assign}))
vi.mock('@/lib/query-client',()=>({queryClient:{invalidateQueries:mocks.cache}}))

afterEach(()=>{ vi.clearAllMocks(); vi.unstubAllGlobals() })

describe('saved cloud providers',()=>{
  it('shows the actual global model, including changes made from the main composer',()=>{
    const models = ['saved','changed']
    const catalog = {provider:'demo',model:'saved',providers:[{name:'Demo',slug:'demo',models}]}
    const view = render(<SavedProvider envName="DEMO_API_KEY" provider="demo" catalog={catalog}/>)
    fireEvent.click(screen.getByText('指定模型'))
    const input = screen.getByLabelText('模型 ID') as HTMLInputElement
    expect(input.value).toBe('saved')
    expect(screen.getByText('设为云端默认').hasAttribute('disabled')).toBe(true)
    view.rerender(<SavedProvider envName="DEMO_API_KEY" provider="demo" catalog={{...catalog,model:'changed'}}/>)
    expect(input.value).toBe('changed')
    fireEvent.change(input,{target:{value:'unfinished'}})
    view.rerender(<SavedProvider envName="DEMO_API_KEY" provider="demo" catalog={catalog}/>)
    expect(input.value).toBe('unfinished')
    expect(mocks.assign).not.toHaveBeenCalled()
  })

  it('requests only a model list with a stored key and separately confirms a switch',async()=>{
    const api=vi.fn().mockResolvedValue({ok:true,models:['demo','second'],message:'已连接'})
    vi.stubGlobal('hermesDesktop',{api})
    const selected=vi.fn()
    render(<SavedProvider envName="DEMO_API_KEY" provider="demo" onSelected={selected}/>)
    expect(api).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('测试连接'))
    await screen.findByText('已连接')
    expect(api).toHaveBeenCalledWith({path:'/api/providers/validate',method:'POST',body:{key:'DEMO_API_KEY',stored:true}})
    expect(mocks.assign).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('模型 ID'),{target:{value:'second'}})
    fireEvent.click(screen.getByText('设为云端默认'))
    await waitFor(()=>expect(selected).toHaveBeenCalledWith('demo','second'))
    expect(mocks.assign).toHaveBeenCalledWith({provider:'demo',model:'second'})
  })

  it('does not present a canceled key check as active',async()=>{
    vi.stubGlobal('hermesDesktop',{api:vi.fn().mockRejectedValue(Error('已取消'))})
    render(<SavedProvider envName="DEMO_API_KEY" provider="demo"/>)
    fireEvent.click(screen.getByText('测试连接'))
    await screen.findByText('已取消，未执行操作。')
    expect(mocks.assign).not.toHaveBeenCalled()
  })

  it('switches require an explicit server capability; catalog membership is insufficient',()=>{
    expect(cloudToolState({name:'terminal',owner_configurable:true})).toBe('')
    expect(cloudToolState({name:'terminal'})).toBe('尚未接入')
    expect(cloudToolState({name:'kanban'})).toBe('在插件中启用')
    expect(cloudToolState({name:'pa_safe'})).toBe('云端内置')
  })
})
