package dev.xiaotuan.app

import android.Manifest
import android.app.KeyguardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.VpnService
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.*
import androidx.activity.viewModels
import androidx.core.content.ContextCompat
import dev.xiaotuan.core.ApprovalDetail

class MainActivity:ComponentActivity() {
    private val desk:Desk by viewModels()
    private var toReview:Pair<ApprovalDetail,Boolean>?=null
    private val export=registerForActivityResult(CreateDocument("application/json")){ uri->uri?.let(desk::exportRequest) }
    private val profile=registerForActivityResult(OpenDocument()){ uri->uri?.let(desk::enroll) }
    private val document=registerForActivityResult(OpenDocument()){ uri->uri?.let(desk::upload) }
    private val download=registerForActivityResult(CreateDocument("text/plain")){uri->uri?.let(desk::saveAsset)}
    private val permissions=registerForActivityResult(RequestPermission()){desk.notificationResult(it)}
    private val vpn=registerForActivityResult(StartActivityForResult()){
        desk.permissionUpdated()
        if(it.resultCode!=RESULT_OK)desk.show("连接未获允许，你可以再次开启。")
    }
    private val verify=registerForActivityResult(StartActivityForResult()){
        val item=toReview
        toReview=null
        if(it.resultCode==RESULT_OK && item!=null){
            desk.confirmAfterUnlock(item.first,item.second)
        }else desk.show("没有提交任何审批决定")
    }
    override fun onCreate(savedInstanceState:Bundle?){
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if(!BuildConfig.DEBUG)window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        if(savedInstanceState==null)desk.handle(intent)
        setContent { AppShell(desk,this) }
    }
    override fun onNewIntent(intent:Intent){super.onNewIntent(intent);setIntent(intent);desk.handle(intent)}
    override fun onStart(){
        super.onStart()
        (application as Xiaotuan).foreground=true
        desk.resumeSession()
    }
    override fun onStop(){
        (application as Xiaotuan).foreground=false
        desk.pause()
        super.onStop()
    }
    internal fun beginVpn(){
        val offer=VpnService.prepare(this)
        if(offer==null)desk.permissionUpdated() else vpn.launch(offer)
    }
    internal fun exportPublic()=export.launch("xiaotuan-"+desk.enrollmentCode.replace(" ","")+".json")
    internal fun chooseProfile()=profile.launch(arrayOf("*/*"))
    internal fun chooseFile()=document.launch(arrayOf("*/*"))
    internal fun saveTo(file:dev.xiaotuan.core.Asset){
        desk.attachmentToSave=file
        download.launch(file.name)
    }
    internal fun notifySetting(enable:Boolean){
        if(enable && Build.VERSION.SDK_INT>=33 &&
            ContextCompat.checkSelfPermission(this,Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED){
            permissions.launch(Manifest.permission.POST_NOTIFICATIONS)
        }else desk.notificationResult(enable)
    }
    @Suppress("DEPRECATION")
    internal fun review(item:ApprovalDetail,yes:Boolean){
        if(!desk.online||!desk.approvalFresh)return
        val keyguard=getSystemService(KeyguardManager::class.java)
        val check=if(keyguard.isDeviceSecure)
            keyguard.createConfirmDeviceCredentialIntent(if(yes)"确认同意本次操作" else "确认拒绝本次操作","解锁后将再次核对审批状态和内容") else null
        if(check==null){desk.show("请先为手机设置安全锁屏，再处理审批。");return}
        toReview=item to yes
        verify.launch(check)
    }
}
