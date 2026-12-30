import { useStore } from '@nanostores/react'
import { useQuery } from '@tanstack/react-query'
import { atom } from 'nanostores'
import { useEffect, useState } from 'react'
import { getGlobalModelOptions } from '@/hermes'
import { queryClient } from '@/lib/query-client'
import { $activeProfile } from '@/store/profile'
import { $connection } from '@/store/session'
import { $cloudWorkspaceId } from './cloud-model-scope'

const $inactiveProfile = atom('')

// The cloud computer owns the default. Both readers follow Settings' existing
// model-options invalidation, but cannot display a different account's cache.
export function useCloudModelOptions(enabled: boolean, mainId?: string, profile?: string) {
  const connection = useStore($connection)
  const active = useStore(enabled && profile == null ? $activeProfile : $inactiveProfile)
  const workspaceId = useStore($cloudWorkspaceId)
  const key = ['model-options', 'cloud-default', connection?.connectionId, connection?.baseUrl,
    profile ?? active, mainId ?? workspaceId]
  const catalog = useQuery({
    queryKey: key,
    enabled,
    queryFn: async () => {
      const result = await getGlobalModelOptions({explicitOnly:true}, profile)
      if (!result?.model || !result.provider || !Array.isArray(result.providers)) throw Error('模型目录不可用')
      return {...result, model:result.model, provider:result.provider}
    },
    staleTime: 0, retry: false, refetchOnWindowFocus: true, refetchOnReconnect: true,
    // Another device can change the default while this conversation stays open.
    refetchInterval: enabled ? 30_000 : false, refetchIntervalInBackground: false
  }, queryClient)
  return {key, catalog}
}

type ModelDraft = { scope: string; provider: string; model: string }

// The native settings panel can outlive a switch on a different device.
// Only a deliberate edit gets its own value. Never present that edit as saved.
export function useCloudModelDraft(enabled: boolean, profile?: string) {
  const {key, catalog} = useCloudModelOptions(enabled, undefined, profile)
  const scope = JSON.stringify(key)
  const [draft, edit] = useState<ModelDraft>()
  const current = enabled && !catalog.isError ? catalog.data : undefined
  const local = enabled && draft?.scope === scope ? draft : undefined
  const matched = !!(local && current && local.provider === current.provider && local.model === current.model)
  useEffect(() => {
    if (draft && (!local || matched)) edit(undefined)
  }, [draft, local, matched])
  const value = local ?? current
  return {
    enabled, current, value,
    dirty: !!local && !matched,
    reading: catalog.isFetching,
    refresh: catalog.refetch,
    chooseProvider(provider: string) {
      if (current && provider !== value?.provider) edit({scope, provider, model: ''})
    },
    chooseModel(model: string) {
      if (current && value?.provider) edit({scope, provider: value.provider, model})
    }
  }
}

export async function reconcileCloudModel() {
  await queryClient.invalidateQueries({queryKey: ['model-options']})
}
