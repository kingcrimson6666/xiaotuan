import { app, shell, safeStorage } from 'electron'
import { join } from 'node:path'
import { readFile } from 'node:fs/promises'
import { createClient } from './client.mjs'
import { credentials } from './login.mjs'

let instance, loading, closed = false
async function start() {
  await app.whenReady()
  const profile = app.getPath('userData')
  const file = process.env.PA_PLATFORM_CONFIG || join(profile, 'gateway-client.json')
  const config = JSON.parse((await readFile(file, 'utf8')).replace(/^\uFEFF/, ''))
  const ca = config.ca ? await readFile(config.ca) : undefined
  if (closed) throw Error('客户端已关闭')
  instance = createClient({
    url:config.url, ca, batch:config.batch === true,
    pairingCode:config.pairingFile ? async () => (await readFile(config.pairingFile,'utf8')).trim() : undefined,
    token:credentials(config,{ open:url => shell.openExternal(url), secure:safeStorage, profile }),
    onChange(info) { if (primaryContents && !primaryContents.isDestroyed()) primaryContents.send('pa-cloud:change',info) }
  })
  return instance
}
function get() { return instance || (loading ||= start().finally(() => { loading = undefined })) }
export const cloudTransport = {
  async product(raw,method,body) { return (await get()).product(productRoute(raw,method),method,body) },
  async descriptor() { return (await get()).descriptor() },
  async ticket(endpoint,purpose) { return (await get()).ticket(endpoint,purpose) },
  close() { closed = true; instance?.close() }
}
