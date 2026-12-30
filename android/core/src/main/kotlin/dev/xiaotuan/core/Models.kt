package dev.xiaotuan.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.time.ZoneId
import java.util.UUID

fun obj(vararg pairs: Pair<String, Any?>) = JSONObject().also { data ->
    for ((k, v) in pairs) if (v != null) data.put(k, v)
}
fun JSONObject.str(name: String, fallback:String = "") =
    if (isNull(name)) fallback else optString(name, fallback)
fun JSONObject.rows(name: String): List<JSONObject> {
    val array = optJSONArray(name) ?: return emptyList()
    return (0 until array.length()).mapNotNull { array.optJSONObject(it) }
}
fun JSONObject.strings(name: String): List<String> {
    val array = optJSONArray(name) ?: return emptyList()
    return (0 until array.length()).mapNotNull { array.opt(it) as? String }
}
fun String.wireId() = apply { require(matches(Regex("[A-Za-z0-9_-]{1,200}"))) { "无效标识" } }
fun String.shortLine(limit: Int = 90): String {
    val clean = trim().replace(Regex("\\s+"), " ")
    return if (clean.codePointCount(0, clean.length) <= limit) clean
        else clean.substring(0, clean.offsetByCodePoints(0,limit)) + "…"
}
fun guid(): String = UUID.randomUUID().toString()

/** Old Android java.time accepts Z but not every numeric offset in Instant.parse. */
fun serverInstant(value:String):Instant? {
    if(value.isBlank())return null
    return runCatching{java.time.OffsetDateTime.parse(value).toInstant()}.getOrNull()
}
data class Topic(
    val id: String, val title: String, val summary: String, val archived:Boolean,
    val lastReply: String, val lastSeq:Long, val readSeq:Long, val version: Long,
    val latestRecord:String, val attention:Boolean
) {
    val unread get() = lastSeq > readSeq
    internal val returnedAt:Instant?=serverInstant(lastReply)
    companion object {
        fun from(o:JSONObject) = Topic(o.getString("id").wireId(),o.str("title").ifBlank { "新会话" },
            o.str("summary").shortLine(),o.optBoolean("archived"), o.str("last_reply_at"),
            o.optLong("latest_result_seq",0),o.optLong("read_seq",0),o.optLong("version",0),
            o.str("result_record_id"),o.optBoolean("needs_attention"))
    }
}

data class Workspace(
    val main:String,val topics:List<Topic>,val pinned:List<String>,val cursor:Long,
    val capabilities:JSONObject? = null
) {
    private val entries=topics.associateBy {it.id}
    val hasUnread=topics.any {it.id!=main && !it.archived && it.unread}
    fun find(id:String) = entries[id]
    // Sort a snapshot once. The unread indicators do not need an ordered list.
    private val active by lazy { ordered(false) }
    private val archived by lazy { ordered(true) }
    fun visible(archive:Boolean=false)=if(archive)archived else active
    private fun ordered(archive:Boolean):List<Topic> {
        val order=pinned.withIndex().associate { it.value to it.index }
        return topics.filter { it.id!=main && it.archived==archive }
            .sortedWith(compareBy<Topic> { order[it.id] ?: Int.MAX_VALUE }
                .thenByDescending { it.returnedAt }
                .thenByDescending { it.lastSeq })
    }
    fun withSeen(seen:Map<String,Long>)=if(seen.isEmpty())this else copy(topics=topics.map { t ->
        val local = seen[t.id] ?: 0L
        if (local<=t.readSeq) t else t.copy(readSeq = minOf(local, t.lastSeq))
    })
    companion object {
        fun from(o:JSONObject) = Workspace(o.getString("main_id").wireId(), o.rows("conversations").map(Topic::from),
            o.strings("pinned_ids"),o.getLong("cursor").also { require(it>=0) },
            if (o.optBoolean("work_tools")) o.optJSONObject("work_capabilities") else null)
    }
}

data class Dispatch(
    val id:String, val target:String, val status:String, val preview:String, val resultId:String,
    val error:String, val version:Long, val choices:List<String>, val source:JSONObject
) {
    val terminal get() = status in setOf("completed","failed","cancelled","superseded","replaced","discarded")
    val interrupted get() = status == "failed" && source.errorKey() == "turn_interrupted"
    val reviewBeforeRetry get() = status=="unknown" || interrupted
    val stateLabel get() = when(status) {
        "completed" -> "已完成"
        "failed" -> if (interrupted) "已中断" else "处理失败"
        "unknown" -> "待核对"
        "confirm_redirect" -> "待确认改派"
        "queued","pending" -> "排队中"
        "clarify","needs_choice","waiting_choice","awaiting_choice","needs_clarification" -> "需要你确认"
        "cancelled","superseded","replaced","discarded" -> "已结束"
        else -> "正在处理"
    }
    companion object {
        fun from(o:JSONObject) = Dispatch(o.str("id"),o.str("target_id").ifBlank { o.str("pending_target_id") },
            o.str("status"), o.str("result_preview").ifBlank { o.str("result") }.shortLine(82),
            o.str("result_id"),o.dispatchError(),o.optLong("version",0),o.strings("candidates"),o)
    }
}

data class ChatRow(
    val id:String,val role:String,val text:String,val request:String,val at:String,
    val dispatch:Dispatch?,val resultSeq:Long,val source:JSONObject
) {
    companion object {
        fun from(o:JSONObject)=ChatRow(o.getString("id"),o.getString("role"),o.str("text"),
            o.str("request_id"),o.str("created_at"),o.optJSONObject("dispatch")?.let(Dispatch::from),
            o.optLong("result_seq",0),o)
    }
}

/** A routed result in a child timeline lives inside dispatch.result. Native turns
 * can also have a top-level assistant record. Both use the result record as anchor. */
fun List<ChatRow>.visibleRows(main:Boolean):List<ChatRow>{
    if(main){
        val linked=mapNotNull { if(it.role=="dispatch")it.dispatch?.resultId?.takeIf(String::isNotBlank) else null }.toSet()
        return filter{it.role=="user"||it.role=="dispatch"||it.role=="system"||
            it.role=="assistant"&&it.dispatch==null&&it.id !in linked}
    }
    val native=filter { it.role=="assistant" }.map{it.id}.toSet()
    return mapNotNull { r->
        val d=r.dispatch
        when {
            r.role!="dispatch"||d==null -> r
            d.status=="completed" && d.resultId in native->null
            d.status=="completed" -> r.copy(id=d.resultId.ifBlank{r.id},role="assistant",
                text=d.source.str("result").ifBlank{"暂时无法获取完整答复，请重新同步。"})
            d.status in setOf("cancelled","replaced","discarded","superseded")->null
            else -> r
        }
    }.distinctBy{it.id}
}
fun String.cleanPreview(title:String):String {
    val line=replace(Regex("(^|\\s)#{1,6}\\s+")," ").replace("**","").replace("__","")
        .replace(Regex("\\[([^\\]]+)]\\([^)]*\\)"),"$1").replace("`","").trim()
    val short=if(title.isNotBlank() && line.startsWith(title+" "))line.removePrefix(title).trimStart()else line
    return short.replace(Regex("\\s+[-*+]\\s+")," · ").shortLine(82)
}

data class Pending(
    val id:String,val entry:String,val text:String,val target:String?,val zone:String,val created:Long,
    val work:String?=null, val stage:String="waiting", val error:String=""
) {
    fun body()=obj("client_request_id" to id,"entry_id" to entry,"text" to text,"timezone" to zone,
        "target_id" to target,"work" to work?.let(::JSONObject))
    fun json()=body().put("created",created).put("stage",stage).put("error",error)
    companion object {
        fun create(entry:String,text:String,target:String?=null,work:JSONObject?=null):Pending {
            require(text.isNotBlank()) { "请输入内容" }
            return Pending(guid(),entry.wireId(),text.trim(),target?.wireId(),ZoneId.systemDefault().id,
                System.currentTimeMillis(),work?.toString())
        }
        fun from(o:JSONObject)=Pending(o.getString("client_request_id").wireId(),o.getString("entry_id").wireId(),
            o.getString("text"),o.str("target_id").ifBlank { null },o.getString("timezone"),o.getLong("created"),
            o.optJSONObject("work")?.toString(),o.str("stage","waiting"),o.str("error"))
    }
}

// Match the public failure codes emitted by the product service. Never classify
// an ordinary answer by its contents or render a provider's raw diagnostic.
private val modelNotices=mapOf(
    "insufficient_quota" to "模型额度不足，请补充额度或更换模型后手动重试。",
    "rate_limit_exceeded" to "模型请求过于频繁，请稍后重试。",
    "model_unavailable" to "模型服务暂时不可用，本次请求未完成，请稍后重试。",
    "turn_failed" to "本次请求执行失败，重试前请先核对已执行的操作。",
    "turn_interrupted" to "任务已中断，未自动重发。重试前请先核对已执行的操作。"
)
private fun modelCode(code:String,raw:String=""):String? {
    val key=code.trim().lowercase()
    if(key in modelNotices)return key
    if(key in setOf("result_unknown","rate_limited","busy"))return null
    val v=key+" "+raw.lowercase()
    return if(listOf("insufficient_quota","insufficient balance","insufficient_balance","quota_exhausted",
        "insufficient_credits","billing_hard_limit_reached","credits_exhausted","余额不足","额度不足",
        "额度已","余额已","配额不足").any { it in v }) "insufficient_quota" else null
}
private fun JSONObject.errorKey():String {
    val nested=optJSONObject("error")
    return str("error_code").ifBlank { nested?.str("code") ?: str("error") }.ifBlank { str("code") }
}
private fun JSONObject.errorText():String = optJSONObject("error")?.str("message").orEmpty()
    .ifBlank { str("message") }.ifBlank { str("detail") }
private fun JSONObject.dispatchError():String {
    if(str("status") in setOf("completed","queued","running","pending"))return ""
    if(str("status")!="failed")return if(optJSONObject("error")==null)str("error").shortLine(140) else ""
    val code=errorKey()
    val raw=errorText().ifBlank { if(optJSONObject("error")==null)str("error") else "" }
    return modelNotices[modelCode(code,raw)] ?: if(has("error_code")||optJSONObject("error")!=null)
        "本次请求未完成，请核对执行结果后重试。" else friendly(400,code,raw)
}
internal fun httpProblem(status:Int,data:JSONObject?):ApiProblem {
    val code=data?.errorKey().orEmpty()
    val raw=data?.errorText().orEmpty()
    val key=modelCode(code,raw) ?: code
    return ApiProblem(status,key,friendly(status,key,raw))
}
class ApiProblem(val status:Int,val code:String,val friendly:String):IOException(friendly) {
    val revoked get() = code in setOf("authorization_changed","revoked","device_revoked")
    val transient get() = modelCode(code)==null && (status>=500 || status in setOf(408,425,429) || code in
        setOf("agent_offline","result_unknown","busy","route_unavailable","identity_unavailable","rate_limited"))
}
fun friendly(status:Int, code:String, raw:String=""):String {
    modelNotices[modelCode(code,raw)]?.let { return it }
    return when(code){
        "agent_offline"->"云电脑暂时离线，恢复后继续同步。"
        "authorization_changed","revoked","device_revoked"->"设备授权已撤销，请重新登记。"
        "invalid_credentials"->"登录凭证无效，请检查设备授权。"
        "result_unknown"->"暂未收到回执，正在核对原任务。"
        "rate_limited"->"操作太频繁，请稍后重试。"
        "not_bound"->"此账号还没有绑定云电脑。"
        "busy"->"云端繁忙，请稍后重试。"
        else->when(status){
            401->"设备登录已过期，请重新验证。"
            403->"当前设备没有操作权限。"
            404->"未找到这条记录，请刷新。"
            409->"内容或状态已更新，请重新确认。"
            429->"请求过于频繁，请稍后重试。"
            in 500..599->"云端暂时不可用，稍后将重试。"
            else->raw.takeIf{ it.isNotBlank() && it.length<=140 && !it.contains("://") } ?: "请求未完成，请检查输入。"
        }
    }
}
fun Throwable.forUser()=when(this){
    is ApiProblem->friendly
    is javax.net.ssl.SSLException->"无法验证安全连接，请核对设备证书和时间。"
    is java.net.SocketTimeoutException->"连接超时，请检查私网是否可用。"
    is IOException->"暂时无法连接云端，请检查网络和私网。"
    is IllegalArgumentException->message?.takeIf { it.length<80 && it.any { c->c.code in 0x4e00..0x9fff } } ?: "输入格式不正确。"
    else->"暂时无法完成操作，请刷新重试。"
}
