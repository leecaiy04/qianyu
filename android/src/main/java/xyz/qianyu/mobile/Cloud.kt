package xyz.qianyu.mobile

import android.net.Uri
import android.content.SharedPreferences
import android.os.CancellationSignal
import android.util.Xml
import okhttp3.Credentials
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody
import org.xmlpull.v1.XmlPullParser
import java.io.OutputStream
import java.util.ArrayDeque

fun defaultJournal(root: String)="$root/.qianyu/sync"

private fun libraryKey(site: String,user: String,root: String)=
    "journal."+listOf(site.trimEnd('/').toHttpUrl().toString(),user,root).joinToString("\u0000").toByteArray().digest()

fun savedJournal(prefs: SharedPreferences,site: String,user: String,root: String): String? {
    val key=runCatching { libraryKey(site,user,root) }.getOrNull() ?: return null
    prefs.getString(key,null)?.let { return it }
    val previous=prefs.getString("site",null) ?: return null
    if (prefs.getString("root",null)!=root || prefs.getString("user",null)!=user) return null
    return if (libraryKey(previous,user,root)==key) prefs.getString("journal",null) else null
}

fun rememberJournal(prefs: SharedPreferences,client: Cloud): SharedPreferences.Editor {
    val editor=prefs.edit()
    val previous=prefs.getString("site",null)
    val user=prefs.getString("user",null)
    val root=prefs.getString("root",null)
    if (previous!=null && user!=null && root!=null)
        editor.putString(libraryKey(previous,user,root),prefs.getString("journal",null))
    return editor.putString(libraryKey(client.site,client.user,client.root),client.journal)
}

class Cloud(val site: String, val user: String, val root: String, val journal: String, password: String,
            builder: OkHttpClient.Builder=OkHttpClient.Builder()) {
    private val base = site.trimEnd('/').toHttpUrl()
    val account = listOf(base.toString(),user,root,journal).joinToString("\u0000").toByteArray().digest()
    private val auth = Credentials.basic(user,password,Charsets.UTF_8)
    private val client = builder.followRedirects(false).followSslRedirects(false).build()

    init {
        require(base.isHttps && base.username.isEmpty() && base.password.isEmpty() && base.query==null && base.fragment==null) { "请填写 HTTPS 站点根地址" }
        require(valid(user) && '/' !in user && ':' !in user && password.isNotEmpty()) { "请填写用户 ID 和应用密码" }
        if (root.isNotEmpty() || journal.isNotEmpty()) {
            require(valid(root) && valid(journal)) { "请填写有效的资料目录和同步目录" }
            require(root.split('/').none { it.equals(".qianyu",true) }) { "不能使用配置目录" }
            require(journal==defaultJournal(root) || journal.split('/').none { it.equals(".qianyu",true) })
            require(root.split('/').none { it.equals(".qianyu-sync",true) }) { "不能把同步数据作为资料目录" }
            require(journal==defaultJournal(root) || journal=="$root/.qianyu-sync" || (!"$journal/".startsWith("$root/",true) &&
                !"$root/".startsWith("$journal/",true))) { "旧同步路径必须在资料目录之外" }
        }
    }

    private fun url(path: String) = base.newBuilder().addPathSegments("remote.php/dav/files/$user/$path").build()

    private class Missing(val path: String): Exception("404：找不到 $path，请核对用户 ID 和目录路径")
    private fun <Result> request(path: String, method: String, content: ByteArray? = null, depth: Int=1,
                                 read: (ResponseBody) -> Result): Result {
        check(!Thread.currentThread().isInterrupted)
        val builder = Request.Builder().url(url(path)).header("Authorization",auth)
        if (method=="PROPFIND") builder.header("Depth",depth.toString()).header("Content-Type","application/xml; charset=utf-8")
        if (method=="PUT") builder.header("If-None-Match","*").header("Content-Type","application/json")
        val request = builder.method(method,content?.toRequestBody()).build()
        client.newCall(request).execute().use { response ->
            if (method=="PUT" && response.code==412) {
                check(bytes(path).contentEquals(content)) { "同步记录冲突" }
            } else {
                val accepted = when (method) {
                    "PROPFIND" -> response.code==207
                    "MKCOL" -> response.code==201 || response.code==405
                    "PUT" -> response.code==201 || response.code==204
                    else -> response.code==200
                }
                if (!accepted) when (response.code) {
                    401 -> error("401：认证失败，请核对用户 ID 和应用密码")
                    403 -> error("403：服务器拒绝 $method，请检查 $path 的访问权限")
                    404 -> throw Missing(path)
                    409 -> error("409：无法创建 $path，请检查上级目录")
                    in 300..399 -> error("站点发生重定向，请填写最终 HTTPS 根地址")
                    else -> error("Nextcloud ${response.code}：$method $path")
                }
            }
            return read(checkNotNull(response.body))
        }
    }

    private fun limited(body: ResponseBody): ByteArray {
        val source = body.source()
        require(!source.request(16L*1024*1024+1)) { "单次同步响应超过 16 MiB" }
        return source.readByteArray()
    }
    private fun bytes(path: String) = request(path,"GET",read=::limited)

    private fun list(path: String, depth: Int=1, revisions: MutableMap<String,String>?=null): Map<String,Boolean> {
        val xml = """<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getetag/></d:prop></d:propfind>"""
        val directory=if (path.isEmpty()) "" else "$path/"
        val data = request(directory,"PROPFIND",xml.toByteArray(),depth,::limited)
        val prefix = Uri.decode(url(directory).encodedPath)
        val parser = Xml.newPullParser()
        val children = mutableMapOf<String,Boolean>()
        parser.setInput(data.inputStream(),"UTF-8")
        var href = ""
        var folder = false
        var self = false
        var etag=""
        while (parser.next() != XmlPullParser.END_DOCUMENT) {
            if (parser.namespace != "DAV:") continue
            if (parser.eventType == XmlPullParser.START_TAG) when (parser.name) {
                "response" -> { href=""; folder=false; etag="" }
                "getetag" -> etag=parser.nextText().trim().takeUnless { it.startsWith("W/") || it=="\"\"" }.orEmpty()
                "href" -> if (parser.depth==3) href=Uri.parse(parser.nextText()).path.orEmpty().trimEnd('/')
                "collection" -> folder=true
            }
            if (parser.eventType==XmlPullParser.END_TAG && parser.name=="response") {
                if (href==prefix.trimEnd('/')) {
                    self=folder
                    if (folder) revisions?.put("",etag)
                }
                else if (href.startsWith(prefix)) {
                    val child=href.removePrefix(prefix)
                    if (valid(child) && '/' !in child) {
                        children[child]=folder
                        if (folder) revisions?.put(child,etag)
                    }
                }
            }
        }
        check(self) { "WebDAV 返回的目录不匹配，请核对站点和用户 ID" }
        return children
    }

    fun folders(path: String, signal: CancellationSignal): List<String> {
        require(path.isEmpty() || valid(path))
        signal.setOnCancelListener { client.dispatcher.cancelAll() }
        try {
            signal.throwIfCanceled()
            return list(path).filter { (name,folder) -> folder && !name.equals(".qianyu",true) && !name.equals(".qianyu-sync",true) }.keys.sorted()
        } catch (missing: Missing) {
            if (path.isEmpty()) error("404：无法打开网盘根目录，请检查 HTTPS 站点根地址和用户 ID（不是显示名称）")
            throw missing
        } finally { signal.setOnCancelListener(null) }
    }

    private fun journalFiles(create: Boolean, signal: CancellationSignal): Map<String,Boolean> {
        try { return list(journal) } catch (missing: Missing) {
            check(create) { "404：找不到同步数据 $journal。请核对旧库路径，或恢复原有记录。" }
        }
        if (journal==defaultJournal(root)) {
            val parent="$root/.qianyu"
            try { list(parent,0) } catch (missing: Missing) {
                signal.throwIfCanceled()
                request("$parent/","MKCOL") { Unit }
                list(parent,0)
            }
            signal.throwIfCanceled()
            request("$journal/","MKCOL") { Unit }
            return list(journal)
        }
        var path=""
        for (part in journal.split('/')) {
            signal.throwIfCanceled()
            path=if (path.isEmpty()) part else "$path/$part"
            try { list(path,0) } catch (missing: Missing) {
                signal.throwIfCanceled()
                request("$path/","MKCOL") { Unit }
                list(path,0)
            }
        }
        return list(journal)
    }

    private fun updateFiles(library: Library, signal: CancellationSignal, progress: (String)->Unit, revision: String, force: Boolean) {
        if (!force && library.unchanged("",revision)) {
            progress("资料未变，沿用本机索引")
            return
        }
        val folders = ArrayDeque<String>()
        folders.add(root)
        var visited=0
        var reused=0
        library.scan(null,signal,progress, { emit ->
            while (folders.isNotEmpty()) {
                signal.throwIfCanceled()
                val current = folders.removeFirst()
                val revisions=mutableMapOf<String,String>()
                val children=list(current,1,revisions)
                library.remember(if (current==root) "" else current.removePrefix("$root/"),revisions[""].orEmpty())
                for ((name,folder) in children) {
                    signal.throwIfCanceled()
                    if (name.startsWith('.') || name.startsWith("~\$") || name=="\$\$TGL.DATA") continue
                    val path = "$current/$name"
                    val relative=path.removePrefix("$root/")
                    if (!folder) emit(Entry(relative))
                    else if (!force && library.unchanged(relative,revisions[name].orEmpty())) {
                        library.reuse(relative)
                        reused++
                    } else folders.add(path)
                }
                visited++
                progress("已读 $visited 个目录 · 复用 $reused 个分支")
            }
        }, account)
    }

    fun sync(library: Library, create: Boolean, signal: CancellationSignal, force: Boolean=false, progress: (String)->Unit) {
        require(root.isNotEmpty() && library.account==account)
        signal.setOnCancelListener { client.dispatcher.cancelAll() }
        try {
            signal.throwIfCanceled()
            progress("检查资料目录：$root")
            val revisions=mutableMapOf<String,String>()
            try { list(root,0,revisions) } catch (missing: Missing) {
                error("404：找不到资料目录「$root」。请点修改设置，再点浏览资料目录，从网盘中选择已有文件夹。")
            }
            signal.throwIfCanceled()
            val remote=journalFiles(create && !library.hasSynced(),signal)
            val names=remote.filter { !it.value && batchName.matches(it.key) }.keys.sorted()
            check(names.isNotEmpty() || remote.isEmpty()) { "同步目录中有其他文件，请选择专用的空目录" }
            check(names.isNotEmpty() || !library.hasSynced()) { "同步目录的历史记录已丢失，请核对并恢复后再同步" }
            updateFiles(library,signal,progress,revisions[""].orEmpty(),force)
            progress("同步标签和备注")
            for (name in names) {
                signal.throwIfCanceled()
                if (!library.known(name)) library.applyBatch(name,bytes("$journal/$name"))
            }
            library.flush { name,body ->
                signal.throwIfCanceled()
                request("$journal/$name","PUT",body) { Unit }
            }
        } finally { signal.setOnCancelListener(null) }
    }

    fun download(path: String, output: OutputStream) {
        require(root.isNotEmpty() && valid(path))
        request("$root/$path","GET") { it.byteStream().copyTo(output) }
    }
}
