package dev.xiaotuan.app

import android.app.Application
import android.util.Log
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import dev.xiaotuan.core.*
import kotlinx.coroutines.*
import org.json.JSONObject
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class LabValidation {
    private val args get()=InstrumentationRegistry.getArguments()
    private lateinit var app:Xiaotuan
    private lateinit var s:Session
    private val net get()=s.net
    private val run get()=args.getString("batch")?:"b1"
    @Before fun connect(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab") && args.getString("pilot")=="xt-emulator")
        app=ApplicationProvider.getApplicationContext()
        s=runBlocking{requireNotNull(app.load())}
        check(s.identity.direct && s.identity.account=="xt-lab" && s.identity.device==args.getString("enrolled"))
    }
    private suspend fun topics()=Workspace.from(net.call("/workspace/open",obj()))
    private suspend fun room(label:String):String {
        val w=topics()
        return w.topics.find{it.title==label}?.id?:net.call("/conversations",obj("title" to label)).getString("id")
    }
    @Test fun isolatesAndAuthenticatesCache():Unit=runBlocking{
        val db=Room.inMemoryDatabaseBuilder(app,CacheDb::class.java).build()
        try{
            val chosen=LocalVault(db,"chosen")
            val other=LocalVault(db,"other")
            val data="private fixture "+guid()
            chosen.set("draft/key",data)
            assertEquals(data,chosen.get("draft/key"))
            assertNull(other.get("draft/key"))
            val blob=db.data().find("chosen/draft/key")!!.payload
            assertFalse(blob.toString(Charsets.UTF_8).contains(data))
            assertTrue(runCatching{SafeBytes.open("other/draft/key",blob)}.isFailure)
            blob[blob.lastIndex]=(blob.last().toInt() xor 1).toByte()
            assertTrue(runCatching{SafeBytes.open("chosen/draft/key",blob)}.isFailure)
            assertNull(s.identity.secret.encoded)
            assertTrue(runCatching{app.registration.install("{}")}.isFailure)
        }finally{db.close()}
    }
    @Test fun disconnects():Unit=runBlocking{
        val id=room("连接恢复 "+run)
        val db=CacheDb.open(app)
        try{
            val v=LocalVault(db,"lab-tests-"+run)
            for(type in listOf("before-send","lost-receipt")){
                for(i in 0 until 20){
                    val p=Pending.create(id,"$type $run-$i")
                    val first=Outbox(v)
                    first.enqueue(p)
                    assertTrue("test ingress must cut the connection",runCatching{first.flush(net)}.isFailure)
                    assertEquals("unknown",first.list().single{it.id==p.id}.stage)
                    val resumed=Outbox(v)
                    assertEquals(1,resumed.flush(net))
                    val timeline=net.timeline(id)
                    assertEquals(1,timeline.count{it.request==p.id&&it.role=="user"})
                    resumed.confirm(timeline)
                    assertTrue(resumed.list().isEmpty())
                }
                Log.i("XTJourney","20/20 recovered: "+type)
            }
        }finally{db.close()}
    }
    private suspend fun recover(){
        s.ledger.box.flush(net)
        s.ledger.reconcile(net,null)
        assertTrue(s.ledger.box.list().isEmpty())
    }
    @Test fun killWindow():Unit=runBlocking {
        recover()
        val id=room("进程恢复 "+run)
        val i=args.getString("round")!!.toInt()
        val p=Pending.create(id,"terminate $run-$i")
        s.ledger.box.enqueue(p)
        s.ledger.box.flush(net)
        fail("lab host must have stopped this AVD process by now")
    }
    @Test fun afterKill():Unit=runBlocking {
        recover()
        val id=room("进程恢复 "+run)
        val history=net.timeline(id)
        val rows=history.filter{it.role=="user"&&it.text.startsWith("terminate $run-")}
        assertEquals(20,rows.size)
        assertEquals(20,rows.map{it.text}.distinct().size)
        assertEquals(20,history.count{turn->turn.dispatch?.status=="completed"&&rows.any{it.request==turn.request}})
        Log.i("XTJourney","20/20 force-stops recovered in persistent Room queue")
    }
    @Test fun revokeOtherLabPhone():Unit=runBlocking{
        val other="android-099900110099"
        val mine=s.identity.device
        val state=net.call("/security/status")
        assertTrue(state.rows("devices").any{it.str("id")==other&&it.optBoolean("active")})
        assertTrue(runCatching{net.revokeMobile(mine,mine)}.isFailure)
        assertTrue(runCatching{net.revokeMobile(mine,"lab-desktop")}.isFailure)
        net.revokeMobile(mine,other)
        val refreshed=net.call("/security/status")
        assertTrue(refreshed.rows("devices").any{it.str("id")==other&&!it.optBoolean("active")})
        assertTrue(refreshed.rows("devices").any{it.str("id")=="lab-desktop"&&it.optBoolean("active")})
    }
    @Test fun fourAnswers():Unit=runBlocking{
        val snapshot=topics()
        val main=net.timeline(snapshot.main)
        val proposals=main.filter{it.dispatch?.status=="completed" && snapshot.find(it.dispatch!!.target)?.title in
            listOf("明天的评审提纲","周末骑行清单","其他")}.map{it.dispatch!!}
        assertTrue(proposals.size>=4)
        val rendered=main.visibleRows(true)
        assertFalse(rendered.any{it.role=="assistant" && it.text.contains("气筒")})
        for(t in proposals){
            val child=net.timeline(t.target).visibleRows(false)
            val full=child.single{it.id==t.resultId}
            assertEquals("assistant",full.role)
            assertFalse(full.text.isBlank())
            assertFalse(t.preview.cleanPreview(snapshot.find(t.target)!!.title).contains("**"))
            if(full.text.contains("气筒")){
                assertTrue(full.text.endsWith("时候。"))
                assertTrue(full.text.length>t.preview.length)
            }
        }
    }
    @Test fun assistantChanges():Unit=runBlocking{
        val entry=room("个人助理联验 "+run)
        suspend fun send(text:String) {
            val p=Pending.create(entry,text)
            val answer=net.call("/requests",p.body())
            assertEquals(p.id,answer.getString("id"))
            withTimeout(10000){
                while(!net.call("/requests/"+p.id).rows("dispatches").any{it.str("status")=="completed"})delay(120)
            }
        }
        suspend fun change(action:String,v:JSONObject?=null,payload:JSONObject=obj()):JSONObject {
            return net.call("/assistant/commands",obj("command_id" to guid(),"action" to action,
                "target_id" to (v?.str("id")?:""),"expected_revision" to v?.opt("revision"),"payload" to payload))
        }
        val start=(100000..899999).random()
        val next=start+1
        send("请记住我的预算上限为"+start+"元")
        suspend fun appeared(collection:String,predicate:(JSONObject)->Boolean):JSONObject{
            repeat(45){
                net.call("/assistant").rows(collection).firstOrNull(predicate)?.let { return it }
                delay(200)
            }
            error("Assistant did not update "+collection)
        }
        val memory=appeared("memories"){it.str("role")=="user"&&it.str("text").contains(start.toString())}
        val revised=change("correct",memory,obj("text" to "预算上限"+next+"元"))
        val v=revised.rows("memories").first{it.str("text").contains(next.toString())}
        assertTrue(assistantHits(revised,emptyList(),start.toString()).none{it.kind=="memories"})
        val changed=change("forget",v)
        assertTrue(assistantHits(changed,emptyList(),next.toString()).none{it.kind=="memories"})
        assertTrue(net.call("/assistant").rows("memories").none{it.str("text").contains(next.toString())})
        Log.i("XTJourney","memory corrected and forgotten")
        send("我答应小林在周五 15 点的评审前把繁星预算给她。帮我跟进，提前一天上午 9 点提醒，先整理一份草稿。")
        var item=appeared("items"){it.str("title").contains("预算")||it.str("title").contains("繁星")}
        if(item.str("status")=="pending")item=change("accept",item).rows("items").first{it.str("id")==item.str("id")}
        if(item.str("status")!="completed"){
            val done=change("complete",item)
            assertFalse(done.rows("items").any{it.str("id")==item.str("id")&&it.str("status")=="active"})
        }
        val brief=change("brief",payload=obj("period" to "week"))
        assertTrue(brief.rows("briefs").any{it.str("period")=="week"})
        Log.i("XTJourney","personal item, brief and search synchronized")
    }
    @Test fun localFiles():Unit=runBlocking{
        val file=net.upload("notes.md","周末骑行\n出发时间 08:30".toByteArray())
        assertTrue(file.size>0)
        assertTrue(net.library().any{it.id==file.id&&it.hash==file.hash})
    }
    @Test fun simultaneousDecisionAndLostAcknowledgement():Unit=runBlocking{
        var accepted=0
        var rejected=0
        repeat(21){i->
            val title=if(i==20)"lost-xt" else "race-xt"
            val row=net.call("/security/proposals",obj("recipient" to "android@xt.example.test","subject" to title,
                "body" to "仅在测试收件箱存储 "+i,"purpose" to "站内模拟双端竞态","attachments" to org.json.JSONArray(),"operation_id" to guid()))
            val id=row.getString("id")
            val before=net.approval(id)
            val attempt=runCatching{net.decide(before,i%2==0,guid(),true)}
            val err=attempt.exceptionOrNull()
            if(i==20)assertTrue(err is java.io.IOException && err !is ApiProblem)
            else if(err!=null)assertTrue("collision "+err.javaClass.name,err is ApiProblem&&err.status==409)
            val actual=net.approval(id)
            when(actual.state){
                "completed"->{accepted++;assertFalse(actual.original.isNull("receipt"))}
                "rejected"->{rejected++;assertTrue(actual.original.isNull("receipt"))}
                else->error("unexpected outcome "+actual.state)
            }
            assertTrue(runCatching{net.decide(before,true,guid(),true)}.isFailure)
            assertEquals(actual.state,net.approval(id).state)
        }
        assertEquals(21,accepted+rejected)
        Log.i("XTJourney","20 simultaneous decisions + 1 lost receipt: completed="+accepted+" rejected="+rejected)
    }
    @Test fun normalizedClockAndOrder(){
        val instant="2026-12-20T09:46:26.448598+00:00"
        val utc="2026-12-20T09:46:26.448598Z"
        val local="2026-12-20T17:46:26.448598+08:00"
        assertNotNull(serverInstant(instant))
        assertEquals(serverInstant(utc),serverInstant(local))
        assertEquals(serverInstant(utc),serverInstant(instant))
        val expected=serverInstant(local)!!.atZone(java.time.ZoneId.systemDefault())
            .format(java.time.format.DateTimeFormatter.ofPattern("HH:mm"))
        assertTrue(localTime(instant).endsWith(expected))
        val newer=obj("id" to "newer","latest_result_seq" to 1,"last_reply_at" to instant)
        val older=obj("id" to "older","latest_result_seq" to 2,"last_reply_at" to "2026-12-20T17:46:25+08:00")
        val workspace=Workspace.from(obj("main_id" to "main","cursor" to 1,
            "conversations" to org.json.JSONArray().put(older).put(newer)))
        assertEquals(listOf("newer","older"),workspace.visible().map{it.id})
    }
    @Test fun longHistory():Unit=runBlocking{
        val id=room("长对话 "+run)
        val existing=net.timeline(id).count{it.role=="user"}
        for(i in existing until 56){
            val task=Pending.create(id,"整理条目 "+i)
            net.call("/requests",task.body())
        }
        withTimeout(25000){
            while(net.timeline(id).count{it.dispatch?.status=="completed"}<56)delay(250)
        }
        val rows=net.timeline(id).visibleRows(false)
        assertEquals(112,rows.size)
        assertEquals(112,rows.distinctBy{it.id}.size)
        assertTrue(rows.first().text.endsWith(" 0"))
        assertTrue(rows.last().text.contains(" 55"))
        val history=s.ledger.reconcile(net,id).lines.getValue(id)
        assertEquals(rows.map{it.id},history.visibleRows(false).map{it.id})
        Log.i("XTJourney","112 messages synchronized across pages")
    }
    @Test fun decision():Unit=runBlocking{
        val draft=net.call("/security/proposals",obj("recipient" to "qa@example.test","subject" to "预算复核",
            "body" to "仅在内测站内生成回执","purpose" to "审批流程演练","attachments" to org.json.JSONArray(),"operation_id" to guid()))
        val id=draft.getString("id")
        val view=net.approval(id)
        assertTrue("can act status="+view.state+" expiry="+view.expires,view.canAct(System.currentTimeMillis()/1000))
        assertTrue(runCatching{net.decide(view,true,guid(),false)}.isFailure)
        assertTrue(runCatching{net.decide(view.copy(title="changed"),true,guid(),true)}.isFailure)
        val deny=net.decide(view,false,guid(),true)
        assertEquals("rejected",deny.state)
        assertTrue(runCatching{net.decide(view,true,guid(),true)}.isFailure)
        assertEquals("rejected",net.approval(id).state)
    }
}
