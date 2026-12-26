import {app,BrowserWindow,ipcMain,safeStorage} from 'electron'
import {randomUUID} from 'node:crypto'
import {readFile} from 'node:fs/promises'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {createOwnerSession} from './owner-session.mjs'

const url=new URL('./owner.html',import.meta.url).href
const indexURL=new URL('./dist/index.html',import.meta.url).href
let account, loginWindow, preferences, starting, next, shuttingDown=false, inflight=false
function windowFor(parent){
  const w=new BrowserWindow({
    width:parent?470:454,height:parent?592:598,minWidth:380,minHeight:455,
    title:parent?'小团账号':'登录小团',icon:join(process.resourcesPath,'icon.ico'),show:false,autoHideMenuBar:true,
    backgroundColor:'#ffffff',maximizable:false,fullscreenable:false,
    ...(parent?{parent,modal:true}:{}),
    webPreferences:{
      preload:fileURLToPath(new URL('./owner-preload.cjs',import.meta.url)),
      partition:'xt-owner-'+randomUUID(),sandbox:true,contextIsolation:true,
      nodeIntegration:false,devTools:false,webSecurity:true,spellcheck:false
    }
  })
  w.setMenu(null)
  w.webContents.setWindowOpenHandler(()=>({action:'deny'}))
  w.webContents.on('will-navigate',event=>event.preventDefault())
  w.webContents.session.setPermissionRequestHandler((_wc,_permission,cb)=>cb(false))
  w.webContents.session.setPermissionCheckHandler(()=>false)
  w.once('ready-to-show',()=>{if(!w.isDestroyed()){w.show();w.focus()}})
  w.loadURL(url).catch(()=>{if(!w.isDestroyed())w.destroy()})
  return w
}
export function ownerActive(){return !!account?.active() && !shuttingDown}
export function ownerCredentials(){
  if(!account||!account.active()||shuttingDown)throw Error('请先登录小团')
  return account.token()
}
export function ownerPrimaryReady(contents){
  const login=loginWindow
  if(!login)return
  loginWindow=null
  if(!login.isDestroyed())login.destroy()
}
const devicesURL='pa-cloud://api/v1/security/status'
async function devices(transport){
  const result=await transport.product(devicesURL,'GET')
  const status=result.body
  if(result.status!==200||!status?.enabled||!Array.isArray(status.devices))throw Error()
  return status.devices.filter(d=>d.active===true && typeof d.id==='string').map(d=>({
    id:d.id,here:d.id===status.device_id,phone:/^android-[a-f0-9]{12}$/.test(d.id)
  }))
}
export async function startOwner(transport,trustedPrimary){
  if(starting)return starting
  starting=new Promise(resolve=>{next=resolve})
  const profile=app.getPath('userData')
  const config=JSON.parse((await readFile(process.env.PA_PLATFORM_CONFIG||join(profile,'gateway-client.json'),'utf8')).replace(/^\uFEFF/,''))
  function restart(){
    if(shuttingDown)return
    shuttingDown=true
    transport.close()
    app.exit(42)
  }
  account=createOwnerSession({profile,config,secure:safeStorage,expired:()=>{
    if(!shuttingDown)void account.forget().catch(()=>{}).finally(restart)
  }})
  ipcMain.handle('xt-account:open',event=>{
    if(!trustedPrimary(event,indexURL)||!account.active()||shuttingDown)return
    const parent=BrowserWindow.fromWebContents(event.sender)
    if(!parent)return
    if(preferences && !preferences.isDestroyed())return preferences.focus()
    preferences=windowFor(parent)
    preferences.on('closed',()=>{preferences=null})
  })
  let initialError=''
  ipcMain.handle('xt-account:request',async(event,action,data={})=>{
    const win=BrowserWindow.fromWebContents(event.sender)
    if(!win || (win!==loginWindow&&win!==preferences) || event.senderFrame!==event.sender.mainFrame ||
       event.senderFrame.url!==url||shuttingDown)return {error:403}
    const login=win===loginWindow
    if(action==='screen')return {login,initialError}
    if(inflight)return {error:429}
    inflight=true
    try{
      if(login){
        if(action!=='login'||account.active())return {error:403}
        await account.login(data.login,data.password,data.remember)
        if(!win.isDestroyed())win.hide()
        next(true)
        return {ok:true}
      }
      if(action==='logout'){
        await account.logout()
        restart()
        return {ok:true}
      }
      if(!account.active())return {error:401}
      if(action==='password'){
        await account.password(data.old,data.next)
        restart()
        return {ok:true}
      }
      if(action==='devices')return {rows:await devices(transport)}
      if(action==='revoke'){
        const current=await devices(transport)
        if(!current.some(row=>row.id===data.id&&!row.here&&row.phone))return {error:403}
        const result=await transport.product('pa-cloud://api/v1/security/controls','POST',
          JSON.stringify({action:'revoke_device',target_id:data.id,operation_id:randomUUID()}))
        if(result.status!==200)return {error:503}
        const rows=await devices(transport)
        if(rows.some(row=>row.id===data.id))return {error:503}
        return {rows}
      }
      return {error:403}
    }catch(err){return {error:err.status||503}}
    finally{inflight=false}
  })
  try{
    if(await account.resume()){next(true);return starting}
  }catch{initialError='自动登录未完成，请检查连接或手动登录。'}
  loginWindow=windowFor()
  loginWindow.on('closed',()=>{if(!account.active()&&!shuttingDown)app.exit(0)})
  return starting
}
