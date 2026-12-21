package dev.xiaotuan.app

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.input.*
import androidx.compose.ui.unit.*
import dev.xiaotuan.core.Gateway
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.net.ssl.*

internal class AccountProblem(val help:String):Exception()

internal object AccountLogin {
    fun exchange(login:String,password:String,request:String):String {
        val leaf=cert(BuildConfig.OWNER_TLS)
        val anchors=KeyStore.getInstance(KeyStore.getDefaultType()).apply{
            load(null,null);setCertificateEntry("owner",leaf)
        }
        val trust=TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply{
            init(anchors)
        }.trustManagers.filterIsInstance<X509TrustManager>().single()
        val ctx=SSLContext.getInstance("TLS").apply{init(null,arrayOf<TrustManager>(trust),null)}
        val client=Gateway.safeClient().sslSocketFactory(ctx.socketFactory,trust)
            .readTimeout(150,TimeUnit.SECONDS).callTimeout(155,TimeUnit.SECONDS).build()
        val bytes=JSONObject().put("login",login).put("password",password)
            .put("device",JSONObject(request)).toString().toByteArray()
        try{
            val call=Request.Builder().url("https://"+BuildConfig.OWNER_HOST+"/v1/owner/login")
                .post(bytes.toRequestBody("application/json".toMediaType())).build()
            client.newCall(call).execute().use{r->
                if(r.code!=200)throw AccountProblem(when(r.code){
                    401->"账号或密码不正确。首次使用请先在电脑上绑定账号。"
                    403->"本机登记已失效，请在电脑端核对设备权限。"
                    409->"请在电脑端检查已登记的设备，再试一次。"
                    423->"云电脑正在忙，请稍后再登录。"
                    429->"登录过于频繁，请等一分钟再试。"
                    else->"暂时无法完成登录，请稍后重试。"
                })
                val body=checkNotNull(r.body)
                val source=body.source()
                require(!source.request(32769L))
                val raw=source.readUtf8()
                require(JSONObject(raw).getString("issuer")=="account-v1")
                return raw
            }
        }finally{bytes.fill(0);client.connectionPool.evictAll()}
    }
}

@Composable internal fun AccountFields(d:Desk,manual:()->Unit){
    var login by remember{mutableStateOf("")}
    var password by remember{mutableStateOf("")}
    var visible by remember{mutableStateOf(false)}
    val focus=LocalFocusManager.current
    val ready=login.isNotBlank()&&password.isNotEmpty()&&!d.signingIn
    fun submit(){
        if(ready){
            focus.clearFocus()
            d.signIn(login,password)
            password="";visible=false
        }
    }
    OutlinedTextField(login,{if(it.length<=254)login=it},Modifier.fillMaxWidth(),
        enabled=!d.signingIn,singleLine=true,shape=Round,label={Text("手机号或邮箱")},
        keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Email,imeAction=ImeAction.Next,autoCorrectEnabled=false))
    Spacer(Modifier.height(12.dp))
    OutlinedTextField(password,{if(it.length<=256)password=it},Modifier.fillMaxWidth(),
        enabled=!d.signingIn,singleLine=true,shape=Round,label={Text("密码")},
        visualTransformation=if(visible)VisualTransformation.None else PasswordVisualTransformation(),
        trailingIcon={IconButton({visible=!visible}){Icon(if(visible)Icons.Outlined.VisibilityOff else Icons.Outlined.Visibility,
            if(visible)"隐藏密码" else "显示密码",tint=Sub)}},
        keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Password,imeAction=ImeAction.Done,autoCorrectEnabled=false),
        keyboardActions=KeyboardActions(onDone={submit()}))
    Spacer(Modifier.height(22.dp))
    Primary(if(d.signingIn)"正在登录…" else "登录",Modifier.fillMaxWidth(),ready){submit()}
    Spacer(Modifier.height(12.dp))
    Text(if(d.signingIn)"首次登录正在为这台手机建立安全连接" else "首次使用，请在已授权的电脑上绑定账号。",fontSize=13.sp,color=Sub)
    TextButton(manual,enabled=!d.signingIn){Text("使用授权文件登录",color=Green,fontSize=13.sp)}
}
