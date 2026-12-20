// Single page in a fresh profile, with no generic browser automation endpoint.
const {chromium} = require(process.env.PA_PLAYWRIGHT)
const {readFileSync} = require('node:fs')
const request = JSON.parse(readFileSync(0,'utf8'))
const output = data => process.stdout.write(JSON.stringify(data)+'\n')
const stop = x => {if(!x) throw new Error('Unexpected browser state')}
let browser
async function close() { if (browser) await browser.close().catch(()=>{}) }
process.once('SIGTERM',async()=>{await close(); process.exit(2)})
async function main() {
  stop(['read','preview','submit'].includes(request.kind))
  const form = request.kind !== 'read'
  const submit = request.kind === 'submit'
  const url = request.url
  const origin = new URL(url).origin
  const target = 'http://127.0.0.1:48665/pa-review/submit'
  if (form) stop(url==='http://127.0.0.1:48665/pa-review/')
  else stop(url.startsWith('https://'))
  browser = await chromium.launchPersistentContext(process.env.PA_PROFILE,{
    executablePath:process.env.PA_CHROMIUM, headless:true, chromiumSandbox:true,
    acceptDownloads:false, serviceWorkers:'block', permissions:[], timeout:18000,
    viewport:{width:920,height:660}, locale:'zh-CN', javaScriptEnabled:true,
    args:['--disable-background-networking','--disable-gpu','--disable-dev-shm-usage','--disable-breakpad',
          '--disable-extensions','--no-first-run','--disable-sync','--no-default-browser-check']
  })
  const [page]=browser.pages()
  stop(page && browser.pages().length===1)
  let forbidden=false,loaded=false,submitted=false,blocked=0
  browser.on('page',extra=>{ if(extra!==page){forbidden=true;void extra.close().catch(()=>{})} })
  page.on('download',item=>{forbidden=true;void item.cancel().catch(()=>{})})
  page.on('filechooser',()=>{forbidden=true})
  page.on('dialog',d=>{forbidden=true;void d.dismiss().catch(()=>{})})
  page.setDefaultTimeout(6000)
  await browser.routeWebSocket('**/*',ws=>ws.close())
  await browser.route('**/*',async route=>{
    const req=route.request()
    if (!loaded && req.isNavigationRequest() && req.frame()===page.mainFrame() &&
        req.method()==='GET' && req.url()===url) {
      loaded=true
      const policy = "default-src 'none'; script-src 'unsafe-inline'; img-src 'self'; object-src 'none'; "+
        "connect-src 'none'; frame-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action "+(form?"'self'":"'none'")
      return route.fulfill({status:200,body:request.html,contentType:'text/html; charset=utf-8',
        headers:{'Content-Security-Policy':policy,'Cache-Control':'no-store','Referrer-Policy':'no-referrer'}})
    }
    if (submit && !submitted && req.method()==='POST' && req.url()===target &&
        req.isNavigationRequest() && req.frame()===page.mainFrame()) {
      const fields=new URLSearchParams(req.postData()||'')
      const same=fields.size===2 && fields.get('subject')===request.subject &&
        (fields.get('body')||'').replaceAll('\r\n','\n')===request.body
      if (same && page.url()===url && Date.now() < request.deadline*1000) {
        submitted=true
        return route.continue({headers:{...req.headers(),'x-pa-check':request.proof}})
      }
    }
    blocked++
    return route.abort('blockedbyclient')
  })
  await page.goto(url,{waitUntil:'load'})
  stop(loaded && page.url()===url && !forbidden)
  process.stderr.write('pa-page-open\n')
  if (!form) {
    if (request.dynamic) await page.locator('[data-ready="yes"]').waitFor({state:'attached'})
    const content=await page.locator('body').innerText()
    stop(!forbidden && page.url()===url && content.trim().length>0)
    return {text:content.slice(0,5500),truncated:content.length>5500,blocked,pages:browser.pages().length}
  }
  const title=page.locator('[name=subject]'), body=page.locator('[name=body]')
  await title.fill(request.subject)
  await body.fill(request.body)
  stop(await title.inputValue()===request.subject && await body.inputValue()===request.body)
  stop(await page.locator('form').getAttribute('action')===target)
  if (submit) {
    stop(Date.now() < request.deadline*1000)
    await page.locator('button[type=submit]').click()
    await page.waitForURL(target)
    stop(submitted && page.url()===target && await page.locator('body').innerText()==='received')
  }
  stop(!forbidden)
  return {filled:true,submitted,blocked,pages:browser.pages().length}
}
main().then(async data=>{await close();output(data)}).catch(async()=>{await close();output({error:'browser unavailable'});process.exitCode=1})
