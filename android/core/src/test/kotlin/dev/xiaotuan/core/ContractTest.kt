package dev.xiaotuan.core

import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import org.json.JSONObject
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.security.MessageDigest
import java.util.Base64

private class Memory:Vault{
    private val data=linkedMapOf<String,String>()
    override suspend fun get(key:String)=synchronized(data){data[key]}
    override suspend fun list(prefix:String)=synchronized(data){data.filterKeys { it.startsWith(prefix) }}
    override suspend fun apply(entries:Map<String,String?>) {
        synchronized(data) { entries.forEach{(key,value)->if(value==null)data.remove(key) else data[key]=value} }
    }
    override suspend fun wipe()=synchronized(data){data.clear()}
}
private class Fake(val eventsList:List<Event> = emptyList(),val answer:suspend(String,JSONObject?,String)->JSONObject):Remote{
    override fun events(after:Long)=eventsList.asFlow()
    override suspend fun call(path:String,body:JSONObject?,method:String)=answer(path,body,method)
}
private fun task(seq:Int)=Pending("request-$seq","main","任务$seq",null,"Asia/Shanghai",1000L+seq)
private fun row(q:Pending)=obj("id" to "item-"+q.id,"request_id" to q.id,"role" to "user","text" to q.text)
private fun topic(id:String,seq:Int,at:String="2026-12-18T10:00:00Z",read:Int=0)=obj(
    "id" to id,"last_reply_at" to at,"latest_result_seq" to seq,"read_seq" to read,"title" to id)
private fun directory(vararg items:JSONObject)=obj("main_id" to "main","conversations" to JSONArray(items.toList()),"cursor" to 45)
private suspend inline fun <reified T:Throwable> expect(block:()->Any?):T{
    try{block()}catch(e:Throwable){if(e is T)return e else throw e}
    error("expected an exception")
}
class ContractTest {
    @Test fun publicModelErrorsAreSafeAndDistinct(){
        val cases=mapOf("insufficient_quota" to "模型额度不足","rate_limit_exceeded" to "模型请求过于频繁",
            "turn_failed" to "核对已执行","model_unavailable" to "模型服务暂时不可用","turn_interrupted" to "任务已中断")
        for((code,label)in cases){
            val task=Dispatch.from(obj("status" to "failed","error_code" to code,"error" to "private debug data"))
            assertTrue(task.error.contains(label))
            assertFalse(task.error.contains("private"))
            val problem=httpProblem(429,obj("error" to obj("code" to code,"message" to "private debug data")))
            assertTrue(problem.friendly.contains(label))
            assertFalse(problem.transient)
        }
        assertTrue(httpProblem(503,obj("error" to "result_unknown")).transient)
        assertTrue(httpProblem(429,obj("error" to "rate_limited")).transient)
        assertTrue(httpProblem(429,null).transient)
        assertFalse(httpProblem(503,obj("error" to "insufficient_quota")).transient)
        assertTrue(Dispatch.from(obj("status" to "completed","result" to "如何解决额度不足？")).error.isEmpty())
    }
    @Test fun interruptedIsNotQuotaAndOldErrorsDoNotFollowNewTurns(){
        val interrupted=Dispatch.from(obj("status" to "failed","error_code" to "turn_interrupted","error" to "旧错误 额度不足"))
        assertTrue(interrupted.reviewBeforeRetry && interrupted.interrupted && interrupted.terminal)
        assertEquals("已中断",interrupted.stateLabel)
        assertFalse(interrupted.error.contains("额度"))
        assertTrue(Dispatch.from(obj("status" to "unknown")).reviewBeforeRetry)
        for(stage in listOf("queued","running","completed")){
            val next=Dispatch.from(obj("status" to stage,"error_code" to "insufficient_quota","error" to "旧的额度不足"))
            assertTrue(next.error.isEmpty())
            assertFalse(next.reviewBeforeRetry)
        }
    }
    @Test fun rejectedModelRequestDoesNotBlockOrAutomaticallyReplay()=runBlocking{
        val box=Outbox(Memory())
        val posts=mutableListOf<String>()
        val remote=Fake{_,body,_->
            val key=body!!.getString("client_request_id")
            posts.add(key)
            if(key==task(1).id)throw httpProblem(429,obj("error_code" to "insufficient_quota"))
            obj("id" to key)
        }
        box.enqueue(task(1));box.enqueue(task(2))
        assertEquals(1,box.flush(remote))
        repeat(3){assertEquals(0,box.flush(remote))}
        assertEquals(listOf(task(1).id,task(2).id),posts)
        assertEquals(listOf("failed","accepted"),box.list().map{it.stage})
        assertTrue(box.list().first().error.contains("额度不足"))
    }
    @Test fun appendDuringBlockedPostPreservesOrderEvenAcrossReopen()=runBlocking{
        val vault=Memory()
        val box=Outbox(vault)
        val started=CompletableDeferred<Unit>()
        val unblock=CompletableDeferred<Unit>()
        val posts=mutableListOf<String>()
        val remote=Fake{_,b,_->
            val key=b!!.getString("client_request_id")
            posts.add(key)
            started.complete(Unit)
            unblock.await()
            obj("id" to key)
        }
        box.enqueue(task(1))
        val sending=async{box.flush(remote)}
        withTimeout(3000){
            started.await()
            box.enqueue(task(2).copy(created=task(1).created))
            box.enqueue(task(3).copy(created=10L))
        }
        unblock.complete(Unit)
        assertEquals(1,sending.await())
        val reopened=Outbox(vault)
        reopened.enqueue(task(4).copy(created=5L))
        assertEquals(3,reopened.flush(remote))
        assertEquals((1..4).map{task(it).id},posts)
    }
    @Test fun onePreviewAndSingleFullNativeResult(){
        val answer="已核对。".repeat(90)
        val d=obj("id" to "dispatch","role" to "dispatch","dispatch" to obj(
            "id" to "d","status" to "completed","result_id" to "a","result_preview" to "预览",
            "result" to answer,"target_id" to "child"))
        val native=obj("id" to "a","role" to "assistant","text" to answer,"result_seq" to 17)
        val raw=listOf(ChatRow.from(d),ChatRow.from(native))
        assertEquals("预览",raw.visibleRows(true).single().dispatch!!.preview)
        val full=raw.visibleRows(false).single()
        assertEquals("a",full.id)
        assertEquals(17L,full.resultSeq)
        assertEquals(answer,full.text)
        assertEquals(answer,raw.take(1).visibleRows(false).single().text)
    }
    @Test fun attachmentGuardRunsBeforeFileRead(){
        listOf("记录.MD","日程.csv","说明.txt").forEach(::requireAttachmentName)
        listOf("txt","../日程.csv","photo.jpg",".md","测试.txt.exe").forEach{
            assertTrue(runCatching{requireAttachmentName(it)}.isFailure)
        }
    }
    @Test fun earlierResultIsAvailableAfterPagedSyncWithUnchangedTail()=runBlocking{
        val ledger=Ledger(Memory())
        val remote=Fake{path,_,_->
            when{
                path=="/workspace/open" -> directory(topic("child",1200))
                path.startsWith("/conversations/main/")->obj("items" to JSONArray())
                else->{
                    val after=path.substringAfter("after=").substringBefore("&").toInt()
                    val items=JSONArray()
                    for(i in after+1..after+100)items.put(obj("id" to "r$i","role" to "assistant",
                        "text" to "答复 $i","result_seq" to i,"conversation_id" to "child"))
                    obj("items" to items,"cursor" to after+100,"has_more" to (after+100<1200))
                }
            }
        }
        ledger.reconcile(remote,"child")
        val cached=ledger.history("child")
        assertEquals(320,cached.size)
        assertFalse(cached.any{it.id=="r187"})
        val full=ledger.reconcile(remote,"child").lines.getValue("child")
        assertEquals(cached.last().id,full.last().id)
        assertEquals("答复 187",full.single{it.id=="r187"}.text)
    }
    @Test fun recoverSixtyDisconnects()=runBlocking {
        // Fresh process per retry. A lost receipt must be looked up by original key.
        for(mode in 0..2)repeat(20){ i->
            val disk=Memory()
            val q=task(i)
            var writes=0
            var accepted=0
            var gets=0
            val net=Fake{ path,b,_->
                when(path){
                    "/requests"->{
                        assertEquals(q.id,b!!.getString("client_request_id"))
                        writes++
                        if(mode==0&&writes==1)throw IOException("before delivery")
                        accepted++
                        if(mode==1&&writes==1)throw IOException("receipt lost")
                        if(mode==2&&writes==1)throw CancellationException("process killed")
                        obj("id" to q.id,"entry_id" to q.entry)
                    }
                    "/requests/"+q.id->{
                        gets++
                        if(accepted==0)throw ApiProblem(404,"not_found","")
                        obj("id" to q.id,"entry_id" to q.entry)
                    }
                    "/workspace/open"->directory()
                    "/conversations/main/timeline?after=0&limit=100"->obj("items" to JSONArray().put(row(q)))
                    else->error(path)
                }
            }
            disk.set("draft/main","old")
            val first=Outbox(disk)
            first.enqueue(q)
            assertNull(disk.get("draft/main"))
            assertTrue(runCatching{first.flush(net)}.isFailure)
            assertEquals("unknown",first.list().single().stage)
            assertFalse(first.cancel(q.id))
            val restarted=Ledger(disk)
            assertEquals(1,restarted.box.flush(net))
            assertEquals(1,gets)
            assertEquals(1,accepted)
            assertEquals(0,restarted.box.flush(net))
            assertEquals("accepted",restarted.box.list().single().stage)
            val result=restarted.reconcile(net,null)
            assertEquals(1,result.lines["main"]!!.size)
            assertTrue(restarted.box.list().isEmpty())
            assertEquals(q.text,Ledger(disk).history("main").single().text)
        }
    }
    @Test fun orderSurvivesConcurrentFlushAndManualCancel()=runBlocking{
        val box=Outbox(Memory())
        val order=mutableListOf<String>()
        val net=Fake{_,b,_->
            delay(3)
            val key=b!!.getString("client_request_id")
            order.add(key)
            obj("id" to key)
        }
        (0..30).map(::task).forEach{box.enqueue(it)}
        assertTrue(box.cancel(task(5).id))
        val counts=(1..6).map{async{box.flush(net)}}.awaitAll()
        assertEquals(30,counts.sum())
        assertEquals((0..30).filter{it!=5}.map{task(it).id},order)
    }
    @Test fun failureDoesNotSpinOrBlockNextTask()=runBlocking{
        val box=Outbox(Memory())
        var writes=0
        val net=Fake{_,b,_->
            writes++
            if(writes==1)throw ApiProblem(422,"quota_exhausted",friendly(422,"quota_exhausted"))
            obj("id" to b!!.getString("client_request_id"))
        }
        box.enqueue(task(1));box.enqueue(task(2))
        assertEquals(1,box.flush(net));assertEquals(0,box.flush(net))
        assertEquals(2,writes)
        assertTrue(box.list().first().error.contains("额度不足"))
        assertTrue(box.cancel(task(1).id))
    }
    @Test fun mismatchedReceiptStaysRecoverable()=runBlocking{
        val box=Outbox(Memory())
        box.enqueue(task(7))
        expect<IOException>{box.flush(Fake{_,_,_->obj("id" to "other")})}
        assertEquals("unknown",box.list().single().stage)
    }
    @Test fun chronologicalPinsAndNewerReply()=runBlocking {
        val w=Workspace.from(directory(topic("one",11),topic("new",3,"2026-12-19T08:00:00+08:00"),
            topic("pin",1),topic("old",18).put("archived",true),topic("main",100)).put("pinned_ids",JSONArray().put("pin")))
        assertEquals(listOf("pin","new","one"),w.visible().map{it.id})
        assertEquals("old",w.visible(true).single().id)
        assertFalse(w.withSeen(mapOf("one" to 11L)).find("one")!!.unread)
        assertTrue(w.withSeen(mapOf("one" to 10L)).find("one")!!.unread)
        assertEquals(11L,w.withSeen(mapOf("one" to 999L)).find("one")!!.readSeq)
    }
    @Test fun lateReadReceiptCannotSwallowNextReply()=runBlocking {
        val l=Ledger(Memory())
        l.mark("one",11)
        l.submitReads(Fake{_,b,_->
            assertEquals(11L,b!!.getLong("result_seq"))
            l.mark("one",13)
            obj()
        })
        assertEquals(mapOf("one" to 13L),l.seen())
        l.mark("one",12)
        l.submitReads(Fake{_,b,_->assertEquals(13,b!!.getInt("result_seq"));obj()})
        assertTrue(l.seen().isEmpty())
    }
    @Test fun eventDuplicateAndReset()=runBlocking{
        val l=Ledger(Memory())
        val seen=mutableListOf<Boolean>()
        val net=Fake(listOf(Event(12),Event(13),Event(13),Event(9),Event(7,true),Event(9))){_,_,_->error("unexpected")}
        DispatchStream(l,net).listen(12){seen+=it}
        assertEquals(listOf(false,true,false),seen)
    }
    @Test fun failedSnapshotDoesNotCommitWatermarkOrRemovePending()=runBlocking{
        val disk=Memory()
        val old=directory(topic("a",2)).put("cursor",22)
        disk.set("workspace",old.toString())
        disk.set("chat/a",JSONArray().put(row(task(1))).toString())
        val l=Ledger(disk)
        val net=Fake{path,_,_-> if(path=="/workspace/open")directory() else throw IOException()}
        expect<IOException>{l.reconcile(net,null,true)}
        assertEquals(22L,l.cached()!!.cursor)
        assertEquals(1,l.history("a").size)
        l.reconcile(Fake{path,_,_->if(path=="/workspace/open")directory()else obj("items" to JSONArray())},null,true)
        assertTrue(l.history("a").isEmpty())
        assertEquals(45L,l.cached()!!.cursor)
    }
    @Test fun longHistoryDeduplicatesAndRefusesWrongRoom()=runBlocking {
        var start=0
        val net=Fake{path,_,_->
            assertTrue(path.contains("after=$start&"))
            val page=(maxOf(0,start-1)..start+99).map{row(task(it))}
            start+=100
            obj("cursor" to start,"items" to JSONArray(page),"has_more" to (start<400))
        }
        assertEquals(400,net.timeline("a").size)
        expect<IOException>{Fake{_,_,_->obj("has_more" to true,"cursor" to 0)}.timeline("a")}
        val badRow=row(task(7)).put("conversation_id","b")
        expect<IOException>{Fake{_,_,_->obj("items" to JSONArray().put(badRow))}.timeline("a")}
        Unit
    }
    @Test fun aliasesAndSensitiveErrors(){
        assertTrue(friendly(402,"insufficient_quota").contains("额度不足"))
        assertTrue(friendly(429,"rate_limited").contains("频繁"))
        assertTrue(friendly(502,"").contains("云端"))
        assertTrue(friendly(401,"authorization_changed").contains("撤销"))
        assertFalse(friendly(502,"", "https://should.not.leak").contains("https"))
        assertTrue(java.net.SocketTimeoutException().forUser().contains("私网"))
        assertTrue(javax.net.ssl.SSLException("X").forUser().contains("证书"))
        assertEquals("好🐼…","好🐼好的".shortLine(2))
        assertTrue(runCatching{"x/../y".wireId()}.isFailure)
    }
    @Test fun previewIsBoundedAndCompleteAnswerRemains(){
        val long="小团".repeat(200)
        val d=Dispatch.from(obj("status" to "completed","result" to long,"target_id" to "one","result_id" to "r1"))
        assertTrue(d.terminal)
        assertEquals(83,d.preview.length)
        assertEquals(long,ChatRow.from(obj("id" to "r1","text" to long,"role" to "assistant")).text)
    }
    @Test fun freshApprovalsOnlyAndNoUnexpectedExternalDelivery()=runBlocking{
        fun approval()=obj("id" to "review","intent_hash" to "hash","recipient" to "test.invalid",
            "body" to "test","subject" to "test","status" to "pending","connector" to "mock_mail","expires_at" to 10000L)
        val old=ApprovalDetail.from(approval())
        val changes=listOf("intent_hash" to "new","subject" to "changed","body" to "changed","recipient" to "other",
            "expires_at" to 700,"status" to "completed","id" to "another","connector" to "outlook")
        for((k,v) in changes) {
            var writes=0
            val net=Fake{_,b,_-> if(b!=null)writes++;approval().put(k,v)}
            assertTrue(runCatching {net.decide(old,true,guid(),true){10}}.isFailure)
            assertEquals(0,writes)
        }
        val off=Fake{_,_,_->error("offline must not make a call")}
        expect<IllegalArgumentException>{off.decide(old,true,guid(),false){10}}
        val expired=Fake{_,b,_->assertNull(b);approval()}
        expect<ApiProblem>{expired.decide(old,true,guid(),true){10000}}
        val real=approval().put("connector","outlook")
        expect<IllegalArgumentException>{Fake{_,b,_->assertNull(b);real}.decide(ApprovalDetail.from(real),true,guid(),true){10}}
        val op=guid()
        val yes=Fake{_,b,_->if(b==null)approval() else{
            assertEquals("approve",b.getString("decision"))
            assertEquals(op,b.getString("operation_id"))
            approval().put("status","approved")
        }}
        assertEquals("approved",yes.decide(old,true,op,true){10}.state)
    }
    @Test fun searchRecomputesAgainstLatestSnapshot(){
        val fact=obj("id" to "f1","text" to "燕麦拿铁")
        assertEquals("f1",assistantHits(obj("memories" to JSONArray().put(fact)),emptyList(),"拿铁").single().ref)
        assertTrue(assistantHits(obj(),emptyList(),"拿铁").isEmpty())
        assertEquals("approvals",assistantHits(null,emptyList(),"审批").single().kind)
    }
    @Test fun attachmentLimitsAndCorruptData()=runBlocking {
        val content="A".repeat(126500).toByteArray()
        val sum=MessageDigest.getInstance("SHA-256").digest(content).joinToString(""){ "%02x".format(it) }
        val file="a".repeat(32)
        var bytes=0
        val net=Fake{path,b,_->
            assertEquals("/tools/upload",path)
            assertEquals(bytes,b!!.getInt("offset"))
            bytes+=Base64.getDecoder().decode(b.getString("data")).size
            obj("id" to file,"offset" to bytes,"ready" to (bytes==content.size),"sha256" to sum)
        }
        val asset=net.upload("notes.md",content)
        assertEquals(sum,asset.hash)
        assertEquals(bytes,content.size)
        expect<IllegalArgumentException>{net.upload("../../bad.txt",content)}
        expect<IllegalArgumentException>{net.upload("bad.exe",content)}
        expect<IllegalArgumentException>{net.upload("bad.txt",byteArrayOf(-1))}
        expect<IllegalArgumentException>{net.upload("huge.txt",ByteArray(FILE_LIMIT+1))}
        val report=asset.copy(kind="report")
        fun source(bad:Boolean)=Fake{path,_,_->
            val start=path.substringAfter("offset=").toInt()
            val block=content.copyOfRange(start,minOf(content.size,start+49152))
            if(bad)block[0]=42
            obj("offset" to start,"size" to bytes,"id" to file,"data" to Base64.getEncoder().encodeToString(block),"sha256" to sum)
        }
        assertArrayEquals(content,source(false).download(report))
        expect<IllegalArgumentException>{source(true).download(report)}
        Unit
    }
}
