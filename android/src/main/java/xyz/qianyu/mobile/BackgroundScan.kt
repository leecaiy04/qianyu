package xyz.qianyu.mobile

import android.content.Context
import androidx.work.*
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock

val scanLock=ReentrantLock()

class BackgroundScanWorker(context: Context, params: WorkerParameters): Worker(context,params) {
    private val task=ScanTask()
    override fun onStopped() { task.signal.cancel() }

    override fun doWork(): Result {
        val prefs=applicationContext.getSharedPreferences("qianyu",0)
        if (!prefs.getBoolean("backgroundScan",false)) return Result.success()
        if (ScanService.current?.finished==false) return Result.retry()
        val error=runCatching { task.run(applicationContext) {} }.exceptionOrNull()
        prefs.edit().putString("lastScan",when {
            error==null -> "完成"
            error is SecurityException -> "目录授权失效"
            isStopped -> "任务已停止"
            else -> "扫描失败，请手动刷新"
        }).apply()
        return if (error!=null && error !is SecurityException && runAttemptCount<2) Result.retry() else Result.success()
    }

    companion object {
        fun setEnabled(context: Context, enabled: Boolean) {
            val manager=WorkManager.getInstance(context)
            val name="qianyu-periodic-local-scan"
            if (!enabled) { manager.cancelUniqueWork(name); return }
            val request=PeriodicWorkRequestBuilder<BackgroundScanWorker>(6,TimeUnit.HOURS)
                .setConstraints(Constraints.Builder().setRequiresBatteryNotLow(true)
                    .setRequiresCharging(true).setRequiresDeviceIdle(true).build()).build()
            manager.enqueueUniquePeriodicWork(name,ExistingPeriodicWorkPolicy.UPDATE,request)
        }
    }
}
