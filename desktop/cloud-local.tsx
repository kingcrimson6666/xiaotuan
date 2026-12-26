import { useState } from 'react'
import { hermesApi } from '@/api/client'

type Message = {role: 'user' | 'assistant', content: string}

export function localTurns(previous: Message[], text: string): Message[] {
  const turns: Message[] = [...previous.slice(-8), {role:'user',content:text.trim()}]
  while (turns.length > 1 && JSON.stringify(turns).length > 14000) turns.splice(0,2)
  return turns
}

export function LocalTest({ model }: { model: string | null }) {
  const [draft,setDraft]=useState('')
  const [pending,setPending]=useState(false)
  const [history,setHistory]=useState<Message[]>([])
  const [error,setError]=useState('')
  const send = async () => {
    if (!model || pending || !draft.trim()) return
    setPending(true)
    setError('')
    const messages=localTurns(history,draft)
    try {
      const result=await hermesApi<{text: string}>({
        path:'/api/local-models/preview',method:'POST',body:{model,messages}
      })
      setHistory([...messages,{role:'assistant',content:result.text}])
      setDraft('')
    } catch (e) {
      setError(e instanceof Error && e.message.includes('取消') ? '已取消，草稿已保留。' : '请确认本机模型服务正在运行，或试试更小的模型。')
    } finally {setPending(false)}
  }
  return <div className="mb-5 space-y-3 text-[0.8125rem]">
    <p className="leading-5 text-muted-foreground">模型和试用消息留在这台电脑上。小团的主会话和其他设备继续使用云端模型。</p>
    {model && <details className="rounded-xl border bg-background px-4 py-3">
      <summary className="cursor-pointer font-medium">在本机试用 · {model}</summary>
      <p className="mt-2 text-xs text-muted-foreground">仅保留最近几轮，离开此页后清空。</p>
      <div aria-live="polite" className="my-3 grid gap-3">
        {history.map((m,i)=><div key={i} className="whitespace-pre-wrap break-words leading-6">
          <strong className="mr-2">{m.role==='user'?'你':'本机'}</strong>{m.content}
        </div>)}
        {pending && <span>正在等待本机回复…</span>}
        {error && <span role="alert">{error}</span>}
      </div>
      <form className="flex items-end gap-3" onSubmit={e=>{e.preventDefault();void send()}}>
        <textarea aria-label="试用本机模型" className="min-w-0 flex-1 rounded-lg border bg-transparent p-2"
          value={draft} onChange={e=>setDraft(e.target.value)} maxLength={1600} placeholder="输入一条试用消息" disabled={pending}/>
        {history.length>0 && <button type="button" disabled={pending} onClick={()=>{setHistory([]);setError('');setDraft('')}}>清空</button>}
        <button type="submit" disabled={pending || !draft.trim()} className="rounded-lg bg-primary px-3 py-2 text-primary-foreground disabled:opacity-50">发送</button>
      </form>
    </details>}
  </div>
}
