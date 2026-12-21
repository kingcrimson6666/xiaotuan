'use strict'
const el=id=>document.getElementById(id)
const api=window.owner
let busy=false, confirmed, cancelTo='account'
function message(text=''){el('notice').textContent=text}
function display(name,focus) {
  for(const part of document.querySelectorAll('section'))part.hidden=part.id!==name
  document.title=name==='login'?'登录小团':'小团账号'
  for(const input of document.querySelectorAll('input[type=password]'))input.value=''
  message()
  if(focus)el(focus).focus()
}
async function run(job,success) {
  if(busy)return
  busy=true
  message()
  const buttons=document.querySelectorAll('button')
  for(const b of buttons)b.disabled=true
  try{
    const res=await job()
    if(res?.error){
      const text={400:'请检查输入内容，密码长度为 6 至 128 个字符。',401:'账号或密码不正确，请重新输入。',
        403:'这台电脑的设备授权不可用，请检查设备登记。',409:'新密码不能和当前密码相同。',
        422:'当前密码不正确。',429:'尝试次数过多，请等一分钟再试。'}
      message(text[res.error]||'暂时无法连接云电脑，请检查网络后重试。')
    }else success?.(res)
  }catch{message('连接中断，请重新打开小团。')}
  finally{busy=false;for(const b of buttons)b.disabled=false}
}
el('signin').onsubmit=e=>{
  e.preventDefault()
  if(busy)return
  if(!el('alias').value.trim()){message('请输入手机号或邮箱。');return}
  const btn=e.target.querySelector('button')
  btn.textContent='正在登录…'
  run(()=>{
    const promise=api.login(el('alias').value.trim(),el('secret').value,el('keep').checked)
    el('secret').value=''
    return promise
  }).finally(()=>{btn.textContent='登录';el('secret').focus()})
}
el('change').onsubmit=e=>{
  e.preventDefault()
  if(el('fresh').value!==el('repeat').value){message('两次输入的新密码不一致。');return}
  const n=[...el('fresh').value.normalize()].length
  if(n<6||n>128){message('请输入 6 至 128 个字符的新密码。');return}
  run(()=>api.password(el('old').value,el('fresh').value))
}
function confirmAction(title,note,action,back,fn){
  cancelTo=back;confirmed=fn
  el('question').textContent=title;el('note').textContent=note;el('yes').textContent=action
  display('confirm','no')
}
function showDevices({rows}){
  display('devices')
  const list=el('list')
  list.replaceChildren()
  if(!rows.length)list.textContent='没有已授权设备'
  for(const item of rows){
    const line=document.createElement('div')
    line.className='device'
    const label=document.createElement('div')
    label.textContent=item.here?'Windows 电脑':item.phone?'Android 手机':item.id==='web-a'?'网页版':'已授权设备'
    const sub=document.createElement('small')
    sub.textContent=item.here?'当前设备':item.phone?'设备尾号 '+item.id.slice(-6):item.id
    label.append(sub);line.append(label)
    if(item.phone&&!item.here){
      const btn=document.createElement('button');btn.textContent='撤销'
      btn.onclick=()=>confirmAction('撤销这台手机的授权？','设备尾号 '+item.id.slice(-6)+'。手机将无法继续同步。云端会话保留。','撤销授权','devices',
        ()=>run(()=>api.revoke(item.id),showDevices))
      line.append(btn)
    }
    list.append(line)
  }
}
for(const b of document.querySelectorAll('.back'))b.onclick=()=>display('account')
el('edit').onclick=()=>display('password','old')
el('leave').onclick=()=>confirmAction('退出这台电脑？','小团将返回登录页。云端历史和其他设备的登录状态会保留。','退出登录','account',()=>run(()=>api.logout()))
el('yes').onclick=()=>confirmed?.()
el('no').onclick=()=>display(cancelTo)
el('manage').onclick=el('refresh').onclick=()=>run(()=>api.devices(),showDevices)
api.screen().then(data=>{
  display(data.login?'login':'account',data.login?'alias':null)
  if(data.login)message(data.initialError)
}).catch(()=>message('无法打开账号服务，请重新启动小团。'))
