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
import androidx.compose.material.icons.automirrored.outlined.Assignment
import androidx.compose.material.icons.automirrored.outlined.DirectionsBike
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.boundsInWindow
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
import kotlinx.coroutines.flow.first
import org.json.JSONObject
import java.time.*
import java.time.format.DateTimeFormatter

@Composable private fun ChatInput(d:Desk,host:MainActivity,submit:()->Unit,picker:()->Unit){
    var attach by remember {mutableStateOf(false)}
    val ready=d.draft.isNotBlank()&&!d.uploadBusy&&d.selected.isNotEmpty()
    val kb=LocalSoftwareKeyboardController.current
    if(d.current?.archived==true){
        Row(Modifier.fillMaxWidth().padding(12.dp),horizontalArrangement=Arrangement.Center){
            TextButton({d.current?.let{d.changeTopic(it,"archived",false)}}){Text("恢复会话后继续聊天")}
        }
        return
    }
    Surface(Modifier.fillMaxWidth().padding(horizontal=13.dp,vertical=10.dp),
        color=Color.White,shape=RoundedCornerShape(23.dp),border=BorderStroke(1.dp,Color(0xFFDDE3DF)),shadowElevation=1.dp){
        Column(Modifier.padding(top=8.dp,start=9.dp,end=9.dp,bottom=7.dp)){
            if(d.file!=null||d.source!=null||d.uploadBusy){
                Row(Modifier.fillMaxWidth().clip(Round).background(Soft).padding(start=10.dp),verticalAlignment=Alignment.CenterVertically){
                    Icon(Icons.Outlined.AttachFile,null,Modifier.size(18.dp),tint=Green)
                    Text(if(d.uploadBusy)"正在校验上传" else d.file?.name?:d.source?.str("label").orEmpty(),Modifier.weight(1f),fontSize=13.sp,maxLines=1)
                    if(!d.uploadBusy)ActionIcon(Icons.Outlined.Close,"移除材料"){d.file=null;d.source=null}
                }
            }
            BasicTextField(value=d.draft,onValueChange=d::edit,modifier=Modifier.fillMaxWidth().padding(horizontal=7.dp,vertical=5.dp)
                .heightIn(min=29.dp).testTag("input"),textStyle=TextStyle(fontSize=16.sp,lineHeight=24.sp,color=Ink),
                cursorBrush=SolidColor(Ink),maxLines=5,keyboardOptions=KeyboardOptions(imeAction=ImeAction.Send),
                keyboardActions=KeyboardActions(onSend={if(ready)submit()}),
                decorationBox={inner->
                    Box {
                        if(d.draft.isEmpty())Text(if(d.isMain)"给小团发消息" else "继续这个话题",fontSize=16.sp,lineHeight=24.sp,color=Color(0xFF808984))
                        inner()
                    }
                })
            Row(Modifier.fillMaxWidth(),verticalAlignment=Alignment.CenterVertically){
                if(d.workspace?.capabilities!=null){
                    Box{
                        ActionIcon(Icons.Outlined.Add,"添加材料"){attach=true}
                        DropdownMenu(attach,{attach=false},containerColor=Color.White){
                            DropdownMenuItem({
                                Column {
                                    Text("从手机选择文件")
                                    Text("TXT、Markdown、CSV · 最大 1 MiB",fontSize=12.sp,color=Sub)
                                }
                            },{attach=false;kb?.hide();host.chooseFile()})
                            if(d.workspace?.capabilities?.optBoolean("library")==true)
                                DropdownMenuItem({Text("选择云端产物")},{attach=false;d.go("library")})
                        }
                    }
                }
                Box(Modifier.weight(1f),contentAlignment=Alignment.CenterStart){
                    if(d.isMain){
                        Row(Modifier.widthIn(max=284.dp).clip(CircleShape).background(Soft)
                            .clickable{kb?.hide();picker()}.padding(horizontal=10.dp,vertical=8.dp),
                            horizontalArrangement=Arrangement.spacedBy(5.dp),verticalAlignment=Alignment.CenterVertically){
                            Icon(if(d.target=="")Icons.Outlined.AutoAwesome else Icons.Outlined.ChatBubbleOutline,null,Modifier.size(15.dp),tint=Green)
                            Text(d.workspace?.find(d.target)?.title?:"自动分派",Modifier.weight(1f,false),fontSize=13.sp,maxLines=1,overflow=TextOverflow.Ellipsis)
                            Icon(Icons.Outlined.KeyboardArrowDown,null,Modifier.size(16.dp))
                        }
                    }else Text("当前会话",fontSize=12.sp,color=Sub,modifier=Modifier.padding(start=4.dp))
                }
                IconButton(onClick=submit,enabled=ready,modifier=Modifier.testTag("send")){
                    Box(Modifier.size(39.dp).clip(CircleShape).background(if(ready)Ink else Soft),contentAlignment=Alignment.Center){
                        Icon(Icons.Outlined.ArrowUpward,"发送",tint=if(ready)Color.White else Color(0xFF919A95),modifier=Modifier.size(24.dp))
                    }
                }
            }
        }
    }
}
@Composable private fun UserBubble(text:String,d:Desk,id:String){
    val mark=if(BuildConfig.DEBUG && d.echoProbe!=null)
        Modifier.onGloballyPositioned{if(!it.boundsInWindow().isEmpty)d.echoProbe?.invoke(id,true)}
        else Modifier
    Row(Modifier.fillMaxWidth().then(mark),horizontalArrangement=Arrangement.End){
        Surface(Modifier.fillMaxWidth(.88f).wrapContentWidth(Alignment.End),color=Soft,shape=RoundedCornerShape(19.dp,19.dp,5.dp,19.dp)){
            SelectionContainer{Text(text,Modifier.padding(horizontal=15.dp,vertical=11.dp),fontSize=16.sp,lineHeight=25.sp)}
        }
    }
}
@Composable private fun AssistantMark(note:String=""){
    Row(Modifier.padding(top=8.dp,bottom=6.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(8.dp)){
        Panda(31);Text("小团",fontSize=15.sp,fontWeight=Strong)
        if(note.isNotEmpty())Text("·  "+note,color=Sub,fontSize=13.sp)
    }
}
@Composable internal fun FullAnswer(body:String) {
    val annotated=remember(body){ buildAnnotatedString {
        for((i,raw) in body.lines().withIndex()){
            if(i>0)append('\n')
            val heading=raw.trimStart().startsWith("#")
            val line=when{
                heading->raw.trimStart().trimStart('#',' ')
                raw.startsWith("- ")||raw.startsWith("* ")->"•  "+raw.substring(2)
                else->raw
            }
            val segments=line.split("**")
            if(segments.size%2==0&&!heading)append(line) else for((index,s)in segments.withIndex()){
                if(index%2==1||heading)withStyle(SpanStyle(fontWeight=Strong)){append(s)}else append(s)
            }
        }
    }}
    SelectionContainer {Text(annotated,Modifier.fillMaxWidth().padding(bottom=8.dp),fontSize=16.sp,lineHeight=27.sp)}
}
private fun topicIcon(name:String):ImageVector=when{
    listOf("会议","跟进","评审","计划","工作").any{name.contains(it)}->Icons.AutoMirrored.Outlined.Assignment
    listOf("骑行","运动").any{name.contains(it)}->Icons.AutoMirrored.Outlined.DirectionsBike
    listOf("旅行","野餐","周末").any{name.contains(it)}->Icons.Outlined.Park
    name.contains("回顾")->Icons.Outlined.AutoStories
    else->Icons.Outlined.ChatBubbleOutline
}
@Composable private fun ResultPreview(d:Desk,r:ChatRow,choose:(ChatRow)->Unit){
    val task=r.dispatch?:return
    val topic=d.workspace?.find(task.target)
    val name=topic?.title?:when(task.status){"clarify"->"需要确认";"failed"->"任务未完成";else->"正在分派"}
    val text=when{
        task.error.isNotBlank()->task.error
        task.status=="clarify"->task.source.str("text","请选择处理这个问题的会话。")
        task.status=="completed"&&task.preview.isNotBlank()->task.preview.cleanPreview(name)
        else->task.stateLabel
    }
    val color=(name.hashCode() and Int.MAX_VALUE)%3
    val canChoice=task.status in setOf("clarify","confirm_redirect")
    val canOpen=topic!=null&&task.target!=d.selected
    Column{
        Row(Modifier.fillMaxWidth().testTag("route-"+task.id).clickable(enabled=canOpen||canChoice){
            if(canChoice)choose(r) else topic?.let{d.openChat(it.id,task.resultId)}
        }.padding(vertical=11.dp),horizontalArrangement=Arrangement.spacedBy(11.dp)){
            Symbol(topicIcon(name),listOf(Mint,Sand,Sky)[color],listOf(Green,Amber,Blue)[color])
            Column(Modifier.weight(1f)){
                Row(verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(8.dp)){
                    Text(name,Modifier.weight(1f,false),fontSize=15.sp,fontWeight=Strong,maxLines=1,overflow=TextOverflow.Ellipsis)
                    if(topic?.unread==true&&(topic.latestRecord.isBlank()||topic.latestRecord==task.resultId))Dot()
                }
                Text(text,Modifier.padding(top=4.dp),fontSize=14.sp,lineHeight=22.sp,color=if(task.error.isBlank())Sub else ErrorRed,
                    maxLines=if(task.error.isBlank())2 else 4,overflow=TextOverflow.Ellipsis)
            }
            if(canOpen||canChoice)Icon(Icons.Outlined.ChevronRight,"查看会话",Modifier.padding(top=4.dp).size(19.dp),tint=Sub)
        }
        if(task.status in setOf("failed","unknown","clarify","confirm_redirect")){
            TextButton({choose(r)},enabled=d.online&&!d.operating){
                Text(when{task.status=="clarify"->"选择会话";task.status=="confirm_redirect"->"确认改派";task.reviewBeforeRetry->"核对后重试";else->"重试"},color=Green)
            }
        }
        HorizontalDivider(color=Line)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable internal fun Conversation(d:Desk,host:MainActivity) {
    var pick by remember{mutableStateOf(false)}
    var route by remember{mutableStateOf<ChatRow?>(null)}
    var create by remember{mutableStateOf(false)}
    val scroll=rememberSaveable(d.selected,saver=LazyListState.Saver){LazyListState()}
    val raw=d.currentRows
    val list=remember(raw,d.isMain) { raw.visibleRows(d.isMain) }
    val taskCounts=remember(list){list.filter{it.role=="dispatch"}.groupingBy{it.request}.eachCount()}
    val sent=remember(list){list.filter{it.role=="user"}.map{it.request}.toSet()}
    val queue=d.outbox.filter {it.entry==d.selected&&it.id !in sent}
    val last=list.lastOrNull()
    val count=list.size+queue.size
    val selected=d.selected
    var follow by rememberSaveable(selected){mutableStateOf(true)}
    var keepAnchor by remember(selected){mutableStateOf(false)}
    val anchor=d.anchor
    // A cached tail may precede the requested result. Re-evaluate its position
    // when history is filled in, even if the last message hasn't changed.
    val at=remember(list,anchor){if(anchor.isEmpty())-1 else list.indexOfFirst{it.id==anchor}}
    var missing by remember(selected,anchor){mutableStateOf(false)}
    LaunchedEffect(selected,anchor,at){
        if(anchor.isNotEmpty()&&at<0){
            delay(2500)
            missing=true
        }
    }
    val tail=queue.lastOrNull()?.id
    LaunchedEffect(scroll,anchor,at,last?.id,tail,count){
        if(count==0)return@LaunchedEffect
        when{
            anchor.isNotEmpty()->{
                if(at>=0){
                    // A live update can resume this effect during LazyColumn
                    // subcomposition. Request the next layout instead of forcing
                    // a second synchronous measure from inside the first.
                    scroll.requestScrollToItem(at)
                    snapshotFlow { scroll.layoutInfo.visibleItemsInfo.any { it.key == anchor } }
                        .first { it }
                    if(d.selected!=selected||d.anchor!=anchor)return@LaunchedEffect
                    follow=at==count-1
                    keepAnchor=true
                    d.anchor=""
                }
            }
            keepAnchor->keepAnchor=false
            tail!=null||follow->{
                if(tail!=null)follow=true
                val key=if(tail!=null)"out-"+tail else last?.id
                val target=count-1
                if(scroll.layoutInfo.visibleItemsInfo.lastOrNull()?.key!=key)
                    scroll.requestScrollToItem(target)
                if(tail!=null||last?.role=="user"){
                    // An optimistic row may be replaced by its server row at
                    // the same index. Wait for the right key, not just its index.
                    val layout=snapshotFlow { scroll.layoutInfo }
                        .first { it.visibleItemsInfo.lastOrNull()?.key==key }
                    val item=layout.visibleItemsInfo.last()
                    if(d.selected==selected && item.offset+item.size>layout.viewportEndOffset){
                        scroll.requestScrollToItem(target,(item.size-layout.viewportEndOffset).coerceAtLeast(0))
                    }
                }
            }
        }
    }
    LaunchedEffect(scroll,d.current?.lastSeq,list,count,anchor){
        snapshotFlow {
            val layout=scroll.layoutInfo
            layout.totalItemsCount to layout.visibleItemsInfo.map{it.index to it.key}
        }.collect { (size,visible) ->
            if(visible.isNotEmpty()&&d.selected==selected&&d.anchor.isEmpty()){
                if(size==count)follow=visible.last().first>=count-1
                for((index,key) in visible){
                    list.getOrNull(index)?.takeIf{it.id==key}?.let{d.seenVisible(it)}
                }
            }
        }
    }
    Column(Modifier.fillMaxSize()){
        if(missing&&at<0){
            Row(Modifier.fillMaxWidth().background(Soft).padding(horizontal=16.dp),verticalAlignment=Alignment.CenterVertically){
                Text("还没找到这条答复",Modifier.weight(1f),fontSize=13.sp,color=Sub)
                TextButton({d.refreshSoon()},enabled=!d.busy){Text("重新同步",color=Green)}
                TextButton({follow=true;d.anchor=""}){Text("看最新",color=Green)}
            }
        }
        Box(Modifier.weight(1f).fillMaxWidth()){
            if(count==0){
                Column(Modifier.align(Alignment.Center).padding(horizontal=32.dp),horizontalAlignment=Alignment.CenterHorizontally){
                    if(d.workspace==null){
                        if(d.busy)CircularProgressIndicator(Modifier.size(26.dp),strokeWidth=2.dp)
                        else Empty("暂时没有本地会话","网络恢复后会自动同步")
                    }else{
                        Panda(62)
                        Text(if(d.isMain)"今天想交给我什么？" else "从这里开始聊",Modifier.padding(top=15.dp),fontSize=20.sp,fontWeight=Strong)
                        if(d.isMain)Text("几件事可以一起说",Modifier.padding(top=7.dp),color=Sub,fontSize=14.sp)
                    }
                }
            }else{
                LazyColumn(Modifier.fillMaxSize().testTag("history"),state=scroll,
                    contentPadding=PaddingValues(start=18.dp,end=18.dp,top=14.dp,bottom=14.dp)){
                    itemsIndexed(list,key={_,r->r.id},contentType={_,r->r.role}){i,r->
                        val prev=list.getOrNull(i-1)
                        Column(Modifier.fillMaxWidth()){
                            when(r.role){
                                "user"->{
                                    val stamp=remember(r.at){localTime(r.at)}
                                    if(i==0||stamp!=remember(prev?.at){localTime(prev?.at.orEmpty())}) Text(stamp,
                                        Modifier.fillMaxWidth().padding(vertical=11.dp),fontSize=12.sp,color=Sub,textAlign=TextAlign.Center)
                                    Spacer(Modifier.height(7.dp))
                                    UserBubble(r.text,d,r.request)
                                    Spacer(Modifier.height(9.dp))
                                }
                                "dispatch"->{
                                    if(prev?.role!="dispatch"||prev.request!=r.request){
                                        val n=taskCounts[r.request]?:1
                                        AssistantMark(if(n>1)"已分到 $n 个会话" else "")
                                    }
                                    ResultPreview(d,r){route=it}
                                }
                                "assistant"->{
                                    AssistantMark()
                                    if(d.isMain)Text(r.text.shortLine(),maxLines=2,overflow=TextOverflow.Ellipsis,color=Sub)
                                    else FullAnswer(r.text)
                                    val artifact=runCatching{r.source.optJSONObject("artifact")?.let(Asset::from)}.getOrNull()
                                    if(artifact!=null)MenuRow(artifact.name,"保存至手机",Icons.Outlined.Download,Mint,Green){host.saveTo(artifact)}
                                    r.source.optJSONObject("citation")?.let{Hint("资料来源 · "+it.str("label"))}
                                }
                                else->if(r.text.isNotBlank())Hint(r.text)
                            }
                        }
                    }
                    items(queue,key={"out-"+it.id},contentType={"pending"}){p->
                        Column(Modifier.fillMaxWidth().padding(top=11.dp),horizontalAlignment=Alignment.End){
                            UserBubble(p.text,d,p.id)
                            Row(verticalAlignment=Alignment.CenterVertically){
                                Text(when(p.stage){"failed"->p.error;"accepted"->"云端已接收";"unknown"->"正在核对回执";else->if(d.online)"发送中" else "等待连接"},
                                    Modifier.weight(1f,false).padding(vertical=6.dp),color=if(p.stage=="failed")ErrorRed else Sub,fontSize=12.sp)
                                if(p.stage=="failed")TextButton({d.revisePending(p.id,true)}){Text("重试")}
                                if(p.stage=="waiting"&&!d.online||p.stage=="failed")TextButton({d.revisePending(p.id,false)}){Text("取消")}
                            }
                        }
                    }
                }
            }
        }
        ChatInput(d,host,submit={
            // A new local row should enter the very next layout, even when reading
            // a much older part of the conversation. Long messages stay scrollable.
            val before=d.outbox.lastOrNull()?.id
            d.send()
            if(count>0&&d.outbox.lastOrNull()?.id!=before)scroll.requestScrollToItem(count)
        }){pick=true}
    }
    val task=route?.dispatch
    if(task!=null&&task.status in setOf("unknown","failed")){
        val row=route!!
        Confirm("确认重试",if(task.reviewBeforeRetry)"上次执行可能已完成部分操作，请先核对。重试可能重复执行。" else "将按原任务重新尝试一次。","重试",{route=null}){d.dispatch(row,"retry")}
    }else if(task?.status=="confirm_redirect"){
        val row=route!!
        val id=task.source.str("pending_target_id")
        Confirm("改派到其他会话","改派后将由「"+d.workspace?.find(id)?.title.orEmpty()+"」继续处理。","确定",{route=null}){d.dispatch(row,"redirect",id)}
    }else if(create&&route!=null){
        val row=route!!
        TextPrompt("新建会话并分派",dismiss={create=false;route=null}){d.dispatch(row,"choice",name=it)}
    }else if(pick||route!=null){
        ModalBottomSheet(onDismissRequest={pick=false;route=null},containerColor=Color.White){
            LazyColumn(Modifier.fillMaxWidth().padding(horizontal=20.dp),contentPadding=PaddingValues(bottom=30.dp)){
                item{Text(if(pick)"这条消息发到哪里" else "选择会话",fontSize=19.sp,fontWeight=Strong)}
                item{
                    if(pick)MenuRow("自动分派","根据内容选择会话",Icons.Outlined.AutoAwesome,Mint,Green,if(d.target=="")"当前" else ""){
                        d.target="";pick=false}
                    else MenuRow("新建二级会话",icon=Icons.Outlined.Add){create=true}
                }
                items(d.workspace?.visible().orEmpty(),key={it.id}){item->
                    MenuRow(item.title,icon=topicIcon(item.title),trailing=if(item.id==d.target)"当前" else ""){
                        if(pick)d.target=item.id else route?.let{d.dispatch(it,"choice",item.id)}
                        pick=false;route=null
                    }
                }
            }
        }
    }
}
