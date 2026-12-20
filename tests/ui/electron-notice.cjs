// Run against a patched, isolated apps/desktop checkout. No SSH, real account, or gateway.
const fs = require('node:fs')
const path = require('node:path')
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const root = path.resolve(process.argv[2])
const exe = path.resolve(process.argv[3])
const qa = fs.mkdtempSync(path.join(root, 'pa-notice-'))
const app = path.join(qa, 'app')
const product = path.resolve(__dirname, '../../desktop')
fs.mkdirSync(app)
for (const f of ['cloud-entry.mjs', 'cloud-bootstrap.mjs', 'cloud-build.mjs']) fs.copyFileSync(path.join(product, f), path.join(app, f))
const write = (name, data) => fs.writeFileSync(path.join(qa, name), data)
write('app/package.json', JSON.stringify({ name: 'pa-notice-test', version: '1.0.0', main: 'cloud-entry.mjs' }))
write(
  'index.html',
  '<!doctype html><meta charset="utf-8"><div id="root"></div><script type="module" src="./probe.tsx"></script>'
)
write(
  'probe.tsx',
  `
import {createRoot} from 'react-dom/client'
import {useRef} from 'react'
import {MemoryRouter} from 'react-router'
import {ChildResults} from '@/app/cloud-results'
import {publishDirectory,readOnOpen,directorySessions,$directory,$resultAnchor} from '@/app/cloud-inbox'
import {nativeCommand} from '@/app/cloud-native-turn'
function Transcript() {
 const viewport=useRef(null)
 return <div ref={viewport}><ChildResults viewport={viewport} cid="trip" latest={7} lastRead={7}/></div>
}
const root=createRoot(document.getElementById('root'))
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))
async function check(){
 const publish=(seq,read)=>publishDirectory({cursor:seq+read,main_id:'main',recent_ids:['trip'],pinned_ids:[],
 conversations:[{id:'trip',title:'差旅',summary:'',archived:false,read_seq:read,latest_result_seq:seq,unread:seq>read}]},{trip:'native-trip'})
 const unread=()=>directorySessions($directory.get(),new Map()).recent[0].cloudResultUnread
 publish(7,0)
 const preview=unread()
 const start=performance.now()
 readOnOpen('trip')
 const clicked=unread(), elapsed=performance.now()-start
 publish(8,0)
 const newer=unread()
 for (let i=0;i<2;i++){
   $resultAnchor.set({cid:'trip',recordId:'n'})
   root.render(<MemoryRouter key={i}><Transcript/></MemoryRouter>)
   for(let j=0;j<120 && ($resultAnchor.get() || !document.body.innerText.includes('延后两小时'));j++) await wait(50)
   if(document.querySelectorAll('[data-pa-record="n"]').length!==1 || !document.body.innerText.includes('预算提醒全文') ||
     !document.body.innerText.includes('延后两小时') || $resultAnchor.get()) throw Error('notice or anchor missing: '+document.body.innerText)
 }
 await nativeCommand('native_turn','native-trip','t-1','请跟进差旅预算')
 await wait(5100)
 publish(8,7)
 return {preview,clicked,elapsed,newer,afterOldReceipt:unread()}
}
window.probe=check().catch(e=>({error:String(e)}))
`
)
write(
  'vite.probe.mjs',
  `
import {build} from 'vite'
import path from 'node:path'
const here=import.meta.dirname
await build({configFile:path.resolve('vite.config.ts'),root:here,publicDir:false,build:{outDir:path.join(here,'app/dist'),manifest:false}})
`
)
const build = spawnSync(process.execPath, [path.join(qa, 'vite.probe.mjs')], {
  cwd: root,
  windowsHide: true,
  encoding: 'utf8',
  timeout: 180000
})
if (build.status !== 0) throw Error((build.stderr + build.stdout).slice(-1800))
write(
  'app/dist/preload.cjs',
  `const {contextBridge,ipcRenderer}=require('electron')
contextBridge.exposeInMainWorld('personalAgentCloud',{request:(url,options)=>ipcRenderer.invoke('pa-cloud:request',url,options)})`
)
write(
  'app/dist/electron-main.mjs',
  `
import {app,BrowserWindow,protocol} from 'electron'
import {fileURLToPath} from 'node:url'
import {writeFileSync} from 'node:fs'
import {cloudTransport,setCloudPrimary} from '../cloud-bootstrap.mjs'
protocol.registerSchemesAsPrivileged([{scheme:'pa-cloud',privileges:{standard:true,secure:true,supportFetchAPI:true}}])
app.whenReady().then(async()=>{
 const win=new BrowserWindow({show:false,webPreferences:{preload:fileURLToPath(new URL('./preload.cjs',import.meta.url))}})
 setCloudPrimary(win.webContents)
 const log=[]
 win.webContents.on('console-message',(_,details)=>{if(details.level==='error')log.push(details.message)})
 let pages=0,reads=0,turns=0
 cloudTransport.product=async(url,method,body)=>{
  const item={id:'n',role:'assistant',kind:'assistant_notice',conversation_id:'trip',created_at:'2026-12-01T00:00:00Z',text:'预算提醒全文',result_seq:7}
  if(url.includes('/timeline?')){pages++;return {status:200,body:{items:[item],cursor:1,has_more:url.includes('after=0&')}}}
  if(url.endsWith('/read')){reads++;await new Promise(r=>setTimeout(r,5000));return {status:200,body:{}}}
  if(url.endsWith('/assistant')) return {status:200,body:{deliveries:[{id:'n',cid:'trip',item_id:'i'}],items:[{id:'i',cid:'trip',status:'active'}]}}
  if(url.endsWith('/native/bindings')) return {status:200,body:{bindings:{trip:'native-trip'}}}
  if(url.endsWith('/commands')&&JSON.parse(body).action==='native_turn'){turns++;return {status:200,body:{}}}
  return {status:404,body:{}}
 }
 let result
 try{await win.loadFile(fileURLToPath(new URL('./index.html',import.meta.url)));result=await win.webContents.executeJavaScript('window.probe')}
 catch(e){result={error:String(e)}}
 writeFileSync(new URL('../result.json',import.meta.url),JSON.stringify({result,pages,reads,turns,log}))
 app.quit()
})
`
)
const run = spawnSync(exe, [app, '--user-data-dir=' + path.join(qa, 'profile'), '--disable-gpu'], {
  cwd: qa,
  windowsHide: true,
  encoding: 'utf8',
  timeout: 50000,
  env: { ...process.env, HERMES_HOME: path.join(qa, 'home'), HERMES_DESKTOP_USER_DATA_DIR: path.join(qa, 'profile') }
})
if (run.status !== 0) throw Error(run.stderr || String(run.error))
const data = JSON.parse(fs.readFileSync(path.join(app, 'result.json')))
console.log(JSON.stringify(data))
assert.equal(data.result?.preview, true)
assert.equal(data.result.clicked, false)
assert.equal(data.result.newer, true)
assert.equal(data.result.afterOldReceipt, true)
assert.ok(data.result.elapsed < 150)
// Clearing the resolved anchor can also revalidate the two-page timeline.
assert.ok(data.pages >= 4 && data.pages % 2 === 0)
assert.equal(data.reads, 1)
assert.equal(data.turns, 1)
assert.deepEqual(data.log, [])
