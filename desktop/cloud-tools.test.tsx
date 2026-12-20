// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { Workspace } from './cloud-api'
import type { Item } from './cloud-assistant-model'
import { libraryBatch, mergeFiles } from './cloud-library'
import { canDeliver, channelRows, toolCards, upcoming } from './cloud-tool-model'
import { CloudToolRoute } from './cloud-tool-route'
import { isWorkspacePageRoute } from './routes'

const workspace: Workspace = {
  main_id:'main', conversations:[], cursor:1, work_tools:true,
  work_capabilities:{compute:true,library:true,sources:[{id:'source',label:'示例',digest:'d',url:'https://example.org/'}],
    deliveries:[{id:'trial_self',label:'站内邮件演练'},{id:'form_trial',label:'测试表单'}]}
}
const status = {enabled:true, paused:false, connector_enabled:true, report_connectors:true}
const file = {kind:'report' as const, id:'a'.repeat(32),name:'report.md',sha256:'0'.repeat(64),size:42,created:1722456000}
const input = {...file,kind:'input' as const, id:'b'.repeat(32)}
const signal = () => new AbortController().signal
afterEach(()=>vi.unstubAllGlobals())

it('keeps native page children and the native cron overlay outside the private build',()=>{
  expect(renderToStaticMarkup(<CloudToolRoute name="capabilities"><div>native</div></CloudToolRoute>)).toBe('<div>native</div>')
  expect(renderToStaticMarkup(<CloudToolRoute name="cron" />)).toBe('')
  expect(isWorkspacePageRoute('/cron')).toBe(false)
  vi.stubGlobal('personalAgentCloud',{restrictedRelay:true})
  for(const path of ['/capabilities?tab=toolsets','/messaging','/artifacts','/cron'])expect(isWorkspacePageRoute(path)).toBe(true)
})

it('never advertises compute skills or sources without the corresponding workspace grants',()=>{
  expect(toolCards(workspace).map(x=>x.id)).toEqual(['meeting','audit','weekly','report','compute','source'])
  expect(toolCards({...workspace,work_tools:false})).toEqual([])
  expect(toolCards({...workspace,work_capabilities:undefined})).toEqual([])
  expect(toolCards({...workspace,work_capabilities:{compute:false,sources:[]}}).map(x=>x.id)).toEqual(['report'])
})

it('keeps simulated channels distinct and off by default if permission is absent',()=>{
  const choices = channelRows(workspace,status)
  expect(choices.map(x=>x.id)).toEqual(['trial_self','form_trial'])
  expect(choices[0].note).toContain('不会发出真实邮件')
  expect(channelRows({...workspace,work_tools:false},status)).toEqual([])
  for(const change of [{paused:true},{enabled:false},{connector_enabled:false},{report_connectors:false},{paused:undefined}]) {
    const security = {...status,...change}
    expect(canDeliver(security)).toBe(false)
    expect(channelRows(workspace,security).some(c=>c.ready)).toBe(false)
  }
})

it('does not turn a linked mailbox into a send grant and never includes the address',()=>{
  const outlook = {linked:true,address:'private@example.invalid',can_send:true}
  const mail = (opts = {})=>channelRows({...workspace,work_capabilities:{...workspace.work_capabilities!,
    deliveries:[{id:'outlook_self',label:'测试邮箱'}]}},{...status,outlook:{...outlook,...opts}})[0]
  expect(mail().ready).toBe(true)
  expect(JSON.stringify(mail())).not.toContain(outlook.address)
  for (const opt of [{linked:false},{can_send:false},{offline:true},{consumed:true}]) expect(mail(opt).ready).toBe(false)
  expect(channelRows(workspace,{...status,outlook}).find(c=>c.id==='outlook_self')?.ready).toBe(false)
})

it('shows only scheduled reminders, sorted by actual time without changing the agenda',()=>{
  const base:Item={id:'r',title:'提醒',status:'active',scope:['remind'],remind_at:'2030-01-02T09:00:00+08:00'}
  const first:Item={...base,id:'w',status:'waiting',remind_at:'2030-01-02T00:30:00Z'}
  const values=[base,first,{...base,scope:[]},{...base,remind_at:undefined,due_at:base.remind_at},
    {...base,remind_at:'invalid'},...['pending','paused','completed','stopped'].map(status=>({...base,status}))]
  expect(upcoming(values).map(x=>x.id)).toEqual(['w','r'])
  expect(values[0]).toBe(base)
})

it('skips pinned inputs, reads only metadata, and deduplicates a shifting page boundary',async()=>{
  const request=vi.fn().mockResolvedValueOnce({status:200,body:{files:[input],next:20}})
    .mockResolvedValueOnce({status:200,body:{files:[file],next:40}})
  vi.stubGlobal('personalAgentCloud',{request})
  await expect(libraryBatch(0,signal(),true)).resolves.toEqual({files:[file],next:40})
  expect(request.mock.calls).toEqual([0,20].map(n=>['pa-cloud://api/v1/tools/library?offset='+n,{method:'GET'}]))
  expect(mergeFiles([file],[file,input])).toEqual([file,input])
})

it('does not infer an empty directory from input-only pages or from a denial',async()=>{
  const request=vi.fn().mockImplementation(async(url:string)=>({status:200,body:{
    files:[input],next:Number(new URL(url).searchParams.get('offset'))+20}}))
  vi.stubGlobal('personalAgentCloud',{request})
  await expect(libraryBatch(0,signal(),true)).resolves.toEqual({files:[],next:80})
  expect(request).toHaveBeenCalledTimes(4)
  request.mockResolvedValueOnce({status:403,body:{error:'denied'}})
  await expect(libraryBatch(80,signal(),true)).rejects.toMatchObject({status:403})
  request.mockResolvedValueOnce({status:200,body:{files:[],next:null}})
  await expect(libraryBatch(80,signal(),true)).resolves.toEqual({files:[],next:undefined})
})

it('rejects corrupt metadata, non-advancing cursors, and stale account responses',async()=>{
  const request=vi.fn()
  vi.stubGlobal('personalAgentCloud',{request})
  for(const body of [{},{files:[{...file,id:'bad'}]},{files:[{...file,size:0}]},
    {files:[{...file,kind:'fake'}]},{files:[{...file,created:1e20}]},{files:[],next:0},{files:[],next:2060}]) {
    request.mockResolvedValueOnce({status:200,body})
    await expect(libraryBatch(0,signal(),true)).rejects.toThrow()
  }
  const c=new AbortController()
  request.mockImplementationOnce(async()=>{c.abort();return {status:200,body:{files:[file]}}})
  await expect(libraryBatch(0,c.signal,true)).rejects.toMatchObject({name:'AbortError'})
})
