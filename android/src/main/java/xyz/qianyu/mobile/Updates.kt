package xyz.qianyu.mobile

import android.os.CancellationSignal
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.ResponseBody
import org.json.JSONArray
import java.io.File
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.URI
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

const val RELEASE_PAGE="https://github.com/leecaiy04/qianyu/releases"
private const val RELEASE_API="https://api.github.com/repos/leecaiy04/qianyu/releases?per_page=50"
val updateModes=listOf("system","direct","http","socks5")

data class AndroidUpdate(val version: String, val newer: Boolean, val url: String,
                         val size: Long, val digest: String)

fun updateProxy(mode: String, address: String): String {
    if (mode=="system" || mode=="direct") return mode
    require(mode=="http" || mode=="socks5")
    val input=address.trim()
    val uri=URI(if ("://" in input) input else "$mode://$input")
    require(uri.scheme.equals(mode,true) && !uri.host.isNullOrEmpty() && uri.port in 1..65535 &&
        uri.userInfo==null && uri.query==null && uri.fragment==null && uri.path in listOf("","/") && '%' !in input)
    return "$mode://"+uri.host+":"+uri.port
}

// Construct on the network thread so resolving the proxy never blocks the UI.
fun updateClient(proxy: String): OkHttpClient {
    val builder=OkHttpClient.Builder().followRedirects(false)
    when (proxy) {
        "system" -> Unit
        "direct" -> builder.proxy(Proxy.NO_PROXY)
        else -> {
            val uri=URI(updateProxy(proxy.substringBefore("://"),proxy))
            val type=if (uri.scheme=="http") Proxy.Type.HTTP else Proxy.Type.SOCKS
            builder.proxy(Proxy(type,InetSocketAddress(uri.host.removeSurrounding("[","]"),uri.port)))
        }
    }
    return builder.build()
}

private fun <T> OkHttpClient.fetch(url: String, signal: CancellationSignal, read: (ResponseBody)->T): T {
    var target=url.toHttpUrl()
    repeat(6) {
        signal.throwIfCanceled()
        require(target.isHttps && target.port==443 && target.username.isEmpty() && target.password.isEmpty() &&
            (target.host in listOf("api.github.com","github.com") || target.host.endsWith(".githubusercontent.com")))
        val request=Request.Builder().url(target).header("User-Agent","Qianyu")
            .header("Accept",if (url==RELEASE_API) "application/vnd.github+json" else "application/octet-stream").build()
        val call=newCall(request)
        call.timeout().timeout(if (url==RELEASE_API) 15L else 120L,TimeUnit.SECONDS)
        signal.setOnCancelListener { call.cancel() }
        try {
            call.execute().use { response ->
                if (response.isRedirect) {
                    target=requireNotNull(target.resolve(requireNotNull(response.header("Location"))))
                } else {
                    if (response.code==429 || (response.code==403 && response.header("X-RateLimit-Remaining")=="0"))
                        throw UpdateRateLimit()
                    check(response.code==200)
                    return read(checkNotNull(response.body))
                }
            }
        } finally {
            signal.setOnCancelListener(null)
        }
    }
    error("重定向次数过多")
}

fun OkHttpClient.checkUpdate(signal: CancellationSignal): AndroidUpdate? = fetch(RELEASE_API,signal) { body ->
    val source=body.source()
    check(!source.request(4000001L))
    androidUpdate(JSONArray(source.readUtf8()),BuildConfig.VERSION_NAME)
}

class UpdateRateLimit: Exception("GitHub 请求次数已达上限，请稍后重试或更换连接方式")
class VerificationError: Exception("安装包不完整或 SHA-256 校验失败")

fun OkHttpClient.downloadUpdate(update: AndroidUpdate, folder: File, signal: CancellationSignal,
                                progress: (Int)->Unit): File {
    if (update.size !in 1L..256L*1024*1024 || !update.digest.matches(Regex("sha256:[0-9a-f]{64}")))
        throw VerificationError()
    val temp=File.createTempFile("update-",".part",folder)
    try {
        fetch(update.url,signal) { body ->
            val input=body.byteStream()
            val hash=MessageDigest.getInstance("SHA-256")
            val buffer=ByteArray(64*1024)
            var size=0L
            var last=-1
            temp.outputStream().use { output ->
                while (true) {
                    signal.throwIfCanceled()
                    val n=input.read(buffer)
                    if (n<0) break
                    size+=n
                    if (size>update.size) throw VerificationError()
                    hash.update(buffer,0,n)
                    output.write(buffer,0,n)
                    val percent=(size*100/update.size).toInt()
                    if (percent!=last) { progress(percent); last=percent }
                }
            }
            val digest=hash.digest().joinToString("") { "%02x".format(it) }
            if (size!=update.size || update.digest!="sha256:$digest") throw VerificationError()
        }
        signal.throwIfCanceled()
        return temp
    } catch (error: Throwable) {
        temp.delete()
        throw error
    }
}

private val versionPattern=Regex("""([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})(?:-alpha([0-9]{1,6}))?""")
private fun order(version: String): String {
    val parts=requireNotNull(versionPattern.matchEntire(version)).groupValues
    return parts.drop(1).joinToString(".") { it.ifEmpty { "1000000" }.padStart(7,'0') }
}

fun androidUpdate(releases: JSONArray, current: String): AndroidUpdate? {
    var best: AndroidUpdate?=null
    for (i in 0 until releases.length()) {
        val release=releases.getJSONObject(i)
        if (release.optBoolean("draft")) continue
        val tag=release.optString("tag_name")
        if (!tag.matches(Regex("""(?:android-)?v[0-9.]+(?:-alpha[0-9]+)?"""))) continue
        val assets=release.optJSONArray("assets") ?: continue
        for (j in 0 until assets.length()) {
            val asset=assets.getJSONObject(j)
            val name=asset.optString("name")
            if (asset.optString("state")!="uploaded" || !name.startsWith("Qianyu-") || !name.endsWith(".apk")) continue
            val version=name.removePrefix("Qianyu-").removeSuffix(".apk")
            if (!versionPattern.matches(version)) continue
            if (best==null || order(version)>order(best.version)) {
                best=AndroidUpdate(version,order(version)>order(current),
                    "$RELEASE_PAGE/download/$tag/$name",asset.optLong("size",-1),asset.optString("digest"))
            }
        }
    }
    return best
}
