package xyz.qianyu.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ForegroundInfo
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

class BackgroundScanWorker(context: Context, params: WorkerParameters) :
    CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        if (ScanService.current != null) return Result.retry()
        val manager = applicationContext.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel("background-scan", "后台扫描", NotificationManager.IMPORTANCE_LOW)
        )
        setForeground(ForegroundInfo(16, Notification.Builder(applicationContext, "background-scan")
            .setSmallIcon(R.drawable.logo)
            .setContentTitle("签屿 · 后台更新资料库")
            .setContentText("正在检查已授权的本机目录")
            .setOngoing(true)
            .build()))
        val failure = runCatching { ScanTask().run(applicationContext) {} }.exceptionOrNull()
        if (isStopped) return Result.retry()
        return if (failure == null) Result.success() else Result.retry()
    }

    companion object {
        private const val NAME = "qianyu-periodic-local-scan"

        fun setEnabled(context: Context, enabled: Boolean) {
            val manager = WorkManager.getInstance(context)
            if (!enabled) {
                manager.cancelUniqueWork(NAME)
                return
            }
            val request = PeriodicWorkRequestBuilder<BackgroundScanWorker>(6, TimeUnit.HOURS)
                .setInitialDelay(6, TimeUnit.HOURS)
                .setConstraints(Constraints.Builder().setRequiresBatteryNotLow(true).build())
                .build()
            manager.enqueueUniquePeriodicWork(NAME, ExistingPeriodicWorkPolicy.UPDATE, request)
        }
    }
}
