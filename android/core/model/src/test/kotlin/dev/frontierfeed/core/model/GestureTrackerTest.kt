package dev.frontierfeed.core.model

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class GestureTrackerTest {
    private class FakeEnv : TrackerEnv {
        var now = 1_000L
        private var n = 0
        override fun monotonicMillis() = now
        override fun wallMillis() = 1_765_000_000_000L + now
        override fun tzOffsetMin() = -480
        override fun newId() = "e${n++}"
    }

    private val env = FakeEnv()
    private val tracker = GestureTracker(quickSwipeMs = 2_000, env = env)

    private fun List<GestureEvent>.kinds() = map { it.kind }

    @Test
    fun firstItemIsShown() {
        val out = tracker.onItemSettled("a", "v7", 1)
        assertEquals(listOf(GestureKind.SHOWN), out.kinds())
        assertEquals("a", out[0].cardId)
        assertEquals(1, out[0].slide)
        assertEquals("v7", out[0].promptVersion)
        assertEquals(-480, out[0].tzOffsetMin)
    }

    @Test
    fun sameItemSettlingAgainRecordsNothing() {
        tracker.onItemSettled("a", null, 1)
        assertTrue(tracker.onItemSettled("a", null, 1).isEmpty())
    }

    @Test
    fun swipeAwayAt1900msIsQuick() {
        tracker.onItemSettled("a", null, 1)
        env.now += 1_900
        val out = tracker.onItemSettled("b", null, 1)
        assertEquals(listOf(GestureKind.LEFT, GestureKind.SHOWN), out.kinds())
        val left = out[0]
        assertEquals("a", left.cardId)
        assertEquals(1_900L, left.durationMs)
        assertEquals(true, left.quick)
        assertEquals(null, left.detail)
    }

    @Test
    fun swipeAwayAt2100msIsNotQuick() {
        tracker.onItemSettled("a", null, 1)
        env.now += 2_100
        assertEquals(false, tracker.onItemSettled("b", null, 1)[0].quick)
    }

    @Test
    fun leavingAfterEnteringTheCarouselIsNeverQuick() {
        tracker.onItemSettled("a", null, 1)
        tracker.onSlideSettled("a", 2)
        tracker.onSlideSettled("a", 1)
        env.now += 500
        val left = tracker.onItemSettled("b", null, 1)[0]
        assertEquals(false, left.quick)
        assertEquals(1, left.slide)
    }

    @Test
    fun dropOffIsSlideReachedWithoutFinished() {
        tracker.onItemSettled("a", null, 1)
        val out = tracker.onSlideSettled("a", 2) + tracker.onSlideSettled("a", 3) + tracker.onItemSettled("b", null, 1)
        assertEquals(
            listOf(GestureKind.SLIDE_REACHED, GestureKind.SLIDE_REACHED, GestureKind.LEFT, GestureKind.SHOWN),
            out.kinds(),
        )
        assertEquals(3, out[2].slide)
    }

    @Test
    fun finishFiresOnceAndSlideReachedOnlyForNewFurthest() {
        tracker.onItemSettled("a", null, 1)
        val out = (2..5).flatMap { tracker.onSlideSettled("a", it) } +
            tracker.onSlideSettled("a", 4) + tracker.onSlideSettled("a", 5)
        assertEquals(4, out.count { it.kind == GestureKind.SLIDE_REACHED })
        assertEquals(1, out.count { it.kind == GestureKind.FINISHED })
    }

    @Test
    fun slidesOfAnItemNotOnScreenAreIgnored() {
        tracker.onItemSettled("a", null, 1)
        assertTrue(tracker.onSlideSettled("b", 2).isEmpty())
    }

    @Test
    fun backSwipeReentryReopensOnTheSlideLeftAndDoesNotRepeatSlideReached() {
        tracker.onItemSettled("a", null, 1)
        tracker.onSlideSettled("a", 3)
        tracker.onItemSettled("b", null, 1)
        val out = tracker.onItemSettled("a", null, 3)
        assertEquals(listOf(GestureKind.LEFT, GestureKind.SHOWN), out.kinds())
        assertEquals(3, out[1].slide)
    }

    @Test
    fun backgroundClosesTheVisitAndForegroundStartsANewOne() {
        tracker.onItemSettled("a", null, 1)
        env.now += 30_000
        val bg = tracker.onBackground()
        assertEquals(listOf(GestureKind.LEFT), bg.kinds())
        assertEquals(LeftDetail.BACKGROUND, bg[0].detail)
        assertEquals(null, bg[0].quick)
        assertEquals(30_000L, bg[0].durationMs)
        // Nothing is recorded while in the background.
        assertTrue(tracker.onBackground().isEmpty())
        env.now += 3_600_000
        val fg = tracker.onForeground()
        assertEquals(listOf(GestureKind.SHOWN), fg.kinds())
        assertEquals("a", fg[0].cardId)
        // The new visit's duration starts at the return, not before.
        env.now += 1_000
        val left = tracker.onItemSettled("b", null, 1)[0]
        assertEquals(1_000L, left.durationMs)
        // Coming back counts as having been on the card: not a quick swipe-away.
        assertEquals(false, left.quick)
    }

    @Test
    fun dismissClosesTheVisit() {
        tracker.onItemSettled("a", null, 1)
        val out = tracker.onDismissed("a")
        assertEquals(LeftDetail.DISMISSED, out.single().detail)
        assertEquals(null, tracker.currentCardId)
        // The next item to settle opens a visit with no second "left".
        assertEquals(listOf(GestureKind.SHOWN), tracker.onItemSettled("b", null, 1).kinds())
    }

    @Test
    fun endLineClosesTheVisit() {
        tracker.onItemSettled("a", null, 1)
        assertEquals(LeftDetail.END, tracker.onEndReached().single().detail)
        assertTrue(tracker.onEndReached().isEmpty())
    }

    @Test
    fun eventsHaveUniqueIds() {
        val out = tracker.onItemSettled("a", null, 1) + (2..5).flatMap { tracker.onSlideSettled("a", it) } +
            tracker.onItemSettled("b", null, 1)
        assertEquals(out.size, out.map { it.id }.toSet().size)
    }
}
