import {expect, it} from 'vitest'
import type {TimelineRow, Conversation} from './cloud-api'
import {searchHits, findMessage, type Scope} from './cloud-search-model'

const row=(id:string,title:string,archived=false):Conversation=>({id,title,archived,summary:'资料预览'})
const msg=(id:string,text:string,role:TimelineRow['role']='user',owner='main'):TimelineRow=>
  ({id,text,role,conversation_id:owner,created_at:'2026-12-06',kind:'message',request_id:id})
function results(q:string,scope:Scope='all',remote:Conversation[]=[],security=true){
  return searchHits({
    workspace:{main_id:'main',cursor:8,conversations:[row('main','主会话'),row('1','ＡＢＣ 评审会'),
      row('2','新任务'),row('3','已归档会议',true)],recent_ids:['2','1']},
    remote, main:[msg('4','评审提纲'),msg('5','评审','system'),msg('7','评审','user','other')],
    assistant:{items:[{id:'1',title:'交付文档',project:'评审',status:'completed'}],
      memories:[{id:'1',text:'喜欢先给评审结论'}],briefs:[{id:'1',text:'今日简报\n评审准备'}],
      deliveries:[], settings:{mode:'secretary'}},
    files:[{id:'1',name:'评审.csv',created:100,kind:'input',size:40,sha256:'0'.repeat(64)}],
    security
  },q,scope)
}
it('recent order excludes the main conversation, repeated rows, and archives',()=>{
  expect(results('  ').map(h=>h.name)).toEqual(['新任务','ＡＢＣ 评审会'])
})
it('combines categories without losing identically keyed records',()=>{
  const rows=results('评审','all',[row('1','ＡＢＣ 评审会')])
  expect(rows.map(h=>h.category).sort()).toEqual(['briefs','chats','chats','files','items','memories'])
  expect(rows.filter(h=>h.target.type==='main').map(h=>h.key)).toEqual(['chats:main/4'])
})
it('keeps body-only cloud results searchable and distinguishes archive state',()=>{
  const rows=results('过去的答复','chats',[row('old','旧话题',true),row('main','主会话')])
  expect(rows).toHaveLength(1)
  expect(rows[0].target).toMatchObject({type:'chat',bodyMatch:true,row:{id:'old'}})
  expect(rows[0].time).toBe('已归档')
})
it('finds full-width Latin titles, keywords in a report body, and completed tasks',()=>{
  expect(results('  abc ','chats')[0].name).toContain('评审会')
  expect(results('准备','briefs')[0].detail).toContain('评审准备')
  expect(results('评审','items')[0].time).toBe('已完成')
})
it('never returns a route for disabled approval features or a page from a different category',()=>{
  expect(results('审批','pages',[],false)).toHaveLength(0)
  expect(results('主题','pages')[0]?.target).toEqual({type:'pages',path:'/settings?tab=config:appearance'})
  expect(results('主题','files')).toHaveLength(0)
})
it('chooses the latest user-visible matching message, not a system event',()=>{
  const rows=[msg('1','SAMPLE'),msg('2','Sample','assistant'),msg('3','sample','system')]
  expect(findMessage(rows,'sample')?.id).toBe('2')
  expect(findMessage(rows,' ')).toBeUndefined()
  expect(rows[0].id).toBe('1')
})
