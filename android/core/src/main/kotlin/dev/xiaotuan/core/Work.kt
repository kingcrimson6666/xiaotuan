package dev.xiaotuan.core

import org.json.JSONObject
import java.security.MessageDigest
import java.util.Base64
import java.nio.ByteBuffer

private const val chunk=49152
const val FILE_LIMIT=1_048_576
private val fileId=Regex("^[a-f0-9]{32}$")
private val hashString=Regex("^[a-f0-9]{64}$")
private fun ByteArray.digest()=MessageDigest.getInstance("SHA-256").digest(this).joinToString(""){"%02x".format(it)}
private fun validName(s:String)=s.isNotBlank() && s.length<=180 && !s.any {it.code<32||it in "/\\:"}

data class Asset(val id:String,val name:String,val size:Int,val hash:String,val kind:String){
    init{
        require(fileId.matches(id)&&size in 1..FILE_LIMIT&&validName(name)&&hashString.matches(hash))
    }
    fun attach()=obj("file_id" to id,"file_sha256" to hash)
    companion object{
        fun from(f:JSONObject)=Asset(f.getString("id"),f.getString("name"),f.getInt("size"),f.getString("sha256"),f.str("kind","report"))
    }
}
suspend fun Remote.library():List<Asset>{
    var next=0
    val files=linkedMapOf<String,Asset>()
    for(i in 0..49){
        val page=call("/tools/library?offset=$next")
        page.rows("files").map(Asset::from).forEach { files[it.id]=it }
        if(page.isNull("next"))break
        val more=page.getInt("next")
        require(more>next)
        next=more
    }
    return files.values.toList()
}
fun requireAttachmentName(name:String){
    require(validName(name)&&name.substringBeforeLast('.',"").isNotBlank()&&
        name.substringAfterLast('.').lowercase() in setOf("csv","txt","md")){"请选择 TXT、Markdown 或 CSV 文件，文字草稿已保留。"}
}
suspend fun Remote.upload(name:String,data:ByteArray):Asset{
    requireAttachmentName(name)
    require(data.size in 1..FILE_LIMIT){"请选择 1 MiB 以内的非空文件。"}
    require(runCatching {Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(data))}.isSuccess){"请使用 UTF-8 编码的文件。"}
    val hash=data.digest()
    val transfer=guid()
    var id=""
    for(start in data.indices step chunk){
        val end=minOf(start+chunk,data.size)
        val block=Base64.getEncoder().encodeToString(data.copyOfRange(start,end))
        val saved=call("/tools/upload",obj("id" to transfer,"name" to name,"size" to data.size,
            "offset" to start,"data" to block))
        require(saved.getInt("offset")==end && (id.isEmpty()||saved.str("id")==id))
        id=saved.getString("id")
        require(fileId.matches(id))
        if(end==data.size)require(saved.optBoolean("ready")&&saved.str("sha256")==hash){"上传校验失败。"}
    }
    return Asset(id,name,data.size,hash,"input")
}
suspend fun Remote.download(asset:Asset):ByteArray {
    require(asset.kind=="report"&&asset.name.substringAfterLast('.').lowercase() in setOf("txt","md"))
    val data=ByteArray(asset.size)
    for(start in data.indices step chunk){
        val part=call("/tools/files/"+asset.id+"?offset=$start")
        require(part.getInt("offset")==start&&part.getString("id")==asset.id&&part.getInt("size")==asset.size&&part.str("sha256")==asset.hash)
        val block=Base64.getDecoder().decode(part.getString("data"))
        require(block.size==minOf(chunk,asset.size-start))
        block.copyInto(data,start)
    }
    require(data.digest()==asset.hash){"产物校验失败，请重试。"}
    return data
}
data class Hit(val kind:String,val title:String,val note:String,val ref:String)
fun assistantHits(snapshot:JSONObject?,assets:List<Asset>,query:String):List<Hit>{
    val q=query.trim()
    fun matches(vararg fields:String)=fields.any {it.contains(q,true)}
    val hits=mutableListOf<Hit>()
    if(snapshot!=null)for((kind,name)in listOf("items" to "事项与目标","briefs" to "简报与回顾","memories" to "我的记忆")){
        for(entry in snapshot.rows(kind)){
            val title=entry.str("title").ifBlank {entry.str("text")}.ifBlank {entry.str("subject")}
            if(matches(title,entry.str("text"),name))hits+=Hit(kind,title.shortLine(65),name,entry.str("id"))
        }
    }
    assets.filter {matches(it.name)}.forEach { hits+=Hit("library",it.name,"产物与文件",it.id) }
    for((kind,name)in listOf("items" to "事项与目标","briefs" to "简报与回顾","memories" to "我的记忆",
        "approvals" to "审批与活动","schedules" to "提醒与定时任务","tools" to "技能与工具","me" to "设备与隐私"))
        if(matches(name))hits+=Hit(kind,name,"功能","")
    return hits
}
