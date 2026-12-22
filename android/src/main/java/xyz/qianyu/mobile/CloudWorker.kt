package xyz.qianyu.mobile

import android.content.Context
import android.os.CancellationSignal
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.work.*
import java.security.KeyStore
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.spec.GCMParameterSpec
import org.json.JSONArray

object SyncCredentials {
    private const val alias="qianyu.auto"
    private fun store()=KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    fun disable(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(alias)
        context.getSharedPreferences("qianyu",0).edit().remove(alias).remove("autoAccount").remove("autoStatus").apply()
        store().deleteEntry(alias)
    }

    fun enable(context: Context, client: Cloud, password: String) {
        disable(context)
        val generator=KeyGenerator.getInstance("AES","AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        val cipher=Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE,generator.generateKey())
        val data=JSONArray(listOf(client.site,client.user,client.root,client.journal,password))
        val encrypted=Base64.encodeToString(cipher.iv+cipher.doFinal(data.toString().toByteArray()),Base64.NO_WRAP)
        context.getSharedPreferences("qianyu",0).edit().putString(alias,encrypted).putString("autoAccount",client.account).apply()
        val job=PeriodicWorkRequestBuilder<CloudWorker>(6,TimeUnit.HOURS)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.UNMETERED)
                .setRequiresBatteryNotLow(true).build()).build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(alias,ExistingPeriodicWorkPolicy.CANCEL_AND_REENQUEUE,job)
    }

    fun load(context: Context): Cloud? {
        val prefs=context.getSharedPreferences("qianyu",0)
        val blob=Base64.decode(prefs.getString(alias,null) ?: return null,Base64.NO_WRAP)
        val cipher=Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE,store().getKey(alias,null),GCMParameterSpec(128,blob.copyOf(12)))
        val data=JSONArray(cipher.doFinal(blob,12,blob.size-12).toString(Charsets.UTF_8))
        return Cloud(data.getString(0),data.getString(1),data.getString(2),data.getString(3),data.getString(4))
    }
}

class CloudWorker(context: Context,params: WorkerParameters): Worker(context,params) {
    private val signal=CancellationSignal()
    override fun onStopped() { signal.cancel() }
    override fun doWork(): Result {
        val prefs=applicationContext.getSharedPreferences("qianyu",0)
        if (!scanLock.tryLock()) return Result.retry()
        try {
            val client=SyncCredentials.load(applicationContext) ?: return Result.success()
            signal.throwIfCanceled()
            Library(applicationContext,client.account).use { db ->
                client.sync(db,false,signal) {}
            }
            prefs.edit().putString("autoStatus","同步完成").putLong("success."+client.account,System.currentTimeMillis()).apply()
            return Result.success()
        } catch (failure: Exception) {
            val retry=failure is java.io.IOException && runAttemptCount<2
            prefs.edit().putString("autoStatus",if (retry) "网络异常，稍后重试" else "同步失败，请手动刷新核对").apply()
            return if (retry) Result.retry() else Result.success()
        } finally { scanLock.unlock() }
    }
}
