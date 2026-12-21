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
import kotlinx.coroutines.flow.collectLatest
import org.json.JSONObject
import java.time.*
import java.time.format.DateTimeFormatter

internal val Ink=Color(0xFF202421)
internal val Sub=Color(0xFF69726D)
internal val Soft=Color(0xFFF2F5F3)
internal val Line=Color(0xFFE7EBE8)
internal val Green=Color(0xFF28654D)
internal val Mint=Color(0xFFE6F4EB)
internal val Sand=Color(0xFFFBF1DE)
internal val Amber=Color(0xFF875B27)
internal val Blue=Color(0xFF476586)
internal val Sky=Color(0xFFECF2FA)
internal val ErrorRed=Color(0xFFA13C30)
internal val Strong=FontWeight.SemiBold
internal val Round=RoundedCornerShape(16.dp)
private val palette=lightColorScheme(primary=Ink,onPrimary=Color.White,background=Color.White,
    surface=Color.White,surfaceContainer=Soft,surfaceContainerLow=Soft,secondaryContainer=Mint,
    onSurface=Ink,onSurfaceVariant=Sub,outline=Sub,outlineVariant=Line,error=ErrorRed)

// Decode the panda once per configuration, including while lazy rows are recycled.
private val LocalPanda=staticCompositionLocalOf<androidx.compose.ui.graphics.painter.Painter>{error("No app icon")}
@Composable internal fun Panda(dp:Int=34){
    Image(LocalPanda.current,contentDescription="小团",
        modifier=Modifier.size(dp.dp).clip(RoundedCornerShape((dp/3).dp)),contentScale=ContentScale.Crop)
}
@Composable internal fun Dot(){
    Box(Modifier.size(7.dp).clip(CircleShape).background(Color(0xFF141715)).semantics{contentDescription="未读"})
}
@Composable internal fun Symbol(icon:ImageVector,bg:Color=Soft,fg:Color=Sub,size:Int=40){
    Box(Modifier.size(size.dp).clip(RoundedCornerShape((size/3).dp)).background(bg),contentAlignment=Alignment.Center){
        Icon(icon,null,tint=fg,modifier=Modifier.size((size*0.53f).dp))
    }
}
@Composable internal fun ActionIcon(icon:ImageVector,description:String,unread:Boolean=false,onClick:()->Unit){
    IconButton(onClick=onClick) {
        Box(Modifier.size(28.dp),contentAlignment=Alignment.Center){
            Icon(icon,description,Modifier.size(23.dp))
            if(unread)Box(Modifier.align(Alignment.TopEnd).clip(CircleShape).background(Color.White).padding(1.dp)){Dot()}
        }
    }
}
@Composable internal fun MenuRow(title:String,note:String="",icon:ImageVector=Icons.AutoMirrored.Outlined.Article,
    bg:Color=Soft,fg:Color=Sub,trailing:String="",tap:(()->Unit)?=null){
    Row(Modifier.fillMaxWidth().clip(Round).then(if(tap!=null)Modifier.clickable(onClick=tap)else Modifier)
        .padding(vertical=12.dp,horizontal=3.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(12.dp)){
        Symbol(icon,bg,fg,38)
        Column(Modifier.weight(1f)){
            Text(title,fontSize=15.sp,fontWeight=FontWeight.Medium,lineHeight=22.sp,maxLines=3,overflow=TextOverflow.Ellipsis)
            if(note.isNotBlank())Text(note,fontSize=13.sp,color=Sub,lineHeight=20.sp,maxLines=3,overflow=TextOverflow.Ellipsis)
        }
        if(trailing.isNotEmpty())Text(trailing,fontSize=12.sp,color=Green)
        if(tap!=null)Icon(Icons.Outlined.ChevronRight,null,Modifier.size(18.dp),tint=Sub)
    }
}
@Composable internal fun Section(title:String){
    Text(title,Modifier.padding(top=17.dp,start=3.dp,bottom=7.dp),color=Sub,fontSize=13.sp,fontWeight=FontWeight.Medium)
}
@Composable internal fun Hint(text:String,warning:Boolean=false) {
    Text(text,Modifier.fillMaxWidth().padding(vertical=8.dp),color=if(warning)ErrorRed else Sub,fontSize=13.sp,lineHeight=21.sp)
}
@Composable internal fun Primary(title:String,modifier:Modifier=Modifier,enabled:Boolean=true,onClick:()->Unit){
    Button(onClick,modifier.heightIn(min=48.dp),enabled,shape=Round){Text(title,fontSize=15.sp)}
}
@Composable internal fun Confirm(title:String,note:String,action:String,dismiss:()->Unit,yes:()->Unit){
    AlertDialog(onDismissRequest=dismiss,containerColor=Color.White,title={Text(title,fontSize=19.sp,fontWeight=Strong)},
        text={Text(note,lineHeight=23.sp)},dismissButton={TextButton(dismiss){Text("取消")}},
        confirmButton={TextButton({dismiss();yes()}){Text(action,color=Green,fontWeight=Strong)}})
}
@Composable internal fun TextPrompt(title:String,start:String="",prompt:String="名称",dismiss:()->Unit,done:(String)->Unit){
    var value by remember{mutableStateOf(start)}
    AlertDialog(onDismissRequest=dismiss,title={Text(title,fontSize=19.sp,fontWeight=Strong)},containerColor=Color.White,
        text={OutlinedTextField(value,{value=it},label={Text(prompt)},shape=Round,modifier=Modifier.fillMaxWidth(),maxLines=6)},
        dismissButton={TextButton(dismiss){Text("取消")}},
        confirmButton={TextButton({dismiss();done(value.trim())},enabled=value.isNotBlank()){Text("确认",fontWeight=Strong)}})
}
@Composable internal fun Empty(title:String,help:String=""){
    Column(Modifier.fillMaxWidth().padding(vertical=38.dp,horizontal=18.dp),horizontalAlignment=Alignment.CenterHorizontally) {
        Text(title,fontSize=16.sp,color=Sub)
        if(help.isNotEmpty())Text(help,Modifier.padding(top=10.dp),fontSize=13.sp,color=Sub,textAlign=TextAlign.Center)
    }
}
@Composable private fun Setup(d:Desk,host:MainActivity) {
    var more by rememberSaveable{mutableStateOf(false)}
    var manual by rememberSaveable{mutableStateOf(false)}
    val accountLogin=BuildConfig.OWNER_HOST.isNotBlank() && !manual && !d.needVpn
    var remove by remember{mutableStateOf(false)}
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(26.dp),verticalArrangement=Arrangement.Center,
        horizontalAlignment=Alignment.CenterHorizontally){
        Column(Modifier.widthIn(max=420.dp),horizontalAlignment=Alignment.CenterHorizontally){
            Panda(78)
            Spacer(Modifier.height(19.dp))
            Text("小团",fontWeight=Strong,fontSize=28.sp)
            Spacer(Modifier.height(10.dp))
            Text(when{d.needVpn->"连接你的云电脑";accountLogin->"登录你的个人助理";else->"把这台设备加入小团"},fontSize=16.sp,color=Sub)
            Spacer(Modifier.height(24.dp))
            if(d.needVpn){
                Text("专用连接仅用于小团的登录和消息同步。开启时，Android 可能会暂停当前使用的其他 VPN。",color=Sub,fontSize=15.sp,lineHeight=24.sp)
                Spacer(Modifier.height(20.dp))
                Primary("开启专用连接",modifier=Modifier.fillMaxWidth()){host.beginVpn()}
                TextButton({remove=true}){Text("移除本机登记",color=Sub)}
            }else if(accountLogin){
                AccountFields(d){manual=true;d.problem=""}
            }else{
                if(BuildConfig.OWNER_HOST.isNotBlank())TextButton({manual=false;d.problem=""}){Text("返回账号登录")}
                if(d.enrollmentCode.isNotEmpty()) {
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(21.dp)).background(Soft).padding(18.dp)){
                        Text("设备核对码",fontSize=13.sp,color=Sub)
                        Text(d.enrollmentCode,Modifier.padding(vertical=5.dp),fontWeight=Strong,fontSize=21.sp,letterSpacing=1.sp)
                        Text("将登记请求交给内测管理员，核对上面的代码后导入授权文件。",fontSize=14.sp,lineHeight=22.sp,color=Sub)
                    }
                    Spacer(Modifier.height(19.dp))
                    Primary("保存设备登记请求",modifier=Modifier.fillMaxWidth()){host.exportPublic()}
                    Spacer(Modifier.height(9.dp))
                    OutlinedButton({host.chooseProfile()},Modifier.fillMaxWidth().heightIn(min=48.dp),shape=Round){
                        Text("已有授权文件，选择导入",fontSize=15.sp)
                    }
                    TextButton({more=!more}){Text("为什么需要登记？",color=Sub)}
                    if(more)Hint("每台手机独立授权。文件只含设备公钥和校验信息，登录私钥保留在本机。请不要选择桌面的 SSH 密钥。")
                }else TextButton({remove=true}){Text("重新登记")}
            }
            if(d.problem.isNotBlank())Hint(d.problem,true)
        }
    }
    if(remove)Confirm("移除本机登记","将清除本机缓存和待发消息。云端历史保留。","移除",{remove=false}){d.remove()}
}
internal val titles=mapOf("work" to "工作台","me" to "我的","items" to "事项与目标","memories" to "我的记忆",
    "briefs" to "简报与回顾","approvals" to "审批与活动","approval" to "审批详情","tools" to "技能与工具",
    "schedules" to "提醒与定时任务","library" to "产物与文件","search" to "全局搜索")
private val clockFormat=DateTimeFormatter.ofPattern("HH:mm")
private val dayFormat=DateTimeFormatter.ofPattern("M月d日 HH:mm")
internal fun localTime(value:String):String{
    val dt=serverInstant(value)?.atZone(ZoneId.systemDefault())?:return value.take(16).replace("T"," ")
    return dt.format(if(dt.toLocalDate()==LocalDate.now(dt.zone))clockFormat else dayFormat)
}
internal fun epochTime(n:Long)=if(n>0)localTime(Instant.ofEpochSecond(n).toString()) else ""
@Composable private fun Tabs(d:Desk,drawer:()->Unit){
    Column {
        HorizontalDivider(color=Line)
        Row(Modifier.fillMaxWidth().heightIn(min=62.dp).padding(top=5.dp,bottom=5.dp),verticalAlignment=Alignment.CenterVertically){
            val key=when(d.page){"chat","search"->"chat";"me"->"me";else->"work"}
            for((id,title,icon)in listOf(Triple("chat","会话",Icons.Outlined.Forum),Triple("work","工作台",Icons.Outlined.Dashboard),Triple("me","我的",Icons.Outlined.PersonOutline))){
                val color=if(id==key)Ink else Sub
                Column(Modifier.weight(1f).heightIn(min=50.dp).clip(Round).clickable {
                    if(id=="chat"&&d.page=="chat"){if(d.isMain)drawer()else d.openChat(d.main)}else d.go(id)
                },horizontalAlignment=Alignment.CenterHorizontally,verticalArrangement=Arrangement.Center){
                    Box{
                        Icon(icon,null,tint=color,modifier=Modifier.size(23.dp))
                        if(id=="work"&&d.pendingCount>0||id=="chat"&&key!="chat"&&d.workspace?.hasUnread==true)
                            Box(Modifier.align(Alignment.TopEnd).offset(x=5.dp)){ Dot() }
                    }
                    Text(title,color=color,fontSize=12.sp,fontWeight=if(id==key)Strong else FontWeight.Normal,lineHeight=19.sp)
                }
            }
        }
    }
}

@Composable private fun Threads(d:Desk,onPick:(String)->Unit,create:()->Unit,search:()->Unit,edit:(Topic)->Unit){
    val w=d.workspace
    var archived by rememberSaveable{mutableStateOf(false)}
    Column(Modifier.fillMaxSize().padding(horizontal=10.dp)){
        Row(Modifier.heightIn(min=58.dp).padding(start=11.dp),verticalAlignment=Alignment.CenterVertically){
            Text("会话",Modifier.weight(1f),fontWeight=Strong,fontSize=19.sp)
            ActionIcon(Icons.Outlined.Search,"全局搜索",onClick=search)
            ActionIcon(Icons.Outlined.Edit,"新建二级会话",onClick=create)
        }
        Row(Modifier.fillMaxWidth().clip(Round).background(if(d.isMain&&d.page=="chat")Soft else Color.Transparent)
            .clickable(enabled=w!=null){ w?.let{onPick(it.main)} }.padding(11.dp),verticalAlignment=Alignment.CenterVertically){
            Panda(37);Spacer(Modifier.width(12.dp));Text("主会话",fontSize=16.sp,fontWeight=Strong)
        }
        Row(Modifier.fillMaxWidth().padding(start=11.dp),verticalAlignment=Alignment.CenterVertically){
            Text(if(archived)"已归档" else "最近会话",Modifier.weight(1f),fontSize=13.sp,color=Sub)
            TextButton({archived=!archived}){Text(if(archived)"最近" else "归档",fontSize=13.sp,color=Sub)}
        }
        val list=w?.visible(archived).orEmpty()
        LazyColumn(Modifier.weight(1f)){
            if(list.isEmpty())item {Empty(if(archived)"还没有归档" else "暂无会话")}
            items(list,key={it.id}){ t->
                Row(Modifier.fillMaxWidth().clip(Round).background(if(d.selected==t.id&&d.page=="chat")Soft else Color.Transparent)
                    .clickable{onPick(t.id)}.padding(start=10.dp,top=10.dp,bottom=10.dp),
                    verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(8.dp)){
                    if(t.unread)Dot()else Spacer(Modifier.width(7.dp))
                    Column(Modifier.weight(1f)){
                        Row(verticalAlignment=Alignment.CenterVertically){
                            if(w?.pinned?.contains(t.id)==true)Icon(Icons.Outlined.PushPin,"置顶",Modifier.size(15.dp))
                            Text(t.title,Modifier.weight(1f),maxLines=1,overflow=TextOverflow.Ellipsis,fontSize=15.sp,
                                fontWeight=if(t.unread)Strong else FontWeight.Medium)
                            Text(remember(t.lastReply){localTime(t.lastReply).substringAfterLast(" ")},color=Sub,fontSize=11.sp)
                        }
                        if(t.summary.isNotBlank()||t.attention)Text(if(t.attention)"需要确认" else t.summary,
                            fontSize=13.sp,lineHeight=20.sp,color=Sub,maxLines=1,overflow=TextOverflow.Ellipsis)
                    }
                    ActionIcon(Icons.Outlined.MoreHoriz,"管理"+t.title){edit(t)}
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable internal fun AppShell(d:Desk,host:MainActivity){
    CompositionLocalProvider(LocalPanda provides painterResource(R.drawable.xiaotuan)){
        MainContent(d,host)
    }
}
@OptIn(ExperimentalMaterial3Api::class)
@Composable private fun MainContent(d:Desk,host:MainActivity){
    MaterialTheme(colorScheme=palette){
        val notices=remember{SnackbarHostState()}
        val scope=rememberCoroutineScope()
        val drawer=rememberDrawerState(DrawerValue.Closed)
        val chatStates=key(d.identity?.scope){androidx.compose.runtime.saveable.rememberSaveableStateHolder()}
        var new by remember{mutableStateOf(false)}
        var edit by remember{mutableStateOf<Topic?>(null)}
        var rename by remember{mutableStateOf<Topic?>(null)}
        fun close(){scope.launch{drawer.close()}}
        fun create(){close();if(d.online)new=true else d.show("请联网后再新建会话")}
        fun search(){close();d.go("search")}
        fun pick(id:String){close();d.openChat(id)}
        LaunchedEffect(d){d.feedback.collectLatest{notices.currentSnackbarData?.dismiss();notices.showSnackbar(it)}}
        Surface(Modifier.fillMaxSize(),color=Color.White){
            BoxWithConstraints(Modifier.fillMaxSize().safeDrawingPadding().imePadding()){
                val wide=maxWidth>=700.dp
                val chat=d.page=="chat"
                val root=d.page=="work"||d.page=="me"
                val unread=d.workspace?.hasUnread==true
                fun list(){if(wide)d.openChat(d.main) else scope.launch{drawer.open()}}
                BackHandler(enabled=drawer.isOpen||(!d.isMain||!chat)&&d.registered){
                    if(drawer.isOpen)close()else d.back()
                }
                when{
                    d.initializing->Column(Modifier.align(Alignment.Center),horizontalAlignment=Alignment.CenterHorizontally){
                        Panda(62);Spacer(Modifier.height(14.dp));Text("小团",fontSize=21.sp,fontWeight=Strong)}
                    !d.registered||d.needVpn->Setup(d,host)
                    else->ModalNavigationDrawer(drawerState=drawer,gesturesEnabled=!wide&&chat,
                        drawerContent={
                            if(!wide)ModalDrawerSheet(Modifier.widthIn(max=358.dp).fillMaxWidth(.87f),drawerContainerColor=Color.White){
                                Threads(d,::pick,::create,::search){edit=it}
                            }
                        }){
                        Row(Modifier.fillMaxSize()){
                            if(wide){
                                Column(Modifier.fillMaxHeight().width(296.dp)){
                                    Box(Modifier.weight(1f)){Threads(d,::pick,::create,::search){edit=it}}
                                    Tabs(d,::list)
                                }
                                VerticalDivider(color=Line)
                            }
                            Column(Modifier.weight(1f).fillMaxHeight()){
                                Row(Modifier.fillMaxWidth().heightIn(min=56.dp).padding(horizontal=7.dp),
                                    verticalAlignment=Alignment.CenterVertically){
                                    when{
                                        chat&&d.isMain&&!wide->ActionIcon(Icons.Outlined.Menu,"会话列表",unread,::list)
                                        chat&&!d.isMain||!chat&&!root->ActionIcon(Icons.AutoMirrored.Outlined.ArrowBack,"返回"){d.back()}
                                        else->Spacer(Modifier.width(10.dp))
                                    }
                                    val title=if(chat)if(d.isMain)"主会话" else d.current?.title?:"会话" else titles[d.page].orEmpty()
                                    Text(title,Modifier.weight(1f).padding(horizontal=4.dp),fontWeight=Strong,fontSize=18.sp,
                                        maxLines=1,overflow=TextOverflow.Ellipsis)
                                    if(!wide&&(root||chat))ActionIcon(Icons.Outlined.Search,"全局搜索",onClick=::search)
                                    if(chat&&d.isMain&&!wide)ActionIcon(Icons.Outlined.Edit,"新建二级会话",onClick=::create)
                                    if(chat&&!d.isMain)ActionIcon(Icons.Outlined.MoreHoriz,"管理此会话"){edit=d.current}
                                    if(!root&&!chat&&d.page!="search")ActionIcon(Icons.Outlined.Refresh,"刷新"){d.refreshSoon()}
                                }
                                HorizontalDivider(color=Line)
                                if(!d.online){
                                    Row(Modifier.fillMaxWidth().background(Sand).padding(start=14.dp,end=5.dp),verticalAlignment=Alignment.CenterVertically){
                                        Icon(Icons.Outlined.CloudOff,null,Modifier.size(17.dp),tint=Amber)
                                        Text(if(d.busy)"正在连接云电脑" else d.status,Modifier.weight(1f).padding(horizontal=8.dp,vertical=7.dp),
                                            fontSize=13.sp,color=Amber,lineHeight=19.sp)
                                        if(!d.busy)TextButton({d.resumeSession()}){Text("重连",color=Amber)}
                                    }
                                }
                                Box(Modifier.weight(1f).fillMaxWidth().padding(horizontal=if(wide)12.dp else 0.dp)){
                                    when{
                                        chat->chatStates.SaveableStateProvider(d.selected) { Conversation(d,host) }
                                        else->AssistantPage(d,host)
                                    }
                                }
                                if(!wide && WindowInsets.ime.getBottom(LocalDensity.current)==0)Tabs(d,::list)
                            }
                        }
                    }
                }
                SnackbarHost(notices,Modifier.align(Alignment.BottomCenter).padding(bottom=64.dp))
            }
        }
        if(new)TextPrompt("新建二级会话",prompt="会话名称",dismiss={new=false}){d.newChat(it)}
        edit?.let{topic->ModalBottomSheet(onDismissRequest={edit=null},containerColor=Color.White){
            Column(Modifier.fillMaxWidth().padding(horizontal=21.dp).padding(bottom=28.dp)){
                Text(topic.title,fontSize=18.sp,fontWeight=Strong,maxLines=2)
                MenuRow("重命名",icon=Icons.Outlined.Edit){rename=topic;edit=null}
                if(!topic.archived)MenuRow(if(topic.id in d.workspace?.pinned.orEmpty())"取消置顶" else "置顶",icon=Icons.Outlined.PushPin){
                    edit=null;d.changeTopic(topic,"pin",true)
                }
                MenuRow(if(topic.archived)"恢复会话" else "归档会话",icon=Icons.Outlined.Archive){
                    edit=null;d.changeTopic(topic,"archived",!topic.archived)
                }
            }
        }}
        rename?.let{t->TextPrompt("重命名",t.title,dismiss={rename=null}){d.changeTopic(t,"title",it)}}
    }
}
