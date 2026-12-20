// Optional first-party web window. Uses its own registered Windows profile.
// No device token, private key or one-time login code is placed in a URL.
import {app, dialog, safeStorage, shell} from 'electron'
import {readFile} from 'node:fs/promises'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {createClient} from './client.mjs'
import {deviceCredentials} from './device.mjs'
import {startTrialWeb} from './web-trial.mjs'

export async function runWeb(profile) {
  let server,code=0
  try {
    await app.whenReady()
    const file=process.env.PA_PLATFORM_CONFIG || join(profile,'gateway-client.json')
    const cfg=JSON.parse((await readFile(file,'utf8')).replace(/^\uFEFF/,''))
    if(process.argv.includes('--pa-mvp-web')){
      if(cfg.url!=='https://127.0.0.1:37143'||cfg.deviceLogin!=='https://127.0.0.1:37146/v1/device/token'
          ||cfg.pairingFile||cfg.oidc||cfg.testTokenFile)throw Error('Registered web client required')
      // Distinct loopback listeners let the web and desktop lifetimes differ.
      cfg.url='https://127.0.0.1:37153'
      cfg.deviceLogin='https://127.0.0.1:37156/v1/device/token'
    }
    const token=deviceCredentials(cfg,{profile,secure:safeStorage})
    const ca=await readFile(cfg.ca)
    await token()
    server=await startTrialWeb({
      staticRoot:fileURLToPath(new URL('./web',import.meta.url)),pairing:true,
      makeClient:onChange=>createClient({url:cfg.url,ca,batch:cfg.batch===true,token,onChange})
    })
    app.once('before-quit',()=>server.close())
    await shell.openExternal(server.origin)
    await dialog.showMessageBox({
      type:'info',title:'Personal Agent · 网页内测',
      message:'本机一次性登录码　'+server.loginCode,
      detail:'请在 2 分钟内输入登录码，仅用于 '+server.origin+' 。\n登录后可将本窗口最小化。结束浏览后点击下方按钮断开网页连接。',
      buttons:['断开网页连接'],defaultId:0,cancelId:0,noLink:true
    })
  } catch {
    code=1
    dialog.showErrorBox('网页未连接','请先登记网页设备，再检查内测连接与登录服务。')
  } finally {
    server?.close()
    app.exit(code)
  }
}
