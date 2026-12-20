package dev.xiaotuan.app

import android.app.*
import android.content.*
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.edit
import android.app.job.*
import dev.xiaotuan.core.*
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.util.concurrent.TimeUnit

class Xiaotuan:Application(){
    internal val registration by lazy{ Registration(this) }
    private val cache by lazy{ CacheDb.open(this) }
    private val link by lazy{ Link(this) }
    private val lock=Mutex()
    @Volatile internal var foreground=false
    @Volatile internal var session:Session?=null
    private val noticePrefs by lazy {getSharedPreferences("notifications",MODE_PRIVATE)}
    internal var reminders:Boolean
        get()=noticePrefs.getBoolean("enabled",false)
        set(value){
            noticePrefs.edit {
                putBoolean("enabled",value)
                if(!value){remove("next");remove("scope");remove("approvals")}
            }
            if(!value)getSystemService(NotificationManager::class.java).cancel(17)
        }
    internal fun canNotify():Boolean{
        val manager=getSystemService(NotificationManager::class.java)
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel("xt-private")?.importance!=NotificationManager.IMPORTANCE_NONE &&
            (Build.VERSION.SDK_INT<33 || checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)==PackageManager.PERMISSION_GRANTED)
    }
    internal suspend fun load():Session?=withContext(Dispatchers.IO){
        lock.withLock{
            session?:registration.current()?.let{ identity->
                val vault=LocalVault(cache,identity.scope)
                Session(identity,identity.gateway(),link,vault).also{session=it}
            }
        }
    }
    internal suspend fun erase(expected:Session?=null)=withContext(Dispatchers.IO + NonCancellable) {
        lock.withLock{
            if(expected!=null&&expected!==session)return@withLock
            RefreshJobs.cancel(this@Xiaotuan)
            val previous=session
            session=null
            previous?.shutdown()
            link.stop()
            cache.data().clear()
            getSystemService(NotificationManager::class.java).cancelAll()
            noticePrefs.edit(commit=true){clear()}
            registration.clear()
        }
    }
    internal fun compensate(fast:Boolean=false){
        if(session==null)return
        RefreshJobs.schedule(this,reminders,fast)
    }
    internal fun announce(owner:Session,workspace:Workspace,old:Workspace?,approvals:Int=0){
        if(owner!==session||!reminders||foreground||old==null||!canNotify())return
        if(Build.VERSION.SDK_INT>=33 && checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED)return
        val nm=getSystemService(NotificationManager::class.java)
        val channel="xt-private"
        nm.createNotificationChannel(NotificationChannel(channel,"任务与审批",NotificationManager.IMPORTANCE_DEFAULT).apply{
            lockscreenVisibility=Notification.VISIBILITY_PRIVATE
        })
        val changed=workspace.visible().firstOrNull {it.unread && it.lastSeq>(old.find(it.id)?.lastSeq?:0)}
        val oldCount=noticePrefs.getInt("approvals",0)
        noticePrefs.edit{putInt("approvals",approvals)}
        if(changed==null&&approvals<=oldCount)return
        val intent=Intent(this,MainActivity::class.java).setAction("dev.xiaotuan.NEW_RESULTS")
        val target=if(changed!=null)changed.id else "approvals"
        noticePrefs.edit{putString("next",target);putString("scope",owner.identity.scope)}
        val jump=PendingIntent.getActivity(this,17,intent,PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val note=Notification.Builder(this,channel).setSmallIcon(R.drawable.ic_notice)
            .setContentTitle("小团有新进展").setContentText("打开小团查看").setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE).setContentIntent(jump).build()
        nm.notify(17,note)
    }
    internal fun useJump():String? {
        val id=noticePrefs.getString("next",null)
        val scope=noticePrefs.getString("scope",null)
        noticePrefs.edit{remove("next");remove("scope")}
        return id?.takeIf { scope!=null && session?.identity?.scope==scope }
    }
}
internal class Session(val identity:Identity,val net:Gateway,private val link:Link,val vault:Vault) {
    val ledger=Ledger(vault)
    private val refresh=Mutex()
    @Volatile private var closed=false
    fun available()=!closed&&link.available(identity)
    suspend fun connect()=withContext(Dispatchers.IO){
        check(!closed)
        link.connect(identity)
        check(!closed)
    }
    suspend fun reconcile(selected:String?,reset:Boolean=false,connect:Boolean=true)=withContext(Dispatchers.IO) {
        refresh.withLock {
            check(!closed)
            if(connect)this@Session.connect()
            else if(!link.available(identity))throw java.io.IOException("Private link unavailable")
            ledger.box.flush(net)
            ledger.submitReads(net)
            ledger.reconcile(net,selected,reset)
        }
    }
    suspend fun shutdown() {
        closed=true
        net.close()
        refresh.withLock{}
    }
}
/**
 * A private link can be usable even when Android can't validate the public internet.
 * Let JobScheduler start the network operation when our UID has an execution window.
 * Never hold a foreground service, request VPN permission or restart the VPN here.
 */
internal object RefreshJobs{
    private const val SOON=2701
    private const val PERIODIC=2702
    fun cancel(context:Context){
        val jobs=context.getSystemService(JobScheduler::class.java)
        jobs.cancel(SOON);jobs.cancel(PERIODIC)
    }
    fun schedule(context:Context,notify:Boolean,outbox:Boolean){
        val jobs=context.getSystemService(JobScheduler::class.java)
        if(!notify)jobs.cancel(PERIODIC)
        if(!notify&&!outbox)return
        val network=android.net.NetworkRequest.Builder()
            .removeCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
            .addCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_RESTRICTED)
            .build()
        fun job(id:Int)=JobInfo.Builder(id,ComponentName(context,ReconcileJob::class.java))
            .setRequiredNetwork(network)
        // Avoid rescheduling a queued job on each new message or activity transition.
        if(jobs.getPendingJob(SOON)==null){
            jobs.schedule(job(SOON).setMinimumLatency(if(outbox)2000L else 20_000L)
                .setOverrideDeadline(if(outbox)14_000L else 35_000L)
                .setBackoffCriteria(30_000L,JobInfo.BACKOFF_POLICY_EXPONENTIAL).build())
        }
        if(notify&&jobs.getPendingJob(PERIODIC)==null)
            jobs.schedule(job(PERIODIC).setPeriodic(TimeUnit.MINUTES.toMillis(15)).build())
    }
}

class ReconcileJob:JobService(){
    private val scope=CoroutineScope(SupervisorJob()+Dispatchers.Main.immediate)
    private val running=mutableMapOf<Int,Job>()
    override fun onStartJob(params:JobParameters):Boolean{
        val app=application as Xiaotuan
        if(app.foreground||params.network==null)return false
        val task=scope.launch(start=CoroutineStart.LAZY){
            val again=withContext(Dispatchers.IO){sync(app)}
            if(isActive){
                running.remove(params.jobId)
                jobFinished(params,again)
            }
        }
        running.put(params.jobId,task)?.cancel()
        task.start()
        return true
    }
    override fun onStopJob(params:JobParameters):Boolean{
        running.remove(params.jobId)?.cancel()
        return false
    }
    override fun onDestroy(){scope.cancel();super.onDestroy()}
    private suspend fun sync(app:Xiaotuan):Boolean{
        var owner:Session?=null
        try{
            val session=app.load()?:return false
            owner=session
            if(app.foreground||!session.available())return false
            val old=session.ledger.cached()
            val info=session.reconcile(null,connect=false)
            val pending=if(app.reminders)runCatching{
                session.net.call("/security/status").optInt("pending_count",0)
            }.getOrDefault(0)else 0
            currentCoroutineContext().ensureActive()
            app.announce(session,info.workspace,old,pending)
            if(BuildConfig.DEBUG)android.util.Log.i("XTWorker",
                "sync foreground="+app.foreground+" hasSnapshot="+(old!=null)+" notifications="+app.canNotify())
        }catch(e:CancellationException){throw e}
        catch(e:Exception){
            if(BuildConfig.DEBUG)android.util.Log.w("XTWorker",generateSequence<Throwable>(e){it.cause}.take(4)
                .joinToString(" / "){it.javaClass.simpleName+" "+it.stackTrace.firstOrNull()?.let{f->f.className+":"+f.lineNumber}})
            if(e is ApiProblem&&e.revoked&&owner!=null)app.erase(owner)
        }
        // Durable requests stay in Room until the next foreground or periodic sync.
        return false
    }
}
