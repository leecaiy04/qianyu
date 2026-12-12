package xyz.qianyu.mobile

import android.content.Intent
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Test
import java.io.File

class SyncTest {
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
