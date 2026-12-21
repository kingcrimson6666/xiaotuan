const {contextBridge,ipcRenderer}=require('electron')
contextBridge.exposeInMainWorld('owner',{
  screen:()=>ipcRenderer.invoke('xt-account:request','screen'),
  login:(login,password,remember)=>ipcRenderer.invoke('xt-account:request','login',{login,password,remember}),
  logout:()=>ipcRenderer.invoke('xt-account:request','logout'),
  password:(old,next)=>ipcRenderer.invoke('xt-account:request','password',{old,next}),
  devices:()=>ipcRenderer.invoke('xt-account:request','devices'),
  revoke:id=>ipcRenderer.invoke('xt-account:request','revoke',{id})
})
