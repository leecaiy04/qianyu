package xyz.qianyu.mobile

import java.time.DateTimeException
import java.time.LocalDate
import java.time.YearMonth

private val point = Regex("""(\d{4})(?:[-./年](\d{1,2})(?:[-./月](\d{1,2})日?|月)?|年)?""")
private val separator = Regex("""\s*(?:至|~|～|—|\.\.)\s*""")

data class TagPeriod(val start: LocalDate, val end: LocalDate, val range: Boolean=false) {
    init { require(start <= end) }

    fun matches(tag: Label): Boolean {
        val span = tag.timeField() ?: return false
        return if (span.range) span.start <= end && span.end >= start
               else span.start >= start && span.end <= end
    }

    companion object {
        private fun single(value: String): TagPeriod? {
            val parts = point.matchEntire(value.trim())?.groupValues ?: return null
            val year = parts[1].toInt()
            if (year == 0) return null
            val parsedMonth = parts[2].toIntOrNull()
            val parsedDay = parts[3].toIntOrNull()
            val day = if (parsedDay == 0) null else parsedDay
            val month = if (parsedMonth == 0) null else parsedMonth
            if (parsedMonth == 0 && day != null) return null
            return try {
                val first = LocalDate.of(year, month ?: 1, day ?: 1)
                val last = when {
                    day != null -> first
                    month != null -> YearMonth.of(year,month).atEndOfMonth()
                    else -> LocalDate.of(year,12,31)
                }
                TagPeriod(first,last)
            } catch (_: DateTimeException) { null }
        }

        fun parse(text: String): TagPeriod? {
            val parts = text.trim().split(separator, limit=3)
            if (parts.size == 1) return single(text)
            if (parts.size != 2) return null
            val start = single(parts[0])?.start ?: return null
            val end = single(parts[1])?.end ?: return null
            return if (start <= end) TagPeriod(start,end,true) else null
        }
    }
}

fun Label.timeField(): TagPeriod? {
    val path = fullPath.trimStart('#')
    val prefix = listOf("时间/", "日期/", "时间:", "时间：").firstOrNull { path.startsWith(it) }
    return TagPeriod.parse(if (prefix == null) path else path.removePrefix(prefix))
        ?: TagPeriod.parse(name.trimStart('#'))
}
