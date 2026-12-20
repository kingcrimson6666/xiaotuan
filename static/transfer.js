// Shared by the web app and the isolated Electron renderer. The only file
// capability sent in a draft is the opaque upload ID, never local paths/bytes.
(() => {
  const chunk = 49152, max = 1024 * 1024
  async function digest(bytes) {
    const sum = await crypto.subtle.digest('SHA-256', bytes)
    return Array.from(new Uint8Array(sum), b => b.toString(16).padStart(2, '0')).join('')
  }
  function check(ok) { if (!ok) throw new Error('文件校验失败，请重新选择文件。') }
  async function upload(api, file, progress = () => {}) {
    if (!/\.(csv|txt|md)$/i.test(file.name) || !file.size || file.size > max)
      throw new Error('请选择不超过 1 MiB 的 TXT、Markdown 或 CSV 文件。')
    const data = new Uint8Array(await file.arrayBuffer())
    try { new TextDecoder('utf-8', {fatal:true}).decode(data) }
    catch { throw new Error('请将文件另存为 UTF-8 编码后重试。') }
    const id = crypto.randomUUID()
    let fileId
    for (let offset=0; offset < data.length; offset+=chunk) {
      const block = data.subarray(offset, offset+chunk)
      const payload = {id, name:file.name, offset, size:file.size, data:btoa(String.fromCharCode(...block))}
      const saved = await api('tools/upload',payload)
      check(saved && /^[a-f0-9]{32}$/.test(saved.id) && (!fileId || fileId === saved.id))
      check(saved.offset === offset+block.length)
      fileId = saved.id
      progress(Math.round(100*saved.offset/data.length))
      if (saved.offset === data.length) check(saved.ready && saved.sha256 === await digest(data))
    }
    return fileId
  }
  async function download(api, file) {
    check(/^[a-f0-9]{32}$/.test(file.id) && Number.isInteger(file.size) && file.size>0 && file.size<=max)
    check(/^[^\\/\x00-\x1f:]+[.](?:txt|md)$/i.test(file.name))
    const data = new Uint8Array(file.size)
    for (let offset=0; offset < data.length; offset+=chunk) {
      const part = await api('tools/files/'+file.id+'?offset='+offset)
      check(part.offset===offset && part.id===file.id && part.size===file.size && part.sha256===file.sha256)
      const block = Uint8Array.from(atob(part.data), c=>c.charCodeAt(0))
      check(block.length===Math.min(chunk,file.size-offset))
      data.set(block,offset)
    }
    check(await digest(data) === file.sha256)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([data],{type:'text/plain;charset=utf-8'}))
    link.download = file.name
    link.click()
    setTimeout(()=>URL.revokeObjectURL(link.href), 30000)
  }
  const names={
    outlook_self:['Outlook 测试邮件','批准并发送一次','将向已登记的本人邮箱真实发送一封邮件，含下列附件。受理后仍需核对收件箱。'],
    trial_self:['站内邮件演练','批准演练一次','只写入隔离测试收件端，不会向外部邮箱发送。'],
    form_trial:['测试表单','批准并提交一次','只提交下列标题和摘要到指定测试站点，不附带原始报告。'],
    mock_mail:['模拟邮件','批准一次','核对收件人和正文。模拟审批只生成回执，不会实际发信。']
  }
  function delivery(id='mock_mail') {
    const key=id||'mock_mail'
    const item=Object.hasOwn(names,key) ? names[key] : null
    return item ? {id:key,label:item[0],confirm:item[1],hint:item[2]} : null
  }
  function loginLink(value) {
    const u=new URL(value)
    const q=u.searchParams
    const required=['client_id','scope','redirect_uri','response_type','response_mode','prompt','code_challenge','code_challenge_method','nonce','state']
    if (u.origin!=='https://login.microsoftonline.com'||u.username||u.password||u.hash||
        u.pathname!=='/consumers/oauth2/v2.0/authorize'||q.size!==required.length||
        !required.every(k=>q.getAll(k).length===1)||q.get('response_type')!=='code'||q.get('response_mode')!=='query'||
        q.get('redirect_uri')!=='http://localhost:48654/pa/outlook/return'||q.get('code_challenge_method')!=='S256'||
        q.get('scope')!=='openid email offline_access https://graph.microsoft.com/Mail.Send'||
        q.get('prompt')!=='select_account'||!(/^[a-f0-9-]{36}$/).test(q.get('client_id'))||
        !['code_challenge','nonce','state'].every(k=>/^[a-zA-Z0-9_-]{43}$/.test(q.get(k))))
      throw new Error('授权地址或权限与设置不符，已停止连接。')
    return u.href
  }
  // The same native dialog serves the desktop composer and the web client.
  function choose(api, signal) {
    if (signal?.aborted || document.querySelector('dialog.pa-library[open]')) return Promise.resolve(null)
    return new Promise(resolve => {
      function node(tag, label, css) {
        const el=document.createElement(tag)
        if (label!=null) el.textContent=label
        if (css) el.className=css
        return el
      }
      function btn(label, click, css) {
        const el=node('button',label,css)
        el.type='button'
        el.addEventListener('click',click)
        return el
      }
      const sheet=node('dialog',null,'pa-library')
      sheet.setAttribute('aria-label','工作区文件')
      const heading=node('header')
      const list=node('div',null,'pa-library-list')
      const status=node('p')
      status.setAttribute('role','status')
      const close=btn('×',()=>finish(null),'pa-library-close')
      close.setAttribute('aria-label','关闭工作区')
      heading.append(node('h2','工作区'),close)
      const info=node('p','选一个文件用于本轮对话。发送后，所选内容可供云端模型分析。')
      const hint=node('p','本设备上传的原件默认保留 24 小时。生成的报告可在你的其他设备上继续使用。','pa-library-hint')
      sheet.append(heading,info,list,status,hint)
      let busy=false, done=false, sequence=0
      function cancel(){ finish(null) }
      function finish(file){
        if (done) return
        done=true
        signal?.removeEventListener('abort',cancel)
        if(sheet.open) sheet.close()
        sheet.remove()
        resolve(file)
      }
      function showError(){
        status.replaceChildren(document.createTextNode('工作区暂时不可用。'),btn('重试',()=>void show(0)))
      }
      async function retain(f){
        if (busy || done) return
        busy=true
        status.textContent='正在更新…'
        try {
          await api('tools/library',{file_id:f.id,sha256:f.sha256,pinned:!f.pinned})
          if (!done) {
            busy=false
            await show(0)
          }
        } catch {
          if (!done) showError()
        } finally { busy=false }
      }
      function row(f){
        const item=node('div',null,'pa-library-entry')
        const pick=btn(null,()=>{ if(!busy) finish(f) },'pa-library-pick')
        const meta=node('span')
        const date = new Date(f.created*1000)
        const stamp = date.toLocaleString('zh-CN',{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})
        const type = f.kind==='report' ? '报告' : f.pinned ? '保留的原件' : '上传文件'
        const size = f.size < 1024 ? f.size+' B' : Math.ceil(f.size/1024)+' KB'
        meta.append(node('strong',f.name),node('small',type+' · '+size+' · '+stamp))
        pick.append(node('span',f.name.split('.').pop().toUpperCase(),'pa-library-format'),meta)
        pick.title='本轮使用 '+f.name
        item.append(pick)
        if (f.kind==='input') {
          const toggle=btn(f.pinned?'取消保留':'保留',()=>void retain(f),'pa-library-keep')
          toggle.title=f.pinned?'恢复从上传起算的 24 小时时限，已到期的文件会从列表中移除':'保留在本设备的工作区，方便以后使用'
          toggle.setAttribute('aria-label',toggle.textContent+' '+f.name)
          item.append(toggle)
        }
        return item
      }
      async function show(offset){
        if(busy || done) return
        const id=++sequence
        busy=true
        status.textContent='正在读取文件…'
        list.setAttribute('aria-busy','true')
        try {
          const page=await api('tools/library?offset='+offset)
          if (id!==sequence || done) return
          if (!offset) list.replaceChildren()
          list.querySelector('.pa-library-more')?.remove()
          for(const f of page.files) list.append(row(f))
          if (page.next!=null) list.append(btn('加载更多',()=>void show(page.next),'pa-library-more'))
          status.textContent=list.childElementCount?'':'暂无文件。上传资料或生成报告后，会在这里看到它们。'
        } catch {
          if (!done) showError()
        } finally {
          busy=false
          list.removeAttribute('aria-busy')
        }
      }
      sheet.addEventListener('close',cancel,{once:true})
      sheet.addEventListener('cancel',cancel,{once:true})
      sheet.addEventListener('keydown',e=>e.stopPropagation())
      signal?.addEventListener('abort',cancel,{once:true})
      document.body.append(sheet)
      sheet.showModal()
      void show(0)
    })
  }
  function validPage(source, input) {
    if (!source.prefix || typeof input!=='string' || input.length>320) return false
    try {
      const base=new URL(source.url), value=new URL(input)
      return base.protocol==='https:' && value.origin===base.origin &&
        value.origin+value.pathname===input && value.pathname.startsWith(source.prefix) &&
        !value.pathname.includes('//') && /^\/[A-Za-z0-9._~/-]*$/.test(value.pathname) &&
        (value.pathname.endsWith('/') || /\.html?$/.test(value.pathname))
    } catch { return false }
  }
  globalThis.paTransfer = Object.freeze({upload,download,delivery,loginLink,choose,validPage})
})()
