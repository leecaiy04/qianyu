package xyz.qianyu.mobile

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.CancellationSignal
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.OpenableColumns
import androidx.core.content.FileProvider
import java.io.File
import java.util.ArrayDeque
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

fun sharedFiles(intent: Intent): List<Uri> {
    val streams = when (intent.action) {
        Intent.ACTION_SEND -> listOfNotNull(intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM))
        Intent.ACTION_SEND_MULTIPLE -> intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
        else -> return emptyList()
    }
    val clip = intent.clipData
    val files = if (streams.isEmpty() && clip!=null) (0 until clip.itemCount).mapNotNull { clip.getItemAt(it).uri } else streams
    return files.distinct().filter { it.scheme=="content" && !it.authority.isNullOrEmpty() }
}

class Documents(private val context: Context) {
    private val resolver = context.contentResolver
    private val inbox = File(context.filesDir,"inbox")
    private val authority = context.packageName + ".imports"

    fun importShared(files: List<Uri>, library: Library) {
        require(files.size in 1..30 && library.account=="local") { "每次最多导入 30 个文件" }
        val created = mutableListOf<File>()
        var remaining = 128L*1024*1024
        try {
            val entries = files.map { uri ->
                require(uri.scheme=="content" && uri.authority!=authority) { "不支持此分享来源" }
                val name = resolver.query(uri,arrayOf(OpenableColumns.DISPLAY_NAME),null,null,null)?.use {
                    if (it.moveToFirst()) it.getString(0) else null
                } ?: "分享文件"
                require(valid(name) && '/' !in name && name.toByteArray().size<=240) { "文件名不合法或过长" }
                val id = UUID.randomUUID().toString()
                val folder = File(inbox,id)
                check(folder.mkdirs())
                created.add(folder)
                val target = File(folder,name)
                checkNotNull(resolver.openInputStream(uri)).use { source ->
                    target.outputStream().use { output ->
                        val buffer = ByteArray(65536)
                        while (true) {
                            val count = source.read(buffer)
                            if (count<0) break
                            remaining -= count
                            require(remaining>=0) { "单次分享总量不能超过 128 MiB" }
                            check(!Thread.currentThread().isInterrupted)
                            output.write(buffer,0,count)
                        }
                    }
                }
                Entry("inbox/分享收件箱/$id/$name",FileProvider.getUriForFile(context,authority,target).toString())
            }
            library.index(entries.asSequence(),false)
        } catch (error: Exception) {
            created.forEach { it.deleteRecursively() }
            throw error
        }
    }

    fun scan(tree: Uri, library: Library, signal: CancellationSignal, progress: (String)->Unit) {
        require(library.account=="local")
        signal.throwIfCanceled()
        val key = tree.toString().toByteArray().digest().take(16)
        val root = DocumentsContract.getTreeDocumentId(tree)
        val uri = DocumentsContract.buildDocumentUriUsingTree(tree,root)
        val title = resolver.query(uri,arrayOf(Document.COLUMN_DISPLAY_NAME),null,null,null,signal)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: "本机目录"
        val columns = arrayOf(Document.COLUMN_DOCUMENT_ID,Document.COLUMN_DISPLAY_NAME,Document.COLUMN_MIME_TYPE)
        val queue = ArrayDeque<Pair<String,String>>()
        queue.add(root to "$key/$title")
        val visited = mutableSetOf<String>()
        val configs=mutableListOf<FolderConfig>()
        val warnings=mutableListOf<String>()
        library.scan(key,signal,progress, { emit ->
            walk(tree,columns,queue,visited,signal,progress,emit,configs,warnings)
        }, tree.toString())
        library.syncFolderConfigs(configs,warnings,key)
    }

    private fun walk(tree: Uri, columns: Array<String>, queue: ArrayDeque<Pair<String,String>>,
                     visited: MutableSet<String>, signal: CancellationSignal, progress: (String)->Unit, emit: (Entry)->Unit,
                     configs: MutableList<FolderConfig>, warnings: MutableList<String>) {
        while (queue.isNotEmpty()) {
            signal.throwIfCanceled()
            val (id,parent) = queue.removeFirst()
            if (!visited.add(id)) continue
            if (visited.size==1 || visited.size%32==0) progress("扫描第 ${visited.size} 个目录 · ${parent.substringAfterLast('/')}")
            val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree,id)
            checkNotNull(resolver.query(children,columns,null,null,null,signal)).use { rows ->
                while (rows.moveToNext()) {
                    signal.throwIfCanceled()
                    check(!Thread.currentThread().isInterrupted)
                    val child = rows.getString(0)
                    val name = rows.getString(1) ?: continue
                    if (!valid(name) || '/' in name) continue
                    val path = "$parent/$name"
                    if (name==".qianyu" && rows.getString(2)==Document.MIME_TYPE_DIR) {
                        readFolderConfig(tree,child,parent,configs,warnings)
                        continue
                    }
                    if (name.startsWith('.')) continue
                    if (rows.getString(2)==Document.MIME_TYPE_DIR) queue.add(child to path)
                    else emit(Entry(path,DocumentsContract.buildDocumentUriUsingTree(tree,child).toString()))
                }
                check(!rows.extras.getBoolean(DocumentsContract.EXTRA_LOADING)) { "目录尚在加载，请稍后刷新" }
            }
        }
    }

    private fun readFolderConfig(tree: Uri, folder: String, directory: String,
                                 configs: MutableList<FolderConfig>, warnings: MutableList<String>) {
        val children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,folder)
        val columns=arrayOf(Document.COLUMN_DOCUMENT_ID,Document.COLUMN_DISPLAY_NAME,Document.COLUMN_MIME_TYPE)
        try {
            var configUri: Uri?=null
            checkNotNull(resolver.query(children,columns,null,null,null)).use { rows ->
                while (rows.moveToNext()) {
                    if (rows.getString(1)=="tags.json" && rows.getString(2)!=Document.MIME_TYPE_DIR) {
                        configUri=DocumentsContract.buildDocumentUriUsingTree(tree,rows.getString(0))
                        break
                    }
                }
            }
            if (configUri==null) return
            val text=checkNotNull(resolver.openInputStream(configUri)).bufferedReader(Charsets.UTF_8).use { it.readText() }
            require(text.toByteArray().size<=1024*1024) { "tags.json 超过 1 MiB" }
            val root=JSONObject(text)
            require(root.optString("format")=="qianyu-folder-1") { "format 必须为 qianyu-folder-1" }
            val array=root.optJSONArray("tags") ?: throw IllegalArgumentException("tags 必须是数组")
            require(array.length()>0 && array.length()<=128) { "tags 数量必须为 1 至 128" }
            val tags=buildList {
                for (index in 0 until array.length()) {
                    val record=array.getJSONObject(index)
                    val name=record.getString("name").trim()
                    val group=record.getString("category").trim()
                    val color=record.getString("color")
                    val aliases=record.getString("aliases").trim()
                    require(name.isNotEmpty() && name.length<=120 && '/' !in name && name[0]!='#' && color in palette)
                    add(Label(name,group,color,aliases))
                }
            }
            configs.add(FolderConfig(directory,"$directory/.qianyu/tags.json",tags))
        } catch (error: Exception) {
            warnings.add("$directory/.qianyu/tags.json：${error.message ?: "格式错误"}")
        }
    }

    fun preview(entry: Entry, pageIndex: Int=0): Preview {
        val uri=Uri.parse(entry.uri)
        val type=resolver.getType(uri).orEmpty()
        val ext=entry.title.substringAfterLast('.').lowercase()
        if (type.startsWith("text/") || ext in setOf("txt","md","csv","log","json")) {
            val text=checkNotNull(resolver.openInputStream(uri)).bufferedReader().use { reader ->
                val chars=CharArray(8192)
                val length=reader.read(chars).coerceAtLeast(0)
                String(chars,0,length)
            }
            return Preview(text=text)
        }
        if (type=="application/pdf" || ext=="pdf") {
            checkNotNull(resolver.openFileDescriptor(uri,"r")).use { descriptor ->
                PdfRenderer(descriptor).use { renderer ->
                    require(pageIndex in 0 until renderer.pageCount) { "页码超出范围" }
                    renderer.openPage(pageIndex).use { page ->
                        val scale=1400.0/maxOf(page.width,page.height)
                        val image=Bitmap.createBitmap((page.width*scale).toInt().coerceAtLeast(1),
                            (page.height*scale).toInt().coerceAtLeast(1),Bitmap.Config.ARGB_8888)
                        image.eraseColor(Color.WHITE)
                        page.render(image,null,null,PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                        return Preview(image=image,pages=renderer.pageCount)
                    }
                }
            }
        }
        require(type.startsWith("image/") || ext in setOf("jpg","jpeg","png","webp","gif")) { "请使用其他应用打开该格式" }
        val options=BitmapFactory.Options().apply { inJustDecodeBounds=true; inSampleSize=1 }
        resolver.openInputStream(uri).use { BitmapFactory.decodeStream(it,null,options) }
        require(options.outWidth>0 && options.outHeight>0) { "无法读取图片" }
        while (maxOf(options.outWidth,options.outHeight)/options.inSampleSize>1600) options.inSampleSize*=2
        options.inJustDecodeBounds=false
        val image=resolver.openInputStream(uri).use { BitmapFactory.decodeStream(it,null,options) }
        return Preview(image=checkNotNull(image) { "图片解码失败" })
    }
}

data class Preview(val image: Bitmap?=null,val text: String="",val pages: Int=1)
