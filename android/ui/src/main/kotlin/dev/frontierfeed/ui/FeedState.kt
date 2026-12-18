package dev.frontierfeed.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import dev.frontierfeed.core.model.Card
import dev.frontierfeed.core.model.GestureEvent
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.model.GestureTracker
import dev.frontierfeed.core.model.LongPressChoice

/** One card in the feed, with whether it is saved. */
data class FeedItem(val card: Card, val saved: Boolean)

/** How a slide body fitted: at full size, one step down, or still overflowing (no text). */
enum class Fit { FULL, STEPPED_DOWN, OVERFLOW }

/**
 * The feed for one app open. The order is fixed when the app opens (cards never move under the
 * reader's thumb); only removing a card with "Not interesting" or "Junk" changes it.
 *
 * Every gesture goes through [tracker] and out to [sink] (the app writes it to Room at once).
 *
 * @param firstUnseen the page the feed opens on. Cards before it were already seen today and are
 *   reachable by swiping back; it may equal the item count (the end line).
 */
class FeedState(
    items: List<FeedItem>,
    val firstUnseen: Int,
    private val tracker: GestureTracker,
    private val sink: (GestureEvent) -> Unit,
    showTapHint: Boolean = false,
    private val onTapHintShown: () -> Unit = {},
    private val onFit: (cardId: String, slide: Int, fit: Fit) -> Unit = { _, _, _ -> },
) {
    val items = mutableStateListOf<FeedItem>().apply { addAll(items) }

    /** Where each carousel was left (0-based page), so an item swiped back to reopens there. */
    private val pageOf = mutableStateMapOf<String, Int>()
    private val saved = mutableStateMapOf<String, Boolean>().apply { items.forEach { put(it.card.id, it.saved) } }
    private var hintPending = showTapHint

    /** The card that shows the one-time "Tap any sentence" hint, if any. */
    var hintCardId: String? by mutableStateOf(null)
        private set

    /** Cards before the opening page: already seen today. */
    val seenCount: Int get() = firstUnseen.coerceAtMost(items.size)

    fun pageFor(cardId: String): Int = pageOf[cardId] ?: 0
    fun isSaved(cardId: String): Boolean = saved[cardId] == true

    /** The vertical pager settled on [page] (the end line when past the last card). */
    fun onPageSettled(page: Int) {
        val item = items.getOrNull(page)
        if (item == null) {
            emit(tracker.onEndReached())
            return
        }
        val id = item.card.id
        if (hintPending) {
            hintPending = false
            hintCardId = id
            onTapHintShown()
        }
        emit(tracker.onItemSettled(id, item.card.promptVersion, pageFor(id) + 1))
    }

    /** A carousel settled on [page] (0-based). */
    fun onSlideSettled(cardId: String, page: Int) {
        pageOf[cardId] = page
        emit(tracker.onSlideSettled(cardId, page + 1))
    }

    fun toggleSave(card: Card) {
        val now = !isSaved(card.id)
        saved[card.id] = now
        record(card, if (now) GestureKind.SAVE else GestureKind.UNSAVE)
    }

    /** A choice in the long-press sheet. "Not interesting" and "Junk" remove the card at once. */
    fun choose(card: Card, choice: LongPressChoice) {
        record(card, GestureKind.LONG_PRESS, detail = choice.wire)
        if (choice.removesCard) {
            emit(tracker.onDismissed(card.id))
            items.removeAll { it.card.id == card.id }
        }
    }

    /** An action that isn't a page change: open paper, deep dive, a source or a coverage link. */
    fun record(card: Card, kind: GestureKind, detail: String? = null, sentence: Int? = null) {
        sink(tracker.event(card.id, card.promptVersion, kind, pageFor(card.id) + 1, detail, sentence))
    }

    fun reportFit(cardId: String, slide: Int, fit: Fit) = onFit(cardId, slide, fit)

    fun onBackground() = emit(tracker.onBackground())
    fun onForeground() = emit(tracker.onForeground())

    private fun emit(events: List<GestureEvent>) = events.forEach(sink)
}
