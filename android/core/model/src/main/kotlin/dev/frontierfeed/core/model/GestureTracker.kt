package dev.frontierfeed.core.model

import java.util.UUID

/** Clocks and IDs for [GestureTracker], replaceable in tests. */
interface TrackerEnv {
    /** Monotonic milliseconds, for durations (never goes back when the wall clock changes). */
    fun monotonicMillis(): Long

    /** Wall-clock epoch milliseconds, for [GestureEvent.atMillis]. */
    fun wallMillis(): Long

    /** The phone's current UTC offset in minutes. */
    fun tzOffsetMin(): Int

    fun newId(): String

    companion object {
        val System: TrackerEnv = object : TrackerEnv {
            override fun monotonicMillis() = java.lang.System.nanoTime() / 1_000_000
            override fun wallMillis() = java.lang.System.currentTimeMillis()
            override fun tzOffsetMin() =
                java.util.TimeZone.getDefault().getOffset(java.lang.System.currentTimeMillis()) / 60_000
            override fun newId() = UUID.randomUUID().toString()
        }
    }
}

/**
 * Turns what the feed's pagers report (an item settled, a slide settled, the app went to the
 * background) into [GestureEvent]s. Pure Kotlin, so the rules are unit-tested without a phone.
 *
 * Rules:
 * - A visit starts when an item settles on screen ([GestureKind.SHOWN]) and ends when another
 *   item settles, the end line is reached, the card is dismissed or the app goes to the background
 *   ([GestureKind.LEFT]).
 * - A swipe-away is quick when the reader never left the hook in this visit and the visit was
 *   shorter than [quickSwipeMs].
 * - [GestureKind.SLIDE_REACHED] fires once per new furthest slide per card in this session;
 *   [GestureKind.FINISHED] once, when slide [SLIDES] is reached.
 * - Drop-off is not recorded: it is a slide_reached above 1 without a finished.
 *
 * Not thread-safe: call it from the main thread only (Compose effects run there).
 */
class GestureTracker(
    private val quickSwipeMs: Long,
    private val env: TrackerEnv = TrackerEnv.System,
) {
    private class Visit(val cardId: String, val promptVersion: String?, val startedAt: Long, var slide: Int, var leftHook: Boolean)

    private var visit: Visit? = null
    private var paused = false
    private val furthest = HashMap<String, Int>()
    private val finished = HashSet<String>()

    /** The card currently on screen, if a visit is open. */
    val currentCardId: String? get() = visit?.cardId

    /**
     * An item settled on screen, showing [slide] (1-based; an item swiped back to reopens on the
     * slide it was left on). Returns nothing when the same item settles again.
     */
    fun onItemSettled(cardId: String, promptVersion: String?, slide: Int): List<GestureEvent> {
        if (paused) return emptyList()
        val current = visit
        if (current != null && current.cardId == cardId) return emptyList()
        val out = mutableListOf<GestureEvent>()
        if (current != null) out += close(current, detail = null)
        out += open(cardId, promptVersion, slide)
        return out
    }

    /** The reader reached the end-of-feed line. */
    fun onEndReached(): List<GestureEvent> = closeCurrent(LeftDetail.END)

    /** The carousel of [cardId] settled on [slide] (1-based). Ignored unless it is on screen. */
    fun onSlideSettled(cardId: String, slide: Int): List<GestureEvent> {
        val current = visit ?: return emptyList()
        if (paused || current.cardId != cardId || slide == current.slide) return emptyList()
        current.slide = slide
        if (slide > 1) current.leftHook = true
        return reached(cardId, current.promptVersion, slide)
    }

    /** The card was removed with a long-press choice that removes it. */
    fun onDismissed(cardId: String): List<GestureEvent> =
        if (visit?.cardId == cardId) closeCurrent(LeftDetail.DISMISSED) else emptyList()

    /** The app went to the background: the visit ends, so a killed process loses nothing. */
    fun onBackground(): List<GestureEvent> {
        if (paused) return emptyList()
        val current = visit
        paused = true
        if (current == null) return emptyList()
        // Kept (as paused) so the same card reopens as a new visit on return.
        val event = close(current, LeftDetail.BACKGROUND)
        visit = Visit(current.cardId, current.promptVersion, 0, current.slide, leftHook = true)
        return listOf(event)
    }

    /** The app came back: the card on screen starts a new visit. */
    fun onForeground(): List<GestureEvent> {
        if (!paused) return emptyList()
        paused = false
        val resumed = visit ?: return emptyList()
        visit = null
        // A return to the same card is never a quick swipe-away from it.
        return open(resumed.cardId, resumed.promptVersion, resumed.slide, resumed = true)
    }

    /** An event that is not about pages (save, open paper, ...), stamped like the others. */
    fun event(
        cardId: String,
        promptVersion: String?,
        kind: GestureKind,
        slide: Int,
        detail: String? = null,
        sentence: Int? = null,
    ): GestureEvent = stamp(cardId, promptVersion, kind, slide, detail = detail, sentence = sentence)

    private fun open(cardId: String, promptVersion: String?, slide: Int, resumed: Boolean = false): List<GestureEvent> {
        visit = Visit(cardId, promptVersion, env.monotonicMillis(), slide, leftHook = resumed || slide > 1)
        val out = mutableListOf(stamp(cardId, promptVersion, GestureKind.SHOWN, slide))
        out += reached(cardId, promptVersion, slide)
        return out
    }

    private fun closeCurrent(detail: String): List<GestureEvent> {
        val current = visit ?: return emptyList()
        visit = null
        if (paused) return emptyList()   // already closed when the app went to the background
        return listOf(close(current, detail))
    }

    private fun close(v: Visit, detail: String?): GestureEvent {
        val duration = (env.monotonicMillis() - v.startedAt).coerceAtLeast(0)
        val quick = if (detail == null) !v.leftHook && duration < quickSwipeMs else null
        return stamp(v.cardId, v.promptVersion, GestureKind.LEFT, v.slide, durationMs = duration, quick = quick, detail = detail)
    }

    private fun reached(cardId: String, promptVersion: String?, slide: Int): List<GestureEvent> {
        val out = mutableListOf<GestureEvent>()
        if (slide > (furthest[cardId] ?: 1)) {
            furthest[cardId] = slide
            out += stamp(cardId, promptVersion, GestureKind.SLIDE_REACHED, slide)
        }
        if (slide >= SLIDES && finished.add(cardId)) out += stamp(cardId, promptVersion, GestureKind.FINISHED, slide)
        return out
    }

    private fun stamp(
        cardId: String,
        promptVersion: String?,
        kind: GestureKind,
        slide: Int,
        durationMs: Long? = null,
        quick: Boolean? = null,
        detail: String? = null,
        sentence: Int? = null,
    ) = GestureEvent(
        id = env.newId(), cardId = cardId, kind = kind, slide = slide, atMillis = env.wallMillis(),
        tzOffsetMin = env.tzOffsetMin(), promptVersion = promptVersion, durationMs = durationMs,
        quick = quick, detail = detail, sentence = sentence,
    )

    companion object {
        const val SLIDES = 5
    }
}
