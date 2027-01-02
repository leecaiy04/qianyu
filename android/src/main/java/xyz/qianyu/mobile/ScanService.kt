package xyz.qianyu.mobile

import android.app.*
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import android.os.SystemClock

class ScanTask(val cloud: Cloud?=null, val tree: Uri?=null, val create: Boolean=false, val force: Boolean=false) {
    val account=cloud?.account ?: "local"
    val signal=CancellationSignal()
    var text="正在启动扫描"
    var finished=false
    var error: String?=null

    fun run(context: Context, report: (String)->Unit) {
        check(scanLock.tryLock()) { "已有扫描任务" }
        try {
            perform(context,report)
            context.getSharedPreferences("qianyu",0).edit().putLong("success.$account",System.currentTimeMillis()).apply()
        } finally { scanLock.unlock() }
    }

    private fun perform(context: Context, report: (String)->Unit) {
        val prefs=context.getSharedPreferences("qianyu",Context.MODE_PRIVATE)
        Library(context,account).use { library ->
            if (cloud!=null) {
                rememberJournal(prefs,cloud).putString("active",account).putBoolean("pending.$account",true)
                    .putBoolean("force.$account",force)
                    .putString("site",cloud.site).putString("user",cloud.user).putString("root",cloud.root)
                    .putString("journal",cloud.journal).commit()
                cloud.sync(library,create,signal,force,report)
                prefs.edit().putString("cloud",account).remove("pending.$account").remove("force.$account").apply()
            } else {
                val documents=Documents(context)
                val trees=prefs.getStringSet("trees",emptySet()).orEmpty()
                if (tree!=null) {
                    context.contentResolver.takePersistableUriPermission(tree,Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    prefs.edit().putStringSet("trees",trees+tree.toString()).putString("active","local").commit()
                    documents.scan(tree,library,signal,report)
                } else trees.forEach { documents.scan(Uri.parse(it),library,signal,report) }
            }
        }
    }
}

class ScanService: Service() {
    companion object {
        private const val CHANNEL="scan"
        private const val ID=15
        @Volatile var current: ScanTask?=null
            private set
        var observer: ((ScanTask)->Unit)?=null

        fun start(context: Context, task: ScanTask) {
            check(current==null) { "已有扫描任务" }
            current=task
            try { checkNotNull(context.startForegroundService(Intent(context,ScanService::class.java))) }
            catch (failure: Exception) { current=null; throw failure }
            observer?.invoke(task)
        }

        fun consume(task: ScanTask) {
            if (current===task && task.finished) current=null
        }

        fun cancel() {
            val task=current ?: return
            if (!task.finished) Thread { task.signal.cancel() }.start()
        }
    }

    private val main=Handler(Looper.getMainLooper())
    private var running: ScanTask?=null
    private val manager by lazy { checkNotNull(getSystemService(NotificationManager::class.java)) }
    override fun onBind(intent: Intent?)=null

    private fun notification(text: String): Notification {
        val open=Intent(this,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val stop=Intent(this,ScanService::class.java).setAction("cancel")
        return Notification.Builder(this,CHANNEL).setSmallIcon(R.drawable.logo).setContentTitle("签屿 · 更新资料库")
            .setContentText(text).setOnlyAlertOnce(true).setOngoing(true).setProgress(0,0,true)
            .setContentIntent(PendingIntent.getActivity(this,0,open,PendingIntent.FLAG_IMMUTABLE))
            .addAction(android.R.drawable.ic_menu_close_clear_cancel,"取消",PendingIntent.getService(this,0,stop,PendingIntent.FLAG_IMMUTABLE))
            .build()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action=="cancel") {
            if (running!=null) cancel() else stopSelf()
            return START_NOT_STICKY
        }
        val task=current
        if (task==null || task.finished) { stopSelf(); return START_NOT_STICKY }
        if (running!=null) return START_NOT_STICKY
        running=task
        try {
            manager.createNotificationChannel(NotificationChannel(CHANNEL,"扫描进度",NotificationManager.IMPORTANCE_LOW))
            startForeground(ID,notification(task.text))
        } catch (failure: Exception) {
            finish(task,"系统未允许后台扫描，请返回应用后重试")
            return START_NOT_STICKY
        }
        Thread {
            var last=0L
            val failure=runCatching {
                task.run(applicationContext) { text ->
                    val now=SystemClock.elapsedRealtime()
                    if (now-last>=700) {
                        last=now
                        main.post {
                            if (running===task && !task.signal.isCanceled) {
                                task.text=text
                                observer?.invoke(task)
                                manager.notify(ID,notification(text))
                            }
                        }
                    }
                }
            }.exceptionOrNull()
            main.post { finish(task,if (task.signal.isCanceled) "已取消" else failure?.let { it.message ?: "扫描失败" }) }
        }.start()
        return START_NOT_STICKY
    }

    private fun finish(task: ScanTask, reason: String?) {
        if (running!==task) return
        running=null
        task.finished=true
        task.error=reason
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        observer?.invoke(task)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        cancel()
        running?.let { finish(it,"后台扫描达到系统时限，请重新刷新") }
        stopSelf()
    }

    override fun onDestroy() {
        running?.let { task ->
            Thread { task.signal.cancel() }.start()
            finish(task,"扫描已中断")
        }
        super.onDestroy()
    }
}
