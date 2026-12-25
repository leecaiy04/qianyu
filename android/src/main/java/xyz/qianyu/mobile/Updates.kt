package xyz.qianyu.mobile

import org.json.JSONArray

data class AndroidUpdate(val version: String, val newer: Boolean, val url: String)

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
                    "https://github.com/leecaiy04/qianyu/releases/download/$tag/$name")
            }
        }
    }
    return best
}
