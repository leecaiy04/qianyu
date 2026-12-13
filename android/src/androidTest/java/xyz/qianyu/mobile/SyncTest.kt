package xyz.qianyu.mobile

import android.content.Intent
import android.content.ContentValues
import android.graphics.Bitmap
import android.net.Uri
import android.provider.MediaStore
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Test
import java.io.File

class SyncTest {
    @Test fun directoryLabels() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("folders.db")
        Library(context,"folders").use { library ->
            library.index(sequenceOf(Entry("项目/甲.txt"),Entry("项目二/乙.txt")),true)
            library.setFolder("项目",setOf("预算"))
            library.index(sequenceOf(Entry("项目/年度/丙.txt")),false)
            val results=library.search("预算",false,0)
            check(results.size==2 && results.all { it.inherited==setOf("预算") && it.tags.isEmpty() })
            check(library.pending()==0)
            library.edit(results.first(),setOf("预算"),"",false)
            library.setFolder("项目",emptySet())
            check(library.search("预算",false,0).single().tags==setOf("预算"))
        }
    }

    @Test fun shareAndPreview() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val resolver=context.contentResolver
        val details=ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME,"签屿样本.png")
            put(MediaStore.Images.Media.MIME_TYPE,"image/png")
        }
        val uri=checkNotNull(resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI,details))
        try {
            checkNotNull(resolver.openOutputStream(uri)).use { output ->
                Bitmap.createBitmap(48,32,Bitmap.Config.ARGB_8888).compress(Bitmap.CompressFormat.PNG,100,output)
            }
            val files=sharedFiles(Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(
                Intent.EXTRA_STREAM,arrayListOf(uri,uri,Uri.parse("file:///excluded"))))
            check(files==listOf(uri))
            val docs=Documents(context)
            context.deleteDatabase("local.db")
            Library(context,"local").use { library ->
                docs.importShared(files,library)
                val entry=library.search("签屿样本",false,0).single()
                check(entry.folder=="分享收件箱" && docs.preview(entry).image?.width==48)
            }
        } finally { resolver.delete(uri,null,null) }
    }

    @Test fun desktopRoundTrip() {
        val test = InstrumentationRegistry.getInstrumentation()
        val context = test.targetContext
        val activity = test.startActivitySync(Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        test.waitForIdleSync()
        test.runOnMainSync { activity.finish() }
        context.deleteDatabase("fixture.db")
        val assets = test.context.assets
        val name = assets.list("")!!.single { batchName.matches(it) }
        val bytes = assets.open(name).use { it.readBytes() }
        Library(context,"fixture").use { library ->
            library.index(sequenceOf(Entry("项目 A/进展 #1.txt")),true)
            check(runCatching { library.applyBatch(name,bytes + 0.toByte()) }.isFailure)
            library.applyBatch(name,bytes)
            library.applyBatch(name,bytes)
            val item = library.search("进展 待办",true,0).single()
            check(item.note=="来自桌面" && item.tags==setOf("待办"))
            library.edit(item,setOf("已读"),"手机已处理",false)
            check(runCatching { library.flush { _,_ -> error("offline") } }.isFailure)
        }
        Library(context,"fixture").use { library ->
            check(library.pending()==1 && library.search("待办",false,0).isEmpty())
            check(library.search("已读",false,0).single().note=="手机已处理")
            library.flush { filename,body ->
                File(context.filesDir,"name").writeText(filename)
                File(context.filesDir,"body").writeBytes(body)
            }
            check(library.pending()==0)
        }
    }
}
