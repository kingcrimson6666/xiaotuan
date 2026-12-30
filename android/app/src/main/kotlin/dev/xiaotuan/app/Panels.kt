package dev.xiaotuan.app

import androidx.activity.compose.BackHandler
import androidx.compose.animation.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material.icons.automirrored.outlined.Article
import androidx.compose.material.icons.automirrored.outlined.Grading
import androidx.compose.material.icons.automirrored.outlined.Logout
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.*
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.*
import androidx.compose.ui.unit.*
import dev.xiaotuan.core.*
import kotlinx.coroutines.*
import org.json.JSONObject
import java.time.*
import java.time.format.DateTimeFormatter

@Composable private fun SummaryCard(title:String,note:String,action:String="",click:()->Unit={}){
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(21.dp)).background(Color(0xFFF0F6F2)).padding(18.dp)){
        Text(title,fontSize=19.sp,fontWeight=Strong,lineHeight=27.sp)
        if(note.isNotBlank())Text(note,Modifier.padding(top=7.dp),fontSize=14.sp,color=Sub,lineHeight=22.sp)
        if(action.isNotBlank())TextButton(click,contentPadding=PaddingValues(horizontal=1.dp)){
            Text(action,color=Green,fontWeight=Strong);Icon(Icons.Outlined.ChevronRight,null,Modifier.size(18.dp),tint=Green)
        }
    }
}
@Composable private fun WorkPage(d:Desk) {
    val a=d.assistant
    val items=a?.rows("items").orEmpty().filter{it.str("status") in setOf("pending","active","waiting","needs_time")}
    val pending=d.approvals.firstOrNull{it.str("status")=="pending"}
    when{
        pending!=null->SummaryCard("有 "+d.pendingCount+" 项需要你确认",pending.str("subject"),"查看审批"){
            d.go("approval",pending.str("id"))
        }
        a==null->SummaryCard(if(d.online)"正在核对工作台" else "等待同步","联网后查看你需要处理的事。")
        items.isNotEmpty()->SummaryCard("接下来要跟进",items.first().str("title"),"查看事项"){d.go("items",items.first().str("id"))}
        else->SummaryCard("暂时没有待确认的事","可以在主会话里交代下一件事。","回到主会话"){d.openChat(d.main)}
    }
    Section("个人助理")
    MenuRow("事项与目标",if(items.isEmpty())"查看承诺、截止日期和进展" else items.size.toString()+" 项待跟进",Icons.Outlined.Checklist,Mint,Green){d.go("items")}
    MenuRow("简报与回顾","按事情查看近期结果",Icons.Outlined.AutoStories,Sky,Blue){d.go("briefs")}
    MenuRow("我的记忆","查看、更正或遗忘",Icons.Outlined.Eco,Mint,Green){d.go("memories")}
    Section("管理")
    MenuRow("审批与活动",icon=Icons.Outlined.VerifiedUser,trailing=if(d.pendingCount>0)"待确认 "+d.pendingCount else ""){d.go("approvals")}
    MenuRow("提醒与定时任务",icon=Icons.Outlined.Schedule){d.go("schedules")}
    if(d.workspace?.capabilities!=null){
        MenuRow("技能与工具",icon=Icons.Outlined.Widgets){d.go("tools")}
        if(d.workspace?.capabilities?.optBoolean("library")==true)MenuRow("产物与文件",icon=Icons.Outlined.FolderOpen){d.go("library")}
    }
}
private val itemState=mapOf("pending" to "待确认","active" to "跟进中","waiting" to "等待中","paused" to "已暂停","completed" to "已完成",
    "stopped" to "已停止","rejected" to "已拒绝","expired" to "已过期","needs_time" to "待补时间","cancelled" to "已取消")
@Composable private fun RecordList(d:Desk) {
    val type=d.page
    val entries=d.assistant?.rows(type).orEmpty()
    val memory=type=="memories"
    val briefs=type=="briefs"
    var open by remember(type,d.detailId){mutableStateOf(d.detailId)}
    var changes by remember { mutableStateOf<JSONObject?>(null) }
    var confirm by remember { mutableStateOf<Pair<String,JSONObject>?>(null) }
    if(briefs){
        Row(horizontalArrangement=Arrangement.spacedBy(8.dp)){
            for((name,v)in listOf("今日" to "day","本周" to "week","本月" to "month")){
                OutlinedButton({d.assistantCommand("brief",attrs=obj("period" to v))},Modifier.weight(1f),enabled=d.online&&!d.operating,
                    contentPadding=PaddingValues(6.dp)){Text(name)}
            }
        }
        Section("已生成的回顾")
    }
    if(entries.isEmpty()){
        val title=if(memory)"还没有可见的记忆" else if(briefs)"还没有生成简报" else "没有待跟进的事项"
        Empty(if(d.assistant==null)"等待同步" else title)
    }
    val shown=entries.sortedByDescending {it.str("id")==d.detailId}
    for(entry in shown){
        val id=entry.str("id")
        val state=entry.str("status")
        val expanded=id==open
        val desc=when{
            memory->entry.str("text")
            briefs->entry.str("text")
            else->listOf(localTime(entry.str("due_at")),entry.str("reason")).filter(String::isNotBlank).joinToString(" · ")
        }
        val title=when{
            memory->desc.shortLine(55).ifBlank{entry.str("subject")}
            briefs->(mapOf("week" to "本周回顾","month" to "本月回顾","day" to "今日简报","evening" to "晚报")[entry.str("period")]?:"简报")+
                "  "+localTime(entry.str("at"))
            else->entry.str("title")
        }
        MenuRow(title,if(expanded||desc==title)"" else desc,if(memory)Icons.Outlined.Eco else if(briefs)Icons.Outlined.AutoStories else Icons.Outlined.Checklist,
            if(briefs)Sky else Mint,if(briefs)Blue else Green,itemState[state].orEmpty()){open=if(expanded)""else id}
        if(expanded) {
            if(desc.isNotBlank())FullAnswer(desc)
            if(!briefs&&!memory){
                val plan=entry.strings("plan")
                if(plan.isNotEmpty())FullAnswer(plan.joinToString("\n"){"•  $it"})
                if(entry.str("draft").isNotBlank())FullAnswer(entry.str("draft"))
            }
            val acts=when{
                memory->listOf("更正" to "correct","遗忘" to "forget")+if(entry.str("cid").isNotEmpty())listOf("停记此会话" to "disable_source")else emptyList()
                state=="pending"->listOf("确认" to "accept","拒绝" to "reject")
                state in listOf("active","waiting")->listOf("完成" to "complete","暂停" to "pause","停止跟进" to "stop")
                state=="paused"->listOf("恢复" to "resume","停止跟进" to "stop")
                else->emptyList()
            }
            if(acts.isNotEmpty())Row(Modifier.horizontalScroll(rememberScrollState())){
                for((label,cmd) in acts)TextButton({
                    when(cmd){
                        "correct"->changes=entry
                        "forget","disable_source","stop","reject"->confirm=cmd to entry
                        else->d.assistantCommand(cmd,entry)
                    }
                },enabled=d.online&&!d.operating){Text(label,color=if(cmd in listOf("forget","disable_source","stop"))ErrorRed else Green)}
            }
            val cid=entry.str("cid")
            if(d.workspace?.find(cid)!=null)TextButton({d.openChat(cid,entry.str("source_id"))}){Text("进入相关会话",color=Sub)}
        }
        HorizontalDivider(color=Line)
    }
    changes?.let{item->TextPrompt("更正这条记忆",item.str("text"),"内容",{changes=null}){d.assistantCommand("correct",item,obj("text" to it))}}
    confirm?.let{(cmd,item)->
        val message=when(cmd){
            "forget"->"遗忘这条记忆后，相关提醒也可能撤回。原始会话保留。"
            "disable_source"->"该会话已提取的记忆和相关跟进会一起撤回。后续内容也不再记忆，原始会话保留。"
            "stop"->"小团将停止跟进这件事。"
            else->"拒绝后将不再跟进这个建议。"
        }
        Confirm("请确认",message,"确认",{confirm=null}){
            if(cmd=="disable_source")d.assistantCommand(cmd,id=item.str("cid"))else d.assistantCommand(cmd,item)
        }
    }
}
private val securityStates=mapOf("pending" to "待确认","approved" to "已批准","submitted" to "已提交","executing" to "执行中","accepted" to "已受理",
    "completed" to "已完成","failed" to "执行失败","invalidated" to "已失效","expired" to "已过期","rejected" to "已拒绝","unknown" to "待核实",
    "revoked" to "已撤销","superseded" to "已替换","proposed" to "发起审批","revoke_device" to "撤销设备")
@Composable private fun ApprovalPage(d:Desk,host:MainActivity) {
    if(d.page=="approvals"){
        Section("审批记录")
        if(d.approvals.isEmpty())Empty("暂无审批")
        for(a in d.approvals){
            MenuRow(a.str("subject").ifBlank{"审批请求"},securityStates[a.str("status")]?:"状态待核对",Icons.Outlined.Shield,
                if(a.str("status")=="pending")Mint else Soft,if(a.str("status")=="pending")Green else Sub){d.go("approval",a.str("id"))}
        }
        Section("最近活动")
        for(a in d.activity.take(20)){
            val kind=a.str("kind").ifBlank{a.str("action")}.ifBlank{a.str("event")}
            MenuRow(securityStates[kind]?:securityStates[a.str("status")]?:"安全活动",
                epochTime(a.optLong("at",a.optLong("created_at",0))),Icons.Outlined.History)
        }
    }else{
        val a=d.approval
        if(a==null){Empty(if(d.online)"正在核对最新状态" else "联网后才能读取审批详情");return}
        val o=a.original
        val connector=o.str("connector")
        val trial=connector in listOf("","trial_self","form_trial","mock_mail")
        var now by remember{mutableLongStateOf(System.currentTimeMillis()/1000L)}
        LaunchedEffect(a.id){while(isActive){delay(1000);now=System.currentTimeMillis()/1000L}}
        SummaryCard(a.title.ifBlank{"审批请求"},when{
            a.state=="pending"&&!a.canAct(now)->"已过期或缺少有效授权"
            else->securityStates[a.state]?:"待核对"
        })
        MenuRow("接收方",a.recipient.ifBlank{"未提供"},Icons.Outlined.PersonOutline)
        if(o.str("purpose").isNotBlank())MenuRow("用途",o.str("purpose"),Icons.AutoMirrored.Outlined.Grading)
        Section("完整内容")
        if(a.text.isNotBlank())FullAnswer(a.text)else Hint("无正文")
        for(f in o.rows("attachments"))MenuRow(f.str("name"),f.str("sha256"),Icons.Outlined.AttachFile)
        if(a.expires>0)Hint("有效期至 "+epochTime(a.expires))
        if(a.state=="pending"){
            Hint(if(!trial)"此连接器尚未开放移动审批。" else "仅本次站内演练。解锁后将再次核对操作内容。")
            val enabled=d.online&&d.approvalFresh&&a.canAct(now)&&!d.operating
            Row(horizontalArrangement=Arrangement.spacedBy(9.dp)){
                OutlinedButton({host.review(a,false)},Modifier.weight(1f).heightIn(min=48.dp),enabled,shape=Round){Text("拒绝")}
                Primary("同意本次演练",Modifier.weight(1.5f),enabled&&trial&&a.recipient.isNotBlank()){host.review(a,true)}
            }
        }
        if(!o.isNull("receipt"))Hint("已收到执行回执")
        else if(a.state=="approved")Hint("已授权，尚未收到执行回执。")
    }
}

@Composable private fun ToolsPage(d:Desk,host:MainActivity) {
    val caps=d.workspace?.capabilities
    if(d.page=="schedules"){
        val settings=d.assistant?.optJSONObject("settings")
        val modes=listOf("quiet" to "安静","secretary" to "秘书","active" to "主动")
        Section("主动提醒")
        Row(horizontalArrangement=Arrangement.spacedBy(9.dp)){
            for((id,label)in modes)FilterChip(settings?.str("mode")==id,{
                d.assistantCommand("settings",attrs=obj("mode" to id))
            },{Text(label)},enabled=d.online&&!d.operating&&settings!=null)
        }
        val schedule=d.assistant?.optJSONObject("schedule")
        if(schedule!=null){
            Section("定时任务")
            for(k in schedule.keys()){
                val title=mapOf("morning" to "早报","evening" to "晚报","day" to "每日简报","week" to "每周回顾")[k]?:k
                MenuRow(title,schedule.str(k),Icons.Outlined.Schedule)
            }
        }
        if(settings!=null) {
            val from=settings.str("quiet_start");val to=settings.str("quiet_end")
            if(from.isNotBlank()&&to.isNotBlank())MenuRow("免打扰","$from — $to",Icons.Outlined.Bedtime)
        }
        Section("已约好的提醒")
        val items=d.assistant?.rows("items").orEmpty().filter {it.str("remind_at").isNotEmpty()&&it.str("status") in listOf("active","waiting")}
        for(item in items)MenuRow(item.str("title"),localTime(item.str("remind_at")),Icons.Outlined.NotificationsNone){d.go("items",item.str("id"))}
        if(items.isEmpty())Hint("目前没有生效的定时提醒。")
        MenuRow("新建提醒","在主会话填写时间和内容",Icons.Outlined.AddAlarm,Mint,Green){d.template("请在明天下午 3 点提醒我")}
    }else if(d.page=="library"){
        var selected by remember(d.detailId){mutableStateOf(d.detailId)}
        var delivery by remember{mutableStateOf<Pair<Asset,String>?>(null)}
        if(d.library.isEmpty())Empty("暂无产物","云端生成的报告和保留的材料会显示在这里。")
        for(asset in d.library.sortedByDescending{it.id==d.detailId}){
            MenuRow(asset.name,(if(asset.kind=="input")"材料" else "报告")+" · "+asset.size+" B",Icons.Outlined.Description,Sky,Blue){
                selected=if(selected==asset.id)"" else asset.id
            }
            if(asset.id==selected){
                Row(Modifier.horizontalScroll(rememberScrollState())){
                    TextButton({d.useAsset(asset)}){Text("带入主会话")}
                    if(asset.kind=="report"){
                        TextButton({host.saveTo(asset)}){Text("保存到手机")}
                        for(o in caps?.rows("deliveries").orEmpty().filter{it.str("id") in setOf("trial_self","form_trial")}){
                            TextButton({delivery=asset to o.str("id")}){Text(o.str("label"))}
                        }
                    }
                }
            }
        }
        delivery?.let{(asset,channel)->Confirm("发起站内演练","将为「"+asset.name+"」生成审批请求，确认后仍需单独审批。","发起",{delivery=null}){d.propose(asset,channel)}}
    }else{
        Section("常用技能")
        MenuRow("查询云端技能","先填入主会话，确认发送后再查询",Icons.Outlined.Widgets,Sky,Blue){d.prepareSkillQuery()}
        MenuRow("会议跟进","从纪要整理承诺和截止日期",Icons.Outlined.Checklist,Mint,Green){d.template("请整理这份会议纪要，按负责人列出承诺、截止时间和待确认的问题。")}
        if(caps?.optBoolean("compute")==true){
            MenuRow("表格核对","检查 CSV 的重复和缺失内容",Icons.Outlined.TableChart,Sky,Blue){d.template("请检查这份 CSV 的重复、缺失与格式异常，生成核对报告。")}
            MenuRow("任务表周报","汇总进度、截止和延期",Icons.Outlined.CalendarMonth){d.template("请按今天的日期统计这份 CSV 的已完成、逾期、今天到期和未定期限事项，生成可下载的周报。")}
            MenuRow("数据计算","在受控环境中计算",Icons.Outlined.Calculate){d.template("分析这份 CSV 的主要数值分布和异常值，说明计算方法和限制。")}
        }
        MenuRow("整理成报告","从材料提炼结论、依据与待确认事项",Icons.AutoMirrored.Outlined.Article){d.template("请阅读附件，整理结论、依据和待确认的问题，生成可下载的 Markdown 报告。")}
        if(caps?.rows("sources").orEmpty().isNotEmpty())Section("可核对的公开资料")
        caps?.rows("sources")?.forEach{src-> MenuRow(src.str("label"),src.str("url"),Icons.Outlined.TravelExplore){d.useSource(src)} }
        Hint("选择后在输入框中核对要求。需要文件时，用加号选择 1 MiB 以内的 UTF-8 纯文本、Markdown 或 CSV。")
    }
}
@Composable private fun Profile(d:Desk,host:MainActivity){
    var remove by remember{mutableStateOf(false)}
    var revoke by remember{mutableStateOf<String?>(null)}
    Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(15.dp)){
        Panda(57)
        Column{
            Text("小团",fontSize=21.sp,fontWeight=Strong)
            Text((if(d.online)"已连接" else "离线")+" · Android "+BuildConfig.VERSION_NAME,color=Sub,fontSize=13.sp)
        }
    }
    Section("提醒与隐私")
    Row(verticalAlignment=Alignment.CenterVertically){
        Column(Modifier.weight(1f).padding(end=15.dp)){
            Text("后台同步提醒",fontSize=15.sp,fontWeight=Strong)
            Hint("锁屏隐藏正文。系统允许后台同步时提醒，重新打开小团会补齐结果。")
        }
        Switch(d.notificationOn,{host.notifySetting(it)})
    }
    MenuRow("提醒与定时任务",icon=Icons.Outlined.Alarm){d.go("schedules")}
    Section("已登记设备")
    val mine=d.identity?.device
    val devices=d.security?.rows("devices").orEmpty()
    MenuRow("这台手机",mine.orEmpty(),Icons.Outlined.Smartphone,Mint,Green,if(d.online)"在线" else "离线")
    for(device in devices.filter{it.str("id")!=mine}){
        val id=device.str("id")
        MenuRow(id,if(device.optBoolean("active"))"已授权" else "已撤销",Icons.Outlined.Devices,
            tap=if(device.optBoolean("active")&&id.startsWith("android-"))({revoke=id}) else null)
    }
    if(d.identity!=null)Hint("设备证书有效期至 "+java.time.Instant.ofEpochMilli(d.identity!!.expires).atZone(ZoneId.systemDefault()).toLocalDate())
    Section("本地数据")
    MenuRow("移除本机登记","清除缓存、草稿与待发送消息",Icons.AutoMirrored.Outlined.Logout){remove=true}
    if(remove)Confirm("移除本机登记","云端历史不变，本机未发出的消息将丢失。再次使用需要重新登记。","移除",{remove=false}){d.remove()}
    revoke?.let{id->Confirm("撤销设备","撤销 $id 对云端工作区的访问。需要重新登记才能恢复。","撤销",{revoke=null}){d.revoke(id)}}
}
@Composable private fun SearchPage(d:Desk) {
    var q by rememberSaveable {mutableStateOf("")}
    LaunchedEffect(q,d.online){d.find(q)}
    OutlinedTextField(q,{q=it.take(180)},Modifier.fillMaxWidth(),shape=Round,singleLine=true,
        leadingIcon={Icon(Icons.Outlined.Search,null)},placeholder={Text("会话、事项、记忆、文件和功能",fontSize=14.sp)},
        trailingIcon=if(q.isNotEmpty()){{ActionIcon(Icons.Outlined.Close,"清空搜索"){q=""}}}else null)
    if(d.searchBusy)LinearProgressIndicator(Modifier.fillMaxWidth().padding(top=5.dp),color=Green)
    val threads=(d.workspace?.visible().orEmpty().filter{it.title.contains(q,true)||it.summary.contains(q,true)
        ||d.messages[it.id]?.any{r->r.text.contains(q,true)}==true}+d.searchRows).distinctBy{it.id}.take(if(q.isBlank())4 else 50)
    if(threads.isNotEmpty())Section(if(q.isEmpty())"最近会话" else "会话")
    threads.forEach{t->MenuRow(t.title,t.summary.shortLine(40),Icons.Outlined.ChatBubbleOutline){d.openChat(t.id)}}
    val hits=assistantHits(d.assistant,d.library,q).filter{(q.isNotBlank()||it.note=="功能")&&(it.kind!="tools"||d.workspace?.capabilities!=null)}
    if(hits.isNotEmpty())Section("助理与功能")
    hits.take(50).forEach{h->MenuRow(h.title,h.note,Icons.Outlined.Search){d.go(h.kind,h.ref)}}
    if(hits.isEmpty()&&threads.isEmpty()&&!d.searchBusy)Empty("未找到匹配内容")
    Hint(if(d.online)"包含会话与已同步的助理资料。" else "离线时仅搜索这台设备已载入的内容。")
}
@Composable internal fun AssistantPage(d:Desk,host:MainActivity) {
    key(d.page){
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal=18.dp,vertical=16.dp)){
            if(d.alert.isNotBlank())Hint(d.alert,true)
            when(d.page){
                "work"->WorkPage(d)
                "items","memories","briefs"->RecordList(d)
                "approvals","approval"->ApprovalPage(d,host)
                "tools","schedules","library"->ToolsPage(d,host)
                "me"->Profile(d,host)
                "search"->SearchPage(d)
            }
            Spacer(Modifier.height(24.dp))
        }
    }
}
