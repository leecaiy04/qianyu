package xyz.qianyu.mobile

import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.SharedPreferences
import android.net.Uri
import android.os.CancellationSignal
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.View
import android.widget.*
import java.io.File

fun showAbout(activity: Activity, prefs: SharedPreferences, save: (File,String)->Unit): AlertDialog {
    val saved=prefs.getString("updateProxy","system") ?: "system"
    val form=LinearLayout(activity).apply {
        orientation=LinearLayout.VERTICAL
        val pad=(20*resources.displayMetrics.density).toInt()
        setPadding(pad,pad/2,pad,0)
    }
    form.addView(TextView(activity).apply { text="当前版本  "+BuildConfig.VERSION_NAME })
    val mode=Spinner(activity).apply {
        contentDescription="更新连接方式"
        adapter=ArrayAdapter(activity,android.R.layout.simple_spinner_dropdown_item,
            arrayOf("跟随系统","直连","HTTP 代理","SOCKS5 代理"))
        setSelection(updateModes.indexOf(saved.substringBefore("://")).coerceAtLeast(0))
    }
    val address=EditText(activity).apply {
        hint="主机:端口"
        inputType=InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        setSingleLine()
        isSaveEnabled=false
        setText(saved.substringAfter("://",""))
    }
    val status=TextView(activity)
    val bar=ProgressBar(activity,null,android.R.attr.progressBarStyleHorizontal).apply {
        visibility=View.GONE
    }
    form.addView(mode)
    form.addView(address)
    form.addView(status)
    form.addView(bar)
    val dialog=AlertDialog.Builder(activity).setTitle("关于签屿")
        .setView(ScrollView(activity).apply { addView(form) })
        .setNeutralButton("发布页") { _,_ ->
            try { activity.startActivity(Intent(Intent.ACTION_VIEW,Uri.parse(RELEASE_PAGE))) }
            catch (_: ActivityNotFoundException) { Toast.makeText(activity,"没有可用的浏览器",Toast.LENGTH_LONG).show() }
        }.setPositiveButton("检查更新",null).setNegativeButton("关闭",null).show()
    val action=dialog.getButton(AlertDialog.BUTTON_POSITIVE)
    var update: AndroidUpdate?=null
    var active: CancellationSignal?=null
    fun reset() {
        update=null
        address.visibility=if (mode.selectedItemPosition>=2) View.VISIBLE else View.GONE
        address.error=null
        status.text=""
        action.text="检查更新"
    }
    fun busy(signal: CancellationSignal?) {
        active=signal
        address.isEnabled=signal==null
        mode.isEnabled=signal==null
        dialog.getButton(AlertDialog.BUTTON_NEUTRAL).isEnabled=signal==null
        bar.visibility=if (signal!=null) View.VISIBLE else View.GONE
        action.text=when {
            signal!=null -> "取消"
            update!=null -> "下载 APK"
            else -> "检查更新"
        }
    }
    reset()
    mode.onItemSelectedListener=object: AdapterView.OnItemSelectedListener {
        override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) = reset()
        override fun onNothingSelected(parent: AdapterView<*>?) = Unit
    }
    address.addTextChangedListener(object: TextWatcher {
        override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) = Unit
        override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) = Unit
        override fun afterTextChanged(s: Editable?) = reset()
    })
    dialog.setOnDismissListener { active?.cancel() }
    action.setOnClickListener {
        if (active!=null) {
            active?.cancel()
            busy(null)
            status.text="已取消"
            return@setOnClickListener
        }
        val proxy=runCatching { updateProxy(updateModes[mode.selectedItemPosition],address.text.toString()) }
            .getOrElse {
                address.error="请填写有效的地址和端口，例如 127.0.0.1:7890"
                address.requestFocus()
                return@setOnClickListener
            }
        prefs.edit().putString("updateProxy",proxy).apply()
        val signal=CancellationSignal()
        val release=update
        busy(signal)
        bar.isIndeterminate=release==null
        bar.progress=0
        status.text=if (release==null) "正在检查更新…" else "正在下载 APK…"
        Thread {
            var apk: File?=null
            val result=runCatching {
                val client=updateClient(proxy)
                if (release==null) client.checkUpdate(signal) else {
                    apk=client.downloadUpdate(release,activity.cacheDir,signal) { percent ->
                        activity.runOnUiThread { if (active===signal) bar.progress=percent }
                    }
                    release
                }
            }
            activity.runOnUiThread {
                if (!dialog.isShowing || active!==signal || activity.isFinishing || activity.isDestroyed) {
                    apk?.delete()
                    return@runOnUiThread
                }
                val latest=result.getOrNull()
                val error=result.exceptionOrNull()
                status.text=when {
                    error is VerificationError || error is UpdateRateLimit -> error.message
                    error!=null -> if (release==null) "检查失败，请核对网络和代理设置" else "下载失败，请检查代理和存储空间"
                    latest==null -> "未找到可用的安卓安装包"
                    latest.newer -> "发现新版本  "+latest.version
                    else -> "暂无更新"
                }
                update=release ?: latest?.takeIf { it.newer }
                busy(null)
                if (apk!=null && release!=null) {
                    dialog.dismiss()
                    save(checkNotNull(apk),release.version)
                }
            }
        }.start()
    }
    return dialog
}
