package dev.frontierfeed.setup

import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale

/**
 * The quiet "renew by" line (#58 plan, section 3; no notifications, DECISIONS 2026-11-30).
 * The date comes from the set-up code: the expiry the owner chose for the tokens. If the R2 token
 * form has no hard expiry, it is a rotation reminder rather than a cut-off (plan review on #58).
 */
object Renewal {
    /** The line turns into a reminder this many days before the date. */
    const val REMIND_DAYS = 30L

    private val DATE = DateTimeFormatter.ofPattern("d MMM yyyy", Locale.ENGLISH)

    data class Line(val text: String, val needsAction: Boolean)

    fun format(date: LocalDate): String = DATE.format(date)

    fun line(expires: LocalDate, today: LocalDate, rejected: Boolean = false): Line {
        if (rejected) return Line("Storage refused the saved tokens. Make new ones and set up again.", true)
        val days = ChronoUnit.DAYS.between(today, expires)
        return when {
            days < 0 -> Line("Storage access was due for renewal on ${format(expires)}. Make new tokens and set up again.", true)
            days == 0L -> Line("Storage access is due for renewal today. Make new tokens and set up again.", true)
            days <= REMIND_DAYS -> Line(
                "Storage access is due for renewal on ${format(expires)}, in $days ${if (days == 1L) "day" else "days"}. Make new tokens and set up again.",
                true,
            )
            else -> Line("Renew storage access by ${format(expires)}.", false)
        }
    }
}
