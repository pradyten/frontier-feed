package dev.frontierfeed.ui

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.click
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.compose.ui.test.swipeLeft
import androidx.compose.ui.test.swipeUp
import dev.frontierfeed.core.model.Bundle
import dev.frontierfeed.core.model.CardJson
import dev.frontierfeed.core.model.GestureEvent
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.model.GestureTracker
import dev.frontierfeed.core.model.LeftDetail
import dev.frontierfeed.core.model.TrackerEnv
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The main gestures on the feed (#59 plan section 8), with the repo's two synthetic example
 * cards. Compose UI tests on Robolectric: no emulator needed.
 */
@RunWith(RobolectricTestRunner::class)
@Config(qualifiers = "w411dp-h891dp-xxhdpi")
class FeedScreenTest {
    @get:Rule
    val rule = createComposeRule()

    private val cards = CardJson.decodeFromString(
        Bundle.serializer(),
        requireNotNull(javaClass.getResource("/examples/bundle.example.json")).readText(),
    ).cards
    private val c0 = cards[0]
    private val c1 = cards[1]

    private val events = mutableListOf<GestureEvent>()
    private val opened = mutableListOf<String>()
    private val shared = mutableListOf<Pair<String, String>>()
    private var hintShown = 0

    private val env = object : TrackerEnv {
        var n = 0
        override fun monotonicMillis() = 0L   // every visit lasts 0 ms: swipe-aways are quick
        override fun wallMillis() = 1_765_000_000_000L
        override fun tzOffsetMin() = 0
        override fun newId() = "e${n++}"
    }

    private val handoff = object : Handoff {
        override fun open(url: String) { opened += url }
        override fun deepDive(title: String, url: String) { shared += title to url }
    }

    private fun show(firstUnseen: Int = 0, hint: Boolean = false): FeedState {
        val state = FeedState(
            items = cards.map { FeedItem(it, saved = false) },
            firstUnseen = firstUnseen,
            tracker = GestureTracker(quickSwipeMs = 2_000, env = env),
            sink = { events += it },
            showTapHint = hint,
            onTapHintShown = { hintShown++ },
        )
        rule.setContent { FeedTheme { FeedScreen(state, handoff = handoff) } }
        rule.waitForIdle()
        return state
    }

    private fun kinds(cardId: String) = events.filter { it.cardId == cardId }.map { it.kind }

    @Test
    fun opensOnTheFirstCardAndRecordsShown() {
        show()
        assertEquals(listOf(GestureKind.SHOWN), kinds(c0.id))
        rule.onNodeWithTag("slides-${c0.id}").assertExists()
    }

    @Test
    fun swipeUpMovesToTheNextItemAndRecordsAQuickSwipeAway() {
        show()
        rule.onNodeWithTag("feed").performTouchInput { swipeUp() }
        rule.waitForIdle()
        val left = events.single { it.kind == GestureKind.LEFT }
        assertEquals(c0.id, left.cardId)
        assertEquals(true, left.quick)
        assertEquals(listOf(GestureKind.SHOWN), kinds(c1.id))
    }

    @Test
    fun swipeLeftReachesSlide2AndTheProgressBarShowsIt() {
        show()
        rule.onNodeWithTag("slides-${c0.id}").performTouchInput { swipeLeft() }
        rule.waitForIdle()
        val reached = events.single { it.kind == GestureKind.SLIDE_REACHED }
        assertEquals(2, reached.slide)
        rule.onNodeWithContentDescription("Slide 2 of 5").assertExists()
    }

    @Test
    fun tappingASentenceOpensItsSourceAtOnce() {
        show()
        rule.onNodeWithTag("text-${c0.id}-1").performTouchInput { click(Offset(8f, 8f)) }
        rule.waitForIdle()
        val cited = c0.slides.filterIsInstance<dev.frontierfeed.core.model.HookSlide>().single().headline[0].citations[0]
        rule.onNodeWithText(cited.citedText).assertExists()
        rule.onNodeWithText(cited.docTitle).assertExists()
        val opened = events.single { it.kind == GestureKind.SOURCE_OPENED }
        assertEquals(0, opened.sentence)
        assertEquals("paper", opened.detail)
    }

    @Test
    fun longPressNotInterestingRemovesTheCardAndRecordsTheChoice() {
        val state = show()
        rule.onNodeWithTag("text-${c0.id}-1").performTouchInput { longClick(Offset(8f, 8f)) }
        rule.waitForIdle()
        rule.onNodeWithText("Not interesting").performClick()
        rule.waitForIdle()
        assertEquals(listOf(c1.id), state.items.map { it.card.id })
        val choice = events.single { it.kind == GestureKind.LONG_PRESS }
        assertEquals("not_interesting", choice.detail)
        assertEquals(LeftDetail.DISMISSED, events.single { it.kind == GestureKind.LEFT }.detail)
        // The next card is now on screen and its visit started.
        assertEquals(listOf(GestureKind.SHOWN), kinds(c1.id))
        rule.onNodeWithTag("slides-${c1.id}").assertExists()
    }

    @Test
    fun saveToggles() {
        val state = show()
        val onC0 = hasAnyAncestor(hasTestTag("slides-${c0.id}"))
        rule.onNode(hasText("Save") and onC0).performClick()
        rule.waitForIdle()
        assertTrue(state.isSaved(c0.id))
        rule.onNode(hasText("Saved") and onC0).assertExists()
        rule.onNode(hasText("Saved") and onC0).performClick()
        rule.waitForIdle()
        assertEquals(listOf(GestureKind.SHOWN, GestureKind.SAVE, GestureKind.UNSAVE), kinds(c0.id))
    }

    @Test
    fun deepDiveSharesOnlyTheTitleAndLink() {
        show()
        rule.onNode(hasText("Deep dive in Claude") and hasAnyAncestor(hasTestTag("slides-${c0.id}"))).performClick()
        rule.waitForIdle()
        assertEquals(listOf(c0.paper.title to c0.paper.url), shared)
        assertTrue(GestureKind.DEEP_DIVE in kinds(c0.id))
    }

    @Test
    fun reachingTheEndShowsTheEndLine() {
        show()
        repeat(2) {
            rule.onNodeWithTag("feed").performTouchInput { swipeUp() }
            rule.waitForIdle()
        }
        rule.onNodeWithText(END_LINE).assertExists()
        assertEquals(LeftDetail.END, events.last { it.kind == GestureKind.LEFT }.detail)
    }

    @Test
    fun cardsSeenTodaySitBeforeTheOpeningPage() {
        show(firstUnseen = 1)
        assertEquals(c1.id, events.first().cardId)
        rule.onNodeWithTag("feed").performTouchInput { swipeDown() }
        rule.waitForIdle()
        assertEquals(listOf(GestureKind.SHOWN), kinds(c0.id))
    }

    @Test
    fun theTapHintShowsOnce() {
        show(hint = true)
        rule.onNodeWithText("Tap any sentence to see its source").assertExists()
        assertEquals(1, hintShown)
        rule.onNodeWithTag("feed").performTouchInput { swipeUp() }
        rule.waitForIdle()
        assertEquals(1, hintShown)
    }
}
