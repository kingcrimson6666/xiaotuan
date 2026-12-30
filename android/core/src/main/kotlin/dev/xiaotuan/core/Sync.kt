package dev.xiaotuan.core

import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException

/** Values are namespaced to a verified enrollment. Pending operations and drafts are distinct. */
interface Vault {
    suspend fun get(key:String):String?
    suspend fun list(prefix:String):Map<String,String>
    suspend fun apply(entries:Map<String,String?>)
    suspend fun wipe()
}
suspend fun Vault.set(key:String,value:String?)=apply(mapOf(key to value))

class Outbox(private val store:Vault) {
    private val gate=Mutex()
    private val append=Mutex()
    private var lastCreated:Long?=null
    private fun key(id:String)="send/"+id.wireId()
    suspend fun list()=store.list("send/").values.map { Pending.from(JSONObject(it)) }.sortedBy { it.created }
    // Keep FIFO even across a clock correction, a restart, or a same-ms burst.
    // A slow POST holds gate, so appending must never wait for that lock.
    suspend fun enqueue(p:Pending)=append.withLock {
        check(store.get(key(p.id))==null)
        val previous=lastCreated ?: list().lastOrNull()?.created ?: Long.MIN_VALUE
        val created=maxOf(previous+1,p.created)
        store.apply(mapOf(key(p.id) to p.copy(created=created).json().toString(),"draft/"+p.entry to null))
        lastCreated=created
    }
    suspend fun cancel(id:String):Boolean=gate.withLock {
        val p=store.get(key(id))?.let { Pending.from(JSONObject(it)) } ?:return@withLock false
        if(p.stage !in setOf("waiting","failed"))return@withLock false
        store.set(key(id),null)
        true
    }
    suspend fun retry(id:String)=gate.withLock {
        val p=store.get(key(id))?.let { Pending.from(JSONObject(it)) } ?:return@withLock
        if(p.stage=="failed")save(p.copy(stage="unknown",error=""))
    }
    private suspend fun save(p:Pending)=store.set(key(p.id),p.json().toString())

    /** The first write makes ambiguous delivery recoverable even if Android kills this process. */
    suspend fun flush(net:Remote):Int=gate.withLock {
        var accepted=0
        for(p in list()) {
            if(p.stage=="failed"||p.stage=="accepted")continue
            try{
                val existing=if(p.stage=="waiting")null else try {
                    net.call("/requests/"+p.id.wireId())
                }catch(e:ApiProblem){if(e.status==404)null else throw e}
                val reply=existing?:run{
                    save(p.copy(stage="unknown",error=""))
                    net.call("/requests",p.body())
                }
                if(reply.str("id")!=p.id || reply.str("entry_id",p.entry)!=p.entry)
                    throw IOException("request mismatch")
                save(p.copy(stage="accepted",error=""))
                accepted++
            }catch(e:ApiProblem){
                if(e.revoked||e.status==401||e.transient)throw e
                save(p.copy(stage="failed",error=e.friendly))
            }
        }
        accepted
    }
    suspend fun confirm(rows:List<ChatRow>)=gate.withLock {
        val requests=rows.filter { it.role=="user" }.map { it.request }.toSet()
        val keys=list().filter { it.id in requests && it.stage!="waiting" }.associate { key(it.id) to null }
        if(keys.isNotEmpty())store.apply(keys)
    }
}

data class ViewData(val workspace:Workspace,val lines:Map<String,List<ChatRow>>)
/** A snapshot and its watermark commit together. Never advance based on the WebSocket alone. */
class Ledger(private val disk:Vault, val box:Outbox=Outbox(disk)){
    private val reads=Mutex()
    private val sync=Mutex()
    suspend fun cached():Workspace?=disk.get("workspace")?.let{Workspace.from(JSONObject(it)).withSeen(seen())}
    suspend fun history(id:String):List<ChatRow> = disk.get("chat/"+id.wireId())?.let {
        val rows=JSONArray(it)
        List(rows.length()){ index-> ChatRow.from(rows.getJSONObject(index)) }
    }.orEmpty()
    suspend fun seen():Map<String,Long> = disk.list("seen/").map { it.key.removePrefix("seen/") to it.value.toLong() }.toMap()
    suspend fun mark(id:String,seq:Long)=reads.withLock {
        val key="seen/"+id.wireId()
        if(seq>0 && seq>(disk.get(key)?.toLongOrNull()?:0L))disk.set(key,seq.toString())
    }
    suspend fun submitReads(net:Remote) {
        for((id,seq) in seen()){
            try{net.call("/conversations/"+id.wireId()+"/read",obj("result_seq" to seq))}
            catch(e:ApiProblem){ if(e.status!=404&&e.status!=409)throw e }
            reads.withLock {
                val k="seen/$id"
                if((disk.get(k)?.toLongOrNull()?:0L)<=seq)disk.set(k,null)
            }
        }
    }
    suspend fun reconcile(net:Remote,selected:String?,reset:Boolean=false):ViewData=sync.withLock {
        val data=net.call("/workspace/open",obj())
        val workspace=Workspace.from(data)
        val ids=mutableSetOf(workspace.main)
        if(!selected.isNullOrEmpty() && (workspace.find(selected)!=null||selected==workspace.main))ids+=selected
        val pending=box.list()
        ids+=pending.filter { it.stage=="accepted" }.map { it.entry }.filter { workspace.find(it)!=null }
        val old=if(reset)emptyList() else history(workspace.main)
        // A dispatch on an existing timeline record can be updated in place.
        val unsettled=old.filter { it.dispatch?.terminal==false }.map { it.request }.filter { it.isNotEmpty() }.distinct()
        for(id in unsettled.takeLast(6))try {
            net.call("/requests/"+id.wireId())
        }catch(e:ApiProblem){if(e.status!=404)throw e}
        val pages=coroutineScope {
            ids.map { id->async { id to net.timeline(id) } }.awaitAll().toMap()
        }
        val edits=mutableMapOf<String,String?>()
        if(reset)for(key in disk.list("chat/").keys)edits[key]=null
        for((cid,rows)in pages) {
            val snapshot=JSONArray()
            rows.takeLast(320).forEach { snapshot.put(it.source) }
            edits["chat/$cid"]=snapshot.toString()
        }
        edits["workspace"]=data.toString()
        disk.apply(edits)
        box.confirm(pages.values.flatten())
        ViewData(workspace.withSeen(seen()),pages)
    }
}

class DispatchStream(private val ledger:Ledger,private val net:Remote) {
    suspend fun listen(after:Long,update:suspend (Boolean)->Unit) {
        var cursor=after
        net.events(after).collect { e->
            if(e.reset||e.cursor>cursor){
                update(e.reset)
                cursor=e.cursor
            }
        }
    }
}
