"""Add trusted, device-bound management to a staged cloud desktop (no device material)."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

SOURCE = Path(__file__).resolve().parent


def build_speech(app,meta):
    if os.name!="nt":
        return
    root=Path(os.environ["SystemRoot"])/"Microsoft.NET"
    reference=next((root/"assembly/GAC_MSIL/System.Speech").glob("v4.0_*/System.Speech.dll"))
    exe=app/"native-speech.exe"
    subprocess.run([root/"Framework64/v4.0.30319/csc.exe","/nologo","/optimize+","/target:exe",
                    "/platform:x64","/reference:"+str(reference),"/out:"+str(exe),SOURCE/"native-speech.cs"],
                   creationflags=subprocess.CREATE_NO_WINDOW,check=True,timeout=40)
    meta["sha256"][exe.name]=hashlib.sha256(exe.read_bytes()).hexdigest()
    meta["capabilities"].append("windows-speech-v1")


def install(app, meta, patch):
    if "owner-native-v1" in meta["capabilities"]:
        raise ValueError("Owner controls already applied")
    actions = SOURCE.parents[1] / "security/native_actions.json"
    main = app / "dist/electron-main.mjs"
    boot = app / "cloud-bootstrap.mjs"
    build_speech(app,meta)
    for src in [SOURCE / "native-owner.mjs", SOURCE / "native-local.mjs", SOURCE / "native-local.py",
                SOURCE / "native-speech.mjs", SOURCE / "native-transfer.mjs", actions]:
        shutil.copy2(src, app / src.name)
        meta["sha256"][src.name] = hashlib.sha256(src.read_bytes()).hexdigest()
    patch(boot, "import { ownerCredentials } from './owner-window.mjs'",
          """import { ownerCredentials, ownerActive } from './owner-window.mjs'
import { app as machineApp, BrowserWindow as ControlWindow, dialog as controlDialog } from 'electron'
import { createOwnerControls } from './native-owner.mjs'
import { createLocalModels } from './native-local.mjs'
import { speech as nativeSpeech, stopSpeech } from './native-speech.mjs'
import { createTransfers } from './native-transfer.mjs'
machineApp.once('before-quit',stopSpeech)
let machine
let transfers
async function confirmNative({title,detail,accept,local}){
  if(!primaryContents || primaryContents.isDestroyed() || !ownerActive())return false
  const parent=ControlWindow.fromWebContents(primaryContents)
  if(!parent || parent.isDestroyed() || !parent.isVisible())return false
  const result=await controlDialog.showMessageBox(parent,{
    type:'question',title:local?'小团 · 本机授权':'小团 · 云端授权',message:title,detail,
    buttons:['取消',accept || '仅允许这一次'], defaultId:0,cancelId:0, noLink:true
  })
  return result.response===1 && ownerActive() && !parent.isDestroyed()
}""")
    patch(boot, "token:ownerCredentials(),", """token:ownerCredentials(),
    controls:createOwnerControls({config,secure:safeStorage,profile,confirm:confirmNative,isActive:ownerActive}),""")
    patch(boot, "export const cloudTransport = {",
          """export const cloudTransport = {
  async nativeOwner(op){return (await get()).nativeOwner(op)},
  async nativeTransfer(action,path){
    if(!transfers){
      transfers=createTransfers({dialog:controlDialog,parent:()=>ControlWindow.fromWebContents(primaryContents),
        active:()=>ownerActive() && primaryContents && !primaryContents.isDestroyed() &&
          ControlWindow.fromWebContents(primaryContents)?.isVisible()===true,
        owner:op=>cloudTransport.nativeOwner(op),confirm:confirmNative,documents:machineApp.getPath('documents')})
    }
    return transfers(action,path)
  },
  async nativeMachine(request) {
    if(!ownerActive())throw Error('请先登录小团。')
    if(request.path.startsWith('/api/audio/'))return nativeSpeech(request,ownerActive)
    if(!machine){
      machine=createLocalModels({base:process.env.LOCALAPPDATA,data:machineApp.getPath('userData'),
        isActive:ownerActive,confirm:confirmNative})
      machineApp.once('before-quit',()=>machine.close())
    }
    return machine.request(request)
  },""")
    patch(boot, 'close() { closed = true; instance?.close() }',
          'close() { closed = true; stopSpeech(); machine?.close(); instance?.close() }')
    hook = 'ipcMain17.handle("hermes:saveGatewayFile", (_event, payload) => saveGatewayFile(payload));'
    patch(main,hook,"""ipcMain17.handle("hermes:saveGatewayFile", (_event, payload) => {
      if (!xtTrustedPrimary(_event, new URL('./index.html',import.meta.url).href) ||
          (payload?.connectionId && payload.connectionId!=='local') ||
          (payload?.profile && !['current','default'].includes(payload.profile)))
        throw Error('请选择当前小团云端工作区。')
      return cloudTransport.nativeTransfer('download',payload?.path)
    });""")
    hook = 'ipcMain17.handle("hermes:api", async (_event, request3) => {'
    patch(main, hook, hook + """
      if (request3 && typeof request3.path === 'string' && request3.path.startsWith('/api/')) {
        const {operation} = await import('../native-owner.mjs')
        const localMachine=request3.path.startsWith('/api/local-models/') || request3.path.startsWith('/api/audio/')
        const transfer=['/api/desktop/upload','/api/desktop/download'].includes(request3.path)
        const op = (localMachine||transfer) ? null : operation(request3)
        if(op || localMachine || transfer) {
          if(!xtTrustedPrimary(_event, new URL('./index.html',import.meta.url).href))
            throw Error('请在小团主窗口中操作。')
          const selected=apiRequestRegistryConnectionId(request3)
          if(selected && selected !== 'local') throw Error('请选择当前小团工作区。')
          if(transfer){
            if(request3.method!=='POST'||(request3.profile&&!['current','default'].includes(request3.profile)))
              throw Error('请在当前工作区传输文件。')
            return cloudTransport.nativeTransfer(request3.path.slice('/api/desktop/'.length),request3.body?.path)
          }
          return localMachine ? cloudTransport.nativeMachine(request3) : cloudTransport.nativeOwner(op)
        }
      }""")
    preload = app / "dist/electron-preload.js"
    patch(preload, "restrictedRelay: true,", "restrictedRelay: true,\n  nativeManagement: true,")
    meta["capabilities"].append("owner-native-v1")
    meta["capabilities"].append("local-models-v1")
    meta["capabilities"].append("workspace-transfer-v1")
