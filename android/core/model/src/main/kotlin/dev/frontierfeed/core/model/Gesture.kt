package dev.frontierfeed.core.model

/*
 * Reading gestures (requirements §6, #59). Each one is stored on the phone as soon as it happens
 * and, in a later PR, uploaded to ff-sync for the ranker and the job.
 *
 * An event holds a card ID, a kind, a slide number, times and enum values. Never card text,
 * passages or anything about the reader.
 */

/** What happened. [wire] is the value stored and uploaded; never rename one, add new ones. */
enum class GestureKind(val wire: String) {
    /** An item's hook settled on screen: a visit starts. The card counts as seen. */
    SHOWN("shown"),

    /** The carousel settled on a slide further than this card has reached before. */
    SLIDE_REACHED("slide_reached"),

    /** The visit ended. [GestureEvent.detail] says how; [GestureEvent.quick] only for swipes. */
    LEFT("left"),

    /** The last slide was reached. */
    FINISHED("finished"),
    SAVE("save"),
    UNSAVE("unsave"),
    OPEN_PAPER("open_paper"),
    DEEP_DIVE("deep_dive"),
    SOURCE_OPENED("source_opened"),
    COVERAGE_OPENED("coverage_opened"),

    /** A choice in the long-press sheet ([LongPressChoice] in detail). Cancel records nothing. */
    LONG_PRESS("long_press"),
}

/** The long-press sheet's choices (design.md). */
enum class LongPressChoice(val wire: String, val removesCard: Boolean) {
    NOT_INTERESTING("not_interesting", removesCard = true),
    JUNK("junk", removesCard = true),
    ALREADY_KNOW("already_know", removesCard = false),
    EXPLAIN_AGAIN("explain_again", removesCard = false),
}

/** Why a visit ended, when it wasn't a swipe to another item (a swipe has no detail). */
object LeftDetail {
    /** The app went to the background. The visit restarts (a new "shown") when it returns. */
    const val BACKGROUND = "background"

    /** The card was removed with "Not interesting" or "Junk". */
    const val DISMISSED = "dismissed"

    /** The reader swiped on to the end-of-feed line. */
    const val END = "end"
}

/**
 * One gesture.
 *
 * @param slide 1 to 5 (hook = 1); the slide the card was on when it happened.
 * @param atMillis wall-clock time, epoch milliseconds (UTC).
 * @param tzOffsetMin the phone's UTC offset then, so "evening reading" can be told apart later.
 * @param durationMs only on [GestureKind.LEFT]: how long the visit lasted (monotonic clock). Kept
 *   only to apply and retune the quick swipe-away threshold; never a ranking or quality target.
 * @param quick only on a swipe-away [GestureKind.LEFT]: left from the hook within the threshold.
 * @param detail an enum value: the [LongPressChoice], a [LeftDetail], or a [DocKind] wire name.
 * @param sentence the sentence's index on its slide, for [GestureKind.SOURCE_OPENED] only.
 */
data class GestureEvent(
    val id: String,
    val cardId: String,
    val kind: GestureKind,
    val slide: Int,
    val atMillis: Long,
    val tzOffsetMin: Int,
    val promptVersion: String?,
    val durationMs: Long? = null,
    val quick: Boolean? = null,
    val detail: String? = null,
    val sentence: Int? = null,
)
