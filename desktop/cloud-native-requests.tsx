import { useStore } from '@nanostores/react'
import { atom } from 'nanostores'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { notify, dismissNotification } from '@/store/notifications'
import { nativeManagement } from './cloud-relay'

type Proposal = {id: string; title: string; preview: string; digest: string; remaining: number}
type Activity = {title: string; time: number; status: string; reference: string}
type Snapshot = {pending: Proposal[]; history: Activity[]; offline?: boolean}
const blank: Snapshot = {pending: [], history: []}
const tag = 'xt-native-approval'
export const $nativeRequests = atom<Snapshot>(blank)
let reload = () => {}

export function startNativeRequests() {
  if (!nativeManagement()) return () => {}
  let stopped = false
  let busy = false
  let queued = false
  let timer: ReturnType<typeof setTimeout>
  let failures = 0
  const poll = async () => {
    if (stopped) return
    clearTimeout(timer)
    if (busy) {queued = true; return}
    busy = true
    try {
      const snapshot = await window.hermesDesktop.api<Snapshot>({path: '/api/native/requests'})
      if (stopped) return
      if (!Array.isArray(snapshot.pending) || !Array.isArray(snapshot.history)) throw Error()
      const previous = $nativeRequests.get()
      if (snapshot.pending.some(row => !previous.pending.some(old => row.id === old.id))) {
        notify({id: tag, kind: 'info', title: '小团需要你的许可', message: '到「审批与活动」核对本次操作。超时将自动取消。'})
      } else if (previous.pending.length && !snapshot.pending.length) dismissNotification(tag)
      if (JSON.stringify(snapshot) !== JSON.stringify(previous)) $nativeRequests.set(snapshot)
      failures = 0
    } catch {
      failures++
      if (!stopped && failures >= 2) {
        $nativeRequests.set({...blank, offline:true})
        dismissNotification(tag)
      }
    } finally {
      busy = false
      if (!stopped) {
        const ms = queued ? 0 : failures ? 12000 : $nativeRequests.get().pending.length ? 2000 : document.hidden ? 12000 : 5500
        timer = setTimeout(() => void poll(), ms)
        queued = false
      }
    }
  }
  reload = () => void poll()
  const focus = reload
  window.addEventListener('focus',focus)
  timer = setTimeout(focus, 1200)
  return () => {
    stopped = true
    clearTimeout(timer)
    window.removeEventListener('focus',focus)
    if (reload === focus) reload = () => {}
    $nativeRequests.set(blank)
    dismissNotification(tag)
  }
}

const states: Record<string,string> = {completed:'已执行',approved:'已授权',failed:'未完成',expired:'已超时',rejected:'已拒绝'}
export function NativeRequests() {
  const snapshot = useStore($nativeRequests)
  const [busy,setBusy] = useState('')
  const [error,setError] = useState('')
  if (!nativeManagement()) return null
  const decide = async (row:Proposal, permit:boolean) => {
    if (busy) return
    setBusy(row.id)
    setError('')
    try {
      const value = await window.hermesDesktop.api<{ok:boolean}>({
        path:'/api/native/requests/'+row.id+(permit?'/approve':'/reject'),
        method:'POST', body:{preview:row.preview,digest:row.digest}
      })
      if (!value.ok) setError('未完成操作，请核对工具开关、文件和服务状态。')
    } catch (e) {
      setError(e instanceof Error && /已取消/.test(e.message) ? '已取消本次确认。' : '未能确认结果，请核对下方的执行记录。')
    } finally {
      setBusy('')
      reload()
    }
  }
  const {pending, history, offline} = snapshot
  if (!offline && !pending.length && !history.length && !error) return null
  return <section className="my-4 grid min-w-0 gap-3" aria-label="云端工具审批">
    {offline && <div className="flex items-center justify-between gap-3 text-sm text-muted-foreground" role="status">
      暂时无法读取云端工具审批<Button size="sm" variant="outline" onClick={() => reload()}>刷新</Button>
    </div>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {pending.map(row => <article key={row.id} className="min-w-0 rounded-xl border border-border bg-background px-4 py-3">
      <header className="flex items-center justify-between gap-3">
        <strong className="text-sm">{row.title}</strong>
        <span className="text-xs text-muted-foreground">约 {row.remaining} 秒后取消</span>
      </header>
      <pre className="my-3 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-muted/60 p-3 text-xs leading-relaxed">{row.preview}</pre>
      <div className="flex flex-wrap items-center justify-end gap-2">
        <Button size="sm" variant="outline" disabled={!!busy} onClick={() => void decide(row,false)}>拒绝</Button>
        <Button size="sm" disabled={!!busy} onClick={() => void decide(row,true)}>核对并允许一次</Button>
      </div>
    </article>)}
    {history.length>0 && <details className="rounded-lg border border-border px-4 py-2.5 text-sm">
      <summary className="cursor-pointer">最近的云端工具操作 · {history.length}</summary>
      <ul className="mt-3 grid gap-2">{history.map(row => <li key={row.reference} className="flex gap-3 text-xs">
        <time className="text-muted-foreground">{new Date(row.time*1000).toLocaleTimeString()}</time>
        <span className="flex-1">{row.title}</span><span>{states[row.status] || '已处理'}</span>
      </li>)}</ul>
    </details>}
  </section>
}
