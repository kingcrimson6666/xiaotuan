// Private, one-browser front end. Gateway tokens never cross into browser JavaScript.
import {createServer} from 'node:http'
import {randomBytes,randomInt,timingSafeEqual} from 'node:crypto'
import {readFile} from 'node:fs/promises'
import path from 'node:path'

const random=()=>randomBytes(32).toString('base64url')
function equal(a,b) {
  if (typeof a!=='string'||typeof b!=='string'||!a||Buffer.byteLength(a)!==Buffer.byteLength(b)) return false
  return timingSafeEqual(Buffer.from(a),Buffer.from(b))
}
const files=new Map([
  ['/', ['index.html','text/html']],
  ['/static/style.css',['style.css','text/css']],
  ['/static/transfer.js',['transfer.js','text/javascript']],
  ['/static/app.js',['app.js','text/javascript']]
])
const paths=/^\/v1\/(?:assistant(?:\/commands)?|workspace\/(?:open|pins)|conversations(?:\/[A-Za-z0-9_-]+(?:\/(?:timeline|read))?)?|native\/bindings|requests(?:\/[A-Za-z0-9_-]+(?:\/choice)?)?|dispatches\/[A-Za-z0-9_-]+\/(?:retry|redirect)|sources\/[A-Za-z0-9_-]+|security\/(?:status|activity|controls|proposals|approvals(?:\/[A-Za-z0-9_-]+(?:\/decision)?)?)|tools\/(?:library|upload|outputs\/[A-Za-z0-9_-]+|files\/[a-f0-9]{32}))$/

export async function startTrialWeb({staticRoot,makeClient,pairing=false}) {
  const clients=new Set()
  const agent=makeClient(({online,reset})=>{
    for(const stream of clients){
      if(!online) stream.end()
      else if(!stream.write('event: '+(reset?'reset':'change')+'\ndata: {}\n\n')) stream.end()
    }
  })
  const cookie='pa_trial_'+random().slice(0,10)+'='+random()
  let once=pairing ? String(randomInt(10_000_000,100_000_000)) : random(),origin,host
  let tries=0,closed=false
  const expires=Date.now()+120000
  let enrolled=false
  async function dispatch(req,res) {
    res.setHeader('X-Content-Type-Options','nosniff')
    res.setHeader('X-Frame-Options','DENY')
    res.setHeader('Cross-Origin-Resource-Policy','same-origin')
    res.setHeader('Referrer-Policy','no-referrer')
    res.setHeader('Cache-Control','no-store')
    res.setHeader('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; font-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    const json=(status,body)=>{res.writeHead(status,{'Content-Type':'application/json; charset=utf-8'});res.end(JSON.stringify(body))}
    const deny=()=>json(403,{error:'操作未获许可'})
    const route=req.url
    if(req.headers.host!==host || req.headers.origin && req.headers.origin!==origin ||
        req.headers['sec-fetch-site'] && !['same-origin','none'].includes(req.headers['sec-fetch-site']) ||
        !route.startsWith('/') || route.startsWith('//') || route.includes('\\')) return deny()
    if(req.method==='GET' && files.has(route)) {
      const [basename,mime]=files.get(route)
      let content=await readFile(path.join(staticRoot,basename))
      if(route==='/')content=content.toString('utf8').replace('访问令牌','本机一次性登录码')
        .replace('autocomplete="current-password"','autocomplete="one-time-code"')
      res.writeHead(200,{'Content-Type':mime+'; charset=utf-8'})
      res.end(content)
      return
    }
    if(route==='/favicon.ico') { res.writeHead(204);res.end();return }
    if (!['GET','POST','PATCH'].includes(req.method) || !route.startsWith('/v1/')) return deny()
    let payload
    if (req.method!=='GET') {
      if(req.headers.origin!==origin || !/^application\/json(?:;|$)/i.test(req.headers['content-type']||'')) return deny()
      let size=0
      const parts=[]
      for await (const part of req) {
        if ((size+=part.length)>131072) {json(413,{error:'文件块过大'});return}
        parts.push(part)
      }
      if(!size)return deny()
      payload=Buffer.concat(parts).toString('utf8')
      const value=JSON.parse(payload)
      if(!value||typeof value!=='object'||Array.isArray(value)) return deny()
      if(route==='/v1/login'&&req.method==='POST') {
        if(enrolled||closed||Date.now()>=expires||++tries>5||!equal(once,value.token)||Object.keys(value).length!==1) return deny()
        const reserved=once
        once=''
        // Reserve the code before any await. Only the idempotent workspace open
        // can retry. A failed transient connection grants no browser session.
        let ws
        for (let attempt=0;attempt<3;attempt++){
          if(closed||res.destroyed||Date.now()>=expires)return deny()
          try { ws=await agent.product('/v1/workspace/open','POST','{}') }
          catch { ws={status:503} }
          if(![502,503,504].includes(ws.status))break
          if(attempt<2)await new Promise(resolve=>setTimeout(resolve,350*(attempt+1)))
        }
        if(closed||res.destroyed||Date.now()>=expires)return deny()
        if(ws.status!==200||!ws.body?.main_id){
          const retry=[502,503,504].includes(ws.status)
          if(retry&&tries<5)once=reserved
          return json(retry?503:403,{error:retry&&once?'云端正在连接，请用当前登录码重试。':'云端服务未连接，请重新打开。'})
        }
        enrolled=true
        res.setHeader('Set-Cookie',cookie+'; Path=/v1; HttpOnly; SameSite=Strict')
        json(200,ws.body)
        return
      }
    }
    if(!enrolled||!(req.headers.cookie||'').split(/;\s*/).some(part=>equal(cookie,part))) return json(401,{error:'尚未登录'})
    if(req.method==='POST'&&route==='/v1/logout') {
      enrolled=false
      res.setHeader('Set-Cookie',cookie.split('=')[0]+'=; Path=/v1; HttpOnly; SameSite=Strict; Max-Age=0')
      for(const stream of clients)stream.end()
      agent.close()
      return json(200,{})
    }
    if(req.method==='GET'&&/^\/v1\/events\?after=[0-9]{1,18}$/.test(route)) {
      if(clients.size>=4) return json(429,{error:'已有多个页面连接'})
      res.writeHead(200,{'Content-Type':'text/event-stream','Connection':'keep-alive'})
      res.write('event: reset\ndata: {}\n\n')
      clients.add(res)
      res.on('close',()=>clients.delete(res))
      return
    }
    if(!paths.test(route.split('?')[0])||route.length>8192) return deny()
    const result=await agent.product(route,req.method,payload)
    json(result.status,result.body)
  }
  const server=createServer({requestTimeout:20000,headersTimeout:4000},(req,res)=>{
    dispatch(req,res).catch(()=>{
      if(!res.headersSent)res.writeHead(503,{'Content-Type':'application/json'})
      res.end('{"error":"连接暂时不可用"}')
    })
  })
  // Some Windows hosts allocate low ephemeral ports (including 2049) blocked by browsers.
  for(let attempt=0;attempt<10;attempt++){
    try {
      await new Promise((resolve,reject)=>{
        const onError=e=>{server.off('listening',onReady);reject(e)}
        const onReady=()=>{server.off('error',onError);resolve()}
        server.once('error',onError)
        server.once('listening',onReady)
        server.listen(randomInt(49152,65536),'127.0.0.1')
      })
      break
    } catch (e) {
      if(attempt===9||!['EADDRINUSE','EACCES'].includes(e.code)){agent.close();throw e}
    }
  }
  host='127.0.0.1:'+server.address().port
  origin='http://'+host
  return {
    origin,loginCode:once,
    close(){
      if(closed)return
      closed=true
      enrolled=false;once=''
      for (const stream of clients) stream.end()
      server.close();server.closeAllConnections();agent.close()
    }
  }
}
