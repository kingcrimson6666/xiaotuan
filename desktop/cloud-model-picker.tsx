import type { ModelOptionsResult } from '@hermes/shared'
import { useIsMutating, useMutation } from '@tanstack/react-query'
import { Settings2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'

import { ModelPill } from '@/app/chat/composer/model-pill'
import { SETTINGS_ROUTE } from '@/app/routes'
import {
  DropdownMenuItem, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSearch, DropdownMenuSeparator
} from '@/components/ui/dropdown-menu'
import { queryClient } from '@/lib/query-client'
import { setMainModelAssignment } from '@/store/model-assignment'
import { notify } from '@/store/notifications'
import { reconcileCloudModel, useCloudModelOptions } from './cloud-model-options'

type Choice = {provider: string; model: string}
type MenuProps = {
  catalog?: ModelOptionsResult
  failed: boolean
  reading: boolean
  refresh: () => void
  select: (choice: Choice) => void
}

// The native pill owns the keyboard shortcut, menu focus and selection restoration.
// Only show the cloud directory. Session overrides and local models live elsewhere.
function CloudModelMenu({catalog, failed, reading, refresh, select}: MenuProps) {
  const navigate = useNavigate()
  const [filter, setFilter] = useState('')
  const term = filter.trim().toLowerCase()
  const providers = catalog?.providers.filter(p => p.authenticated && p.models?.length) ?? []
  const groups = providers.map(p => ({
    ...p, models: (p.models ?? []).filter(id => [p.name, p.slug, id].some(s => s.toLowerCase().includes(term)))
  })).filter(p => p.models.length)
  const searchable = providers.reduce((n,p) => n + (p.models?.length ?? 0), 0) > 7

  // A failed initial lookup must never block the composer. Opening the menu
  // gives it one more read, with manual recovery if the device is still offline.
  const retryOnOpen = useRef(failed && !reading)
  useEffect(() => {
    if (retryOnOpen.current) {
      retryOnOpen.current = false
      refresh()
    }
  }, [refresh])

  return <>
    <div className="px-3 pt-2.5 pb-1.5">
      <div className="text-sm font-medium">云端默认模型</div>
      <p className="mt-0.5 text-xs text-muted-foreground">切换后，所有设备的后续请求都会使用它，包括还在排队的消息。</p>
    </div>
    {searchable && !failed && <DropdownMenuSearch aria-label="搜索模型或提供方" placeholder="搜索模型或提供方"
      value={filter} onValueChange={setFilter} />}
    <DropdownMenuSeparator />
    {failed || !catalog ? <div className="px-3 py-2 text-xs text-muted-foreground" role="status">
      {reading ? '正在读取云端模型…' : '暂时无法读取云端模型'}
    </div> : <div className="max-h-[min(19rem,45vh)] overflow-y-auto px-1">
      {groups.map(p => <DropdownMenuRadioGroup key={p.slug} aria-label={p.name}
        value={p.slug === catalog.provider ? catalog.model : ''}>
        <DropdownMenuLabel className="truncate text-xs text-muted-foreground">{p.name}</DropdownMenuLabel>
        {p.models.map(id => <DropdownMenuRadioItem key={id} value={id} textValue={id}
          onSelect={() => select({provider:p.slug,model:id})}>
          <span className="truncate" title={id}>{id}</span>
        </DropdownMenuRadioItem>)}
      </DropdownMenuRadioGroup>)}
      {!groups.length && <p role="status" className="px-2 py-2 text-xs text-muted-foreground">
        {term ? '没找到匹配的模型' : '请先在设置中配置提供方'}
      </p>}
    </div>}
    <DropdownMenuSeparator />
    <div className="px-1 pb-1">
      {failed && <DropdownMenuItem disabled={reading} onSelect={e => { e.preventDefault(); refresh() }}>重新读取</DropdownMenuItem>}
      <DropdownMenuItem onSelect={() => navigate(SETTINGS_ROUTE + '?tab=providers&pview=keys')}>
        <Settings2 aria-hidden="true" size={14} /> 管理模型提供方
      </DropdownMenuItem>
    </div>
  </>
}

export function CloudModelPicker({mainId, disabled = false}: {
  mainId?: string; disabled?: boolean
}) {
  const {key, catalog} = useCloudModelOptions(true, mainId)
  const busy = useIsMutating({mutationKey:key}, queryClient) > 0
  const active = catalog.data
  const current = catalog.isError ? undefined : active?.providers.find(p => p.slug === active.provider)
  const assignment = useMutation({
    mutationKey: key,
    mutationFn: (choice: Choice) => setMainModelAssignment(choice),
    retry: false,
    onError: (error) => {
      if (error instanceof Error && error.message.includes('取消')) return
      notify({kind:'error', message:'未收到切换确认，已重新请求云端默认模型。'})
    },
    // Even a lost reply may follow a committed change. Re-read, never replay.
    onSettled: reconcileCloudModel
  }, queryClient)
  const select = (choice: Choice) => {
    if (queryClient.isMutating({mutationKey:key}) || catalog.isError || !active) return
    if (choice.provider === active.provider && choice.model === active.model) return
    assignment.mutate(choice)
  }
  const label = catalog.isError ? '模型未同步' : active?.model || '云端模型'
  return <div className="pa-cloud-model" role="group" aria-label="云端默认模型" aria-busy={busy}
    data-xt-model-surface={mainId ? 'main' : 'child'}>
    <ModelPill compact={false} disabled={busy || disabled} model={{
      model:label, provider:current?.name || '云端默认', canSwitch:true,
      modelMenuContent:<CloudModelMenu catalog={active} failed={catalog.isError} reading={catalog.isFetching}
        refresh={catalog.refetch} select={select} />
    }} />
  </div>
}
