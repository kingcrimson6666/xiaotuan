package dev.xiaotuan.core

import kotlinx.coroutines.*
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.Closeable
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

data class Event(val cursor:Long,val reset:Boolean=false)
interface Remote:Closeable {
    suspend fun call(path:String, body:JSONObject?=null, method:String=if(body==null)"GET" else "POST"):JSONObject
    fun events(after:Long): Flow<Event>
    override fun close() {}
}

class Gateway(
    private val issuer: OkHttpClient, private val api: OkHttpClient,
    private val account:String, private val device:String, private val generation:Long,
    issuerUrl:String="https://127.0.0.1:27146/",
    gatewayUrl:String="https://127.0.0.1:27143/",
    private val clock:()->Long={System.nanoTime()/1_000_000L}
):Remote {
    private val auth=issuerUrl.toHttpUrl().also { require(it.isHttps) }
    private val base=gatewayUrl.toHttpUrl().also { require(it.isHttps) }
    private val jsonType="application/json".toMediaType()
    @Volatile private var stopped=false
    private var token=""
    private var renewAt=0L
    private val lock=Any()
    private fun decode(client:OkHttpClient,request:Request):JSONObject{
        check(!stopped)
        client.newCall(request).execute().use { response ->
            val body=response.body
            val text=if(body==null)"" else {
                val src=body.source()
                if(src.request(4*1024*1024L+1))throw IOException("response too large")
                src.readUtf8()
            }
            val data=if(text.isBlank())JSONObject() else runCatching{JSONObject(text)}.getOrNull()
            if(!response.isSuccessful) {
                val code=data?.str("error")?:""
                throw ApiProblem(response.code,code,friendly(response.code,code,
                    data?.str("message")?.ifBlank { data.str("detail") }.orEmpty()))
            }
            return data ?: throw IOException("invalid server response")
        }
    }
    private fun credential(invalid:String?=null):String=synchronized(lock){
        check(!stopped)
        if(token.isNotEmpty()&&token!=invalid&&clock()<renewAt) return@synchronized token
        token=""
        val start=clock()
        val info=try {
            decode(issuer,Request.Builder().url(auth.newBuilder().encodedPath("/v1/device/token").build())
                .post(ByteArray(0).toRequestBody(null)).build())
        }catch(e:ApiProblem) {
            if(e.status==403)throw ApiProblem(403,"device_revoked",friendly(403,"device_revoked"))
            throw e
        }
        val candidate=info.getString("access_token")
        val ttl=info.getLong("expires_in")
        require(candidate.isNotBlank() && candidate.length<=4096 && ttl in 1L..3600L)
        val me=decode(api,Request.Builder().url(base.newBuilder().encodedPath("/v1/gateway/me").build())
            .header("Authorization","Bearer $candidate").build())
        val binding=me.optJSONObject("binding")?:throw ApiProblem(403,"not_bound",friendly(403,"not_bound"))
        if(me.str("account")!=account||me.str("device")!=device||binding.str("account")!=account||
            binding.optLong("generation",0)!=generation||generation<=0L)
            throw ApiProblem(403,"authorization_changed",friendly(403,"authorization_changed"))
        check(!stopped)
        token=candidate
        renewAt=start+(ttl*1000L-45_000L).coerceAtLeast(1000L)
        candidate
    }
    override suspend fun call(path:String,body:JSONObject?,method:String):JSONObject=withContext(Dispatchers.IO) {
        require(path.startsWith("/")&&!path.contains("..")&&!path.startsWith("//")&&!path.contains('\\')&&
            !path.contains('#')&&method in setOf("GET","POST","PATCH"))
        val raw=body?.toString()?.toByteArray()
        require(raw==null || raw.size<=131072) { "请求过大，请缩短内容。" }
        val url=base.newBuilder().encodedPath("/v1"+path.substringBefore('?'))
            .encodedQuery(path.substringAfter('?', "").ifBlank { null }).build()
        fun run(key:String)=decode(api,Request.Builder().url(url)
            .method(method,raw?.toRequestBody(jsonType)).header("Authorization","Bearer $key").build())
        val key=credential()
        try{run(key)}catch(e:ApiProblem){
            if(e.status==403&&e.code=="forbidden"&&path=="/workspace/open")
                throw ApiProblem(403,"device_revoked",friendly(403,"device_revoked"))
            if(e.status!=401 || e.revoked)throw e
            run(credential(key))
        }
    }
    override fun events(after:Long):Flow<Event> = callbackFlow {
        val key=withContext(Dispatchers.IO){credential()}
        val request=Request.Builder().url(base.newBuilder().encodedPath("/v1/events")
            .addQueryParameter("after",after.toString()).build()).header("Authorization","Bearer $key")
            .header("Sec-WebSocket-Protocol","pa-events-v1").build()
        val socket=api.newWebSocket(request,object:WebSocketListener(){
            override fun onOpen(webSocket:WebSocket,response:Response) {
                if(response.header("Sec-WebSocket-Protocol")!="pa-events-v1"){
                    webSocket.cancel();channel.close(IOException("event protocol mismatch"))
                }
            }
            override fun onMessage(webSocket:WebSocket,text:String){
                val packet=runCatching {
                    require(text.length<=65536)
                    val data=JSONObject(text)
                    Event(data.getLong("cursor").also { require(it>=0) },data.optBoolean("reset",false))
                }.getOrNull()
                if(packet==null || trySend(packet).isFailure)channel.close(IOException("resync"))
            }
            override fun onClosing(webSocket:WebSocket,code:Int,reason:String) { webSocket.close(1000,null); channel.close() }
            override fun onClosed(webSocket:WebSocket,code:Int,reason:String) { channel.close() }
            override fun onFailure(webSocket:WebSocket,t:Throwable,response:Response?) { channel.close(IOException("reconnect")) }
        })
        awaitClose { socket.cancel() }
    }
    override fun close(){
        stopped=true
        listOf(issuer,api).forEach { it.dispatcher.cancelAll();it.connectionPool.evictAll() }
        synchronized(lock){token="";renewAt=0}
    }
    companion object {
        fun safeClient()=OkHttpClient.Builder().proxy(java.net.Proxy.NO_PROXY)
            .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false)
            .connectTimeout(9,TimeUnit.SECONDS).readTimeout(33,TimeUnit.SECONDS)
            .callTimeout(36,TimeUnit.SECONDS).pingInterval(25,TimeUnit.SECONDS)
            .protocols(listOf(Protocol.HTTP_1_1))
    }
}

/** Disable gateway first, then invalidate approvals. Partial failure remains retryable. */
suspend fun Remote.revokeMobile(myId:String,target:String) {
    require(target.matches(Regex("android-[a-f0-9]{12}")) && target!=myId)
    val state=call("/security/status")
    require(state.str("device_id")==myId && state.rows("devices").any {it.str("id")==target && it.optBoolean("active")})
    try {
        check(call("/gateway/revoke",obj("device" to target)).optBoolean("revoked"))
    }catch(e:ApiProblem){
        if(e.status!=409||e.code!="binding_conflict")throw e
    }
    call("/security/controls",obj("action" to "revoke_device","target_id" to target,"operation_id" to guid()))
    check(call("/security/status").rows("devices").none{it.str("id")==target && it.optBoolean("active")})
}

suspend fun Remote.timeline(id:String):List<ChatRow> {
    val result=linkedMapOf<String,ChatRow>()
    var cursor=0L
    do {
        val page=call("/conversations/"+id.wireId()+"/timeline?after=$cursor&limit=100")
        for(r in page.rows("items")){
            val item=ChatRow.from(r)
            if(r.str("conversation_id",id)!=id)throw IOException("wrong conversation")
            result[item.id]=item
        }
        if(!page.optBoolean("has_more"))break
        val next=page.getLong("cursor")
        if(next<=cursor)throw IOException("cursor did not advance")
        cursor=next
    }while(true)
    return result.values.toList()
}
suspend fun Remote.search(q:String):List<Topic>{
    val arg=URLEncoder.encode(q.trim().take(300),"UTF-8")
    return call("/conversations/search?q=$arg&limit=50&offset=0").rows("conversations").map(Topic::from)
}
data class ApprovalDetail(val id:String,val hash:String,val state:String,val title:String,val recipient:String,
                          val text:String,val expires:Long,val original:JSONObject){
    fun canAct(now:Long)=state=="pending"&&hash.isNotBlank()&&expires>now
    companion object {
        fun from(o:JSONObject)=ApprovalDetail(o.getString("id").wireId(),o.str("intent_hash"),o.str("status"),
            o.str("subject"),o.str("recipient"),o.str("body"),o.optLong("approval_expires_at",0).takeIf { it>0 }
                ?:o.optLong("expires_at",0),o)
    }
}
suspend fun Remote.approval(id:String)=ApprovalDetail.from(call("/security/approvals/"+id.wireId()))
suspend fun Remote.decide(seen:ApprovalDetail,accept:Boolean,op:String,online:Boolean,
                         now:()->Long={System.currentTimeMillis()/1000}):ApprovalDetail {
    require(online){"离线时不能审批。"}
    val fresh=approval(seen.id)
    if(fresh.id!=seen.id||fresh.hash!=seen.hash||fresh.recipient!=seen.recipient||fresh.title!=seen.title||
        fresh.text!=seen.text||fresh.expires!=seen.expires||!fresh.canAct(now()))
        throw ApiProblem(409,"changed","审批已处理、变更或过期，请刷新。")
    val payload=obj("operation_id" to op.wireId(),"decision" to if(accept)"approve" else "reject","intent_hash" to seen.hash)
    val connector=fresh.original.str("connector")
    require(connector==seen.original.str("connector"))
    if(accept && connector.isNotBlank() && connector!="mock_mail"){
        require(connector in setOf("form_trial","trial_self")){"内测版仅支持站内演练。"}
        payload.put("confirm_connector",connector)
    }
    return ApprovalDetail.from(call("/security/approvals/"+seen.id+"/decision",payload))
}
