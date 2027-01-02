package xyz.qianyu.mobile

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.CancellationSignal
import android.provider.OpenableColumns
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.*
import android.content.ActivityNotFoundException
import java.io.File
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private var updateDialog: AlertDialog? = null
    private var pendingApk: File? = null
    private val worker = Executors.newSingleThreadExecutor()
    private val documents by lazy { Documents(applicationContext) }
    private var rules = emptyMap<String,Set<String>>()
    private val prefs by lazy { getSharedPreferences("qianyu",MODE_PRIVATE) }
    private var account = "local"
    private var cloud: Cloud? = null
    private var page = 0
    private var busy = false
    private var scanning=false
    private var refreshPending=false
    private val observeScan: (ScanTask)->Unit = { task -> showScan(task) }
    private lateinit var cancel: Button
    private lateinit var filterButton: Button
    private var filter=""
    private var label: String?=null
    private var directory=""
    private var directoryAccount=""
    private var periodText=""
    private lateinit var periodButton: ImageButton
    private var catalog=emptyMap<String,Label>()
    private val labels get()=catalog.keys
    private var destination: String? = null
    private var items = listOf<Entry>()
    private var selectionMode=false
    private var previousBeforeSelection=false
    private var nextBeforeSelection=false
    private lateinit var list: ListView
    private lateinit var status: TextView
    private lateinit var search: SearchView
    private lateinit var star: CheckBox
    private lateinit var add: ImageButton
    private lateinit var sync: ImageButton
    private lateinit var previous: ImageButton
    private lateinit var next: ImageButton
    private lateinit var progress: ProgressBar
    private lateinit var selectionPanel: HorizontalScrollView
    private lateinit var selectionCount: TextView
    private val reload = Runnable { page=0; refresh() }
    private fun dp(size: Int) = (resources.displayMetrics.density * size).toInt()
    private fun row() = LinearLayout(this).apply { gravity=Gravity.CENTER_VERTICAL }
    private fun column() = row().apply { orientation=LinearLayout.VERTICAL }
    private fun LinearLayout.flex(view: View) = addView(view,LinearLayout.LayoutParams(0,-2,1f))
    private fun tool(icon: Int, title: String, click: () -> Unit) = ImageButton(this).apply {
        setImageResource(icon)
        layoutParams=LinearLayout.LayoutParams(dp(48),dp(48))
        contentDescription=title
        tooltipText=title
        setBackgroundResource(android.R.drawable.list_selector_background)
        setOnClickListener { if (!busy) click() }
    }
    private fun message(text: String) = Toast.makeText(this,text,Toast.LENGTH_LONG).show()

    private fun saveApk(file: File, version: String) {
        pendingApk=file
        try {
            startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                type="application/vnd.android.package-archive"
                addCategory(Intent.CATEGORY_OPENABLE)
                putExtra(Intent.EXTRA_TITLE,"Qianyu-$version.apk")
            },4)
        } catch (_: ActivityNotFoundException) {
            file.delete()
            pendingApk=null
            message("没有可用的文件保存工具")
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        pendingApk=state?.getString("pendingApk")?.takeIf {
            it.matches(Regex("""update-[a-zA-Z0-9_-]+\.part"""))
        }?.let { File(cacheDir,it) }
        account=state?.getString("account") ?: prefs.getString("active","local")!!
        directoryAccount=account
        periodText=state?.getString("period").orEmpty()
        destination=state?.getString("destination")
        val layout=column()
        layout.setOnApplyWindowInsetsListener { view,insets ->
            view.setPadding(dp(12)+insets.systemWindowInsetLeft,insets.systemWindowInsetTop,
                dp(12)+insets.systemWindowInsetRight,insets.systemWindowInsetBottom)
            insets
        }
        val header=row()
        header.addView(ImageView(this).apply { setImageResource(R.drawable.logo) })
        header.flex(TextView(this).apply { text="  签屿"; textSize=22f; setTypeface(typeface,1) })
        sync=tool(R.drawable.refresh,"刷新资料库") {
            if (account=="local") refreshTrees() else if (cloud==null) connect() else synchronize()
        }
        sync.setOnLongClickListener {
            if (!busy && !scanning && account!="local" && cloud!=null) {
                AlertDialog.Builder(this).setTitle("重新扫描全部云端目录？")
                    .setPositiveButton("全量扫描") { _,_ -> synchronize(force=true) }.setNegativeButton("取消",null).show()
                true
            } else false
        }
        add=tool(R.drawable.folder_plus,"添加文件或目录",::pick)
        header.addView(tool(android.R.drawable.ic_menu_agenda,"按目录筛选") { chooseDirectory(directory) })
        header.addView(add)
        header.addView(sync)
        header.addView(tool(R.drawable.more,"资料库设置") { settings() })
        layout.addView(header)
        val filters=row()
        val suggestions=row()
        search=SearchView(this).apply {
            setIconifiedByDefault(false)
            queryHint="文件、备注、tag:标签"
            setOnQueryTextListener(object: SearchView.OnQueryTextListener {
                override fun onQueryTextSubmit(text: String): Boolean { clearFocus(); return true }
                override fun onQueryTextChange(text: String): Boolean {
                    suggestions.removeAllViews()
                    val token=text.substringAfterLast(' ')
                    if (token.substringBefore(':').lowercase() in listOf("tag","-tag") && ':' in token) {
                        val part=token.substringAfter(':').trimStart('#')
                        catalog.values.asSequence().map { it.fullPath }
                            .filter { ' ' !in it && it.contains(part,true) }.take(6).forEach { path ->
                                suggestions.addView(Button(this@MainActivity).apply {
                                    isAllCaps=false
                                    this.text=path
                                    setOnClickListener {
                                        search.setQuery(text.substringBeforeLast(':')+":"+path+" ",false)
                                    }
                                })
                            }
                    }
                    removeCallbacks(reload); postDelayed(reload,220); return true
                }
            })
        }
        filters.flex(search)
        star=CheckBox(this).apply { text="星标"; setOnCheckedChangeListener { _,_ -> reload.run() } }
        filters.addView(star)
        layout.addView(filters)
        layout.addView(HorizontalScrollView(this).apply { addView(suggestions) })
        val shortcuts=row()
        for (option in listOf("全部","未贴标","有备注")) shortcuts.flex(Button(this).apply {
            text=option
            setOnClickListener {
                if (!busy) {
                    if (option=="全部") periodText=""
                    selectFilter(if (option=="全部") "" else option)
                }
            }
        })
        filterButton=Button(this).apply {
            text="标签"
            isAllCaps=false
            setSingleLine()
            ellipsize=android.text.TextUtils.TruncateAt.END
            setOnClickListener {
                if (busy) return@setOnClickListener
                labelCenter()
            }
        }
        shortcuts.flex(filterButton)
        periodButton=tool(android.R.drawable.ic_menu_today,"时间标签") { choosePeriod() }
        shortcuts.addView(periodButton)
        layout.addView(shortcuts)
        progress=ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal).apply { isIndeterminate=true }
        layout.addView(progress,-1,dp(4))
        val body=FrameLayout(this)
        list=ListView(this)
        body.addView(list)
        val empty=column().apply { gravity=Gravity.CENTER }
        val emptyLabel=TextView(this).apply { textSize=17f; gravity=Gravity.CENTER }
        empty.addView(emptyLabel)
        empty.addView(Button(this).apply { text="添加本机文件或目录"; setOnClickListener { if (!busy) pick() } })
        empty.addView(Button(this).apply { text="连接 Nextcloud"; setOnClickListener { if (!busy) connect() } })
        body.addView(empty)
        list.emptyView=empty
        list.adapter=object: BaseAdapter() {
            override fun getCount()=items.size
            override fun getItem(position: Int)=items[position]
            override fun getItemId(position: Int)=position.toLong()
            override fun getViewTypeCount()=2
            override fun getItemViewType(position: Int)=if (selectionMode) 1 else 0
            override fun getView(position: Int, recycled: View?, parent: ViewGroup): View {
                val entry=getItem(position)
                val layoutId=if (selectionMode) android.R.layout.simple_list_item_multiple_choice
                    else android.R.layout.simple_list_item_2
                val view=recycled ?: layoutInflater.inflate(layoutId,parent,false)
                view.findViewById<TextView>(android.R.id.text1).apply {
                    text=(if (entry.star) "★  " else "") + entry.title
                    textSize=16f; maxLines=2
                }
                if (selectionMode) {
                    (view as CheckedTextView).isChecked=list.isItemChecked(position)
                    return view
                }
                view.findViewById<TextView>(android.R.id.text2).apply {
                    val details=android.text.SpannableStringBuilder()
                    for (name in entry.tags + entry.inherited) {
                        if (details.isNotEmpty()) details.append("  ")
                        details.append(swatch(catalog[name]?.color ?: "blue")).append(" #").append(name)
                    }
                    for (part in listOf(entry.folder,entry.note)) if (part.isNotBlank()) {
                        if (details.isNotEmpty()) details.append("  ·  ")
                        details.append(part)
                    }
                    text=if (details.isEmpty()) "未贴标签" else details
                    maxLines=2; textSize=13f
                }
                return view
            }
        }
        list.setOnItemLongClickListener { _,_,index,_ ->
            if (!busy && !scanning) {
                if (!selectionMode) {
                    selectionMode=true
                    previousBeforeSelection=previous.isEnabled
                    nextBeforeSelection=next.isEnabled
                    previous.isEnabled=false
                    next.isEnabled=false
                    list.choiceMode=ListView.CHOICE_MODE_MULTIPLE
                    (list.adapter as BaseAdapter).notifyDataSetChanged()
                    list.setItemChecked(index,true)
                    updateSelectionPanel()
                }
            }
            true
        }
        list.setOnItemClickListener { _,_,index,_ ->
            if (selectionMode) updateSelectionPanel()
            else if (scanning) message("扫描完成后可编辑") else if (!busy) edit(items[index])
        }
        layout.addView(body,LinearLayout.LayoutParams(-1,0,1f))
        selectionPanel=HorizontalScrollView(this).apply {
            visibility=View.GONE
            isHorizontalScrollBarEnabled=false
            addView(row().apply {
                setPadding(0,dp(4),0,dp(4))
                selectionCount=TextView(this@MainActivity).apply {
                    textSize=13f
                    setTextColor(0xff007d70.toInt())
                    gravity=Gravity.CENTER_VERTICAL
                    setPadding(dp(8),0,dp(8),0)
                }
                addView(selectionCount)
                addView(Button(this@MainActivity).apply {
                    text="整理"
                    setOnClickListener { batchTag(selectedEntries()) }
                })
                addView(Button(this@MainActivity).apply {
                    text="AI 推荐"
                    setOnClickListener {
                        val chosen=selectedEntries()
                        exitSelection()
                        aiBatch(chosen)
                    }
                })
                addView(Button(this@MainActivity).apply {
                    text="全选本页"
                    setOnClickListener {
                        val checked=!items.indices.all { list.isItemChecked(it) }
                        items.indices.forEach { list.setItemChecked(it,checked) }
                        updateSelectionPanel()
                    }
                })
                addView(Button(this@MainActivity).apply {
                    text="退出"
                    setOnClickListener { exitSelection() }
                })
            })
        }
        layout.addView(selectionPanel)
        val footer=row()
        status=TextView(this).apply { textSize=13f; maxLines=2; setOnClickListener { if (!busy) settings() } }
        footer.flex(status)
        cancel=Button(this).apply {
            text="取消"
            visibility=View.GONE
            setOnClickListener {
                isEnabled=false
                status.text="正在取消…"
                ScanService.cancel()
            }
        }
        footer.addView(cancel)
        previous=tool(R.drawable.left,"上一页") { page--; refresh() }
        next=tool(R.drawable.right,"下一页") { page++; refresh() }
        footer.addView(previous); footer.addView(next)
        layout.addView(footer)
        val navigation=row().apply {
            setPadding(0,dp(4),0,dp(6))
            for ((title,action) in listOf(
                "文件" to { exitSelection() },
                "标签" to { if (!busy) labelCenter() },
                "任务" to { taskCenter() },
                "设置" to { if (!busy) settings() }
            )) {
                flex(Button(this@MainActivity).apply {
                    text=title
                    isAllCaps=false
                    setOnClickListener { action() }
                })
            }
        }
        layout.addView(navigation)
        setContentView(layout)
        layout.isFocusableInTouchMode=true
        layout.requestFocus()
        emptyLabel.text="暂无匹配文件"
        val incoming = if (state==null) runCatching { sharedFiles(intent) }.getOrDefault(emptyList()) else emptyList()
        if (ScanService.current!=null) {
            if (incoming.isNotEmpty()) message("请在扫描完成后重新分享")
        } else if (incoming.isEmpty()) {
            refresh()
            if (state==null) taskCenter(true)
        } else {
            AlertDialog.Builder(this).setTitle("导入 ${incoming.size} 个文件？")
                .setMessage("副本保存在本机分享收件箱，不上传到 Nextcloud。")
                .setPositiveButton("导入") { _,_ ->
                    account="local"
                    refresh { documents.importShared(incoming,it) }
                }.setNegativeButton("取消") { _,_ -> finish() }.setOnCancelListener { finish() }.show()
        }
    }

    private fun selectedEntries(): List<Entry> = items.filterIndexed { index,_ -> list.isItemChecked(index) }

    private fun updateSelectionPanel() {
        if (!selectionMode) return
        val count=selectedEntries().size
        selectionCount.text="已选 $count 项"
        if (count==0) exitSelection() else selectionPanel.visibility=View.VISIBLE
    }

    private fun exitSelection() {
        if (!selectionMode) return
        selectionMode=false
        list.choiceMode=ListView.CHOICE_MODE_NONE
        list.clearChoices()
        previous.isEnabled=previousBeforeSelection
        next.isEnabled=nextBeforeSelection
        selectionPanel.visibility=View.GONE
        (list.adapter as? BaseAdapter)?.notifyDataSetChanged()
    }

    private fun taskCenter(onlyPending: Boolean=false) {
        val selected=account
        worker.execute {
            val saved=runCatching { Library(applicationContext,selected).use { it.scanCheckpoint() } }.getOrNull()
            val pending=prefs.getBoolean("pending.$selected",false)
            val client=if (selected!="local" && prefs.getString("autoAccount",null)==selected)
                runCatching { SyncCredentials.load(applicationContext) }.getOrNull()?.takeIf { it.account==selected }
                else null
            runOnUiThread {
                if (isDestroyed || isFinishing || selected!=account) return@runOnUiThread
                val resume=!scanning && (saved!=null || pending)
                if (onlyPending && !resume) return@runOnUiThread
                val last=prefs.getLong("success.$account",0)
                val time=if (last==0L) "暂无" else java.text.DateFormat.getDateTimeInstance().format(java.util.Date(last))
                val state=when {
                    scanning -> status.text.toString()
                    saved!=null -> "已暂存 ${saved.files} 个文件，当前未完成的目录将重新读取"
                    pending -> "Nextcloud 同步尚未完成"
                    else -> "当前没有运行中的扫描"
                }
                val box=AlertDialog.Builder(this).setTitle(if (resume) "发现未完成的任务" else "任务")
                    .setMessage("$state\n最近成功扫描 · $time")
                    .setNegativeButton("关闭",null)
                if (resume) {
                    val session=cloud?.takeIf { it.account==selected } ?: client
                    box.setPositiveButton(if (selected!="local" && session==null) "重新连接" else "继续") { _,_ ->
                        if (selected!=account || scanning) return@setPositiveButton
                        when {
                            selected=="local" -> scan(ScanTask(tree=Uri.parse(checkNotNull(saved).source)))
                            session!=null -> scan(ScanTask(cloud=session,create=session.journal==defaultJournal(session.root),
                                force=prefs.getBoolean("force.$selected",false)))
                            else -> connect()
                        }
                    }
                    box.setNeutralButton("放弃进度") { _,_ ->
                        worker.execute {
                            if (scanLock.tryLock()) try {
                                Library(applicationContext,selected).use { it.discardScan(saved?.source ?: selected) }
                                prefs.edit().remove("pending.$selected").remove("force.$selected").apply()
                            } finally { scanLock.unlock() }
                            else runOnUiThread { message("扫描正在运行") }
                        }
                    }
                } else box.setNeutralButton(if (scanning) "取消扫描" else "打开设置") { _,_ ->
                    if (scanning) ScanService.cancel() else settings()
                }
                box.show()
            }
        }
    }

    private fun pick() {
        if (scanning) return message("扫描完成后可添加文件")
        AlertDialog.Builder(this).setTitle("添加到本机").setItems(arrayOf("选择文件","选择目录")) { _,index ->
            if (index==0) startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                type="*/*"; addCategory(Intent.CATEGORY_OPENABLE); putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true)
            },1) else startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE),3)
        }.show()
    }

    private fun chooseDirectory(parent: String, choose: (String)->Unit={ directory=it; reload.run() }) {
        val selected=account
        val loading=AlertDialog.Builder(this).setMessage("读取目录…").setNegativeButton("取消",null).show()
        worker.execute {
            val result=runCatching { Library(applicationContext,selected).use { it.directories(parent) } }
            runOnUiThread {
                if (isDestroyed || isFinishing || !loading.isShowing) return@runOnUiThread
                loading.dismiss()
                if (selected!=account) return@runOnUiThread
                val paths=result.getOrElse { message("无法读取目录"); return@runOnUiThread }
                val picker=AlertDialog.Builder(this).setTitle(folderLabel(parent).ifEmpty { "全部目录" })
                    .setNegativeButton("取消",null)
                    .setPositiveButton(if (parent.isEmpty()) "全部目录" else "选此目录") { _,_ ->
                        choose(parent)
                    }
                if (parent.isNotEmpty()) picker.setNeutralButton("上一级") { _,_ ->
                    chooseDirectory(if (selected=="local" && parent.count { it=='/' }<=1) "" else parent.substringBeforeLast('/',""),choose)
                }
                if (paths.isEmpty()) picker.setMessage("暂无子目录")
                else picker.setItems(paths.map { it.substringAfterLast('/') }.toTypedArray()) { _,index -> chooseDirectory(paths[index],choose) }
                picker.show()
            }
        }
    }

    private fun batchPicker(index: Int) {
        val rows=items
        val selected=BooleanArray(rows.size) { it==index }
        val picker=AlertDialog.Builder(this).setTitle("选择文件 · 本页")
            .setMultiChoiceItems(rows.map { listOf(it.folder,it.title).filter(String::isNotEmpty).joinToString("/") }.toTypedArray(),selected) { _,position,checked ->
                selected[position]=checked
            }.setPositiveButton("下一步") { _,_ ->
                val chosen=rows.filterIndexed { position,_ -> selected[position] }
                if (chosen.isEmpty()) message("未选择文件") else batchTag(chosen)
            }.setNeutralButton("全选本页",null).setNegativeButton("取消",null).show()
        val toggle=picker.getButton(AlertDialog.BUTTON_NEUTRAL)
        toggle.setOnClickListener {
            val checked=!selected.all { it }
            selected.fill(checked)
            selected.indices.forEach { picker.listView.setItemChecked(it,checked) }
            toggle.text=if (checked) "取消全选" else "全选本页"
        }
    }

    private fun batchTag(chosen: List<Entry>) {
        if (chosen.isEmpty()) return message("请先选择文件")
        val fields=form()
        val ai=Button(this).apply { text="AI 推荐标签" }
        fields.addView(ai)
        val input=field(fields,"新标签名称（可选）")
        val picked=linkedSetOf<String>()
        val summary=TextView(this).apply { textSize=12f }
        fun updateSummary() {
            summary.text=if (picked.isEmpty()) "尚未选择已有标签" else "已选择："+picked.joinToString("、")
        }
        updateSummary()
        fields.addView(summary)
        if (labels.isNotEmpty()) fields.addView(Button(this).apply {
            text="选择已有标签（可多选）"
            setOnClickListener {
                val available=labels.sortedBy { catalog[it]?.fullPath }
                val checked=BooleanArray(available.size) { available[it] in picked }
                val names=available.map { name ->
                    val record=catalog[name]
                    listOf(record?.group?.takeIf { it.isNotBlank() },name).filterNotNull().joinToString(" · ")
                }
                AlertDialog.Builder(this@MainActivity).setTitle("选择已有标签")
                    .setMultiChoiceItems(names.toTypedArray(),checked) { _,index,value ->
                        checked[index]=value
                    }.setPositiveButton("确定") { _,_ ->
                        picked.clear()
                        available.filterIndexedTo(picked) { index,_ -> checked[index] }
                        updateSummary()
                    }
                    .setNegativeButton("取消",null).show()
            }
        })
        val box=dialog("已选 ${chosen.size} 个文件",fields).setPositiveButton("添加标签",null)
            .setNeutralButton("移除手动标签",null).show()
        ai.setOnClickListener { box.dismiss(); aiBatch(chosen) }
        fun submit(add: Boolean) {
            val name=input.text.toString().trim()
            if (name.isNotEmpty() && name.length !in 1..120) { input.error="请输入 1 到 120 个字符"; return }
            val names=if (name.isEmpty()) picked.toSet() else picked + name
            if (names.isEmpty()) { input.error="请选择已有标签或填写新标签"; return }
            if (busy || scanning) return message("请稍后重试")
            val affected=chosen.filter { entry -> names.any { (it in entry.tags)!=add } }
            if (affected.isEmpty()) return message("没有需要更改的标签")
            val verb=if (add) "添加" else "移除"
            val source=account
            AlertDialog.Builder(this).setTitle("预览 · 共 ${affected.size} 个文件")
                .setMessage(verb+"手动标签\n"+names.joinToString("、")+"\n\n"+
                    affected.joinToString("\n",limit=6,truncated="…") { it.path })
                .setNegativeButton("返回修改",null)
                .setPositiveButton("确认$verb") { _,_ ->
                    if (busy || scanning || account!=source || !selectionMode) {
                        box.dismiss()
                        message("文件列表已刷新，请重新选择")
                    } else {
                        box.dismiss()
                        refresh { it.batch(chosen,names,add) }
                    }
                }.show()
        }
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener { submit(true) }
        box.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener { submit(false) }
    }

    private fun selectFilter(value: String, tag: String?=null) {
        filter=value
        label=tag
        reload.run()
    }

    private fun choosePeriod() {
        val form=form()
        val input=field(form,"年、月、日或起止日期",periodText)
        input.hint="2026-12 或 2026-12-01至2026-12-23"
        val today=java.time.LocalDate.now()
        val quick=row()
        listOf("今年" to today.year.toString(),"本月" to java.time.YearMonth.from(today).toString(),
               "今天" to today.toString()).forEach { (title,value) ->
            quick.flex(Button(this).apply {
                text=title
                setOnClickListener { input.setText(value) }
            })
        }
        form.addView(quick)
        val box=dialog("时间标签", form).setPositiveButton("筛选",null)
            .setNeutralButton("清除") { _,_ -> periodText=""; reload.run() }.show()
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val value=input.text.toString().trim()
            if (TagPeriod.parse(value)==null) input.error="日期无效或起止顺序有误"
            else {
                periodText=value
                box.dismiss()
                reload.run()
            }
        }
    }

    private fun scan(task: ScanTask) {
        if (scanning) return
        try { ScanService.start(this,task) } catch (failure: Exception) {
            message("无法启动后台扫描，请返回应用后重试")
            refresh()
            return
        }
        if (android.os.Build.VERSION.SDK_INT>=33 && !prefs.getBoolean("notificationAsked",false) &&
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)!=android.content.pm.PackageManager.PERMISSION_GRANTED) {
            prefs.edit().putBoolean("notificationAsked",true).apply()
            requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS),15)
        }
    }

    private fun showScan(task: ScanTask) {
        val starting=!scanning
        scanning=!task.finished
        if (starting || task.finished) {
            if (account!=task.account) { page=0; items=emptyList(); (list.adapter as BaseAdapter).notifyDataSetChanged() }
            account=task.account
            cloud=task.cloud
            cancel.visibility=if (scanning) View.VISIBLE else View.GONE
            cancel.isEnabled=!task.signal.isCanceled
            add.isEnabled=!scanning
            sync.isEnabled=!scanning
            if (task.finished) ScanService.consume(task)
            if (busy) refreshPending=true else refresh()
        }
        if (scanning) status.text=if (task.signal.isCanceled) "正在取消…" else task.text
        else if (task.error!=null && task.cloud!=null && !task.signal.isCanceled && !isFinishing) {
            AlertDialog.Builder(this).setTitle("Nextcloud 同步失败").setMessage(task.error)
                .setPositiveButton("修改设置") { _,_ -> connect() }.setNegativeButton("关闭",null).show()
        } else message(task.error ?: "资料库已更新")
    }

    private fun refreshTrees() = scan(ScanTask())

    private fun refresh(action: ((Library) -> Unit)? = null) {
        if (busy) return
        exitSelection()
        busy=true
        progress.visibility=View.VISIBLE
        val query=search.query.toString()
        val starred=star.isChecked
        val offset=page*100
        val selected=account
        val selectedFilter=filter
        if (directoryAccount!=selected) { directoryAccount=selected; directory=""; periodText="" }
        val period=TagPeriod.parse(periodText)
        periodButton.contentDescription=if (period==null) "时间标签" else "时间标签 · $periodText"
        periodButton.tooltipText=periodButton.contentDescription
        if (period!=null) periodButton.setColorFilter(0xff007d70.toInt()) else periodButton.clearColorFilter()
        val scope=directory
        val tag=label
        filterButton.text=tag?.let { "#$it" } ?: "标签"
        val local=selected=="local"
        add.visibility=if (local) View.VISIBLE else View.GONE
        sync.visibility=if (local && prefs.getStringSet("trees",emptySet()).orEmpty().isEmpty()) View.GONE else View.VISIBLE
        val source=if (local) "本机" else if (cloud==null) "Nextcloud 离线" else "Nextcloud"
        if (!scanning) status.text="$source · 处理中"
        worker.execute {
            var error: String?=null
            var pending=0
            var folders=emptyMap<String,Set<String>>()
            var available=emptyMap<String,Label>()
            val result=runCatching {
                Library(applicationContext,selected).use { library ->
                    try { action?.invoke(library) } catch (failure: Exception) {
                        error=failure.message ?: "操作失败"
                    }
                    pending=library.pending()
                    folders=library.folders()
                    available=library.catalog().associateBy { it.name }
                    library.search(query,starred,offset,selectedFilter,tag,scope,period,available.values,folders)
                }
            }
            runOnUiThread {
                if (isDestroyed) return@runOnUiThread
                busy=false
                if (refreshPending) { refreshPending=false; refresh(); return@runOnUiThread }
                catalog=available
                rules=folders
                if (!scanning) progress.visibility=View.INVISIBLE
                error?.let { message(it) }
                if (query!=search.query.toString() || star.isChecked!=starred) { reload.run(); return@runOnUiThread }
                val rows=result.getOrElse { message("无法读取本机索引"); emptyList() }
                if (rows.isEmpty() && page>0) { page--; refresh(); return@runOnUiThread }
                items=rows.take(100)
                (list.adapter as BaseAdapter).notifyDataSetChanged()
                list.setSelection(0)
                previous.isEnabled=page>0
                next.isEnabled=rows.size>100
                if (!scanning) status.text=listOf(source,scope.substringAfterLast('/'),selectedFilter,periodText,tag?.let { "#$it" }.orEmpty(),"第 ${page+1} 页",
                    if (pending>0) "$pending 批待同步" else "").filter { it.isNotBlank() }.joinToString(" · ")
            }
        }
    }

    private fun swatch(key: String)=android.text.SpannableString("●").apply {
        val color=android.graphics.Color.parseColor(palette[key] ?: palette.getValue("blue"))
        setSpan(android.text.style.ForegroundColorSpan(color),0,1,android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
    }

    private fun ranked(related: String?) {
        val selected=account
        worker.execute {
            val result=runCatching { Library(applicationContext,selected).use { it.counts(related) } }
            runOnUiThread {
                if (isFinishing || isDestroyed || selected!=account) return@runOnUiThread
                val counts=result.getOrElse { message("无法读取标签统计"); return@runOnUiThread }
                val records=catalog.values.filter { related==null || it.name in counts }
                    .sortedByDescending { counts[it.name] ?: 0 }
                if (records.isEmpty()) { message("暂无关联标签"); return@runOnUiThread }
                AlertDialog.Builder(this).setTitle(if (related==null) "平铺 · 手动贴标次数" else "与 #$related 同时出现")
                    .setItems(records.map { it.fullPath+"  ·  "+(counts[it.name] ?: 0) }.toTypedArray()) { _,i ->
                        val record=records[i]
                        if (related==null) selectFilter("",record.name)
                        else {
                            search.setQuery("tag:"+record.fullPath,false)
                            selectFilter("",related)
                        }
                    }.setNegativeButton("返回") { _,_ -> labelCenter() }.show()
            }
        }
    }

    private fun savedQueries() {
        val key="queries.$account"
        val queries=prefs.getStringSet(key,emptySet()).orEmpty().sorted()
        val current=search.query.toString().trim()
        val box=AlertDialog.Builder(this).setTitle("保存的搜索")
            .setItems(queries.toTypedArray()) { _,i ->
                search.setQuery(queries[i],false)
                selectFilter("")
            }.setNegativeButton("关闭",null)
        if (current.isNotEmpty()) box.setPositiveButton("保存当前搜索") { _,_ ->
            prefs.edit().putStringSet(key,queries.toSet()+current).apply()
            message("搜索已保存")
        }
        if (queries.isEmpty() && current.isEmpty()) box.setMessage("暂无保存的搜索")
        if (queries.isNotEmpty()) box.setNeutralButton("删除…") { _,_ ->
            AlertDialog.Builder(this).setTitle("删除搜索").setItems(queries.toTypedArray()) { _,i ->
                prefs.edit().putStringSet(key,queries.toSet()-queries[i]).apply()
            }.show()
        }
        box.show()
    }

    private fun moveTags() {
        val records=catalog.values.toList()
        val selected=BooleanArray(records.size)
        AlertDialog.Builder(this).setTitle("批量移动标签").setMultiChoiceItems(records.map { it.fullPath }.toTypedArray(),selected) { _,i,on -> selected[i]=on }
            .setNegativeButton("取消",null).setPositiveButton("下一步") { _,_ ->
                val chosen=records.filterIndexed { i,_ -> selected[i] }
                if (chosen.size !in 1..100) { message("请选择 1 到 100 个标签"); return@setPositiveButton }
                val fields=form()
                val path=field(fields,"目标分组（留空移至根层）")
                dialog("移动 ${chosen.size} 个标签",fields).setPositiveButton("移动") { _,_ ->
                    val group=path.text.toString().trim()
                    refresh { it.moveLabels(chosen,group) }
                }.show()
            }.show()
    }

    private fun conflictHistory() {
        val target=account
        worker.execute {
            val result=runCatching { Library(applicationContext,target).use { it.conflicts() } }
            runOnUiThread {
                if (isDestroyed || target!=account) return@runOnUiThread
                val rows=result.getOrElse { message("读取失败"); return@runOnUiThread }
                if (rows.isEmpty()) { message("没有备注冲突"); return@runOnUiThread }
                AlertDialog.Builder(this).setTitle("备注冲突 · 被覆盖的版本")
                    .setItems(rows.map { it.first }.toTypedArray()) { _,i ->
                        val view=TextView(this).apply { text=rows[i].second.ifEmpty { "（已清空）" }; setTextIsSelectable(true) }
                        dialog(rows[i].first,view).show()
                    }.setNeutralButton("清空记录") { _,_ ->
                        AlertDialog.Builder(this).setMessage("永久清除本机冲突副本？").setPositiveButton("清除") { _,_ ->
                            refresh { it.clearConflicts() }
                        }.setNegativeButton("取消",null).show()
                    }.setNegativeButton("关闭",null).show()
            }
        }
    }

    private fun labelCenter(parent: String="") {
        val prefix=if (parent.isEmpty()) "" else "$parent/"
        val grouped=catalog.values.groupBy { record ->
            record.group.split('/').map { it.trim() }.filter { it.isNotEmpty() }.joinToString("/")
        }
        val children=grouped.keys.filter { it.startsWith(prefix) && it!=parent }
            .map { it.removePrefix(prefix).substringBefore('/') }.distinct().sorted()
        val records=grouped[parent].orEmpty()
        val names=records.map { record ->
            android.text.SpannableStringBuilder().append(swatch(record.color)).append("  ")
                .append(if (record.group.isBlank()) "" else "${record.group} · ").append(record.name)
        }.toTypedArray<CharSequence>()
        val builder=AlertDialog.Builder(this).setTitle(parent.ifEmpty { "标签中心" })
        if (parent.isEmpty()) builder.setNegativeButton("关闭",null)
        else builder.setNegativeButton("上一级") { _,_ -> labelCenter(parent.substringBeforeLast('/',"")) }
        val actions=linkedMapOf<String,()->Unit>()
        if (parent.isEmpty()) {
            actions["平铺 · 按使用次数"]={ ranked(null) }
            actions["保存的搜索"]={ savedQueries() }
            if (!scanning && catalog.isNotEmpty()) actions["批量移动标签"]={ moveTags() }
            if (account!="local") actions["备注冲突记录"]={ conflictHistory() }
            label?.let { name -> actions["关联标签 · #$name"]={ ranked(name) } }
        } else if (' ' !in parent) actions["查看整个分组"]={
            search.setQuery("tag:$parent",false)
            selectFilter("")
        }
        val entries=actions.keys.toMutableList<CharSequence>()
        entries.addAll(children.map { "▸  $it" })
        entries.addAll(names)
        if (entries.isEmpty()) builder.setMessage("暂无标签")
        else builder.setItems(entries.toTypedArray()) { _,position ->
            val index=position-actions.size
            if (index<0) { actions.values.elementAt(position)(); return@setItems }
            if (index<children.size) labelCenter(prefix+children[index])
            else selectFilter("",records[index-children.size].name)
        }
        if (!scanning) {
            builder.setPositiveButton("新建") { _,_ -> editLabel(null,parent) }
            if (records.isNotEmpty()) builder.setNeutralButton("编辑") { _,_ ->
                AlertDialog.Builder(this).setTitle("编辑标签").setItems(names) { _,index ->
                    editLabel(records[index])
                }.show()
            }
        }
        builder.show()
    }

    private fun editLabel(old: Label?,parent: String="") {
        val fields=form()
        val name=field(fields,"标签名称",old?.name.orEmpty())
        name.isEnabled=old==null || account=="local"
        val group=field(fields,"多级分组",old?.group ?: parent).apply { hint="工作/公文/年度" }
        val aliases=field(fields,"别名（逗号分隔）",old?.aliases.orEmpty())
        val colors=palette.keys.toList()
        val choices=colors.zip(listOf("蓝","绿","橙","紫","红","灰","黑")).map { (key,title) ->
            android.text.SpannableStringBuilder().append(swatch(key)).append("  ").append(title)
        }
        val color=Spinner(this).apply {
            adapter=ArrayAdapter(this@MainActivity,android.R.layout.simple_spinner_item,choices).apply {
                setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
            }
            setSelection(colors.indexOf(old?.color).coerceAtLeast(0))
        }
        fields.addView(TextView(this).apply { text="颜色" })
        fields.addView(color)
        val box=dialog(if (old==null) "新建标签" else "编辑标签",fields).setPositiveButton("保存",null).show()
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val title=name.text.toString().trim()
            if (title.length !in 1..120) { name.error="请输入 1 到 120 个字符"; return@setOnClickListener }
            if (title!=old?.name && title in catalog) { name.error="该标签已存在"; return@setOnClickListener }
            if (busy || scanning) return@setOnClickListener message("请稍后重试")
            val updated=Label(title,group.text.toString().trim(),colors[color.selectedItemPosition],aliases.text.toString().trim())
            box.dismiss()
            if (old!=null && label==old.name) label=title
            refresh { it.saveLabel(old,updated) }
        }
    }

    private var apiKey=""
    private val modelWorker=Executors.newSingleThreadExecutor()
    private var modelCall: okhttp3.Call?=null

    private fun aiQuickStart() {
        AlertDialog.Builder(this).setTitle("AI 快速开始")
            .setMessage("第一次使用只需要配置 New API，MCP 可以暂时留空。\n\n"
                + "1. 先建立 2 至 5 个已有标签，例如「会议纪要」「发票」。\n"
                + "2. 填写可信的 New API 基址和本次密钥，刷新并选择聊天模型。\n"
                + "3. 轻点文件后点「AI 推荐」。处理多个文件可在资料库菜单点「AI 推荐标签」。\n"
                + "4. 确认发送，勾选建议，点「添加」，最后点「保存」。\n\n"
                + "AI 只从已有标签中选择，不会自动创建标签。")
            .setPositiveButton("配置 New API") { _,_ -> apiSettings() }
            .setNeutralButton("查看教程") { _,_ -> tutorial() }
            .setNegativeButton("关闭",null).show()
    }

    private fun apiSettings(afterSave: (()->Unit)?=null) {
        val form=form()
        val base=field(form,"New API 基址",prefs.getString("apiBase",defaultGateway).orEmpty())
        val secret=field(form,"密钥（仅本次会话）",apiKey).apply {
            inputType=InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSaveEnabled=false
            importantForAutofill=View.IMPORTANT_FOR_AUTOFILL_NO
        }
        val model=field(form,"模型名称",prefs.getString("apiModel","").orEmpty())
        val actions=row()
        val refresh=Button(this).apply { text="刷新模型" }
        val choose=Button(this).apply { text="选择模型"; isEnabled=false }
        actions.flex(refresh)
        actions.flex(choose)
        form.addView(actions)
        val feedback=TextView(this)
        form.addView(feedback)
        val box=dialog("模型设置",form).setPositiveButton("保存",null).show()
        var names=emptyList<String>()
        fun cancelLoading() {
            modelCall?.cancel()
            modelCall=null
            feedback.text=""
            names=emptyList()
            choose.isEnabled=false
        }
        val load=Runnable {
            cancelLoading()
            val call=runCatching { modelRequest(base.text.toString(),secret.text.toString().trim()) }.getOrNull()
            if (call==null) {
                feedback.text="请核对 HTTPS 基址和密钥"
            } else {
                feedback.text="正在获取模型…"
                modelCall=call
                modelWorker.execute {
                    val result=runCatching { readModels(call) }
                    runOnUiThread {
                        if (isDestroyed || !box.isShowing || modelCall!==call) return@runOnUiThread
                        modelCall=null
                        names=result.getOrDefault(emptyList())
                        choose.isEnabled=names.isNotEmpty()
                        feedback.text=if (names.isEmpty()) "未能获取模型，可检查密钥或手填名称"
                                      else "可用模型 · ${names.size}"
                        if (names.size==1 && model.text.isBlank()) model.setText(names.first())
                    }
                }
            }
        }
        fun watch(field: EditText, changed: ()->Unit) {
            field.addTextChangedListener(object: android.text.TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
                override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
                override fun afterTextChanged(s: android.text.Editable?) {
                    refresh.removeCallbacks(load)
                    cancelLoading()
                    changed()
                }
            })
        }
        watch(base) { secret.text.clear(); model.text.clear() }
        watch(secret) {
            if (secret.text.isNotBlank() && base.text.isNotBlank()) refresh.postDelayed(load,750)
        }
        refresh.setOnClickListener { refresh.removeCallbacks(load); load.run() }
        choose.setOnClickListener {
            AlertDialog.Builder(this).setTitle("选择模型").setItems(names.toTypedArray()) { _, i ->
                model.setText(names[i])
            }.show()
        }
        box.setOnDismissListener { refresh.removeCallbacks(load); cancelLoading() }
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val url=base.text.toString().trim()
            if (url.isNotEmpty() && runCatching { apiUrl(url) }.isFailure) {
                base.error="请使用不含凭据和参数的 HTTPS 地址"
            } else if (url.isEmpty() && secret.text.isNotBlank()) {
                base.error="请填写基址"
            } else {
                apiKey=secret.text.toString().trim()
                prefs.edit().putString("apiBase",url).putString("apiModel",model.text.toString().trim()).apply()
                box.dismiss()
                if (afterSave!=null) {
                    if (url.isEmpty() || apiKey.isEmpty() || model.text.isBlank()) message("请填写基址、密钥和聊天模型")
                    else afterSave()
                }
            }
        }
    }

    private fun recommend(entry: Entry,tags: EditText,note: String,remote: Boolean) {
        val key=apiKey
        val base=prefs.getString("apiBase",defaultGateway).orEmpty()
        val model=prefs.getString("apiModel","").orEmpty()
        if (remote && (key.isBlank() || base.isBlank() || model.isBlank()))
            return apiSettings { if (tags.isAttachedToWindow) recommend(entry,tags,note,true) }
        val skip=tags.text.lines().map { it.trim() }.toSet()+entry.inherited
        val labels=catalog.values
        fun request() {
            val progress=AlertDialog.Builder(this).setMessage("正在推荐…").setNegativeButton("关闭",null).show()
            worker.execute {
                val result=runCatching {
                    val ranked=candidates(entry.title,note.take(1200),labels.filter { it.name !in skip })
                    if (remote) suggestRemote(base,model,key,entry.title,note,ranked.take(80).map { it.first })
                    else ranked.filter { it.second>0 }.take(8).map { it.first }
                }
                runOnUiThread {
                    if (isDestroyed || !progress.isShowing || !tags.isAttachedToWindow) return@runOnUiThread
                    progress.dismiss()
                    val names=result.getOrElse { message("推荐失败，请检查模型设置和网络"); return@runOnUiThread }
                    if (names.isEmpty()) { message("没有匹配的已有标签"); return@runOnUiThread }
                    val chosen=BooleanArray(names.size)
                    AlertDialog.Builder(this).setTitle("推荐标签").setMultiChoiceItems(names.toTypedArray(),chosen) { _,i,on -> chosen[i]=on }
                        .setPositiveButton("添加") { _,_ ->
                            tags.setText((tags.text.lines()+names.filterIndexed { i,_ -> chosen[i] }).filter { it.isNotBlank() }.distinct().joinToString("\n"))
                        }.setNegativeButton("取消",null).show()
                }
            }
        }
        if (!remote) request() else AlertDialog.Builder(this).setTitle("发送至 $base？")
            .setMessage("模型 $model 将收到文件名、备注前 1200 字和最多 80 个候选标签名。")
            .setPositiveButton("发送") { _,_ -> request() }.setNegativeButton("取消",null).show()
    }

    private var preparing: CancellationSignal?=null
    private var recommending: RecommendationGateway?=null
    private var activePlan: RecommendationPlan?=null

    private fun discardPlan() {
        val plan=activePlan ?: return
        activePlan=null
        worker.execute { plan.close() }
    }

    private fun aiBatch(chosen: List<Entry>?=null) {
        if (busy || scanning || activePlan!=null) return message("请等待当前任务结束")
        if (catalog.isEmpty()) {
            AlertDialog.Builder(this).setTitle("先创建供 AI 选择的标签")
                .setPositiveButton("新建标签") { _,_ -> editLabel(null) }.setNegativeButton("取消",null).show()
            return
        }
        val base=prefs.getString("apiBase",defaultGateway).orEmpty()
        val model=prefs.getString("apiModel","").orEmpty()
        if (apiKey.isBlank() || base.isBlank() || model.isBlank()) return apiSettings { aiBatch(chosen) }
        val fields=form()
        val options=mutableListOf("当前筛选结果（所有页）","指定文件夹及子文件夹","整个资料库")
        if (chosen!=null) options.add(0,"选中文件 · ${chosen.size}")
        val scope=Spinner(this).apply {
            adapter=ArrayAdapter(this@MainActivity,android.R.layout.simple_spinner_dropdown_item,options)
        }
        fields.addView(scope)
        var dir=directory
        val folder=Button(this).apply {
            text=if (dir.isEmpty()) "选择文件夹" else folderLabel(dir)
            visibility=View.GONE
            setOnClickListener {
                chooseDirectory(dir) {
                    dir=it
                    text=if (dir.isEmpty()) "选择文件夹" else folderLabel(dir)
                    if (dir.isEmpty()) scope.setSelection(options.lastIndex)
                }
            }
        }
        fields.addView(folder)
        scope.onItemSelectedListener=object: AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?,v: View?,position: Int,id: Long) {
                folder.visibility=if (position==options.lastIndex-1) View.VISIBLE else View.GONE
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
        val untagged=CheckBox(this).apply { text="只处理未贴标签的文件" }
        val notes=CheckBox(this).apply { text="同时发送备注前 1200 字" }
        fields.addView(untagged)
        fields.addView(notes)
        val sizes=listOf(1,5,10,20,32)
        val batch=Spinner(this).apply {
            adapter=ArrayAdapter(this@MainActivity,android.R.layout.simple_spinner_dropdown_item,
                sizes.map { "每次最多 $it 个文件 · 逐批发送" })
            setSelection(2)
        }
        fields.addView(batch)
        val box=dialog("AI 推荐标签",fields).setPositiveButton("下一步",null).show()
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val index=scope.selectedItemPosition
            val kind=options.lastIndex-index
            if (kind==1 && dir.isEmpty()) {
                folder.performClick()
                return@setOnClickListener
            }
            val filterScope=when (kind) {
                2 -> FileScope(search.query.toString(),star.isChecked,filter,label,directory,TagPeriod.parse(periodText))
                1 -> FileScope(directory=dir)
                else -> FileScope()
            }
            val title=options[index]+(if (kind==1) " · "+folderLabel(dir) else "")+
                (if (untagged.isChecked) " · 仅未贴标签" else "")
            box.dismiss()
            prepareAi(title,filterScope.copy(untagged=untagged.isChecked),chosen.takeIf { kind==3 },
                sizes[batch.selectedItemPosition],notes.isChecked,base,model)
        }
    }

    private fun prepareAi(title: String,scope: FileScope,chosen: List<Entry>?,batch: Int,
                          notes: Boolean,base: String,model: String) {
        val selected=account
        val labels=catalog
        val signal=CancellationSignal()
        preparing=signal
        val loading=AlertDialog.Builder(this).setMessage("正在核对文件范围…")
            .setNegativeButton("取消") { _,_ -> signal.cancel() }.setOnCancelListener { signal.cancel() }.show()
        worker.execute {
            val result=runCatching {
                val plan=RecommendationPlan(applicationContext,selected,labels)
                try {
                    Library(applicationContext,selected).use { plan.prepare(it,scope,chosen,signal) }
                    plan
                } catch (error: Exception) { plan.close(); throw error }
            }
            runOnUiThread {
                if (isDestroyed || isFinishing || signal.isCanceled || selected!=account || !loading.isShowing) {
                    result.getOrNull()?.close()
                    return@runOnUiThread
                }
                preparing=null
                loading.dismiss()
                val plan=result.getOrElse { message("读取文件范围失败"); return@runOnUiThread }
                activePlan=plan
                if (plan.count==0) {
                    discardPlan()
                    message("此范围内没有可处理的文件")
                    return@runOnUiThread
                }
                val fields="文件名、每个文件最多 80 个候选标签名"+if (notes) "、备注前 1200 字" else ""
                AlertDialog.Builder(this).setTitle("发送 ${plan.count} 个文件的信息？")
                    .setMessage("$title\n每次最多 $batch 个文件，逐批发送，预计约 ${(plan.count+batch-1)/batch} 次请求。"+
                        "内容较长会拆分，无候选会跳过。\n\n$base\n模型 $model\n$fields\n网关可能转发给上游并产生费用。")
                    .setPositiveButton("发送") { _,_ -> runAi(plan,RecommendationGateway(base,model,apiKey),batch,notes) }
                    .setNegativeButton("取消") { _,_ -> discardPlan() }.setOnCancelListener { discardPlan() }.show()
            }
        }
    }

    private fun runAi(plan: RecommendationPlan,gateway: RecommendationGateway,batch: Int,notes: Boolean) {
        recommending=gateway
        val progress=AlertDialog.Builder(this).setTitle("AI 推荐标签").setMessage("正在准备…")
            .setCancelable(false).setNegativeButton("停止",null).show()
        progress.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener {
            it.isEnabled=false
            gateway.stop()
            progress.setMessage("正在停止，保留已收到的建议…")
        }
        worker.execute {
            val result=runCatching {
                Library(applicationContext,plan.account).use { db ->
                    plan.run(db,gateway,batch,notes) { done,requests ->
                        runOnUiThread {
                            if (progress.isShowing && !gateway.stopped)
                                progress.setMessage("已处理 $done / ${plan.count} 个文件 · 已发 $requests 次请求")
                        }
                    }
                }
            }
            runOnUiThread {
                if (isDestroyed || isFinishing || activePlan!==plan) return@runOnUiThread
                progress.dismiss()
                recommending=null
                val reason=when {
                    result.isFailure -> "任务中断 · "
                    gateway.stopped -> "已停止 · "
                    plan.failures>=3 -> "累计 3 批失败，已停止 · "
                    else -> ""
                }
                val summary="${reason}请求 ${plan.requests} 次 · 建议 ${plan.proposed} 项 · 跳过或异常 ${plan.skipped} 个文件"
                if (plan.proposed==0) {
                    discardPlan()
                    AlertDialog.Builder(this).setTitle("暂无可添加的建议").setMessage(summary)
                        .setPositiveButton("关闭",null).show()
                } else reviewAi(plan,summary)
            }
        }
    }

    private fun reviewAi(plan: RecommendationPlan,summary: String) {
        val selected=java.util.BitSet(plan.proposed)
        var offset=0
        val layout=column().apply { setPadding(dp(12),0,dp(12),0) }
        layout.addView(TextView(this).apply { text=summary })
        val choices=ListView(this).apply { choiceMode=ListView.CHOICE_MODE_MULTIPLE }
        layout.addView(choices,LinearLayout.LayoutParams(-1,dp(280)))
        val actions=row()
        val back=tool(R.drawable.left,"上一页") {}
        val forward=tool(R.drawable.right,"下一页") {}
        val all=Button(this).apply { text="全选所有页" }
        val clear=Button(this).apply { text="清空" }
        actions.addView(back)
        actions.flex(all)
        actions.flex(clear)
        actions.addView(forward)
        layout.addView(actions)
        val dialog=AlertDialog.Builder(this).setTitle("贴标预览").setView(layout)
            .setPositiveButton("应用勾选项",null).setNegativeButton("取消") { _,_ -> discardPlan() }
            .setOnCancelListener { discardPlan() }.show()
        val apply=dialog.getButton(AlertDialog.BUTTON_POSITIVE)
        fun update() {
            val size=selected.cardinality()
            apply.isEnabled=size>0
            dialog.setTitle("第 ${offset/100+1}/${(plan.proposed+99)/100} 页 · 已选 $size 项")
        }
        fun mark() {
            for (i in 0 until choices.count) choices.setItemChecked(i,selected[offset+i])
            update()
        }
        fun loadPage(start: Int) {
            back.isEnabled=false
            forward.isEnabled=false
            worker.execute {
                val page=runCatching { plan.page(start) }
                runOnUiThread {
                    if (!dialog.isShowing || isDestroyed || activePlan!==plan) return@runOnUiThread
                    val rows=page.getOrElse {
                        dialog.dismiss()
                        discardPlan()
                        message("无法读取本次建议，未更改标签")
                        return@runOnUiThread
                    }
                    offset=start
                    choices.clearChoices()
                    choices.adapter=ArrayAdapter(this,android.R.layout.simple_list_item_multiple_choice,
                        rows.map { item ->
                            val path=if (plan.account=="local") item.path.substringAfter('/') else item.path
                            "$path\n#${plan.labels[item.tag]?.fullPath ?: item.tag}"
                        })
                    back.isEnabled=offset>0
                    forward.isEnabled=offset+100<plan.proposed
                    mark()
                }
            }
        }
        back.setOnClickListener { loadPage(offset-100) }
        forward.setOnClickListener { loadPage(offset+100) }
        choices.setOnItemClickListener { _,_,i,_ ->
            selected.set(offset+i,choices.isItemChecked(i))
            update()
        }
        all.setOnClickListener { selected.set(0,plan.proposed); mark() }
        clear.setOnClickListener { selected.clear(); mark() }
        apply.setOnClickListener {
            val hidden=selected.cardinality()-selected.get(offset,offset+choices.count).cardinality()
            val detail=if (hidden>0) "其中 $hidden 项在其他页。" else ""
            AlertDialog.Builder(this).setTitle("确认添加 ${selected.cardinality()} 项标签？")
                .setMessage(detail+if (account!="local") "变更将在同步时发送至云端。" else "保留原有标签、星标和备注。")
                .setNegativeButton("取消",null).setPositiveButton("确认添加") { _,_ ->
                    if (busy || scanning || plan.account!=account) message("资料库忙，请稍后重试")
                    else {
                        dialog.dismiss()
                        activePlan=null
                        page=0
                        refresh { library -> plan.use { it.apply(library,selected::get) } }
                    }
                }.show()
        }
        update()
        loadPage(0)
    }

    private fun tutorial() {
        val text=TextView(this).apply {
            setPadding(dp(22),dp(12),dp(22),dp(16))
            textSize=16f
            setLineSpacing(dp(4).toFloat(),1f)
            setTextIsSelectable(true)
            text=assets.open("help.txt").bufferedReader().use { it.readText() }
        }
        AlertDialog.Builder(this).setTitle("签屿使用教程").setView(ScrollView(this).apply { addView(text) })
            .setPositiveButton("关闭",null).show()
    }

    private fun settings() {
        if (scanning) {
            AlertDialog.Builder(this).setTitle("后台扫描中").setMessage("可切换到其他应用")
                .setPositiveButton("使用教程") { _,_ -> tutorial() }.setNegativeButton("关闭",null).show()
            return
        }
        val saved=prefs.getString("cloud",null)
        val options=mutableListOf("本机文件","连接 Nextcloud…","管理目录标签","后台扫描与状态",
            "AI 推荐标签","AI 快速开始","New API 设置","Nextcloud 自动同步")
        if (saved!=null) options.add("上次的云端资料库（离线）")
        options.add("帮助与使用教程")
        options.add("关于签屿")
        AlertDialog.Builder(this).setTitle("资料库").setItems(options.toTypedArray()) { _,index ->
            if (index==options.lastIndex) {
                updateDialog=showAbout(this,prefs,::saveApk)
            } else if (index==options.lastIndex-1) tutorial() else if (index==1) connect() else if (index==2) {
                val paths=rules.keys.toList()
                if (paths.isEmpty()) message("当前资料库没有目录标签") else {
                    AlertDialog.Builder(this).setTitle("目录标签").setItems(paths.map { folderLabel(it) }.toTypedArray()) { _,position ->
                        folderTags(paths[position])
                    }.show()
                }
            } else if (index==3) {
                val enabled=prefs.getBoolean("backgroundScan",false)
                val last=prefs.getLong("success.$account",0)
                val time=if (last==0L) "暂无" else java.text.DateFormat.getDateTimeInstance().format(java.util.Date(last))
                AlertDialog.Builder(this).setTitle("当前库上次成功 · $time\n本机定时扫描 · "+prefs.getString("lastScan","暂无"))
                    .setMultiChoiceItems(arrayOf("每 6 小时检查本机目录（充电且空闲时）"),booleanArrayOf(enabled)) { _,_,checked ->
                        prefs.edit().putBoolean("backgroundScan",checked).apply()
                        BackgroundScanWorker.setEnabled(this,checked)
                        message(if (checked) "已启用后台扫描" else "已关闭后台扫描")
                    }.setPositiveButton("完成",null).show()
            } else if (index==4) {
                aiBatch()
            } else if (index==5) {
                aiQuickStart()
            } else if (index==6) {
                apiSettings()
            } else if (index==7) {
                val active=prefs.getString("autoAccount",null)
                val fields=form()
                val client=cloud?.takeIf { it.account==account && saved==account }
                val pass=field(fields,"当前库应用密码").apply {
                    inputType=InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                    isSaveEnabled=false
                    isEnabled=client!=null
                }
                val state=when (active) {
                    null -> "未开启"
                    account -> "当前库"
                    else -> "其他库"
                }
                fields.addView(TextView(this).apply {
                    text="自动同步 · $state  "+prefs.getString("autoStatus","").orEmpty()+
                        "\n每 6 小时 · 非计费网络 · 设备加密保存密码 · 替换原自动同步库"
                })
                val box=dialog("Nextcloud 自动同步",fields)
                if (active!=null) box.setNeutralButton("关闭并清除") { _,_ -> changeSync(null,"") }
                if (client!=null) box.setPositiveButton("启用当前库") { _,_ ->
                    if (pass.text.isEmpty()) message("缺少应用密码") else changeSync(client,pass.text.toString())
                } else box.setPositiveButton("连接 Nextcloud") { _,_ -> connect() }
                box.show()
            } else {
                cloud=null
                account=if (index==0) "local" else saved!!
                prefs.edit().putString("active",account).apply()
                selectFilter("")
            }
        }.show()
    }

    private fun field(parent: LinearLayout, title: String, value: String="") = EditText(this).apply {
        parent.addView(TextView(this@MainActivity).apply { text=title })
        setSingleLine(); setText(value); parent.addView(this)
    }
    private fun form()=column().apply { setPadding(dp(20),dp(12),dp(20),0) }
    private fun dialog(title: String, form: View)=AlertDialog.Builder(this).setTitle(title)
        .setView(ScrollView(this).apply { addView(form) }).setNegativeButton("取消",null)

    private fun browse(client: Cloud, target: EditText, path: String="") {
        val signal=CancellationSignal()
        val title=path.ifEmpty { "网盘根目录" }
        val loading=AlertDialog.Builder(this).setTitle(title).setMessage("正在读取文件夹…")
            .setNegativeButton("取消") { dialog,_ -> dialog.cancel() }
            .setOnCancelListener { signal.cancel() }.show()
        worker.execute {
            val result=runCatching { client.folders(path,signal) }
            runOnUiThread {
                if (isFinishing || isDestroyed || !loading.isShowing || signal.isCanceled) return@runOnUiThread
                loading.dismiss()
                val folders=result.getOrElse { failure ->
                    AlertDialog.Builder(this).setTitle("无法浏览网盘").setMessage(failure.message ?: "读取目录失败")
                        .setPositiveButton("返回设置",null).show()
                    return@runOnUiThread
                }
                val picker=AlertDialog.Builder(this).setTitle(title).setNegativeButton("取消",null)
                if (path.isNotEmpty()) {
                    picker.setNeutralButton("上一级") { _,_ -> browse(client,target,path.substringBeforeLast('/',"")) }
                    picker.setPositiveButton("选此目录") { _,_ -> target.setText(path) }
                }
                if (folders.isEmpty()) picker.setMessage("没有子文件夹")
                else picker.setItems(folders.toTypedArray()) { _,index ->
                    browse(client,target,if (path.isEmpty()) folders[index] else "$path/${folders[index]}")
                }
                picker.show()
            }
        }
    }

    private fun connect() {
        if (scanning) return message("扫描完成后可切换资料库")
        val fields=form()
        val site=field(fields,"HTTPS 站点",cloud?.site ?: prefs.getString("site","https://")!!)
        val user=field(fields,"用户 ID",cloud?.user ?: prefs.getString("user","")!!)
        val password=field(fields,"应用密码（仅本次会话）").apply {
            inputType=InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSaveEnabled=false
        }
        fun directory(title: String, value: String): EditText {
            val target=field(fields,title,value)
            fields.addView(Button(this).apply {
                text="浏览$title"
                setOnClickListener {
                    val client=try {
                        Cloud(site.text.toString().trim(),user.text.toString().trim(),"","",password.text.toString())
                    } catch (failure: Exception) { message("请先填写 HTTPS 站点、用户 ID 和应用密码"); return@setOnClickListener }
                    browse(client,target)
                }
            })
            return target
        }
        val root=directory("资料目录",cloud?.root ?: prefs.getString("root","")!!)
        val summary=TextView(this).apply { setTextIsSelectable(true) }
        fields.addView(summary)
        val custom=CheckBox(this).apply { text="高级：指定旧版同步路径" }
        fields.addView(custom)
        val remote=EditText(this).apply { setSingleLine(); hint="例如 QianyuSync/工作资料" }
        fields.addView(remote)
        val browseOld=Button(this).apply {
            text="浏览旧版同步路径"
            setOnClickListener {
                val client=try {
                    Cloud(site.text.toString().trim(),user.text.toString().trim(),"","",password.text.toString())
                } catch (failure: Exception) { message("请先填写站点、用户 ID 和应用密码"); return@setOnClickListener }
                browse(client,remote)
            }
        }
        fields.addView(browseOld)
        fun path()=root.text.toString().trim('/')
        fun previous()=savedJournal(prefs,site.text.toString().trim(),user.text.toString().trim(),path())
        fun updatePath() {
            val saved=previous()
            custom.isChecked=false
            remote.setText(saved.orEmpty())
            summary.text=when {
                path().isBlank() -> "同步数据：待选择资料目录"
                saved!=null && saved!=defaultJournal(path()) -> "同步数据（沿用旧库）：$saved"
                else -> "同步数据：${defaultJournal(path())}"
            }
        }
        custom.setOnCheckedChangeListener { _,checked ->
            remote.visibility=if (checked) View.VISIBLE else View.GONE
            browseOld.visibility=remote.visibility
            summary.visibility=if (checked) View.GONE else View.VISIBLE
        }
        remote.visibility=View.GONE
        browseOld.visibility=View.GONE
        val watcher=object: android.text.TextWatcher {
            override fun beforeTextChanged(text: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(text: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(text: android.text.Editable?) { updatePath() }
        }
        listOf(site,user,root).forEach { it.addTextChangedListener(watcher) }
        updatePath()
        val box=dialog("Nextcloud",fields).setPositiveButton("连接并同步",null).show()
        box.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val journal=if (custom.isChecked) remote.text.toString().trim('/') else previous() ?: defaultJournal(path())
            if (path().isBlank() || journal.isBlank()) {
                message(if (path().isBlank()) "请选择资料目录" else "请选择旧版同步路径")
                return@setOnClickListener
            }
            val client=try {
                Cloud(site.text.toString().trim(),user.text.toString().trim(),path(),journal,password.text.toString())
            } catch (failure: Exception) { message("请核对站点和账号，旧版同步路径应在资料目录之外"); return@setOnClickListener }
            box.dismiss()
            cloud=client
            account=client.account
            page=0
            filter=""; label=null
            synchronize(journal==defaultJournal(client.root),prefs.getBoolean("force.$account",false))
        }
    }

    private fun changeSync(client: Cloud?,password: String) {
        worker.execute {
            val result=runCatching {
                if (client==null) SyncCredentials.disable(applicationContext)
                else SyncCredentials.enable(applicationContext,client,password)
            }
            runOnUiThread { message(if (result.isSuccess) "自动同步设置已更新" else "设置失败，请检查系统密钥库") }
        }
    }

    private fun synchronize(create: Boolean=false, force: Boolean=false) {
        val client=cloud ?: return
        scan(ScanTask(cloud=client,create=create,force=force))
    }

    private fun folderLabel(path: String): String {
        if (account!="local") return path.ifEmpty { "资料库根目录" }
        return path.substringAfter('/',"")
    }

    private fun folderTags(path: String) {
        val fields=form()
        val labels=field(fields,"目录及子目录继承（仅此设备）",rules[path].orEmpty().joinToString("\n"))
        labels.setSingleLine(false)
        dialog(folderLabel(path),fields).setPositiveButton("保存") { _,_ ->
            val tags=labels.text.lines().map { it.trim() }.filter { it.isNotEmpty() }.toSet()
            refresh { it.setFolder(path,tags) }
        }.setNeutralButton("清除") { _,_ -> refresh { it.setFolder(path,emptySet()) } }.show()
    }

    private fun preview(entry: Entry) {
        val layout=column()
        val content=FrameLayout(this)
        layout.addView(content,LinearLayout.LayoutParams(-1,(resources.displayMetrics.heightPixels*0.52).toInt(),1f))
        val navigation=row().apply { visibility=View.GONE }
        layout.addView(navigation)
        val box=AlertDialog.Builder(this).setTitle(entry.title).setView(layout).setPositiveButton("关闭",null).show()
        var current=0
        var pages=1
        lateinit var loadPage: (Int)->Unit
        val back=tool(R.drawable.left,"上一页") { loadPage(current-1) }
        val forward=tool(R.drawable.right,"下一页") { loadPage(current+1) }
        val number=Button(this).apply {
            tooltipText="跳转到指定页"
            setOnClickListener {
                val fields=form()
                val input=field(fields,"页码（1 至 $pages）",(current+1).toString()).apply {
                    inputType=InputType.TYPE_CLASS_NUMBER
                    selectAll()
                }
                val jump=dialog("跳转页面",fields).setPositiveButton("跳转",null).show()
                jump.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                    val target=input.text.toString().toIntOrNull()
                    if (target==null || target !in 1..pages) input.error="请输入有效页码"
                    else { jump.dismiss(); loadPage(target-1) }
                }
            }
        }
        navigation.addView(back)
        navigation.flex(number)
        navigation.addView(forward)
        loadPage={ index ->
            back.isEnabled=false
            forward.isEnabled=false
            number.isEnabled=false
            content.removeAllViews()
            content.addView(ProgressBar(this),FrameLayout.LayoutParams(dp(48),dp(48),Gravity.CENTER))
            worker.execute {
                val result=runCatching { documents.preview(entry,index) }
                runOnUiThread {
                    if (!box.isShowing || isDestroyed) return@runOnUiThread
                    content.removeAllViews()
                    val page=result.getOrNull()
                    if (page!=null) {
                        current=index
                        pages=page.pages
                    }
                    navigation.visibility=if (pages>1) View.VISIBLE else View.GONE
                    number.text="${current+1} / $pages"
                    number.isEnabled=true
                    back.isEnabled=current>0
                    forward.isEnabled=current+1<pages
                    if (page?.image!=null) content.addView(ImageView(this).apply {
                        scaleType=ImageView.ScaleType.FIT_CENTER
                        setImageBitmap(page.image)
                    },-1,-1) else content.addView(ScrollView(this).apply {
                        addView(TextView(this@MainActivity).apply {
                            setPadding(dp(20),dp(12),dp(20),dp(12)); setTextIsSelectable(true)
                            text=page?.text ?: "无法预览，请用其他应用打开。"
                        })
                    })
                }
            }
        }
        loadPage(0)
    }

    private fun edit(entry: Entry) {
        val fields=form()
        val local=entry.uri.isNotBlank()
        val actions=row()
        if (local) actions.flex(Button(this).apply { text="预览"; setOnClickListener { preview(entry) } })
        if (!local || entry.folder.isNotBlank()) actions.flex(Button(this).apply {
            text="目录标签"
            setOnClickListener {
                val parents=generateSequence(entry.directory) { path ->
                    if (path.isEmpty() || local && '/' !in path.substringAfter('/',"")) null else path.substringBeforeLast('/',"")
                }.toList()
                AlertDialog.Builder(this@MainActivity).setTitle("选择目录").setItems(parents.map { folderLabel(it) }.toTypedArray()) { _,index ->
                    folderTags(parents[index])
                }.show()
            }
        })
        fields.addView(actions)
        val dates=(entry.tags+entry.inherited).mapNotNull { name ->
            (catalog[name] ?: Label(name)).timeField()?.let { span ->
                if (span.start==span.end) span.start.toString() else "${span.start} 至 ${span.end}"
            }
        }.distinct()
        if (dates.isNotEmpty()) fields.addView(TextView(this).apply { text="时间 · "+dates.joinToString("、") })
        if (entry.inherited.isNotEmpty()) fields.addView(TextView(this).apply {
            text="继承：" + entry.inherited.joinToString("、")
        })
        val tags=field(fields,"标签（每行一个）",entry.tags.joinToString("\n")).apply { setSingleLine(false); maxLines=5 }
        if (catalog.isNotEmpty()) fields.addView(Button(this).apply {
            text="选择已有标签"
            setOnClickListener {
                val typed=tags.text.lines().map { it.trim() }.filter { it.isNotEmpty() }.toSet()
                val options=(catalog.keys+typed).toList()
                val checked=BooleanArray(options.size) { options[it] in typed }
                val names=options.map { name ->
                    val record=catalog[name]
                    android.text.SpannableStringBuilder().append(swatch(record?.color ?: "blue")).append("  ")
                        .append(record?.group?.takeIf { it.isNotBlank() }?.let { "$it · " }.orEmpty()).append(name)
                }.toTypedArray<CharSequence>()
                AlertDialog.Builder(this@MainActivity).setTitle("选择手动标签")
                    .setMultiChoiceItems(names,checked) { _,position,value -> checked[position]=value }
                    .setPositiveButton("确定") { _,_ ->
                        tags.setText(options.filterIndexed { position,_ -> checked[position] }.joinToString("\n"))
                    }.setNegativeButton("取消",null).show()
            }
        })
        val note=field(fields,"备注",entry.note).apply { setSingleLine(false); maxLines=6 }
        val recommenders=row()
        for (remote in listOf(false,true)) recommenders.flex(Button(this).apply {
            text=if (remote) "AI 推荐" else "本机推荐"
            setOnClickListener { recommend(entry,tags,note.text.toString(),remote) }
        })
        fields.addView(recommenders)
        fields.addView(Button(this).apply {
            text="从备注提取标签"
            setOnClickListener {
                val paths=inlineTags(note.text.toString())
                if (paths.isEmpty()) { message("未找到 #标签"); return@setOnClickListener }
                val checked=BooleanArray(paths.size) { true }
                AlertDialog.Builder(this@MainActivity).setTitle("添加到手动标签")
                    .setMultiChoiceItems(paths.toTypedArray(),checked) { _,i,on -> checked[i]=on }
                    .setNegativeButton("取消",null).setPositiveButton("添加") { _,_ ->
                        val names=paths.filterIndexed { i,_ -> checked[i] }.map { path ->
                            catalog.values.find { it.fullPath.equals(path,true) }?.name ?: path
                        }
                        tags.setText((tags.text.lines()+names).map { it.trim() }.filter { it.isNotEmpty() }.distinct().joinToString("\n"))
                    }.show()
            }
        })
        val favorite=CheckBox(this).apply { text="星标"; isChecked=entry.star }
        fields.addView(favorite)
        dialog(if (local) entry.title else entry.path,fields).setPositiveButton("保存") { _,_ ->
            val labels=tags.text.lines().map { it.trim() }.filter { it.isNotEmpty() }.toSet()
            val text=note.text.toString()
            val marked=favorite.isChecked
            refresh { it.edit(entry,labels,text,marked) }
        }.setNeutralButton(if (local) "打开" else "下载副本") { _,_ ->
            if (local) {
                val uri=Uri.parse(entry.uri)
                try { startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri,contentResolver.getType(uri) ?: "*/*")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)) } catch (failure: Exception) { message("无法打开，请重新授权或安装对应应用") }
            } else if (cloud==null) connect() else {
                destination=entry.path
                startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                    type="application/octet-stream"; addCategory(Intent.CATEGORY_OPENABLE)
                    putExtra(Intent.EXTRA_TITLE,entry.path.substringAfterLast('/'))
                },2)
            }
        }.show()
    }

    override fun onBackPressed() {
        if (selectionMode) {
            exitSelection()
            return
        }
        super.onBackPressed()
    }

    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        super.onActivityResult(code,result,data)
        if (code==4) {
            val file=pendingApk ?: return
            pendingApk=null
            val uri=data?.data
            if (result!=RESULT_OK || uri==null) {
                file.delete()
                return
            }
            worker.execute {
                val saved=runCatching {
                    file.inputStream().use { input ->
                        checkNotNull(contentResolver.openOutputStream(uri)).use { output -> input.copyTo(output) }
                    }
                }
                file.delete()
                runOnUiThread {
                    if (!isDestroyed) message(if (saved.isSuccess) "APK 已校验并保存" else "保存失败，请检查存储空间")
                }
            }
            return
        }
        if (result!=RESULT_OK || data==null) return
        if (code==1) {
            val uris=data.clipData?.let { clip -> (0 until clip.itemCount).map { clip.getItemAt(it).uri } } ?: listOfNotNull(data.data)
            account="local"; page=0
            refresh { library ->
                library.index(uris.asSequence().map { uri ->
                    contentResolver.takePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    val name=contentResolver.query(uri,arrayOf(OpenableColumns.DISPLAY_NAME),null,null,null)?.use {
                        if (it.moveToFirst()) it.getString(0) else null
                    } ?: "文件"
                    Entry(uri.toString().toByteArray().digest().take(16)+"/"+name,uri.toString())
                },false)
            }
        } else if (code==3) {
            val tree=data.data ?: return
            account="local"; page=0
            scan(ScanTask(tree=tree))
        } else if (code==2) {
            val path=destination ?: return
            val output=data.data ?: return
            val client=cloud ?: return message("请重新连接后下载")
            refresh {
                checkNotNull(contentResolver.openOutputStream(output)).use { stream -> client.download(path,stream) }
                runOnUiThread { message("下载完成") }
            }
        }
    }

    override fun onSaveInstanceState(state: Bundle) {
        state.putString("pendingApk",pendingApk?.name)
        state.putString("period",periodText)
        state.putString("account",account); state.putString("destination",destination)
        super.onSaveInstanceState(state)
    }
    override fun onStart() {
        super.onStart()
        ScanService.observer=observeScan
        ScanService.current?.let(observeScan) ?: run { if (scanning) { scanning=false; cancel.visibility=View.GONE; add.isEnabled=true; sync.isEnabled=true; refresh() } }
    }

    override fun onStop() {
        if (ScanService.observer===observeScan) ScanService.observer=null
        super.onStop()
    }

    override fun onDestroy() {
        updateDialog?.dismiss()
        if (isFinishing) pendingApk?.delete()
        search.removeCallbacks(reload)
        preparing?.cancel()
        recommending?.stop()
        discardPlan()
        modelCall?.cancel()
        modelWorker.shutdownNow()
        worker.shutdown()
        super.onDestroy()
    }
}
