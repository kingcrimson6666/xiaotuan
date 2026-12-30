package dev.xiaotuan.app

import android.app.Application
import android.content.Intent
import android.net.Uri
import android.net.VpnService
import android.provider.OpenableColumns
import androidx.compose.runtime.*
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import dev.xiaotuan.core.*
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.FileNotFoundException
import java.io.IOException

internal class Desk(application:Application):AndroidViewModel(application) {
    private val app=application as Xiaotuan
    var initializing by mutableStateOf(true)
    var signingIn by mutableStateOf(false)
        private set
    var enrollmentCode by mutableStateOf("")
    var registered by mutableStateOf(false)
    var needVpn by mutableStateOf(false)
    var online by mutableStateOf(false)
    var busy by mutableStateOf(false)
    var status by mutableStateOf("正在连接")
    var problem by mutableStateOf("")
    var notificationOn by mutableStateOf(app.reminders)
    var page by mutableStateOf("chat")
    var selected by mutableStateOf("")
    var target by mutableStateOf("")
    var anchor by mutableStateOf("")
    var detailId by mutableStateOf("")
    var workspace by mutableStateOf<Workspace?>(null)
    var outbox by mutableStateOf<List<Pending>>(emptyList())
    val messages=mutableStateMapOf<String,List<ChatRow>>()
    val drafts=mutableStateMapOf<String,String>()
    var assistant by mutableStateOf<JSONObject?>(null)
    var approvals by mutableStateOf<List<JSONObject>>(emptyList())
    var activity by mutableStateOf<List<JSONObject>>(emptyList())
    var security by mutableStateOf<JSONObject?>(null)
    var approval by mutableStateOf<ApprovalDetail?>(null)
    var approvalFresh by mutableStateOf(false)
    var library by mutableStateOf<List<Asset>>(emptyList())
    var uploadBusy by mutableStateOf(false)
    var file by mutableStateOf<Asset?>(null)
    var source by mutableStateOf<JSONObject?>(null)
    var searchRows by mutableStateOf<List<Topic>>(emptyList())
    var searchBusy by mutableStateOf(false)
    var alert by mutableStateOf("")
    var attachmentToSave:Asset?=null
    val feedback=MutableSharedFlow<String>(extraBufferCapacity=8)
    val current get()=workspace?.find(selected)
    val main get()=workspace?.main.orEmpty()
    val isMain get()=selected==main
    val identity get()=session?.identity
    val currentRows get()=messages[selected].orEmpty()
    val draft get()=drafts[selected].orEmpty()
    val pendingCount get()=approvals.count {it.str("status")=="pending"}
    private var session:Session?=null
    private var epoch=0
    private var stream:Job?=null
    private var loads:Job?=null
    private var findJob:Job?=null
    private var draftSave:Job?=null
    private val draftLock=Mutex()
    private var sendRevision=0L
    private val saving=mutableMapOf<String,Pending>()
    private var fullRefresh=false
    private var jump=false
    private var decisionOp:String?=null
    private val trigger=Channel<Unit>(Channel.CONFLATED)
    private var previous="chat"
    private var resetting=false
    private val api get()=checkNotNull(session).net
    private var manual=false
    private val opening=mutableMapOf<String,Long>()
    private var activeRead=true
    private var lastPanelSync=0L
    internal var echoProbe:((String,Boolean)->Unit)?=null
    private var assistantVersion=0L
    private var panelJob:Job?=null
    init {
        initDevice()
        viewModelScope.launch {
            for(u in trigger){
                if(!app.foreground || needVpn || !registered)continue
                refresh()
                delay(90)
            }
        }
    }
    private fun initDevice(){
        initializing=true
        viewModelScope.launch{
            try{
                val s=app.load()
                if(s==null){enrollmentCode=withContext(Dispatchers.IO){app.registration.code()};return@launch}
                attach(s)
            }catch(e:Throwable){
                if(e is CancellationException)throw e
                problem="无法读取本机授权。请核对设备时间或重新登记。"
            }finally{initializing=false}
        }
    }
    private suspend fun attach(s:Session){
        epoch++
        session=s
        needVpn=!s.identity.direct && VpnService.prepare(app)!=null
        val data=withContext(Dispatchers.IO){
            Triple(s.ledger.cached(),s.ledger.box.list(),s.vault.list("draft/"))
        }
        workspace=data.first;outbox=data.second
        data.third.forEach{ (key,value)->drafts[key.removePrefix("draft/")]=value }
        selected=data.first?.main.orEmpty()
        if(selected.isNotBlank())messages[selected]=withContext(Dispatchers.IO){s.ledger.history(selected)}
        registered=true
        if(app.foreground)resumeSession()
    }
    fun resumeSession(){
        if(session==null||!registered)return
        if(session!==app.session){remove(true);return}
        if(app.reminders&&!app.canNotify())notificationResult(false)
        needVpn=identity?.direct!=true && VpnService.prepare(app)!=null
        if(needVpn){online=false;status="需要开启专用连接";return}
        refreshSoon()
        if(stream?.isActive==true)return
        val s=session?:return
        val e=epoch
        stream=viewModelScope.launch {
            launch {
                var backoff=750L
                while(isActive&&epoch==e){
                    if(online)try{
                        DispatchStream(s.ledger,s.net).listen(workspace?.cursor?:0L){reset->
                            if(reset)fullRefresh=true
                            backoff=750L
                            refreshSoon()
                        }
                    }catch(x:CancellationException){throw x}
                    catch(x:Throwable){if(x is ApiProblem&&x.revoked){remove(true);return@launch}}
                    delay(backoff)
                    backoff=minOf(15_000,backoff*2)
                    if(online)refreshSoon()
                }
            }
            while(isActive&&epoch==e){
                delay(if(!online)7500L else if(inFlight())4500L else 40_000L)
                if(!needVpn)refreshSoon()
            }
        }
    }
    private fun inFlight()=outbox.any{it.stage!="failed"} ||
        messages[main].orEmpty().takeLast(32).any { it.dispatch?.status in setOf("queued","running","pending") }
    fun pause(){
        stream?.cancel();stream=null
        if(registered){saveDraft(selected,immediate=true);app.compensate(outbox.isNotEmpty())}
        approvalFresh=false
    }
    fun permissionUpdated(){if(registered)resumeSession()}
    fun notificationResult(ok:Boolean){
        val allowed=ok&&app.canNotify()
        app.reminders=allowed;notificationOn=allowed
        if(!allowed)show(if(ok)"请在系统设置中允许小团通知" else "后台提醒已关闭。打开小团时仍会同步结果。")
        app.compensate()
        show(if(ok)"已启用可用时提醒" else "仍可在应用内查看未读结果")
    }
    fun handle(intent:Intent?){
        if(intent?.action=="dev.xiaotuan.NEW_RESULTS"){jump=true;refreshSoon()}
    }
    fun refreshSoon(){trigger.trySend(Unit)}
    fun show(msg:String){feedback.tryEmit(msg)}
    private fun onError(x:Throwable){
        if(x is CancellationException)throw x
        if(x is ApiProblem&&x.revoked){remove(true);return}
        if(x is IOException&&x !is ApiProblem||x is ApiProblem&&x.transient){
            online=false;approvalFresh=false;status=x.forUser()
        }
        show(x.forUser())
    }
    private suspend fun refresh(){
        val s=session?:return
        val cid=selected
        val e=epoch
        busy=true
        val reset=fullRefresh
        fullRefresh=false
        try{
            val view=s.reconcile(cid,reset)
            if(epoch!=e)return
            if(reset)messages.clear()
            workspace=view.workspace.withSeen(opening)
            // A refresh started before opening a new conversation must not
            // navigate away based on an earlier directory snapshot.
            if(selected.isBlank()||(selected==cid&&workspace?.find(cid)==null&&cid!=main)){
                selected=main
                anchor=""
            }
            messages.putAll(view.lines)
            reloadOutbox()
            online=true;status="已连接"
            if(jump){jump=false;val id=app.useJump()
                if(id=="approvals")go("approvals")
                else if(id!=null&&workspace?.find(id)!=null)openChat(id)
            }
            if(cid!=main){
                val atEntry=opening[cid]
                if(atEntry!=null) {
                    val topic=view.workspace.find(cid)
                    val seen=view.lines[cid].orEmpty().visibleRows(false).any { it.resultSeq==atEntry || it.id==topic?.latestRecord && topic.lastSeq==atEntry }
                    if(seen){withContext(Dispatchers.IO){s.ledger.mark(cid,atEntry)};refreshSoon()}
                    opening.remove(cid)
                    if(!seen)workspace=view.workspace.withSeen(opening)
                }
            }
            if(page!="chat"||System.currentTimeMillis()-lastPanelSync>60_000)loadPanel()
        }catch(x:Throwable){
            if(epoch!=e||x is CancellationException)return
            if(BuildConfig.DEBUG)android.util.Log.w("XTNetwork",
                generateSequence(x) { it.cause }.take(6).joinToString(" / "){
                    it.javaClass.simpleName+
                        " at "+it.stackTrace.firstOrNull()?.let{ frame->frame.className+":"+frame.lineNumber }
                })
            if(reset)fullRefresh=true
            if(opening.remove(cid)!=null)workspace=withContext(Dispatchers.IO){s.ledger.cached()}
            if(x is ApiProblem&&x.revoked){remove(true);return}
            online=false;status=x.forUser();approvalFresh=false
            if(identity?.direct==false&&VpnService.prepare(app)!=null)needVpn=true
            reloadOutbox()
        }finally{busy=false}
    }
    private suspend fun reloadOutbox(){
        val s=session?:return
        val revision=sendRevision
        val list=withContext(Dispatchers.IO){s.ledger.box.list()}
        if(s===session&&revision==sendRevision)
            outbox=(list+saving.values).distinctBy{it.id}.sortedBy{it.created}
    }
    fun seenVisible(item:ChatRow){
        val t=current?:return
        if(isMain||!app.foreground||page!="chat"||!online||!t.unread||!activeRead||item.resultSeq<=0||
            item.resultSeq!=t.lastSeq||t.id in opening)return
        val s=session?:return
        workspace=workspace?.withSeen(mapOf(t.id to t.lastSeq))
        viewModelScope.launch {withContext(Dispatchers.IO){s.ledger.mark(t.id,t.lastSeq)};refreshSoon()}
    }
    fun reading(value:Boolean){activeRead=value}
    fun openChat(id:String,record:String=""){
        val s=session?:return
        if(id.isBlank())return
        if(id!=selected){saveDraft(selected,true);file=null;source=null}
        page="chat";anchor=record;detailId="";selected=id;approval=null;target=""
        val t=workspace?.find(id)
        if(id!=main && t!=null && t.unread && (record.isBlank()||record==t.latestRecord)){
            opening[id]=t.lastSeq
            workspace=workspace?.withSeen(opening)
        }
        if(!messages.containsKey(id))viewModelScope.launch {
            val old=withContext(Dispatchers.IO){s.ledger.history(id)}
            if(s===session&&!messages.containsKey(id))messages[id]=old
        }
        refreshSoon()
    }
    fun edit(text:String){
        if(text.length>16_000){show("内容太长，请拆分发送");return}
        drafts[selected]=text
        saveDraft(selected)
    }
    private fun saveDraft(id:String,immediate:Boolean=false){
        val s=session?:return
        if(id.isEmpty())return
        val value=drafts[id]?.ifEmpty { null }
        if(!immediate)draftSave?.cancel()
        else { draftSave?.cancel();draftSave=null }
        val job=viewModelScope.launch(Dispatchers.IO){
            if(!immediate)delay(240)
            draftLock.withLock{ if(s===session)s.vault.set("draft/$id",value) }
        }
        if(!immediate)draftSave=job
    }
    fun send(){
        val s=session?:return
        val q=draft.trim()
        if(q.isBlank()||selected.isEmpty()||current?.archived==true||uploadBusy)return
        val material=file?.attach()?:source?.let{obj("source_id" to it.str("id"),"source_digest" to it.str("digest"))}
        val p=Pending.create(selected,q,if(isMain)target.ifEmpty{null}else null,material)
        if(BuildConfig.DEBUG)echoProbe?.invoke(p.id,false)
        draftSave?.cancel();drafts[selected]=""
        target="";file=null;source=null
        sendRevision++
        saving[p.id]=p
        outbox=outbox+p
        anchor=""
        viewModelScope.launch(start=CoroutineStart.UNDISPATCHED) {
            try{
                draftLock.withLock {withContext(Dispatchers.IO){s.ledger.box.enqueue(p)}}
                saving.remove(p.id)
                sendRevision++
                if(s!==session)return@launch
                // Foreground sends already trigger the live sync path. Register a system
                // job on pause, or here if persistence finished after the app left.
                if(!app.foreground)app.compensate(true)
                refreshSoon()
            }catch(x:Throwable){
                if(s!==session)return@launch
                saving.remove(p.id)
                sendRevision++
                outbox=outbox.filterNot{it.id==p.id}
                if(drafts[p.entry].isNullOrEmpty())drafts[p.entry]=p.text
                show("没有写入本地队列，消息未发出")
            }
        }
    }
    fun revisePending(id:String,retry:Boolean){
        val s=session?:return
        viewModelScope.launch{
            withContext(Dispatchers.IO){
                if(retry)s.ledger.box.retry(id) else s.ledger.box.cancel(id)
            }
            reloadOutbox();refreshSoon()
        }
    }
    fun go(next:String,focus:String=""){
        if(page!=next){ previous=if(page in listOf("chat","work","me")) page else if(page=="search")"search" else "work" }
        page=next;detailId=focus;alert=""
        if(page!="approval"){approval=null;decisionOp=null;approvalFresh=false}
        panelJob?.cancel()
        if(next=="chat")refreshSoon() else {
            loadPanel()
            // Ingestion by the personal-assistant scheduler follows turn completion.
            if(next in setOf("work","items","memories","briefs","schedules","search")) {
                panelJob=viewModelScope.launch {
                    delay(1600)
                    if(page==next && app.foreground && !operating)loadPanel()
                }
            }
        }
    }
    fun back(){
        when(page){
            "chat"->if(!isMain)openChat(main)
            "work","me"->go("chat")
            "approval"->go("approvals")
            "approvals","items","briefs","memories","tools","library","schedules","search"->{
                val p=previous
                go(if(p==page||p !in setOf("work","me","chat","search"))"work" else p)
            }
            else->go("work")
        }
    }
    fun newChat(name:String)=action {
        val item=api.call("/conversations",obj("title" to name.trim()))
        openChat(item.getString("id").wireId())
    }
    fun changeTopic(t:Topic,field:String,value:Any)=action {
        if(field=="pin"){
            val ids=workspace?.pinned.orEmpty().toMutableList()
            if(t.id in ids)ids.remove(t.id) else ids.add(0,t.id)
            api.call("/workspace/pins",obj("ids" to JSONArray(ids)))
        }else {
            api.call("/conversations/"+t.id.wireId(),obj("expected_version" to t.version,field to value),"PATCH")
            if(field=="archived"&&value==true&&selected==t.id)openChat(main)
        }
        refreshSoon()
    }
    fun dispatch(r:ChatRow,action:String,choice:String="",name:String="")=action {
        val d=r.dispatch?:return@action
        val body=obj("idempotency_key" to guid(),"expected_version" to d.version)
        if(action=="choice"){
            body.put("dispatch_id",d.id)
            if(choice.isNotBlank())body.put("target_id",choice)
            if(name.isNotBlank())body.put("title",name.trim())
            api.call("/requests/"+r.request.wireId()+"/choice",body)
        }else {
            if(action=="redirect")body.put("target_id",choice).put("confirm",d.status=="confirm_redirect")
            api.call("/dispatches/"+d.id.wireId()+"/"+action.wireId(),body)
        }
        refreshSoon()
    }
    private fun loadPanel(){
        if(!online||session==null)return
        val e=epoch
        val here=page
        val id=detailId
        if(loads?.isActive==true&&loadingPage==here&&loadingItem==id)return
        loads?.cancel()
        loadingPage=here;loadingItem=id
        loads=viewModelScope.launch {
            lastPanelSync=System.currentTimeMillis()
            suspend fun load(task:suspend ()->Unit){
                try{task()}catch(x:CancellationException){throw x}
                catch(x:Throwable){
                    if(epoch!=e)return
                    if(x is ApiProblem&&x.revoked)remove(true)
                    else if(here!="chat")alert=x.forUser()
                }
            }
            if(here=="approval"){
                approvalFresh=false
                load {
                    val fresh=api.approval(id)
                    if(e==epoch&&here==page&&id==detailId){
                        approvalFresh=approval==null||fresh.hash==approval?.hash
                        if(approvalFresh)approval=fresh else alert="内容已变化，请退出后重新打开。"
                    }
                }
                return@launch
            }
            if(here in listOf("work","items","briefs","memories","schedules","search","tools"))
                load {
                    val revision=assistantVersion
                    val result=api.call("/assistant")
                    if(e==epoch&&revision==assistantVersion&&page==here)assistant=result
                }
            if(here in listOf("chat","work","approvals","me")){
                load {
                    val data=api.call("/security/approvals?before=0")
                    if(e==epoch)approvals=(data.rows("pending")+data.rows("updates")+data.rows("approvals")).distinctBy {it.str("id")}
                }
            }
            if(here=="approvals")load{val a=api.call("/security/activity?before=0");if(e==epoch)activity=a.rows("events")}
            if(here=="me")load{val a=api.call("/security/status");if(e==epoch)security=a}
            if(here in listOf("search","library","tools")&&workspace?.capabilities?.optBoolean("library")==true)
                load{val result=api.library();if(e==epoch)library=result}
        }
    }
    private var loadingPage=""
    private var loadingItem=""
    fun find(q:String){
        findJob?.cancel()
        searchBusy=false;searchRows=emptyList()
        if(q.isBlank()||!online)return
        findJob=viewModelScope.launch{
            searchBusy=true
            try{delay(220);searchRows=api.search(q)}
            catch(x:CancellationException){throw x}
            catch(x:Throwable){alert=x.forUser()}
            finally{searchBusy=false}
        }
    }
    var operating by mutableStateOf(false)
    private fun action(fn:suspend ()->Unit) {
        if(!online){show("恢复连接后再操作");return}
        if(operating)return
        operating=true;alert=""
        viewModelScope.launch {
            try{fn()}catch(x:Throwable){onError(x);refreshSoon()}finally{operating=false}
        }
    }
    fun assistantCommand(cmd:String,item:JSONObject?=null,attrs:JSONObject=obj(),id:String?=null)=action{
        val payload=obj("action" to cmd,"target_id" to (id?:item?.str("id").orEmpty()),
            "payload" to attrs,"command_id" to guid())
        if(item!=null&&!item.isNull("revision"))payload.put("expected_revision",item.getLong("revision"))
        val next=api.call("/assistant/commands",payload)
        assistantVersion++
        assistant=next
        searchRows=emptyList()
        if(cmd=="brief")go("briefs")
        if(cmd in setOf("delete","correct","disable_memory","disable_source","forget")){
            messages.clear()
            fullRefresh=true
            refreshSoon()
        }
        show("已更新")
    }
    fun confirmAfterUnlock(review:ApprovalDetail,accept:Boolean){
        if(page!="approval"||approval?.id!=review.id||!online||!app.foreground){show("请返回审批重新确认。");return}
        if(approval?.hash!=review.hash){show("内容已更改，未提交决定。");return}
        approvalFresh=true
        decide(accept,review)
    }
    private fun decide(accept:Boolean,review:ApprovalDetail)=action{
        require(approvalFresh&&approval?.id==review.id&&review.hash==approval?.hash&&app.foreground){"请重新查看审批。"}
        approvalFresh=false
        val op=decisionOp?:guid().also{decisionOp=it}
        val result=api.decide(review,accept,op,online)
        approval=result;decisionOp=null
        approvals=approvals.map{if(it.str("id")==result.id)result.original else it}
        refreshSoon();show(if(accept)"决定已提交，请查看执行回执" else "已拒绝")
    }
    fun revoke(id:String)=action {
        api.revokeMobile(checkNotNull(identity).device,id)
        security=api.call("/security/status")
        show("已撤销该设备的云端访问权限")
    }
    fun propose(asset:Asset,connector:String)=action{
        require(connector in setOf("trial_self","form_trial")){"仅支持站内演练。"}
        api.call("/security/proposals",obj("connector" to connector,"report_id" to asset.id,"operation_id" to guid()))
        go("approvals")
    }
    fun useAsset(asset:Asset){
        if(page!="chat")openChat(main)
        file=asset;source=null
    }
    fun useSource(src:JSONObject) {
        if(page!="chat")openChat(main)
        file=null;source=src
        if(draft.isBlank())edit("请核对我选定的公开资料，概括主要信息并注明来源。")
    }
    fun prepareSkillQuery(){
        if(main.isBlank()){show("请先同步主会话");return}
        if(!drafts[main].isNullOrEmpty()||file!=null||source!=null||uploadBusy||target.isNotEmpty()){
            show("有未发送的内容或指定会话，请先处理后再查询")
            return
        }
        openChat(main)
        edit("请用只读工具 pa_skills（name 为 *）查询当前可用的云端技能，按用途分组举例。若无法查询，请直接说明原因。")
    }
    fun template(text:String){
        if(page!="chat")openChat(main)
        edit(if(draft.isBlank())text else draft+"\n"+text)
    }
    private fun readBytes(uri:Uri,limit:Int):ByteArray {
        require(uri.scheme=="content"){"请选择系统文件。"}
        val input=app.contentResolver.openInputStream(uri)?:throw FileNotFoundException()
        val out=ByteArrayOutputStream()
        input.use {
            val buffer=ByteArray(8192)
            while(true){
                val n=it.read(buffer)
                if(n<0)break
                require(out.size()+n<=limit){"文件太大。"}
                out.write(buffer,0,n)
            }
        }
        return out.toByteArray()
    }
    private fun write(uri:Uri,bytes:ByteArray){
        require(uri.scheme=="content")
        val out=app.contentResolver.openOutputStream(uri,"wt")?:throw IOException()
        out.use{it.write(bytes)}
    }
    fun upload(uri:Uri)=action {
        val cid=selected
        uploadBusy=true
        try{
            val result=withContext(Dispatchers.IO){
                val name=app.contentResolver.query(uri,arrayOf(OpenableColumns.DISPLAY_NAME),null,null,null)?.use{c->
                    if(c.moveToFirst()) c.getString(0) else ""
                }.orEmpty()
                requireAttachmentName(name)
                api.upload(name,readBytes(uri,FILE_LIMIT))
            }
            if(cid==selected){file=result;source=null;show("文件已校验，可发送")}
            else show("会话已切换，请重新选择文件")
        }finally{uploadBusy=false}
    }
    fun saveAsset(uri:Uri)=action {
        val asset=attachmentToSave?:return@action
        attachmentToSave=null
        withContext(Dispatchers.IO){write(uri,api.download(asset))}
        show("已保存并核对文件")
    }
    fun exportRequest(uri:Uri){
        viewModelScope.launch {
            try{withContext(Dispatchers.IO){write(uri,app.registration.request().toByteArray())}
                show("登记请求已保存，只包含公钥与校验信息")}
            catch(e:Exception){show("保存失败，请重新选择文件位置。")}
        }
    }
    fun signIn(login:String,password:String){
        if(initializing||registered||signingIn)return
        signingIn=true;problem=""
        viewModelScope.launch{
            try{
                withContext(Dispatchers.IO){
                    val profile=AccountLogin.exchange(login.trim(),password,app.registration.request())
                    app.registration.install(profile)
                }
                attach(checkNotNull(app.load()))
            }catch(e:CancellationException){throw e}
            catch(e:AccountProblem){problem=e.help}
            catch(e:javax.net.ssl.SSLException){problem="无法确认登录服务身份，请检查手机时间和小团版本。"}
            catch(e:IOException){problem="暂时连不上登录服务，请检查网络后重试。"}
            catch(e:Exception){problem="本机授权未通过验证，请检查手机时间并重新登录。"}
            finally{signingIn=false}
        }
    }
    fun enroll(uri:Uri){
        if(initializing||registered)return
        initializing=true;problem=""
        viewModelScope.launch{
            try {
                withContext(Dispatchers.IO){app.registration.install(readBytes(uri,65536).toString(Charsets.UTF_8))}
                attach(checkNotNull(app.load()))
            }catch(x:Exception){problem=if(x is IllegalArgumentException)x.forUser() else "无法验证文件，请选择管理员签发给本机的授权。"}
            finally{initializing=false}
        }
    }
    fun remove(revoked:Boolean=false){
        if(resetting)return
        resetting=true
        epoch++
        registered=false;initializing=true;online=false
        stream?.cancel();loads?.cancel();draftSave?.cancel();findJob?.cancel();panelJob?.cancel()
        session=null;messages.clear();drafts.clear();opening.clear();saving.clear();sendRevision++
        workspace=null;outbox=emptyList();assistant=null;security=null
        approval=null;approvals=emptyList();activity=emptyList()
        file=null;source=null;library=emptyList();searchRows=emptyList();attachmentToSave=null
        target="";page="chat";selected="";notificationOn=false;needVpn=false
        jump=false;approvalFresh=false;decisionOp=null;anchor="";detailId="";alert=""
        problem=if(revoked)"本机授权已撤销，本地缓存已清除。" else ""
        viewModelScope.launch{
            app.erase()
            resetting=false
            initDevice()
        }
    }
}
