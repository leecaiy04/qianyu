package xyz.qianyu.mobile

import android.content.Intent
import android.content.ContentValues
import android.graphics.Bitmap
import android.net.Uri
import android.os.CancellationSignal
import android.os.OperationCanceledException
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.JSONArray
import org.json.JSONObject
import android.provider.MediaStore
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Test
import java.io.File
import java.net.Proxy
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class SyncTest {
    @Test fun updatePackages() {
        val releases=JSONArray("""[{"tag_name":"v3.0.0","assets":[]},
            {"tag_name":"v2.0.0","assets":[{"name":"Qianyu-2.0.0-unsigned.apk","state":"uploaded"}]},
            {"tag_name":"android-v1.9.8-alpha20","assets":[{"name":"Qianyu-1.9.8-alpha20.apk","state":"uploaded"}]}]""")
        val update=checkNotNull(androidUpdate(releases,"1.9.8-alpha19"))
        check(update.newer && update.version=="1.9.8-alpha20")
        check(androidUpdate(releases,"1.9.8")?.newer==false)
        check(androidUpdate(JSONArray(),"1.9.8")==null)
    }

    @Test fun updateProxyOptions() {
        check(updateClient(updateProxy("system","")).proxy==null)
        check(updateClient(updateProxy("direct","")).proxy==Proxy.NO_PROXY)
        val http=updateProxy("http","127.0.0.1:7890")
        check(http=="http://127.0.0.1:7890" && updateClient(http).proxy?.type()==Proxy.Type.HTTP)
        val socks=updateProxy("socks5","socks5://127.0.0.1:1080/")
        check(socks=="socks5://127.0.0.1:1080" && updateClient(socks).proxy?.type()==Proxy.Type.SOCKS)
        for (item in listOf("host",":90","localhost:0","host:65536","user:password@host:80",
            "socks5://localhost:80","host:80/path","host:80?query","http://bad host:80")) {
            check(runCatching { updateProxy("http",item) }.isFailure)
        }
    }

    @Test fun aboutOnlyChecksOnRequest() {
        val test=InstrumentationRegistry.getInstrumentation()
        val context=test.targetContext
        val activity=test.startActivitySync(Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        val prefs=context.getSharedPreferences("test-update",0)
        prefs.edit().clear().putString("updateProxy","http://127.0.0.1:7890").apply()
        test.runOnMainSync {
            val dialog=showAbout(activity,prefs) { _,_ -> error("Unexpected download") }
            try {
                fun findText(view: android.view.View): List<android.widget.TextView> = when (view) {
                    is android.widget.TextView -> listOf(view)
                    is android.view.ViewGroup -> (0 until view.childCount).flatMap { findText(view.getChildAt(it)) }
                    else -> emptyList()
                }
                val labels=findText(checkNotNull(dialog.window).decorView)
                val button=dialog.getButton(android.app.AlertDialog.BUTTON_POSITIVE)
                check(button.text.toString()=="检查更新")
                check(labels.any { it.text.contains(BuildConfig.VERSION_NAME) })
                val address=labels.filterIsInstance<android.widget.EditText>().single()
                check(address.text.toString()=="127.0.0.1:7890")
                address.setText("user:pass@localhost:80")
                button.performClick()
                check(address.error!=null && prefs.getString("updateProxy","")=="http://127.0.0.1:7890")
            } finally {
                dialog.dismiss()
                activity.finish()
            }
        }
    }

    @Test fun updateIntegrityAndRedirects() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val data=ByteArray(90000) { it.toByte() }
        val url="https://github.com/leecaiy04/qianyu/releases/download/v2.1.0/Qianyu-2.1.0.apk"
        val info=AndroidUpdate("2.1.0",true,url,data.size.toLong(),"sha256:"+data.digest())
        val expected="https://release-assets.githubusercontent.com/qianyu/test"
        var redirect=expected
        var requests=0
        val client=updateClient("http://127.0.0.1:7890").newBuilder().addInterceptor { chain ->
            val req=chain.request()
            requests++
            check(req.header("Authorization")==null)
            val res=Response.Builder().request(req).protocol(Protocol.HTTP_1_1).message("test")
            if (req.url.toString()==url) res.code(302).header("Location",redirect).body("".toResponseBody()).build()
            else {
                check(req.url.toString()==expected)
                res.code(200).body(data.toResponseBody()).build()
            }
        }.build()
        val folder=File(context.cacheDir,"test-updates").apply { mkdirs() }
        var progress=0
        val result=client.downloadUpdate(info,folder,CancellationSignal()) { progress=it }
        check(result.readBytes().contentEquals(data) && progress==100 && requests==2)
        result.delete()
        val stop=CancellationSignal()
        check(runCatching { client.downloadUpdate(info,folder,stop) { stop.cancel() } }.isFailure)
        check(runCatching { client.downloadUpdate(info.copy(size=1),folder,CancellationSignal()) {} }.isFailure)
        check(runCatching { client.downloadUpdate(info.copy(digest="sha256:"+"0".repeat(64)),folder,CancellationSignal()) {} }.isFailure)
        redirect="http://github.com/unsafe"
        val previous=requests
        check(runCatching { client.downloadUpdate(info,folder,CancellationSignal()) {} }.isFailure)
        check(requests==previous+1 && folder.list()?.isEmpty()==true)
    }
    private fun testGateway(answer: (JSONArray)->JSONArray): RecommendationGateway {
        val mock=OkHttpClient.Builder().addInterceptor { chain ->
            val bytes=Buffer()
            checkNotNull(chain.request().body).writeTo(bytes)
            val prompt=JSONObject(bytes.readUtf8()).getJSONArray("messages").getJSONObject(1).getString("content")
            val result=answer(JSONObject(prompt).getJSONArray("files"))
            val content=JSONObject().put("content",JSONObject().put("results",result).toString())
            val body=JSONObject().put("choices",JSONArray().put(JSONObject().put("message",content)))
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200).message("ok")
                .body(body.toString().toResponseBody()).build()
        }
        return RecommendationGateway("https://example.invalid","test","test",mock)
    }

    @Test fun allPagesAndReview() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("ai-all.db")
        Library(context,"ai-all").use { db ->
            val rows=List(231) { Entry("资料/${it.toString().padStart(3,'0')}/通知.txt") }
            db.index((rows+Entry("资料二/通知.txt")+Entry("资料/排除.txt")).asSequence(),true)
            db.saveLabel(null,Label("甲"))
            db.saveLabel(null,Label("乙"))
            db.edit(rows[0],emptySet(),"仅本地备注",true)
            val before=db.pending()
            val catalog=db.catalog().associateBy { it.name }
            val model=testGateway { files ->
                val answers=JSONArray()
                for (i in files.length()-1 downTo 0) {
                    val item=files.getJSONObject(i)
                    check(item.length()==3 && item.getString("filename")=="通知.txt")
                    val id=item.getString("id")
                    val name=if (id.drop(1).toInt()%2==1) "甲" else "乙"
                    answers.put(JSONObject().put("id",id).put("tags",JSONArray(listOf(name,name,"未知"))))
                }
                answers
            }
            RecommendationPlan(context,db.account,catalog).use { plan ->
                plan.prepare(db,FileScope(query="通知",directory="资料",untagged=true),null,CancellationSignal())
                check(plan.count==231)
                plan.run(db,model,10,false) { _,_ -> }
                check(plan.requests==24 && plan.proposed==231 && plan.skipped==0)
                check(plan.page(0).size==100 && plan.page(200).size==31)
                check(plan.page(100).first().path==rows[100].path)
                check(db.pending()==before && db.search("",false,0,label="甲").isEmpty())
                plan.apply(db) { it!=100 }
                check(db.pending()==before+3)
                val first=db.search("",true,0).single()
                check(first.tags==setOf("甲") && first.note=="仅本地备注")
                check(db.entriesByPath(listOf(rows[1].path),emptyMap()).single().tags==setOf("乙"))
                check(db.entriesByPath(listOf(rows[100].path),emptyMap()).single().tags.isEmpty())
                check(db.search("",false,0,filter="未贴标").size==3)
                check(db.entriesByPath(listOf(rows[230].path),emptyMap()).single().tags==setOf("甲"))
            }
        }
    }

    @Test fun invalidIdsStopAndStalePreview() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("ai-invalid.db")
        Library(context,"ai-invalid").use { db ->
            val rows=List(44) { Entry("目录/$it.txt") }
            db.index(rows.asSequence(),true)
            db.saveLabel(null,Label("合同"))
            val catalog=db.catalog().associateBy { it.name }
            val model=testGateway {
                JSONArray("""[{"id":"f9","tags":["合同"]},{"id":"f1","tags":["合同"]},
                    {"id":"f1","tags":[]},{"id":"f2","tags":["合同"]},{"id":"f999","tags":["合同"]}]""")
            }
            RecommendationPlan(context,db.account,catalog).use { plan ->
                plan.prepare(db,FileScope(),rows,CancellationSignal())
                plan.run(db,model,10,false) { _,n -> if (n==1) model.stop() }
                check(plan.requests==1 && plan.proposed==2 && plan.skipped==8)
                check(plan.page(0).map { it.path }.toSet()==setOf(rows[1].path,rows[8].path))
                db.setFolder("目录",setOf("合同"))
                check(runCatching { plan.apply(db) { true } }.isFailure)
                check(db.search("",false,0).all { it.tags.isEmpty() })
            }
            db.setFolder("目录",emptySet())
            RecommendationPlan(context,db.account,catalog).use { plan ->
                plan.prepare(db,FileScope(),null,CancellationSignal())
                plan.run(db,testGateway { JSONArray() },5,false) { _,_ -> }
                check(plan.requests==3 && plan.failures==3 && plan.proposed==0)
            }
        }
    }

    @Test fun modelListAndHelp() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val help=context.assets.open("help.txt").bufferedReader().use { it.readText() }
        check("New API" in help && ".qianyu/sync" in help)
        val mock=OkHttpClient.Builder().addInterceptor {
            val request=it.request()
            check(request.url.encodedPath=="/gateway/v1/models" && request.method=="GET")
            check(request.header("Authorization")=="Bearer test")
            val body="""{"data":[{"id":" b "},{"id":"A"},{"id":"b"},{"id":2},{"id":""}]}"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200).message("ok")
                .body(body.toResponseBody()).build()
        }
        for (suffix in listOf("","/","/v1","/v1/")) {
            check(readModels(modelRequest("https://example.invalid/gateway$suffix","test",mock))==listOf("A","b"))
        }
        val denied=OkHttpClient.Builder().addInterceptor {
            Response.Builder().request(it.request()).protocol(Protocol.HTTP_1_1).code(403).message("denied")
                .body("{}".toResponseBody()).build()
        }
        check(runCatching { readModels(modelRequest(defaultGateway,"invalid",denied)) }.isFailure)
        for (url in listOf("http://example.invalid","https://user:pw@example.invalid","https://example.invalid?key=x")) {
            check(runCatching { modelRequest(url,"test") }.isFailure)
        }
    }

    @Test fun businessDates() {
        val leap=checkNotNull(TagPeriod.parse("2024年2月29日"))
        check(leap.matches(Label("29","时间/2024/02")))
        check(!leap.matches(Label("2024-02")))
        check(leap.matches(Label("2024-02-28至2024-03-01")))
        check(TagPeriod.parse("2023-02-29")==null && TagPeriod.parse("2026-02至2025")==null)
            check(TagPeriod.parse("2025-00")==TagPeriod.parse("2025年0月"))
            check(TagPeriod.parse("2025-12-00")==TagPeriod.parse("2025年12月0日"))
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("dates.db")
        Library(context,"dates").use { db ->
            val entry=Entry("a.txt")
            db.index(sequenceOf(entry,Entry("旧/不应匹配.txt"))+(0..103).asSequence().map { Entry("年报/$it.txt") },true)
            db.setFolder("年报",setOf("2024-03-01至2024-05-01"))
            db.setFolder("旧",setOf("2024"))
            db.edit(entry,setOf("2024-02-29","汇总"),"",true)
            check(db.search("tag:汇总",true,0,period=leap).single().path==entry.path)
            val march=checkNotNull(TagPeriod.parse("2024-03"))
            check(db.search("",false,0,period=march).size==101)
            check(db.search("",false,100,period=march).size==4)
            check(db.search("",false,0,"未贴标",period=march).isEmpty())
            check(db.search("",false,0,period=checkNotNull(TagPeriod.parse("2025"))).isEmpty())
        }
    }

    @Test fun protectedSync() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val client=Cloud("https://example.invalid","test","docs",defaultJournal("docs"),"test")
        try {
            SyncCredentials.enable(context,client,"test")
            check(SyncCredentials.load(context)?.account==client.account)
        } finally { SyncCredentials.disable(context) }
        check(SyncCredentials.load(context)==null)
    }
    @Test fun conflictAndGroups() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("groups.db")
        Library(context,"groups").use { db ->
            val a=Entry("a.txt")
            db.index(sequenceOf(a),true)
            db.edit(a,setOf("公文","待办"),"初稿",false)
            db.moveLabels(db.catalog().map { it.copy(aliases="材料") },"工作")
            check(db.search("tag:材料 tag:工作",false,0).single().tags.size==2)
            val body="""[[["note","a.txt"],"改稿",""]]""".toByteArray()
            db.applyBatch("qy1-000000000000005-"+"a".repeat(32)+"-"+body.digest()+".json",body)
            check(db.conflicts().single().second=="初稿")
            db.clearConflicts()
            check(db.search("",false,0).single().note=="改稿")
        }
    }
    @Test fun suggestions() {
        check(candidates("通知.doc","",listOf(Label("公文",aliases="通知"))).single().second==2)
        val mock=OkHttpClient.Builder().addInterceptor {
            val content=org.json.JSONObject().put("content","{\"tags\":[\"公文\",\"未知\"]}")
            val answer=org.json.JSONObject().put("choices",org.json.JSONArray().put(org.json.JSONObject().put("message",content)))
            Response.Builder().request(it.request()).protocol(Protocol.HTTP_1_1).code(200).message("ok")
                .body(answer.toString().toResponseBody()).build()
        }
        check(suggestRemote("https://example.invalid/v1","test","test","通知","",listOf("公文"),mock)==listOf("公文"))
    }
    @Test fun tagBranches() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("branches.db")
        Library(context,"branches").use { db ->
            val a=Entry("资料/a.txt")
            val b=Entry("b.txt")
            db.index(sequenceOf(a,b),true)
            db.saveLabel(null,Label("公文","工作/项目"))
            db.setFolder("资料",setOf("工作/归档"))
            db.edit(a,setOf("公文","待办"),"",false)
            db.edit(b,setOf("工作室","待办"),"tag:工作",false)
            check(db.search("tag:#工作 tag:工作/项目",false,0).single().path==a.path)
            check(db.search("tag:待办 -tag:工作/归档",false,0).single().path==b.path)
            check(db.search("tag:工作室 -tag:工作",false,0).single().path==b.path)
            check(db.counts()["待办"]==2 && db.counts("公文")==mapOf("待办" to 1))
            check(inlineTags("#工作/项目 #TODO #todo #123 a#忽略")==listOf("工作/项目","TODO"))
        }
    }

    @Test fun folderConfigInheritanceIsAdditive() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("folder-config.db")
        Library(context,"folder-config").use { db ->
            db.index(sequenceOf(Entry("tree/根/甲.txt"),Entry("tree/根/子/乙.txt")),true)
            db.syncFolderConfigs(listOf(FolderConfig("tree/根","tree/根/.qianyu/tags.json",
                listOf(Label("项目","工作/项目","blue","")))),emptyList(),"tree")
            db.syncFolderConfigs(listOf(
                FolderConfig("tree/根","tree/根/.qianyu/tags.json",listOf(Label("项目","工作/项目"))),
                FolderConfig("tree/根/子","tree/根/子/.qianyu/tags.json",listOf(Label("会议","工作/文种")))),emptyList(),"tree")
            val rows=db.search("",false,0).associateBy { it.path }
            check(rows["tree/根/甲.txt"]?.inherited==setOf("项目"))
            check(rows["tree/根/子/乙.txt"]?.inherited==setOf("项目","会议"))
            db.syncFolderConfigs(emptyList(),listOf("tree/根/子/.qianyu/tags.json：格式错误"),"tree")
            check(db.search("",false,0).all { it.inherited==emptySet<String>() })
            check(db.catalog().any { it.name=="项目" } && db.catalog().any { it.name=="会议" })
        }
    }
    @Test fun journalPreferenceUpgrade() {
        val prefs=InstrumentationRegistry.getInstrumentation().targetContext.getSharedPreferences("upgrade-test",0)
        val site="https://example.invalid"
        prefs.edit().clear().putString("site",site).putString("user","test").putString("root","工作资料")
            .putString("journal","QianyuSync/工作资料").apply()
        val next=Cloud(site,"test","照片",defaultJournal("照片"),"test")
        rememberJournal(prefs,next).putString("root",next.root).putString("journal",next.journal).apply()
        check(savedJournal(prefs,"$site/","test","工作资料")=="QianyuSync/工作资料")
        check(savedJournal(prefs,site,"test","照片")=="照片/.qianyu/sync")
        check(Cloud(site,"test","照片","照片/.qianyu-sync","test").journal=="照片/.qianyu-sync")
        check(savedJournal(prefs,site,"other","工作资料")==null)
        check(savedJournal(prefs,"https://other.invalid","test","工作资料")==null)
        for (path in listOf("照片","照片/其他","照片/.qianyu","照片/.qianyu-sync/其他")) {
            check(runCatching { Cloud(site,"test","照片",path,"test") }.isFailure)
        }
    }

    @Test fun hiddenJournal() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        var exists=false
        var created=0
        val builder=OkHttpClient.Builder().addInterceptor { chain ->
            val request=chain.request()
            val href=request.url.encodedPath
            val path=href.substringAfter("/files/test/")
            check(path in listOf("docs/","docs/.qianyu/","docs/.qianyu/sync/"))
            val code=when {
                request.method=="MKCOL" -> {
                    check(path==if (created==0) "docs/.qianyu/" else "docs/.qianyu/sync/")
                    exists=created==1
                    created++
                    201
                }
                path=="docs/.qianyu/" && created>0 -> 207
                path!="docs/" && !exists -> 404
                else -> 207
            }
            fun folder(name: String)="""<d:response><d:href>$href$name</d:href><d:propstat><d:prop>
                <d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>"""
            val children=if (path=="docs/" && exists && request.header("Depth")=="1")
                folder(".qianyu/")+folder(".qianyu-sync/") else ""
            val xml="""<d:multistatus xmlns:d="DAV:">${folder("")}$children</d:multistatus>"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(code).message("test").body(xml.toResponseBody()).build()
        }
        val cloud=Cloud("https://example.invalid","test","docs",defaultJournal("docs"),"test",builder)
        context.deleteDatabase("${cloud.account}.db")
        Library(context,cloud.account).use { library ->
            cloud.sync(library,true,CancellationSignal()) {}
            check(created==2 && cloud.folders("docs",CancellationSignal()).isEmpty())
            library.edit(Entry("note.txt"),setOf("标签"),"",false)
            library.flush { _,_ -> }
            exists=false
            check(runCatching { cloud.sync(library,true,CancellationSignal()) {} }.isFailure)
            check(created==2)
        }
    }

    @Test fun pdfPages() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val file=File.createTempFile("pages",".pdf",context.cacheDir)
        try {
            val document=android.graphics.pdf.PdfDocument()
            try {
                listOf(android.graphics.Color.RED,android.graphics.Color.BLUE).forEachIndexed { index,color ->
                    val page=document.startPage(android.graphics.pdf.PdfDocument.PageInfo.Builder(200,300,index+1).create())
                    page.canvas.drawColor(color)
                    document.finishPage(page)
                }
                file.outputStream().use { document.writeTo(it) }
            } finally { document.close() }
            val docs=Documents(context)
            val entry=Entry("test/pages.pdf",Uri.fromFile(file).toString())
            val first=docs.preview(entry)
            check(first.pages==2 && first.image?.getPixel(100,100)==android.graphics.Color.RED)
            check(docs.preview(entry,1).image?.getPixel(100,100)==android.graphics.Color.BLUE)
            check(runCatching { docs.preview(entry,2) }.exceptionOrNull() is IllegalArgumentException)
        } finally { file.delete() }
    }

    @Test fun localLabelCenter() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("local.db")
        Library(context,"local").use { library ->
            val original=Label("计划","进度","orange")
            library.saveLabel(null,original)
            check(library.catalog().single()==original)
            val file=Entry("年度/清单.txt")
            library.index(sequenceOf(file),true)
            library.edit(file,setOf("计划","其他"),"保留",true)
            library.setFolder("年度",setOf("计划"))
            check(runCatching { library.saveLabel(original,original.copy(name="其他")) }.isFailure)
            val renamed=original.copy(name="进行中",color="green")
            library.saveLabel(original,renamed)
            val found=library.search("",true,0,label="进行中").single()
            check(found.tags==setOf("进行中","其他") && found.note=="保留" && found.inherited==setOf("进行中"))
            check(library.catalog().contains(renamed) && library.catalog().none { it.name=="计划" })
            check(library.pending()==0)
        }
    }

    @Test fun cloudLabelCenter() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("labels.db")
        context.deleteDatabase("peer.db")
        Library(context,"labels").use { library ->
            val tag=Label("草稿","文稿","blue","初稿")
            library.saveLabel(null,tag)
            val updated=tag.copy(group="写作",color="purple")
            library.saveLabel(tag,updated)
            library.saveLabel(updated,updated)
            check(runCatching { library.saveLabel(updated,updated.copy(name="新名称")) }.isFailure)
            check(library.pending()==2)
            Library(context,"peer").use { peer ->
                library.flush { name,body -> peer.applyBatch(name,body) }
                check(peer.catalog().single()==updated)
            }
        }
    }

    @Test fun scopedBatch() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("scoped.db")
        Library(context,"scoped").use { library ->
            val first=Entry("项目/甲.txt")
            library.index(sequenceOf(first,Entry("项目/子目录/乙.txt"),Entry("项目二/丙.txt")),true)
            library.setFolder("项目",setOf("继承"))
            library.edit(first,setOf("原有"),"备注",true)
            check(library.directories("").toSet()==setOf("项目","项目二"))
            check(library.directories("项目")==listOf("项目/子目录"))
            val selected=library.search("",false,0,directory="项目")
            check(selected.size==2)
            check(runCatching { library.batch(selected,setOf("待办",""),true) }.isFailure)
            library.batch(selected,setOf("待办","审阅"),true)
            val tagged=library.search("",false,0,label="待办")
            check(tagged.all { "审阅" in it.tags })
            check(tagged.size==2 && library.pending()==2)
            library.batch(tagged,"待办",true)
            check(library.pending()==2)
            library.batch(tagged,setOf("待办","审阅"),false)
            check(library.search("",false,0,label="待办").isEmpty())
            val kept=library.search("",true,0).single()
            check(kept.tags==setOf("原有") && kept.inherited==setOf("继承") && kept.note=="备注")
        }
    }

    private class Drive {
        val reads=mutableListOf<String>()
        var revision="1"
        var beforeRead: ()->Unit={}
        private val builder=OkHttpClient.Builder().addInterceptor { chain ->
            beforeRead()
            val request=chain.request()
            val href=request.url.encodedPath
            val path=href.substringAfter("/files/test/")
            fun item(name: String, etag: String): String {
                val marker=if (name.isEmpty() || name.endsWith('/')) "<d:collection/>" else ""
                return """<d:response><d:href>$href$name</d:href><d:propstat><d:prop>
                    <d:resourcetype>$marker</d:resourcetype><d:getetag>$etag</d:getetag>
                    </d:prop></d:propstat></d:response>"""
            }
            var items=item("",if (path=="docs/keep/") "fixed" else revision)
            if (request.header("Depth")=="1") {
                reads.add(path)
                items+=when (path) {
                    "docs/" -> item("keep/","fixed")+item("change/",revision)
                    "docs/keep/" -> item("same.txt","fixed")
                    "docs/change/" -> item("v$revision.txt",revision)
                    else -> ""
                }
            }
            val body="""<d:multistatus xmlns:d="DAV:">$items</d:multistatus>"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(207).message("test").body(body.toResponseBody()).build()
        }
        val cloud=Cloud("https://example.invalid","test","docs","journal","test",builder)
    }

    @Test fun incrementalIndex() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val drive=Drive()
        context.deleteDatabase("${drive.cloud.account}.db")
        fun refresh(force: Boolean=false): List<String> {
            drive.reads.clear()
            return Library(context,drive.cloud.account).use { library ->
                drive.cloud.sync(library,false,CancellationSignal(),force) {}
                library.search("",false,0).map { it.title }
            }
        }
        check(refresh()==listOf("v1.txt","same.txt"))
        check(refresh()==listOf("v1.txt","same.txt") && drive.reads==listOf("journal/"))
        drive.revision="2"
        drive.reads.clear()
        drive.beforeRead={ if (drive.reads.size>=2) error("断网") }
        check(runCatching { refresh() }.isFailure)
        drive.beforeRead={}
        check(refresh()==listOf("v2.txt","same.txt"))
        check(drive.reads==listOf("journal/","docs/change/"))
        refresh(true)
        check("docs/keep/" in drive.reads)
        drive.revision=""
        refresh()
        refresh()
        check("docs/change/" in drive.reads)
    }

    @Test fun scanAfterClosingActivity() {
        val test=InstrumentationRegistry.getInstrumentation()
        val context=test.targetContext
        val drive=Drive()
        val started=CountDownLatch(1)
        val resume=CountDownLatch(1)
        val completed=CountDownLatch(1)
        drive.beforeRead={ started.countDown(); check(resume.await(15,TimeUnit.SECONDS)) }
        context.deleteDatabase("${drive.cloud.account}.db")
        val task=ScanTask(cloud=drive.cloud)
        val activity=test.startActivitySync(Intent(context,MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        test.waitForIdleSync()
        test.runOnMainSync { ScanService.start(activity,task) }
        check(started.await(15,TimeUnit.SECONDS))
        test.runOnMainSync { activity.finish() }
        test.waitForIdleSync()
        test.runOnMainSync { ScanService.observer={ if (it.finished) completed.countDown() } }
        resume.countDown()
        check(completed.await(15,TimeUnit.SECONDS))
        test.runOnMainSync { ScanService.observer=null; ScanService.consume(task) }
        check(task.error==null) { task.error.orEmpty() }
        Library(context,task.account).use { check(it.search("",false,0).size==2) }
        context.getSharedPreferences("qianyu",0).edit().clear().apply()
    }

    @Test fun browseFolders() {
        val paths=mutableListOf<String>()
        var missing=false
        val builder=OkHttpClient.Builder().addInterceptor { chain ->
            val request=chain.request()
            check(request.method=="PROPFIND" && request.header("Depth")=="1")
            val href=request.url.encodedPath
            paths.add(Uri.decode(href))
            fun item(path: String, directory: Boolean)=
                "<d:response><d:href>$path</d:href><d:propstat><d:prop><d:resourcetype>" +
                    (if (directory) "<d:collection/>" else "") +
                    "</d:resourcetype></d:prop></d:propstat></d:response>"
            val child=when (paths.size) {
                1 -> item(href+Uri.encode("项目 #1")+"/",true)
                2 -> item(href+Uri.encode("资料")+"/",true)
                else -> ""
            }
            val xml="""<d:multistatus xmlns:d="DAV:">${item(href,true)}$child${item(href+"notes.txt",false)}</d:multistatus>"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(if (missing) 404 else 207)
                .message("test").body(xml.toResponseBody()).build()
        }
        val cloud=Cloud("https://example.invalid:45443/","test","","","test",builder)
        val signal=CancellationSignal()
        check(cloud.folders("",signal)==listOf("项目 #1"))
        check(cloud.folders("项目 #1",signal)==listOf("资料"))
        check(cloud.folders("项目 #1/资料",signal).isEmpty())
        val base="/remote.php/dav/files/test/"
        check(paths==listOf(base,base+"项目 #1/",base+"项目 #1/资料/"))
        missing=true
        check(runCatching { cloud.folders("",signal) }.exceptionOrNull()?.message?.contains("网盘根目录")==true)
    }

    @Test fun largeScan() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        context.deleteDatabase("scan.db")
        Library(context,"scan").use { library ->
            val interrupted=runCatching {
                library.scan("first",CancellationSignal(),{}) { dir,emit ->
                    if (dir.id!="first") error("中断子目录")
                    emit(Entry("first/finished"))
                    dir.children.add("child" to "first/child")
                }
            }
            check(interrupted.exceptionOrNull()?.message=="中断子目录")
        }
        Library(context,"scan").use { library ->
            library.scan("second",CancellationSignal(),{}) { _,emit -> emit(Entry("second/done")) }
            check(library.scanCheckpoint("first")?.files==1)
            check(library.search("",false,0).single().path=="second/done")
            library.scan("first",CancellationSignal(),{}) { dir,emit ->
                check(dir.id=="child")
                emit(Entry("first/child/new"))
            }
            check(library.search("",false,0).map { it.path }.toSet()==setOf("first/finished","first/child/new","second/done"))
            library.index(sequenceOf(Entry("other/keep"),Entry("tree/old")),true)
            val signal=CancellationSignal()
            val failure=runCatching {
                library.scan("tree",signal,{},walk = { _,emit ->
                    repeat(513) { emit(Entry("tree/stale$it")) }
                    signal.cancel()
                })
            }.exceptionOrNull()
            check(failure is OperationCanceledException && library.search("old",false,0).size==1)
            check(library.scanCheckpoint("tree")?.files == 512)
            library.scan("tree",CancellationSignal(),{},walk = { _,emit -> repeat(10000) { emit(Entry("tree/$it")) } })
            check(library.scanCheckpoint("tree") == null && library.search("stale",false,0).isEmpty())
            check(library.search("",false,10000).size==1 && library.search("old",false,0).isEmpty())
            library.setFolder("tree",setOf("资料"))
            check(library.search("",false,0,"未贴标").single().path=="other/keep")
            check(library.search("",false,9900,label="资料").size==100)
            library.edit(Entry("other/keep"),setOf("资料库"),"备注",false)
            check(library.search("",false,0,"有备注").single().path=="other/keep")
            check(library.search("",false,0,label="资料库").single().path=="other/keep")
        }
    }

    @Test fun firstCloudConnection() {
        val context=InstrumentationRegistry.getInstrumentation().targetContext
        val folders=mutableSetOf("工作资料")
        var denied=0
        val builder=OkHttpClient.Builder().addInterceptor { chain ->
            val request=chain.request()
            val href=request.url.encodedPath
            val path=Uri.decode(href).substringAfter("/files/test/").trimEnd('/')
            val code=when {
                denied!=0 -> denied
                request.method=="MKCOL" -> { folders.add(path); 201 }
                path in folders -> 207
                else -> 404
            }
            val xml="""<d:multistatus xmlns:d="DAV:"><d:response><d:href>$href</d:href><d:propstat><d:prop>
                <d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response></d:multistatus>"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(code).message("test").body(xml.toResponseBody()).build()
        }
        val cloud=Cloud("https://example.invalid:45443/","test","工作资料","QianyuSync/工作资料","test",builder)
        context.deleteDatabase("${cloud.account}.db")
        Library(context,cloud.account).use { library ->
            fun connect(create: Boolean)=runCatching { cloud.sync(library,create,CancellationSignal()) {} }
            check(connect(false).exceptionOrNull()?.message?.contains("404")==true && folders.size==1)
            for (code in listOf(401,403)) {
                denied=code
                check(connect(true).exceptionOrNull()?.message?.contains("$code")==true)
            }
            denied=0
            connect(true).getOrThrow()
            check(folders==setOf("工作资料","QianyuSync","QianyuSync/工作资料"))
            connect(false).getOrThrow()
        }
    }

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
