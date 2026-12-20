package dev.xiaotuan.core

import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import okhttp3.*
import okhttp3.mockwebserver.*
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.Closeable
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger

private class Pairing(
    val hostname:String="127.0.0.1",val withClient:Boolean=true,expired:Boolean=false,
    signed:Boolean=true,var owner:String="mobile",var revoked:Boolean=false
):Closeable{
    private val ca=HeldCertificate.Builder().certificateAuthority(0).commonName("Test root").build()
    private val server=HeldCertificate.Builder().signedBy(ca).commonName("Test listener")
        .addSubjectAlternativeName(hostname).build()
    private val android=HeldCertificate.Builder().apply {
        if(signed)signedBy(ca)
        if(expired)validityInterval(1,86400000)
    }.commonName("mobile").build()
    private val serverKeys=HandshakeCertificates.Builder().heldCertificate(server,ca.certificate)
        .addTrustedCertificate(ca.certificate).build()
    private val clientKeys=HandshakeCertificates.Builder().apply{
        if(withClient&&signed)heldCertificate(android,ca.certificate)
        else if(withClient)heldCertificate(android)
    }.addTrustedCertificate(ca.certificate).build()
    private val trust=HandshakeCertificates.Builder().addTrustedCertificate(ca.certificate).build()
    val issuer=MockWebServer().apply{useHttps(serverKeys.sslSocketFactory(),false);requireClientAuth()}
    val edge=MockWebServer().apply{useHttps(serverKeys.sslSocketFactory(),false)}
    var now=1000L
    val issued=AtomicInteger()
    val reads=AtomicInteger()
    @Volatile var failOnce=false
    @Volatile var redirect=false
    @Volatile var receivedProtocol=""
    @Volatile var credentialAtLogin=false
    val gateway:Gateway
    init{
        issuer.dispatcher=object:okhttp3.mockwebserver.Dispatcher(){
            override fun dispatch(request:RecordedRequest):MockResponse {
                credentialAtLogin=request.getHeader("Authorization")!=null
                if(revoked)return MockResponse().setResponseCode(403)
                if(request.method!="POST" || request.path!="/v1/device/token"||request.bodySize!=0L)
                    return MockResponse().setResponseCode(400)
                val ticket="token-"+issued.incrementAndGet()
                return MockResponse().setBody(obj("expires_in" to 600,"access_token" to ticket).toString())
            }
        }
        edge.dispatcher=object:okhttp3.mockwebserver.Dispatcher(){
            override fun dispatch(request:RecordedRequest):MockResponse {
                if(request.getHeader("Authorization")!="Bearer token-"+issued.get())
                    return MockResponse().setResponseCode(401)
                if(redirect)return MockResponse().setResponseCode(307).setHeader("Location",issuer.url("/other").toString())
                if(request.path=="/v1/gateway/me"){
                    return MockResponse().setBody(obj("account" to "a","device" to owner,
                        "binding" to obj("account" to "a","generation" to 3)).toString())
                }
                if(request.path=="/v1/events?after=41"){
                    receivedProtocol=request.getHeader("Sec-WebSocket-Protocol").orEmpty()
                    return MockResponse().setHeader("Sec-WebSocket-Protocol","pa-events-v1")
                        .withWebSocketUpgrade(object:WebSocketListener(){
                            override fun onOpen(webSocket:WebSocket,response:Response) {
                                webSocket.send(obj("cursor" to 42).toString())
                            }
                        })
                }
                if(failOnce){failOnce=false;return MockResponse().setResponseCode(401)}
                reads.incrementAndGet()
                return MockResponse().setBody(obj("ok" to true).toString())
            }
        }
        val loop=java.net.InetAddress.getByName("127.0.0.1")
        issuer.start(loop,0);edge.start(loop,0)
        fun http(pair:HandshakeCertificates)=Gateway.safeClient().sslSocketFactory(pair.sslSocketFactory(),pair.trustManager).build()
        gateway=Gateway(http(clientKeys),http(trust),"a","mobile",3,
            "https://127.0.0.1:"+issuer.port+"/","https://127.0.0.1:"+edge.port+"/"){now}
    }
    override fun close(){
        gateway.close()
        issuer.shutdown()
        edge.shutdown()
    }
}
class TlsTest {
    @Test fun verifyCertificateAndRenewOnlyOnce()=runBlocking {
        Pairing().use{ p->
            suspend fun burst()=(1..10).map{async {p.gateway.call("/workspace/open",obj()).getBoolean("ok")}}.awaitAll()
            assertTrue(burst().all{it})
            assertEquals(1,p.issued.get())
            p.now+=540000
            assertTrue(burst().all{it})
            assertEquals(1,p.issued.get())
            p.now+=60000
            assertTrue(burst().all{it})
            assertEquals(2,p.issued.get())
            p.failOnce=true
            assertTrue(p.gateway.call("/assistant").getBoolean("ok"))
            assertEquals(3,p.issued.get())
            assertEquals(31,p.reads.get())
            assertFalse(p.credentialAtLogin)
        }
    }
    @Test fun verifiedWebSocketWithResumeCursor()=runBlocking{
        Pairing().use{p->
            val first=withTimeout(6800){p.gateway.events(41).first()}
            assertEquals(Event(42),first)
            assertEquals("pa-events-v1",p.receivedProtocol)
        }
    }
    @Test fun wrongHostAbsentUnknownAndExpiredCertificateFailClosed()=runBlocking{
        for(test in 0..3){
            Pairing(hostname=if(test==0)"wrong.invalid" else "127.0.0.1",withClient=test!=1,expired=test==2,signed=test!=3).use{p->
                val failure=runCatching{p.gateway.call("/assistant")}.exceptionOrNull()
                assertTrue("TLS case "+test+" exception="+failure?.javaClass?.simpleName,failure is IOException)
                assertEquals(0,p.reads.get())
            }
        }
    }
    @Test fun wrongUserCannotReadAndRevokeBlocksRenewal()=runBlocking{
        Pairing(owner="other").use{p->
            val rejected=runCatching{p.gateway.call("/assistant")}.exceptionOrNull()
            assertTrue(rejected is ApiProblem && rejected.revoked)
            assertEquals(0,p.reads.get())
        }
        Pairing().use{p->
            p.gateway.call("/assistant")
            p.revoked=true
            p.now+=601000
            val failure=runCatching{p.gateway.call("/assistant")}.exceptionOrNull()
            assertTrue(failure is ApiProblem&&failure.revoked)
            assertEquals(1,p.reads.get())
        }
    }
    @Test fun noRedirectOrPathEscape()=runBlocking{
        Pairing().use{p->
            p.redirect=true
            val error=runCatching{p.gateway.call("/assistant")}.exceptionOrNull()
            assertTrue(error is ApiProblem && error.status==307)
            assertEquals(1,p.issuer.requestCount)
            for(bad in listOf("//host/","/a/../b","/a#b","https://other.invalid"))
                assertTrue(runCatching{p.gateway.call(bad)}.exceptionOrNull() is IllegalArgumentException)
        }
    }
}
