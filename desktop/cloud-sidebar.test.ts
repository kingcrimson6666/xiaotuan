import { expect, it, vi } from 'vitest'
import type { PaginatedSessions } from '@/types/hermes'
import { readCloudSidebar } from './cloud-sidebar'
const req = {recentsProfile: 'default', recentsLimit: 30, recentsExclude:['cron','telegram'],
  cronLimit: 20, messagingLimit: 80, messagingExclude: ['cron','desktop']}
const page = {sessions: ['desktop','telegram','cron'].map(source => ({id: source, source})),
  errors: [{profile:'default',error:'partial'}], total:3} as PaginatedSessions

it('partitions one restricted page without mixing the three sources or losing errors',async()=>{
  const read=vi.fn().mockResolvedValue(page)
  const result=await readCloudSidebar(req,read)
  expect(read).toHaveBeenCalledTimes(1)
  expect(read).toHaveBeenCalledWith(80)
  for (const [name,source] of [['recents','desktop'],['cron','cron'],['messaging','telegram']] as const) {
    expect(result[name].sessions.map(row=>row.id)).toEqual([source])
    expect(result[name].errors).toEqual(page.errors)
  }
})
it('retries only a temporary product read failure and propagates persistent errors',async()=>{
  const temp=new Error('Error invoking remote method: Error: 502: {"error":"product_unavailable"}')
  const read=vi.fn().mockRejectedValueOnce(temp).mockResolvedValueOnce(page)
  await expect(readCloudSidebar(req,read)).resolves.toBeTruthy()
  expect(read).toHaveBeenCalledTimes(2)
  const broken=vi.fn().mockRejectedValue(temp)
  await expect(readCloudSidebar(req,broken)).rejects.toBe(temp)
  expect(broken).toHaveBeenCalledTimes(2)
})
it.each([401,403,502])('does not retry normal or denied errors with status %i',async code=>{
  const error=new Error(code+': {"error":"forbidden"}')
  const read=vi.fn().mockRejectedValue(error)
  await expect(readCloudSidebar(req,read)).rejects.toBe(error)
  expect(read).toHaveBeenCalledTimes(1)
})
