package dev.xiaotuan.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.ViewModelProvider
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.ext.junit.runners.AndroidJUnit4
import android.util.Log
import dev.xiaotuan.core.*
import kotlinx.coroutines.*
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith

/** Explicit opt-in. Run only on an enrolled disposable AVD, never a user's phone. */
@RunWith(AndroidJUnit4::class)
class PilotJourney {
    @get:Rule val ui=createAndroidComposeRule<MainActivity>()
    private lateinit var desk:Desk
    private val args get()=InstrumentationRegistry.getArguments()
    @Before fun ready(){
        Assume.assumeTrue(args.getString("pilot")=="xt-emulator")
        check(android.os.Build.MODEL.contains("sdk",true))
        ui.runOnIdle { desk=ViewModelProvider(ui.activity)[Desk::class.java] }
        ui.waitUntil(35000){desk.online && desk.main.isNotEmpty()}
        val expected=if(BuildConfig.APPLICATION_ID.endsWith(".lab"))"xt-lab" else "synthetic-a"
        check(desk.identity?.account==expected&&desk.identity?.device==args.getString("enrolled"))
        ui.runOnIdle { desk.openChat(desk.main) }
        ui.waitForIdle()
    }
    private fun typeAndSend(text:String):String{
        val input=ui.onNodeWithTag("input")
        input.performTextReplacement(text)
        val previous=desk.outbox.map{it.id}.toSet()
        val t=android.os.SystemClock.elapsedRealtime()
        ui.onNodeWithTag("send").performClick()
        ui.waitUntil(8000){desk.draft.isEmpty()&&desk.outbox.any{it.id !in previous&&it.text==text}||
            desk.currentRows.any{it.role=="user"&&it.text==text&&it.request !in previous}}
        Log.i("XTJourney","input accepted in ms="+(android.os.SystemClock.elapsedRealtime()-t))
        return desk.outbox.lastOrNull{it.text==text}?.id?:desk.currentRows.last{it.role=="user"&&it.text==text}.request
    }
    @Test fun route(){
        val id=typeAndSend("准备明天的评审提纲，另列周末骑行清单")
        ui.waitUntil(48000){desk.currentRows.any{it.request==id&&it.dispatch!=null}||desk.outbox.any{it.id==id&&it.stage=="failed"}}
        val dispatches=desk.currentRows.filter{it.request==id}.mapNotNull{it.dispatch}
        Log.i("XTJourney","routes="+dispatches.size+" targets="+dispatches.map{it.target}.distinct().size+" status="+dispatches.map{it.status})
        assertEquals(2,dispatches.map{it.target}.distinct().size)
        assertTrue(dispatches.none{it.target.isEmpty()||it.target==desk.main})
        val follow=typeAndSend("给刚才的评审提纲加一条风险检查。")
        val other=typeAndSend("你好")
        val ids=listOf(id,follow,other)
        ui.waitUntil(140000){ids.all { key->desk.currentRows.any{it.request==key&&it.dispatch!=null} } &&
            desk.currentRows.filter{it.request in ids}.mapNotNull{it.dispatch}.all{it.terminal}}
        val tasks=desk.currentRows.filter{it.request in ids}.mapNotNull{it.dispatch}
        Log.i("XTJourney","terminal="+tasks.map{it.status}+" quota="+tasks.count{it.error.contains("额度")||it.preview.contains("额度")})
        assertTrue(desk.currentRows.first{it.request==follow&&it.dispatch!=null}.dispatch!!.target in dispatches.map{it.target})
        val casual=desk.currentRows.first{it.request==other&&it.dispatch!=null}.dispatch!!
        assertEquals("其他",desk.workspace?.find(casual.target)?.title)
        assertTrue(tasks.all{it.status=="completed"})
    }
    @Test fun previewOpensSingleFullReply(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val id=typeAndSend("准备明天的评审提纲，另列周末骑行清单")
        ui.waitUntil(45000){desk.currentRows.count{it.request==id&&it.dispatch?.status=="completed"}==2}
        val tasks=desk.currentRows.filter{it.request==id}.mapNotNull{it.dispatch}
        val ride=tasks.single{it.preview.contains("骑行")||desk.workspace?.find(it.target)?.title=="周末骑行清单"}
        val ending="骑行途中记得补水"
        ui.onAllNodesWithText(ending,substring=true).assertCountEquals(0)
        ui.onNodeWithTag("history").performScrollToNode(hasTestTag("route-"+ride.id))
        ui.onNodeWithTag("route-"+ride.id).performClick()
        ui.waitUntil(15000){desk.selected==ride.target&&desk.anchor.isEmpty()&&
            desk.currentRows.visibleRows(false).count{it.id==ride.resultId&&it.text.contains(ending)}==1}
        ui.onAllNodesWithText(ending,substring=true).assertCountEquals(1)
        assertFalse(desk.current!!.unread)
        ui.runOnIdle{desk.back()}
        ui.waitUntil(5000){desk.isMain}
    }
    @Test fun anchorResolvedWhenOnlyOlderHistoryArrives(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val net=(ui.activity.application as Xiaotuan).session!!.net
        val id=runBlocking{net.call("/conversations",obj("title" to "早期答复核对 "+guid().take(5))).getString("id")}
        val rows=runBlocking{
            repeat(16){net.call("/requests",Pending.create(id,"第 "+it+" 条记录").body())}
            withTimeout(25000){
                var history=net.timeline(id)
                while(history.count{it.dispatch?.status=="completed"}<16){
                    delay(180)
                    history=net.timeline(id)
                }
                history
            }
        }
        val record=rows.first{it.dispatch?.status=="completed"}.dispatch!!.resultId
        val expected=rows.visibleRows(false).single{it.id==record}
        // Only the cached result is stale. Every subsequent refresh reads the
        // actual child timeline; unrelated socket events cannot erase the fixture.
        val cached=rows.map{r->
            if(r.dispatch?.resultId!=record)r else r.copy(dispatch=r.dispatch!!.copy(
                resultId="",status="running",preview=""))
        }
        assertEquals(rows.last().id,cached.last().id)
        assertFalse(cached.visibleRows(false).any{it.id==record})
        ui.runOnIdle{desk.refreshSoon()}
        ui.waitUntil(15000){desk.workspace?.find(id)?.unread==true}
        ui.runOnIdle{
            desk.messages[id]=cached
            desk.openChat(id,record)
            assertEquals(record,desk.anchor)
            assertTrue(desk.current!!.unread)
        }
        ui.waitUntil(15000){desk.selected==id&&desk.anchor.isEmpty()&&
            desk.currentRows.visibleRows(false).any{it.id==record}}
        ui.onNodeWithText(expected.text).assertIsDisplayed()
        assertTrue("Reading an earlier answer cannot acknowledge a later result",desk.current!!.unread)
        ui.runOnIdle{desk.back()}
    }
    @Test fun skillQueryOnlyPreparesDraft(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val previous=desk.outbox.map{it.id}
        val saved=desk.draft
        try{
            ui.runOnIdle{desk.edit("保留这一条草稿");desk.prepareSkillQuery()}
            assertEquals("保留这一条草稿",desk.draft)
            ui.runOnIdle{desk.edit("");desk.go("tools")}
            ui.onNodeWithText("查询云端技能").performClick()
            ui.waitUntil(5000){desk.page=="chat"&&desk.isMain&&desk.draft.contains("pa_skills")}
            assertEquals(previous,desk.outbox.map{it.id})
            ui.onNodeWithTag("send").assertIsEnabled()
        }finally{ui.runOnIdle{desk.openChat(desk.main);desk.edit(saved)}}
    }
    @Test fun echoAndRead(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val net=(ui.activity.application as Xiaotuan).session!!.net
        val label="消息回显 "+guid().take(5)
        val id=runBlocking {net.call("/conversations",obj("title" to label)).getString("id")}
        ui.runOnIdle{desk.refreshSoon()}
        ui.waitUntil(15000){desk.workspace?.find(id)!=null}
        val samples=java.util.concurrent.CopyOnWriteArrayList<Long>()
        val sent=java.util.concurrent.ConcurrentHashMap<String,Long>()
        ui.runOnIdle{
            desk.openChat(id)
            desk.echoProbe={key,visible->
                val time=android.os.SystemClock.elapsedRealtimeNanos()
                if(visible)sent.remove(key)?.let{samples.add((time-it)/1000)}
                else sent[key]=time
            }
        }
        ui.waitUntil(12000){desk.selected==id&&!desk.busy}
        val input=ui.onNodeWithTag("input")
        val send=ui.onNodeWithTag("send")
        for(i in 0 until 30){
            val message="核对第 "+(i+1)+" 项"
            input.performTextReplacement(message)
            ui.waitUntil(5000){desk.draft==message&&desk.selected==id}
            send.assertIsEnabled().performClick()
            try{ui.waitUntil(5000){samples.size==i+1}}
            catch(e:Throwable){
                Log.i("XTPerf","echo timeout sent="+(i+1)+" measured="+samples.size+" history="+desk.currentRows.size+" pending="+desk.outbox.size)
                throw e
            }
        }
        ui.runOnIdle{desk.echoProbe=null}
        val sorted=samples.sorted()
        Log.i("XTPerf","echo submit to visible layout us n="+samples.size+" p50="+sorted[14]+" p95="+sorted[28]+" max="+sorted.last())
        assertEquals(30,samples.size)
        ui.waitUntil(45000){desk.outbox.isEmpty()&&desk.currentRows.count{it.dispatch?.status=="completed"}==30}
        val rows=desk.currentRows.filter{it.role=="user"}
        assertEquals((1..30).map{"核对第 "+it+" 项"},rows.map{it.text})
        assertTrue("slow local echo "+sorted[28],sorted[28]<=150000L)
    }
    @Test fun mainDispatchBurst(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val id=desk.main
        val message="准备明天的评审提纲，另列周末骑行清单"
        val ids=java.util.concurrent.CopyOnWriteArrayList<String>()
        val samples=java.util.concurrent.CopyOnWriteArrayList<Long>()
        val sent=java.util.concurrent.ConcurrentHashMap<String,Long>()
        ui.runOnIdle{
            check(desk.isMain&&desk.target.isEmpty())
            desk.echoProbe={key,visible->
                val at=android.os.SystemClock.elapsedRealtimeNanos()
                if(visible)sent.remove(key)?.let{samples.add((at-it)/1000)}
                else {ids.add(key);sent[key]=at}
            }
        }
        val input=ui.onNodeWithTag("input")
        val send=ui.onNodeWithTag("send")
        try{
            repeat(30){i->
                input.performTextReplacement(message)
                ui.waitUntil(6000){desk.draft==message&&desk.selected==id}
                send.assertIsEnabled().performClick()
                ui.waitUntil(6000){samples.size==i+1&&desk.draft.isEmpty()}
            }
        }finally{ui.runOnIdle{desk.echoProbe=null}}
        assertEquals(30,ids.toSet().size)
        val sorted=samples.sorted()
        Log.i("XTPerf","main double dispatch submit to visible layout us n="+samples.size+" p50="+sorted[14]+" p95="+sorted[28]+" max="+sorted.last())
        val keys=ids.toHashSet()
        ui.waitUntil(180000){
            desk.outbox.isEmpty()&&desk.currentRows.count{it.request in keys&&it.dispatch?.terminal==true}==60
        }
        val rows=desk.currentRows.filter{it.request in keys}
        assertEquals(ids.toList(),rows.filter{it.role=="user"}.map{it.request})
        assertFalse(rows.visibleRows(true).any{it.role=="assistant"})
        for(key in ids){
            val pair=rows.filter{it.request==key}.mapNotNull{it.dispatch}
            assertEquals(2,pair.size)
            assertTrue(pair.all{it.target.isNotEmpty()&&it.target!=id&&it.status=="completed"})
            assertEquals(2,pair.map{it.target}.distinct().size)
        }
        Log.i("XTJourney","30 main inputs, 60 completed routes, 2 distinct targets per input, no duplicated answer")
        assertTrue("slow main echo "+sorted[28],sorted[28]<=150000L)
    }
    @Test fun openAndRead(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val net=(ui.activity.application as Xiaotuan).session!!.net
        val label="已读核对 "+guid().take(5)
        val id=runBlocking{net.call("/conversations",obj("title" to label)).getString("id")}
        val times=mutableListOf<Long>()
        repeat(20){i->
            val p=Pending.create(id,"核对已读 第 "+i+" 项")
            runBlocking{net.call("/requests",p.body())}
            ui.runOnIdle {desk.refreshSoon()}
            ui.waitUntil(16000){desk.workspace?.find(id)?.unread==true}
            val seq=desk.workspace!!.find(id)!!.lastSeq
            val begin=android.os.SystemClock.elapsedRealtime()
            ui.runOnUiThread {
                desk.openChat(id)
                assertFalse(desk.current!!.unread)
            }
            runBlocking{
                withTimeout(9000){
                    while(true){
                        val state=Workspace.from(net.call("/workspace/open",obj()))
                        if((state.find(id)?.readSeq?:0)>=seq)break
                        delay(40)
                    }
                }
            }
            times.add(android.os.SystemClock.elapsedRealtime()-begin)
            ui.runOnIdle{desk.openChat(desk.main)}
            ui.waitUntil(9000){desk.isMain&&!desk.busy}
        }
        val sorted=times.sorted()
        Log.i("XTPerf","tap to server confirmed read ms n=20 p50="+sorted[9]+" p95="+sorted[18]+" max="+sorted.last())
        assertTrue(sorted[18]<=3000)
    }
    @Test fun windowsRoundTrip(){
        Assume.assumeTrue(BuildConfig.APPLICATION_ID.endsWith(".lab"))
        val net=(ui.activity.application as Xiaotuan).session!!.net
        val batch=checkNotNull(args.getString("batch")).also{require(it.matches(Regex("[a-z0-9]{1,10}")))}
        val name="跨端同步 "+batch
        ui.waitUntil(40000){desk.workspace?.visible()?.any{it.title==name&&it.unread}==true}
        val id=desk.workspace!!.visible().first{it.title==name}.id
        val timings=mutableListOf<Long>()
        var previous=0L
        repeat(20){i->
            ui.waitUntil(12000){val item=desk.workspace?.find(id);item!=null&&item.unread&&item.lastSeq>previous}
            val latest=desk.workspace!!.find(id)!!.lastSeq
            val begin=android.os.SystemClock.elapsedRealtime()
            ui.runOnUiThread{
                desk.openChat(id)
                assertFalse(desk.current!!.unread)
            }
            runBlocking{
                withTimeout(9000){
                    while(net.call("/lab/observed",obj("side" to "desktop","id" to id,"seq" to 0)).getLong("seq")<latest)delay(32)
                }
            }
            timings.add(android.os.SystemClock.elapsedRealtime()-begin)
            assertTrue(desk.currentRows.any{it.role=="user" && it.text=="电脑第 "+(i+1)+" 条"})
            assertTrue(desk.currentRows.any{it.dispatch?.status=="completed"&&it.resultSeq==latest} ||
                desk.currentRows.visibleRows(false).any{it.role=="assistant"&&it.text.contains("电脑第 "+(i+1)+" 条")})
            previous=latest
            if(i<19){
                ui.runOnIdle{desk.openChat(desk.main)}
                ui.waitUntil(7000){desk.isMain}
            }
            runBlocking{net.call("/lab/observed",obj("side" to "mobile","id" to id,"seq" to latest))}
        }
        val sorted=timings.sorted()
        Log.i("XTPerf","open to desktop observed read ms n=20 p50="+sorted[9]+" p95="+sorted[18]+" max="+sorted.last())
        assertTrue("desktop read too slow",sorted[18]<=3000)
        val last=typeAndSend("手机接着补充")
        ui.waitUntil(12000){desk.currentRows.any{it.request==last&&it.dispatch?.status=="completed"}}
        assertEquals(21,desk.currentRows.count{it.role=="user"})
        assertTrue(desk.currentRows.visibleRows(false).any{it.role=="assistant"&&it.text.contains("手机接着补充")})
    }
    @Test fun account(){
        val net=(ui.activity.application as Xiaotuan).session!!.net
        runBlocking {
            val sec=net.call("/security/status")
            assertTrue(sec.getBoolean("enabled"))
            assertEquals(desk.identity!!.device,sec.getString("device_id"))
            val w=Workspace.from(net.call("/workspace/open",obj()))
            assertEquals(w.main,desk.main)
            Log.i("XTJourney","topics="+w.topics.size+" rows="+desk.currentRows.size+" services="+w.capabilities?.length())
            val a=net.call("/assistant")
            Log.i("XTJourney","assistant="+a.keys().asSequence().toList().sorted().joinToString(","))
            if(w.capabilities?.optBoolean("library")==true)Log.i("XTJourney","library="+net.library().size)
            net.call("/security/approvals?before=0")
            net.call("/security/activity?before=0")
            net.search("评审")
        }
    }
}
