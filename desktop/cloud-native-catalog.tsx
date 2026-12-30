import type { ModelOptionsResult } from '@hermes/shared'
import { useEffect, useId, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { queryClient } from '@/lib/query-client'
import { setMainModelAssignment } from '@/store/model-assignment'

type Selection = (provider: string, model: string) => void
type Result = { ok: boolean; message: string; models: string[] }
type Saved = { provider: string; envName: string; onSelected?: Selection; catalog?: ModelOptionsResult }
const clean = (error: unknown) => error instanceof Error && error.message.includes('取消')
  ? '已取消，未执行操作。'
  : '请检查服务商配置和连接状态，再手动重试。'

export function SavedProvider({ provider, envName, onSelected, catalog }: Saved) {
  const current = catalog?.provider === provider ? catalog.model || '' : ''
  const [checked, setChecked] = useState<string[]>()
  const options = checked ?? catalog?.providers.find(p => p.slug === provider)?.models ?? []
  const [draft, setDraft] = useState<string>()
  const selected = draft ?? current
  const [notice, setNotice] = useState('')
  const [open, setOpen] = useState(false)
  const [pending, setPending] = useState<'check' | 'apply' | ''>('')
  const buttonId = useId()
  const list = useId()
  const waiting = useRef(false)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])

  async function run(action: 'check' | 'apply') {
    if (waiting.current) return
    waiting.current = true
    setPending(action)
    setNotice('')
    try {
      if (action === 'check') {
        const result = await window.hermesDesktop.api<Result>({
          path: '/api/providers/validate', method: 'POST', body: { key: envName, stored: true }
        })
        if (!alive.current) return
        setNotice(result.message)
        if (result.ok) {
          setChecked(result.models)
          setDraft(old => old ?? (current ? undefined : result.models[0]))
        }
        setOpen(true)
      } else {
        const model = selected.trim()
        if (!/^[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,127}$/.test(model)) {
          setNotice('请填写厂商提供的模型 ID。')
          return
        }
        await setMainModelAssignment({ provider, model })
        if (!alive.current) return
        setNotice('已设为云端默认模型，后续对话将使用 ' + model + '。')
        onSelected?.(provider, model)
      }
    } catch (error) {
      if (alive.current) setNotice(clean(error))
    } finally {
      // The user may have returned to the main chat while confirming.
      void queryClient.invalidateQueries({ queryKey: ['model-options'] })
      waiting.current = false
      if (alive.current) setPending('')
    }
  }

  return <div className="mb-2 flex flex-col gap-2 pl-4 text-xs text-(--ui-text-tertiary)">
    <div className="flex items-center gap-3">
      <Button type="button" size="xs" variant="ghost" disabled={!!pending} onClick={() => void run('check')}>
        {pending === 'check' ? '正在读取模型…' : '测试连接'}
      </Button>
      <Button type="button" size="xs" variant="ghost" aria-controls={buttonId} aria-expanded={open}
        disabled={!!pending} onClick={() => { setOpen(!open); setDraft(undefined) }}>{open ? '收起' : '指定模型'}</Button>
      {current && <span className="truncate text-muted-foreground" title={current}>云端默认 · {current}</span>}
    </div>
    {open && <form id={buttonId} className="flex items-center gap-2" onSubmit={e => { e.preventDefault(); void run('apply') }}>
      <Input aria-label="模型 ID" onChange={e => setDraft(e.target.value)} value={selected}
        placeholder="选择或输入模型 ID" list={list} disabled={!!pending} maxLength={128} autoComplete="off" />
      <datalist id={list}>{options.map(model => <option key={model} value={model} />)}</datalist>
      <Button type="submit" size="sm" disabled={!!pending || !selected.trim() || selected.trim() === current}>
        {pending === 'apply' ? '切换中…' : '设为云端默认'}
      </Button>
    </form>}
    {notice && <div role="status">{notice}</div>}
  </div>
}

export function cloudToolState(info: { name: string; owner_configurable?: boolean }) {
  if (info.owner_configurable === true) return ''
  switch (info.name) {
    case 'pa_safe': return '云端内置'
    case 'kanban': return '在插件中启用'
    case 'stt': case 'tts': return '在本机语音中设置'
    case 'browser': case 'web': return '仅限用户指定的来源'
    case 'computer_use': return '需本机控制授权'
    default: return '尚未接入'
  }
}
