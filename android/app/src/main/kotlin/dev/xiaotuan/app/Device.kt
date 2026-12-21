package dev.xiaotuan.app

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.wireguard.android.backend.GoBackend
import com.wireguard.android.backend.Tunnel
import com.wireguard.config.Config
import com.wireguard.crypto.Key
import dev.xiaotuan.core.*
import okhttp3.OkHttpClient
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.net.*
import java.security.*
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import javax.net.SocketFactory
import javax.net.ssl.*

private fun b64(data:ByteArray)=Base64.getEncoder().encodeToString(data)
private fun decode(s:String)=Base64.getDecoder().decode(s)
private fun digest(b:ByteArray)=MessageDigest.getInstance("SHA-256").digest(b).joinToString("") { "%02x".format(it) }
internal fun cert(encoded:String)=(CertificateFactory.getInstance("X.509")
    .generateCertificate(ByteArrayInputStream(decode(encoded))) as X509Certificate).apply { checkValidity() }
internal data class Identity(val profile:JSONObject,val leaf:X509Certificate,val secret:PrivateKey,val vpnSecret:Key) {
    val direct=BuildConfig.DEBUG && BuildConfig.APPLICATION_ID.endsWith(".lab") && profile.optBoolean("developmentOnly")
    val account=profile.getString("account").wireId()
    val device=profile.getString("device").wireId()
    val generation=profile.getLong("generation").also { require(it>0) }
    val scope=digest("$account/$device/$generation".toByteArray())
    val expires=leaf.notAfter.time
    val remoteIp=if(direct)"10.0.2.2" else BuildConfig.XT_VPN_PREFIX+".1"
    fun gateway():Gateway {
        val issuer=secure(cert(profile.getString("loginCa")),true,27146)
        val api=secure(cert(profile.getString("gatewayCa")),false,27143)
        return Gateway(issuer,api,account,device,generation)
    }
    private fun secure(ca:X509Certificate,login:Boolean,port:Int):OkHttpClient{
        val anchors=KeyStore.getInstance(KeyStore.getDefaultType()).apply{
            load(null,null);setCertificateEntry("root",ca)
        }
        val trust=TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply{
            init(anchors)
        }.trustManagers.filterIsInstance<X509TrustManager>().single()
        val key=if(login)arrayOf<KeyManager>(ClientIdentity(secret,leaf))else emptyArray<KeyManager>()
        val tls=SSLContext.getInstance("TLS").apply { init(key,arrayOf<TrustManager>(trust),SecureRandom()) }
        // As with desktop forwarding, TLS verifies the origin service's loopback SAN.
        // Only the underlying TCP socket is routed through the per-app tunnel.
        return Gateway.safeClient().socketFactory(PrivateSockets(remoteIp,port))
            .sslSocketFactory(tls.socketFactory,trust).build()
    }
}
private class PrivateSockets(private val address:String,private val port:Int):SocketFactory() {
    override fun createSocket()=object:Socket(){
        override fun connect(endpoint:SocketAddress?,timeout:Int) {
            if(endpoint !is InetSocketAddress || endpoint.address?.hostAddress!="127.0.0.1" ||
                endpoint.port!=this@PrivateSockets.port)throw SocketException("Unexpected private destination")
            super.connect(InetSocketAddress(this@PrivateSockets.address,this@PrivateSockets.port),timeout)
        }
    }
    override fun createSocket(s:String,p:Int):Socket=throw SocketException()
    override fun createSocket(s:String,p:Int,l:InetAddress,q:Int):Socket=throw SocketException()
    override fun createSocket(s:InetAddress,p:Int):Socket=throw SocketException()
    override fun createSocket(s:InetAddress,p:Int,l:InetAddress,q:Int):Socket=throw SocketException()
}
private class ClientIdentity(private val secret:PrivateKey,private val leaf:X509Certificate):X509ExtendedKeyManager(){
    override fun chooseClientAlias(types:Array<out String>?,issuers:Array<out Principal>?,socket:Socket?)="xt"
    override fun chooseEngineClientAlias(types:Array<out String>?,issuers:Array<out Principal>?,engine:SSLEngine?)="xt"
    override fun getClientAliases(type:String?,issuers:Array<out Principal>?)=arrayOf("xt")
    override fun getPrivateKey(alias:String?)=if(alias=="xt")secret else null
    override fun getCertificateChain(alias:String?)=if(alias=="xt")arrayOf(leaf) else null
    override fun getServerAliases(type:String?,issuers:Array<out Principal>?):Array<String>?=null
    override fun chooseServerAlias(type:String?,issuers:Array<out Principal>?,socket:Socket?):String?=null
}

// Handle commit() failure before exposing, signing with or removing a device identity.
@Suppress("UseKtx")
internal class Registration(private val context:Context){
    private val prefs=context.getSharedPreferences("local-device",Context.MODE_PRIVATE)
    private val alias="xt.client.signing.v1"
    private fun read(k:String)=prefs.getString(k,null)?.let { SafeBytes.open(k,decode(it)) }
    private fun put(k:String,s:String){
        check(prefs.edit().putString(k,b64(SafeBytes.seal(k,s))).commit())
    }
    private fun signing():PrivateKey=SafeBytes.keys().getKey(alias,null) as PrivateKey
    @Synchronized private fun key():PublicKey {
        SafeBytes.keys().getCertificate(alias)?.publicKey?.let { return it }
        val pair=KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC,"AndroidKeyStore")
        pair.initialize(KeyGenParameterSpec.Builder(alias,KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            // TLS signs an already-computed transcript digest through the platform provider.
            .setDigests(KeyProperties.DIGEST_SHA256,KeyProperties.DIGEST_NONE).build())
        return pair.generateKeyPair().public
    }
    @Synchronized private fun vpn():com.wireguard.crypto.KeyPair {
        val prev=read("vpn")
        if(prev!=null)return com.wireguard.crypto.KeyPair(Key.fromBase64(prev))
        return com.wireguard.crypto.KeyPair().also{put("vpn",it.privateKey.toBase64())}
    }
    @Synchronized fun request():String{
        read("request")?.let{return it}
        val info=obj("type" to "xt-device-v1","publicKey" to b64(key().encoded),
            "vpnPublic" to vpn().publicKey.toBase64(),"nonce" to guid()).toString().toByteArray()
        val signature=Signature.getInstance("SHA256withECDSA").run { initSign(signing());update(info);sign() }
        return obj("request" to b64(info),"proof" to b64(signature)).toString().also{put("request",it)}
    }
    fun code()=digest(decode(JSONObject(request()).getString("request"))).take(12).uppercase().chunked(4).joinToString(" ")
    fun current():Identity?=read("profile")?.let{validate(it,false)}
    @Synchronized fun install(raw:String):Identity {
        require(!prefs.contains("profile")){"请先移除旧的设备登记。"}
        val id=validate(raw,true)
        put("profile",raw)
        return id
    }
    private fun validate(raw:String,fresh:Boolean):Identity {
        require(raw.length<=64*1024)
        val signed=JSONObject(raw)
        val data=decode(signed.getString("enrollment"))
        val fromOwner=signed.optString("issuer")=="account-v1"
        val spki=if(fromOwner) BuildConfig.OWNER_SIGNER else context.getString(R.string.xt_enroller).trim()
        require(spki.isNotEmpty()){"本次构建尚未配置设备登记公钥。"}
        val signer=KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(decode(spki)))
        val valid=Signature.getInstance("SHA256withECDSA").run {
            initVerify(signer);update(data);verify(decode(signed.getString("signature")))
        }
        require(valid){"无法确认授权文件来源。"}
        val o=JSONObject(data.toString(Charsets.UTF_8))
        val req=decode(JSONObject(request()).getString("request"))
        require(o.str("type")=="xt-profile-v1" && o.str("requestHash")==digest(req)){"这份授权不属于本机。"}
        if(fromOwner){
            require(BuildConfig.OWNER_HOST.isNotBlank())
            require(o.str("device")=="android-"+digest(req).take(12))
            require(o.str("endpoint")==BuildConfig.OWNER_HOST+":51820")
            require(o.str("peer")==vpn().publicKey.toBase64())
        }
        if(fresh)require(o.getLong("expires")>System.currentTimeMillis()/1000L){"授权文件已过期。"}
        val leaf=cert(o.getString("certificate"))
        require(leaf.publicKey.encoded.contentEquals(key().encoded)&&leaf.basicConstraints<0&&
            "1.3.6.1.5.5.7.3.2" in leaf.extendedKeyUsage){"证书与本机不匹配。"}
        require(cert(o.getString("loginCa")).basicConstraints>=0&&cert(o.getString("gatewayCa")).basicConstraints>=0)
        require(o.optBoolean("developmentOnly")== (BuildConfig.DEBUG && BuildConfig.APPLICATION_ID.endsWith(".lab"))) { "此授权不适用于当前版本。" }
        if(o.optBoolean("developmentOnly"))require(o.str("account")=="xt-lab")
        else {
            require(BuildConfig.XT_VPN_PREFIX.isNotBlank()){"本次构建尚未配置专用网段。"}
            require(o.getInt("address") in 2..254)
            val endpoint=o.getString("endpoint")
            require(endpoint.matches(Regex("[0-9.]+:51820"))&&endpoint.substringBefore(':').split('.').let{
                it.size==4&&it.all { part->part.toIntOrNull() in 0..255 }
            })
            Key.fromBase64(o.getString("serverVpnPublic"))
        }
        return Identity(o,leaf,signing(),vpn().privateKey)
    }
    @Synchronized fun clear(){
        check(prefs.edit().clear().commit())
        SafeBytes.keys().deleteEntry(alias)
        SafeBytes.forget()
    }
}

internal class Link(private val context:Context):Tunnel{
    private val backend by lazy { GoBackend(context.applicationContext) }
    @Volatile private var up=false
    override fun getName()="Xiaotuan"
    override fun onStateChange(state:Tunnel.State){ up=state==Tunnel.State.UP }
    @Synchronized fun available(id:Identity) = id.direct ||
        up && android.net.VpnService.prepare(context)==null && backend.getState(this)==Tunnel.State.UP
    @Synchronized fun connect(id:Identity) {
        if(available(id))return
        require(android.net.VpnService.prepare(context)==null){"请先允许小团建立专用连接。"}
        val p=id.profile
        val raw=listOf("[Interface]","PrivateKey = "+id.vpnSecret.toBase64(),
            "Address = "+BuildConfig.XT_VPN_PREFIX+"."+p.getInt("address")+"/32","MTU = 1280",
            "IncludedApplications = "+context.packageName,"[Peer]",
            "PublicKey = "+p.getString("serverVpnPublic"),"Endpoint = "+p.getString("endpoint"),
            "AllowedIPs = "+id.remoteIp+"/32","PersistentKeepalive = 25").joinToString("\n")
        val cfg=Config.parse(raw.byteInputStream())
        check(backend.setState(this,Tunnel.State.UP,cfg)==Tunnel.State.UP)
        up=true
    }
    @Synchronized fun stop(){
        if(up)runCatching{backend.setState(this,Tunnel.State.DOWN,null)}
        up=false
    }
}
