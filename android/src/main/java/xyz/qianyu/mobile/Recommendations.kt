package xyz.qianyu.mobile

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.os.CancellationSignal
import org.json.JSONArray
import org.json.JSONObject
import java.io.Closeable
import java.io.File

data class Proposal(val path: String,val uri: String,val tag: String)
data class AiFile(val id: String,val labels: List<String>,val data: JSONObject)

class RecommendationPlan(context: Context,val account: String,val labels: Map<String,Label>) : Closeable {
    private val file=File.createTempFile("qianyu-ai-",".db",context.cacheDir)
    private val db=SQLiteDatabase.openOrCreateDatabase(file,null)
    var count=0
        private set
    var proposed=0
        private set
    var requests=0
        private set
    var skipped=0
        private set
    var failures=0
        private set

    init {
        db.execSQL("CREATE TABLE scope(id INTEGER PRIMARY KEY,path TEXT UNIQUE,uri TEXT)")
        db.execSQL("CREATE TABLE results(id INTEGER PRIMARY KEY,number INTEGER,tag TEXT)")
    }

    override fun close() {
        db.close()
        SQLiteDatabase.deleteDatabase(file)
    }

    fun prepare(library: Library,scope: FileScope,selected: List<Entry>?,signal: CancellationSignal) {
        require(library.account==account)
        db.beginTransaction()
        try {
            db.compileStatement("INSERT OR IGNORE INTO scope(path,uri) VALUES(?,?)").use { statement ->
                fun insert(path: String,uri: String) {
                    statement.bindString(1,path)
                    statement.bindString(2,uri)
                    if (statement.executeInsert()!=-1L) count++
                }
                if (selected==null) library.matchingPaths(scope,signal,::insert)
                else for (entry in selected) {
                    if (!scope.untagged || entry.tags.isEmpty() && entry.inherited.isEmpty()) insert(entry.path,entry.uri)
                }
            }
            db.setTransactionSuccessful()
        } finally { db.endTransaction() }
    }

    fun run(library: Library,gateway: RecommendationGateway,batchSize: Int,sendNote: Boolean,
            progress: (Int,Int)->Unit) {
        require(batchSize in 1..32 && library.account==account)
        val rules=library.folders()
        var done=0
        val batch=mutableListOf<AiFile>()
        var bytes=16
        fun send() {
            if (batch.isEmpty() || gateway.stopped || failures>=3) return
            requests++
            val answers=try { gateway.recommend(batch) } catch (_: Exception) { emptyMap() }
            if (answers.isEmpty() && !gateway.stopped) failures++
            skipped+=batch.size-answers.size
            db.beginTransaction()
            try {
                for (entry in batch) for (tag in answers[entry.id].orEmpty()) {
                    db.execSQL("INSERT INTO results(number,tag) VALUES(?,?)",arrayOf(entry.id.drop(1).toInt(),tag))
                    proposed++
                }
                db.setTransactionSuccessful()
            } finally { db.endTransaction() }
            done+=batch.size
            batch.clear()
            bytes=16
            progress(done,requests)
        }
        for (offset in 0 until count step 100) {
            if (gateway.stopped || failures>=3) break
            val paths=linkedMapOf<String,Pair<Int,String>>()
            db.rawQuery("SELECT id,path,uri FROM scope WHERE id>? ORDER BY id LIMIT 100",
                arrayOf(offset.toString())).use { rows ->
                while (rows.moveToNext()) paths[rows.getString(1)]=rows.getInt(0) to rows.getString(2)
            }
            val entries=library.entriesByPath(paths.keys.toList(),rules).associateBy { it.path }
            for ((path,identity) in paths) {
                if (gateway.stopped || failures>=3) break
                val entry=entries[path]
                if (entry==null || entry.uri!=identity.second || entry.tags.size>=128) {
                    skipped++
                    done++
                    continue
                }
                val available=labels.values.filter { it.name !in entry.tags && it.name !in entry.inherited }
                if (available.isEmpty()) { done++; continue }
                val names=if (available.size<=80) available.map { it.name }
                    else candidates(entry.title,entry.note.take(1200),available).take(80).map { it.first }
                val id="f${identity.first}"
                val data=JSONObject().put("id",id).put("filename",entry.title.take(256))
                if (sendNote && entry.note.isNotEmpty()) data.put("note",entry.note.take(1200))
                var keep=names.size
                var length: Int
                do {
                    data.put("labels",JSONArray(names.take(keep)))
                    length=data.toString().toByteArray().size+1
                    if (length+16<=24576 || keep<=1) break
                    keep/=2
                } while (true)
                if (bytes+length>24576) send()
                if (gateway.stopped || failures>=3) break
                batch.add(AiFile(id,names.take(keep),data))
                bytes+=length
                if (batch.size==batchSize) send()
            }
            progress(done,requests)
        }
        send()
    }

    fun page(offset: Int): List<Proposal> =
        db.rawQuery("""SELECT s.path,s.uri,r.tag FROM results r JOIN scope s ON r.number=s.id
            WHERE r.id>? ORDER BY r.id LIMIT 100""",arrayOf(offset.toString())).use { rows ->
            buildList {
                while (rows.moveToNext()) add(Proposal(rows.getString(0),rows.getString(1),rows.getString(2)))
            }
        }

    fun apply(library: Library,chosen: (Int)->Boolean) {
        require(account==library.account)
        library.applyRecommendations(sequence {
            for (offset in 0 until proposed step 100) {
                page(offset).forEachIndexed { i,item -> if (chosen(offset+i)) yield(item) }
            }
        },labels)
    }
}
