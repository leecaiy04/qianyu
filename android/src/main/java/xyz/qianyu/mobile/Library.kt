package xyz.qianyu.mobile

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.os.CancellationSignal
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest
import java.util.Locale
import java.util.UUID

fun ByteArray.digest() = MessageDigest.getInstance("SHA-256").digest(this)
    .joinToString("") { "%02x".format(it) }

fun valid(path: String) = path.none { it == '\\' || it == '\u0000' } &&
    path.split('/').all { it.isNotEmpty() && it != "." && it != ".." }

val batchName = Regex("qy1-[0-9]{15}-[a-f0-9]{32}-[a-f0-9]{64}\\.json")
val palette=linkedMapOf("blue" to "#3266bd","green" to "#138468","orange" to "#b86314",
    "purple" to "#8251bc","red" to "#c34757","grey" to "#607483","black" to "#343e54")
data class Label(val name: String,val group: String="",val color: String="blue",val aliases: String="")
data class FolderConfig(val directory: String, val source: String, val tags: List<Label>)
val Label.fullPath get() = (group.split('/').map { it.trim() }.filter { it.isNotEmpty() } + name).joinToString("/")

private val inlinePattern=Regex("""(?<![\p{L}\p{N}_/#\\])#([\p{L}\p{N}_-]+(?:/[\p{L}\p{N}_-]+)*)(?![\p{L}\p{N}_/-])""")
fun inlineTags(text: String) = inlinePattern.findAll(text).map { it.groupValues[1] }
    .filter { path -> path.split('/').none { it.length>120 || it.all(Char::isDigit) } }
    .distinctBy { it.lowercase() }.take(100).toList()

data class Entry(val path: String, val uri: String = "", val tags: Set<String> = emptySet(),
                 val note: String = "", val star: Boolean = false, val inherited: Set<String> = emptySet()) {
    val directory get() = if (uri.isNotEmpty() && path.startsWith("inbox/")) "inbox/分享收件箱" else path.substringBeforeLast('/',"")
    val title get() = path.substringAfterLast('/')
    val folder get() = if (uri.isEmpty()) directory else directory.substringAfter('/',"")
}

data class FileScope(val query: String="",val starred: Boolean=false,val filter: String="",
                     val label: String?=null,val directory: String="",val period: TagPeriod?=null,
                     val untagged: Boolean=false)

data class ScanCheckpoint(val source: String, val files: Int, val updated: Long)

class Library(context: Context, val account: String) : SQLiteOpenHelper(context, "$account.db", null, 7) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE files(path TEXT PRIMARY KEY, uri TEXT)")
        db.execSQL("CREATE TABLE state(path TEXT,kind TEXT,tag TEXT,value TEXT,stamp TEXT,PRIMARY KEY(path,kind,tag))")
        db.execSQL("CREATE TABLE log(name TEXT PRIMARY KEY,body BLOB)")
        db.execSQL("CREATE TABLE device(id TEXT)")
        db.execSQL("INSERT INTO device VALUES(?)", arrayOf(UUID.randomUUID().toString().replace("-","")))
        onUpgrade(db,1,7)
    }
    override fun onUpgrade(db: SQLiteDatabase, old: Int, new: Int) {
        if (old<2) db.execSQL("CREATE TABLE folders(prefix TEXT,tag TEXT,PRIMARY KEY(prefix,tag))")
        if (old<3) db.execSQL("CREATE TABLE revisions(path TEXT PRIMARY KEY,etag TEXT NOT NULL)")
        if (old<4) db.execSQL("CREATE TABLE conflicts(id INTEGER PRIMARY KEY,path TEXT,note TEXT)")
        if (old<5) db.execSQL("CREATE TABLE config_folders(path TEXT NOT NULL,tag TEXT NOT NULL,source TEXT NOT NULL,PRIMARY KEY(path,tag))")
        if (old==6) {
            db.execSQL("DROP TABLE scan_stage")
            db.execSQL("DROP TABLE scan_checkpoint")
        }
        if (old<7) {
            db.execSQL("CREATE TABLE scan_stage(source TEXT,path TEXT,uri TEXT,PRIMARY KEY(source,path))")
            db.execSQL("CREATE TABLE scan_checkpoint(source TEXT PRIMARY KEY,files INTEGER,updated INTEGER,version TEXT,boundary INTEGER)")
            db.execSQL("CREATE TABLE scan_dirs(source TEXT,id TEXT,path TEXT,done INTEGER DEFAULT 0,config TEXT,PRIMARY KEY(source,id))")
            db.execSQL("CREATE INDEX queue ON scan_dirs(source,done)")
            db.execSQL("CREATE TABLE scan_versions(source TEXT,path TEXT,etag TEXT,PRIMARY KEY(source,path))")
        }
    }

    fun setFolder(directory: String, tags: Set<String>) = transaction { db ->
        require(directory.isEmpty() || valid(directory))
        require(tags.size<=128 && tags.all { it.isNotBlank() && it.length<=120 }) { "目录标签过长或过多" }
        val prefix = if (directory.isEmpty()) "" else "$directory/"
        db.execSQL("DELETE FROM folders WHERE prefix=?",arrayOf(prefix))
        tags.forEach { db.execSQL("INSERT INTO folders VALUES(?,?)",arrayOf(prefix,it)) }
    }

    fun folders(): Map<String,Set<String>> {
        val rules=mutableMapOf<String,MutableSet<String>>()
        readableDatabase.rawQuery("SELECT prefix,tag FROM folders ORDER BY prefix,tag",null).use { rows ->
            while (rows.moveToNext()) rules.getOrPut(rows.getString(0).removeSuffix("/")) { mutableSetOf() }.add(rows.getString(1))
        }
        return rules
    }

    fun syncFolderConfigs(configs: List<FolderConfig>, warnings: List<String> = emptyList(), scopePrefix: String? = null) = transaction { db ->
        val bounds = scopePrefix?.let { arrayOf("$it/", "${it}0") }
        val configWhere = if (bounds == null) "1" else "c.path>=? AND c.path<?"
        val rowWhere = if (bounds == null) "1" else "path>=? AND path<?"
        db.execSQL("DELETE FROM folders WHERE EXISTS (SELECT 1 FROM config_folders c WHERE c.path=folders.prefix AND c.tag=folders.tag AND $configWhere)", bounds ?: emptyArray())
        db.execSQL("DELETE FROM config_folders WHERE $rowWhere", bounds ?: emptyArray())
        for (config in configs) {
            require(valid(config.directory))
            for (label in config.tags) {
                require(label.name.isNotBlank() && label.name.length<=120 && '/' !in label.name && label.color in palette)
                val existing = db.rawQuery("SELECT path FROM state WHERE kind='tag' AND path=? AND tag=''",arrayOf(label.name)).use {
                    if (it.moveToFirst()) it.getString(0) else null
                }
                if (existing==null) {
                    val value=JSONArray().put(label.group).put(label.color).put(label.aliases).toString()
                    db.execSQL("INSERT OR IGNORE INTO state VALUES(?,?,?,?,?)",arrayOf(label.name,"tag","",value,"config"))
                }
                val prefix=if (config.directory.isEmpty()) "" else "${config.directory}/"
                db.execSQL("INSERT OR IGNORE INTO folders VALUES(?,?)",arrayOf(prefix,label.name))
                db.execSQL("INSERT OR IGNORE INTO config_folders VALUES(?,?,?)",arrayOf(prefix,label.name,config.source))
            }
        }
        db.execSQL("INSERT OR REPLACE INTO state(path,kind,tag,value,stamp) VALUES('__qianyu__','warning','',?,?)",
            arrayOf(JSONObject().put("folderConfigs",JSONArray(warnings)).toString(),System.currentTimeMillis().toString()))
    }

    private fun transaction(work: (SQLiteDatabase) -> Unit) {
        val db = writableDatabase
        db.beginTransaction()
        try {
            work(db)
            db.setTransactionSuccessful()
        } finally { db.endTransaction() }
    }

    fun index(entries: Sequence<Entry>, replace: Boolean, subtree: String? = null) = transaction { db ->
        db.execSQL("DELETE FROM revisions")
        if (replace) db.execSQL("DELETE FROM files")
        if (subtree!=null) db.execSQL("DELETE FROM files WHERE instr(path,?)=1",arrayOf("$subtree/"))
        entries.forEach { db.execSQL("INSERT OR REPLACE INTO files VALUES(?,?)", arrayOf(it.path,it.uri)) }
    }

    fun unchanged(path: String, etag: String) = etag.isNotBlank() &&
        scalar("SELECT etag FROM revisions WHERE path=?",path)==etag

    fun scanCheckpoint(source: String?=null): ScanCheckpoint? {
        val sql=if (source==null) "SELECT source,files,updated FROM scan_checkpoint ORDER BY updated DESC LIMIT 1"
                 else "SELECT source,files,updated FROM scan_checkpoint WHERE source=?"
        val args=source?.let { arrayOf(it) }
        return readableDatabase.rawQuery(sql,args).use { rows ->
            if (!rows.moveToFirst()) null else ScanCheckpoint(rows.getString(0),rows.getInt(1),rows.getLong(2))
        }
    }

    fun discardScan(source: String) = transaction { db ->
        for (table in listOf("scan_stage","scan_dirs","scan_versions","scan_checkpoint"))
            db.delete(table,"source=?",arrayOf(source))
    }

    class Directory(val id: String,val path: String) {
        val children=mutableListOf<Pair<String,String>>()
        val reuse=mutableListOf<String>()
        var config: String?=null
        var etag=""
    }

    fun scan(subtree: String?, signal: CancellationSignal, progress: (String)->Unit,
             source: String=subtree ?: account, root: String=source, title: String=root,
             version: String=title, configure: ()->Unit={},
             walk: (Directory,(Entry)->Unit)->Unit) {
        val db=writableDatabase
        val args=arrayOf(source)
        val batch=ArrayList<Entry>(256)
        transaction {
            if (version.isEmpty() || scalar("SELECT version FROM scan_checkpoint WHERE source=?",source)!=version) {
                discardScan(source)
                db.execSQL("INSERT INTO scan_checkpoint VALUES(?,0,?,?,0)",arrayOf<Any>(source,System.currentTimeMillis(),version))
                db.execSQL("INSERT INTO scan_dirs(source,id,path) VALUES(?,?,?)",arrayOf(source,root,title))
            } else {
                // Only the last unfinished directory can have uncommitted batches.
                db.execSQL("DELETE FROM scan_stage WHERE source=? AND rowid>(SELECT boundary FROM scan_checkpoint WHERE source=?)",arrayOf(source,source))
                db.execSQL("UPDATE scan_checkpoint SET files=(SELECT count(*) FROM scan_stage WHERE source=?) WHERE source=?",arrayOf(source,source))
                progress("继续扫描 · 已完成 ${scanCheckpoint(source)?.files} 个文件")
            }
        }
        var count=checkNotNull(scanCheckpoint(source)).files
        db.compileStatement("INSERT OR REPLACE INTO scan_stage VALUES(?,?,?)").use { insert ->
            fun flush() {
                for (entry in batch) {
                    signal.throwIfCanceled()
                    insert.bindString(1,source)
                    insert.bindString(2,entry.path)
                    insert.bindString(3,entry.uri)
                    insert.executeInsert()
                }
                db.execSQL("UPDATE scan_checkpoint SET files=?,updated=? WHERE source=?",arrayOf<Any>(count,System.currentTimeMillis(),source))
                batch.clear()
            }
            while (true) {
                signal.throwIfCanceled()
                val dir=db.rawQuery("SELECT id,path FROM scan_dirs WHERE source=? AND done=0 ORDER BY rowid LIMIT 1",args).use {
                    if (it.moveToFirst()) Directory(it.getString(0),it.getString(1)) else null
                } ?: break
                progress("已扫描 $count 个文件 · ${dir.path.substringAfterLast('/')}")
                walk(dir) { entry ->
                    signal.throwIfCanceled()
                    batch.add(entry)
                    count++
                    if (batch.size==256) transaction { flush() }
                    if (count%64==0) progress("扫描中 · $count 个文件")
                }
                signal.throwIfCanceled()
                transaction {
                    for ((id,path) in dir.children)
                        db.execSQL("INSERT OR IGNORE INTO scan_dirs(source,id,path) VALUES(?,?,?)",arrayOf(source,id,path))
                    if (dir.etag.isNotBlank())
                        db.execSQL("INSERT INTO scan_versions VALUES(?,?,?)",arrayOf(source,dir.path,dir.etag))
                    for (path in dir.reuse) {
                        val bounds=arrayOf("$path/","${path}0")
                        db.execSQL("INSERT INTO scan_stage SELECT ?,path,uri FROM files WHERE path>=? AND path<?",arrayOf(source,*bounds))
                        count+=scalar("SELECT changes()")!!.toInt()
                        db.execSQL("INSERT INTO scan_versions SELECT ?,path,etag FROM revisions WHERE path=? OR (path>=? AND path<?)",arrayOf(source,path,*bounds))
                    }
                    flush()
                    db.execSQL("UPDATE scan_dirs SET done=1,config=? WHERE source=? AND id=?",arrayOf(dir.config,source,dir.id))
                    db.execSQL("UPDATE scan_checkpoint SET boundary=coalesce((SELECT max(rowid) FROM scan_stage),0) WHERE source=?",args)
                }
            }
        }
        configure()
        progress("更新索引 · $count 个文件")
        transaction {
            signal.throwIfCanceled()
            val obsolete="NOT EXISTS(SELECT 1 FROM scan_stage s WHERE s.source=? AND s.path=files.path)"
            if (subtree==null) db.execSQL("DELETE FROM files WHERE $obsolete",args)
            else db.execSQL("DELETE FROM files WHERE path>=? AND path<? AND $obsolete",arrayOf("$subtree/","${subtree}0",source))
            db.execSQL("""INSERT OR REPLACE INTO files SELECT s.path,s.uri FROM scan_stage s
                LEFT JOIN files f ON f.path=s.path WHERE s.source=? AND f.uri IS NOT s.uri""",args)
            db.execSQL("DELETE FROM revisions")
            db.execSQL("INSERT INTO revisions SELECT path,etag FROM scan_versions WHERE source=?",args)
            signal.throwIfCanceled()
            discardScan(source)
        }
    }

    fun scanConfigs(source: String, read: (String,String)->Unit) {
        readableDatabase.rawQuery("SELECT config,path FROM scan_dirs WHERE source=? AND config IS NOT NULL",arrayOf(source)).use {
            while (it.moveToNext()) read(it.getString(0),it.getString(1))
        }
    }

    private fun scalar(sql: String, vararg args: String) = readableDatabase.rawQuery(sql,args).use {
        if (it.moveToFirst()) it.getString(0) else null
    }
    fun pending() = scalar("SELECT count(*) FROM log WHERE body IS NOT NULL")!!.toInt()
    fun hasSynced() = scalar("SELECT 1 FROM log WHERE body IS NULL LIMIT 1")!=null
    fun known(name: String) = scalar("SELECT name FROM log WHERE name=?",name) != null
    fun flush(send: (String,ByteArray) -> Unit) {
        while (true) {
            val (name,body) = readableDatabase.rawQuery("SELECT name,body FROM log WHERE body IS NOT NULL ORDER BY name LIMIT 1",null).use {
                if (!it.moveToFirst()) return
                it.getString(0) to it.getBlob(1)
            }
            send(name,body)
            writableDatabase.execSQL("UPDATE log SET body=NULL WHERE name=?",arrayOf(name))
        }
    }

    fun catalog(): List<Label> = readableDatabase.rawQuery("""SELECT names.name,definition.value FROM
        (SELECT tag AS name FROM state WHERE kind='link' AND value IS NOT NULL
        UNION SELECT tag FROM folders UNION SELECT path FROM state WHERE kind='tag' AND value IS NOT NULL) names
        LEFT JOIN state definition ON definition.path=names.name AND definition.kind='tag' AND definition.tag=''""",null).use { rows ->
        val result=mutableListOf<Label>()
        while (rows.moveToNext()) {
            val name=rows.getString(0)
            val parts=if (rows.isNull(1)) null else JSONArray(rows.getString(1))
            result.add(if (parts==null) Label(name) else Label(name,parts.getString(0),parts.getString(1),parts.getString(2)))
        }
        result.sortedWith(compareBy({it.group},{it.name}))
    }

    fun saveLabel(old: Label?, updated: Label) = transaction { db ->
        val name=updated.name
        require(name.isNotBlank() && name==name.trim() && name.length<=120 && '\n' !in name && updated.color in palette)
        if (old?.name!=name) {
            require(catalog().none { it.name==name }) { "该标签已存在" }
            if (old!=null) {
                require(account=="local") { "云端标签请在桌面端改名" }
                db.execSQL("DELETE FROM state WHERE kind='link' AND tag=? AND value IS NULL",arrayOf(name))
                db.execSQL("UPDATE state SET tag=? WHERE kind='link' AND tag=?",arrayOf(name,old.name))
                db.execSQL("UPDATE folders SET tag=? WHERE tag=?",arrayOf(name,old.name))
                db.execSQL("DELETE FROM state WHERE kind='tag' AND path=?",arrayOf(old.name))
            }
        } else if (old==updated) return@transaction
        val value=JSONArray().put(updated.group).put(updated.color).put(updated.aliases)
        commitChanges(JSONArray().put(JSONArray().put(JSONArray().put("tag").put(name)).put(value).put(stamp(name,"tag",""))))
    }

    fun conflicts()=readableDatabase.rawQuery("SELECT path,note FROM conflicts ORDER BY id DESC",null).use { rows ->
        buildList { while (rows.moveToNext()) add(rows.getString(0) to rows.getString(1).orEmpty()) }
    }
    fun clearConflicts() { writableDatabase.delete("conflicts",null,null) }
    fun moveLabels(records: List<Label>,group: String)=transaction {
        require(records.size in 1..100 && group.length<=120) { "每次移动 1 至 100 个标签，分组最多 120 字" }
        val changes=JSONArray()
        for (label in records) {
            val value=JSONArray().put(group).put(label.color).put(label.aliases)
            changes.put(JSONArray().put(JSONArray().put("tag").put(label.name)).put(value).put(stamp(label.name,"tag","")))
        }
        commitChanges(changes)
    }

    fun directories(parent: String): List<String> {
        if (account=="local" && parent.isEmpty()) {
            val sql="""SELECT DISTINCT substr(path,1,instr(path,'/')) ||
                substr(rest,1,instr(rest,'/')-1) AS folder FROM
                (SELECT path,substr(path,instr(path,'/')+1) AS rest FROM files)
                WHERE instr(rest,'/')>0 ORDER BY folder"""
            return readableDatabase.rawQuery(sql,null).use { rows ->
                buildList { while (rows.moveToNext()) add(rows.getString(0)) }
            }
        }
        if (parent=="inbox/分享收件箱") return emptyList()
        val prefix=if (parent.isEmpty()) "" else "$parent/"
        val bounds=if (parent.isEmpty()) "" else "AND path>=? AND path<?"
        val args=mutableListOf(prefix)
        if (parent.isNotEmpty()) args.addAll(listOf(prefix,"${parent}0"))
        val sql="""SELECT DISTINCT substr(rest,1,instr(rest,'/')-1) AS child FROM
            (SELECT substr(path,length(?)+1) AS rest FROM files WHERE 1 $bounds)
            WHERE instr(rest,'/')>0 ORDER BY child"""
        return readableDatabase.rawQuery(sql,args.toTypedArray()).use { rows ->
            buildList { while (rows.moveToNext()) add(prefix+rows.getString(0)) }
        }
    }

    fun counts(related: String?=null): Map<String,Int> {
        val condition=if (related==null) "" else """AND s.tag<>? AND EXISTS
            (SELECT 1 FROM state t WHERE t.path=s.path AND t.kind='link' AND t.tag=? AND t.value IS NOT NULL)"""
        return readableDatabase.rawQuery("""SELECT s.tag,count(*) FROM state s JOIN files f ON f.path=s.path
            WHERE s.kind='link' AND s.value IS NOT NULL $condition GROUP BY s.tag ORDER BY count(*) DESC,s.tag""",
            related?.let { arrayOf(it,it) }).use { rows ->
            buildMap { while (rows.moveToNext()) put(rows.getString(0),rows.getInt(1)) }
        }
    }

    fun search(query: String, starred: Boolean, offset: Int, filter: String="", label: String?=null, directory: String="",
               period: TagPeriod?=null, cachedLabels: Collection<Label>?=null,
               cachedRules: Map<String,Set<String>>?=null): List<Entry> {
        val (where,args)=conditions(FileScope(query,starred,filter,label,directory,period),cachedLabels)
        return entries("WHERE $where ORDER BY path LIMIT 101 OFFSET ?",args+offset.toString(),cachedRules)
    }

    fun matchingPaths(scope: FileScope, signal: CancellationSignal, accept: (String,String)->Unit) {
        val (where,args)=conditions(scope,null)
        readableDatabase.rawQuery("SELECT path,uri FROM files f WHERE $where ORDER BY path",
            args.toTypedArray(),signal).use { rows ->
            while (rows.moveToNext()) {
                signal.throwIfCanceled()
                accept(rows.getString(0),rows.getString(1))
            }
        }
    }

    fun entriesByPath(paths: List<String>,rules: Map<String,Set<String>>): List<Entry> {
        require(paths.size in 1..100)
        return entries("WHERE path IN (${paths.joinToString(",") { "?" }})",paths,rules)
    }

    private fun conditions(scope: FileScope, cachedLabels: Collection<Label>?): Pair<String,List<String>> {
        val (query,starred,filter,label,directory,period,untagged)=scope
        val args = mutableListOf<String>()
        val where = StringBuilder("1")
        if (directory.isNotEmpty()) {
            where.append(" AND f.path>=? AND f.path<?")
            args.addAll(listOf("$directory/","${directory}0"))
        }
        if (starred) where.append(" AND EXISTS(SELECT 1 FROM state WHERE path=f.path AND kind='star' AND value IS NOT NULL)")
        if (filter=="有备注") where.append(" AND EXISTS(SELECT 1 FROM state WHERE path=f.path AND kind='note' AND value IS NOT NULL)")
        if (filter=="未贴标" || untagged) {
            where.append(""" AND NOT (EXISTS(SELECT 1 FROM state WHERE path=f.path AND kind='link' AND value IS NOT NULL)
                OR EXISTS(SELECT 1 FROM folders WHERE instr(f.path,prefix)=1))""")
        }
        if (label!=null) {
            where.append(""" AND (EXISTS(SELECT 1 FROM state WHERE path=f.path AND kind='link' AND value IS NOT NULL AND tag=?)
                OR EXISTS(SELECT 1 FROM folders WHERE instr(f.path,prefix)=1 AND tag=?))""")
            args.addAll(listOf(label,label))
        }
        val definitions by lazy { cachedLabels ?: catalog() }
        fun matchLabels(matches: List<Label>, exclude: Boolean) {
            // Large branches can exceed Android SQLite's bind parameter limit.
            val names=matches.joinToString(",") { android.database.DatabaseUtils.sqlEscapeString(it.name) }
            where.append(if (exclude) " AND NOT (" else " AND (")
            where.append("""EXISTS(SELECT 1 FROM state WHERE path=f.path AND kind='link' AND value IS NOT NULL AND tag IN ($names))
                OR EXISTS(SELECT 1 FROM folders WHERE instr(f.path,prefix)=1 AND tag IN ($names)))""")
        }
        if (period!=null) {
            val matches=definitions.filter { period.matches(it) }
            if (matches.isEmpty()) return "0" to emptyList()
            matchLabels(matches,false)
        }
        for (word in query.split(Regex("\\s+")).filter { it.isNotBlank() }.take(12)) {
            val key=word.substringBefore(':').lowercase()
            val branch=word.substringAfter(':',"").trimStart('#').trim('/').lowercase()
            if (key in listOf("tag","-tag") && branch.isNotEmpty()) {
                val matches=definitions.filter {
                    val path=it.fullPath.lowercase()
                    path==branch || path.startsWith(branch+"/") || it.name.lowercase()==branch ||
                        it.aliases.split(',', ';','，','；','\n').any { alias ->
                            val value=alias.trim().lowercase()
                            value==branch || value.startsWith(branch+"/")
                        }
                }
                if (matches.isEmpty()) {
                    if (key=="tag") return "0" to emptyList()
                    continue
                }
                matchLabels(matches,key=="-tag")
                continue
            }
            where.append(""" AND (instr(lower(f.path),lower(?)) OR EXISTS(SELECT 1 FROM state
                WHERE path=f.path AND value IS NOT NULL AND (instr(lower(tag),lower(?)) OR (kind='note' AND instr(lower(value),lower(?)))))
                OR EXISTS(SELECT 1 FROM folders WHERE instr(f.path,prefix)=1 AND instr(lower(tag),lower(?))))""")
            args.addAll(listOf(word,word,word,word))
        }
        return where.toString() to args
    }

    private fun entries(clause: String,args: List<String>,cachedRules: Map<String,Set<String>>?): List<Entry> {
        val results = mutableListOf<Entry>()
        val sql = """SELECT f.path,f.uri,s.kind,s.tag,s.value FROM
            (SELECT * FROM files f $clause) f
            LEFT JOIN state s ON s.path=f.path AND s.value IS NOT NULL ORDER BY f.path"""
        readableDatabase.rawQuery(sql,args.toTypedArray()).use { rows ->
            while (rows.moveToNext()) {
                val path = rows.getString(0)
                if (results.lastOrNull()?.path != path) results.add(Entry(path,rows.getString(1)))
                val item = results.last()
                results[results.lastIndex] = when (rows.getString(2)) {
                    "star" -> item.copy(star=true)
                    "note" -> item.copy(note=rows.getString(4))
                    "link" -> item.copy(tags=item.tags + rows.getString(3))
                    else -> item
                }
            }
        }
        val rules=cachedRules ?: folders()
        if (rules.isEmpty()) return results
        return results.map { entry ->
            val inherited=rules.filterKeys { it.isEmpty() || entry.path.startsWith("$it/") }.values.flatten().toSet()
            entry.copy(inherited=inherited)
        }
    }

    private fun stamp(path: String, kind: String, tag: String) =
        scalar("SELECT stamp FROM state WHERE path=? AND kind=? AND tag=?",path,kind,tag) ?: ""

    fun applyRecommendations(chosen: Sequence<Proposal>, labels: Map<String,Label>) = transaction {
        val current=catalog().associateBy { it.name }
        val rules=folders()
        val defined=mutableSetOf<String>()
        val stale="文件或标签已变化，请重新推荐。此次未做修改"
        // Re-read file state for each block, including files spanning two blocks.
        for (group in chosen.chunked(100)) {
            val files=entriesByPath(group.map { it.path },rules).associateBy { it.path }
            val changes=JSONArray()
            for ((path,items) in group.groupBy { it.path }) {
                val file=requireNotNull(files[path]) { stale }
                require(file.uri==items.first().uri && file.tags.size+items.size<=128) { stale }
                for (item in items) {
                    val name=item.tag
                    require(current[name]!=null && current[name]==labels[name] &&
                        name !in file.tags && name !in file.inherited) { stale }
                    if (defined.add(name) && scalar("SELECT value FROM state WHERE path=? AND kind='tag'",name)==null)
                        changes.put(JSONArray().put(JSONArray().put("tag").put(name))
                            .put(JSONArray().put("").put("blue").put("")).put(stamp(name,"tag","")))
                    changes.put(JSONArray().put(JSONArray().put("link").put(path).put(name))
                        .put(true).put(stamp(path,"link",name)))
                }
            }
            require(changes.toString().toByteArray().size<=16*1024*1024) { "同步记录过大，未做修改" }
            commitChanges(changes)
        }
    }

    fun batch(entries: List<Entry>, tag: String, add: Boolean) = batch(entries,setOf(tag),add)

    fun batch(entries: List<Entry>, tags: Set<String>, add: Boolean) {
        require(entries.size in 1..100 && tags.isNotEmpty() && tags.all { it.isNotBlank() && it.length<=120 }) { "请选择文件并填写有效标签" }
        val changes=JSONArray()
        val rows=entries.distinctBy { it.path }
        require(!add || rows.all { (it.tags + tags).size<=128 }) { "有文件将超过标签上限，未做修改" }
        for (tag in tags) {
            val affected=rows.filter { (tag in it.tags)!=add }
            if (affected.isEmpty()) continue
            if (add && scalar("SELECT value FROM state WHERE path=? AND kind='tag'",tag)==null) {
                changes.put(JSONArray().put(JSONArray().put("tag").put(tag))
                    .put(JSONArray().put("").put("blue").put("")).put(stamp(tag,"tag","")))
            }
            for (entry in affected) changes.put(JSONArray().put(JSONArray().put("link").put(entry.path).put(tag))
                .put(if (add) true else JSONObject.NULL).put(stamp(entry.path,"link",tag)))
        }
        commitChanges(changes)
    }

    fun edit(old: Entry, tags: Set<String>, note: String, star: Boolean) {
        require(note.length <= 32000 && tags.size <= 128 && tags.all { it.isNotBlank() && it.length <= 120 }) { "标签或备注过长" }
        val changes = JSONArray()
        fun change(kind: String, path: String, value: Any?, tag: String = "") {
            val key = JSONArray().put(kind).put(path)
            if (kind == "link") key.put(tag)
            changes.put(JSONArray().put(key).put(value ?: JSONObject.NULL).put(stamp(path,kind,tag)))
        }
        for (tag in tags - old.tags) {
            if (scalar("SELECT value FROM state WHERE path=? AND kind='tag'",tag) == null)
                change("tag",tag,JSONArray().put("").put("blue").put(""))
            change("link",old.path,true,tag)
        }
        for (tag in old.tags - tags) change("link",old.path,null,tag)
        if (note != old.note) change("note",old.path,note.ifEmpty { null })
        if (star != old.star) change("star",old.path,if (star) true else null)
        commitChanges(changes)
    }

    private fun commitChanges(changes: JSONArray) {
        if (changes.length()==0) return
        val clock = scalar("SELECT max(name) FROM log")?.substring(4,19)?.toLong() ?: 0L
        val body = changes.toString().toByteArray()
        val name = String.format(Locale.ROOT,"qy1-%015d-%s-%s.json",clock+1,scalar("SELECT id FROM device"),body.digest())
        applyBatch(name,body,account != "local")
    }

    fun applyBatch(name: String, body: ByteArray, outgoing: Boolean = false) {
        require(batchName.matches(name) && name.endsWith("-${body.digest()}.json")) { "同步记录校验失败" }
        if (known(name)) return
        val changes = JSONArray(body.toString(Charsets.UTF_8))
        transaction { db ->
            for (index in 0 until changes.length()) {
                val change = changes.getJSONArray(index)
                val key = change.getJSONArray(0)
                val kind = key.getString(0)
                if (kind in listOf("filter","rule")) continue
                val path = key.getString(1)
                val tag = if (kind=="link") key.getString(2) else ""
                require(kind in listOf("tag","star","link","note") && (kind=="tag" || valid(path)))
                val previous=stamp(path,kind,tag)
                val value = if (change.isNull(1)) null else change.getString(1)
                if (kind=="note" && previous.isNotEmpty() && previous!=change.optString(2) && !change.optString(2).startsWith("move:")) {
                    val old=scalar("SELECT value FROM state WHERE path=? AND kind='note' AND tag=''",path)
                    if (old!=value) {
                        db.execSQL("INSERT INTO conflicts(path,note) VALUES(?,?)",arrayOf(path,if (previous<name) old else value))
                        db.execSQL("DELETE FROM conflicts WHERE id NOT IN (SELECT id FROM conflicts ORDER BY id DESC LIMIT 30)")
                    }
                }
                if (name <= previous) continue
                db.execSQL("INSERT OR REPLACE INTO state VALUES(?,?,?,?,?)",arrayOf(path,kind,tag,value,name))
            }
            db.execSQL("INSERT INTO log VALUES(?,?)",arrayOf(name,if (outgoing) body else null))
        }
    }
}
