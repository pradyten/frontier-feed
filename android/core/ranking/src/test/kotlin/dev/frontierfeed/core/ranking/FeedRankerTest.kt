package dev.frontierfeed.core.ranking

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate
import kotlin.math.abs

class FeedRankerTest {
    private val today = LocalDate.of(2026, 12, 17)
    private val shares = mapOf("A" to 0.283, "B" to 0.283, "C" to 0.283, "D" to 0.075, "E" to 0.075)

    private fun card(id: String, group: String, bundle: String = "2026-12-17", position: Int = 0, prior: Double = 1.0, expires: LocalDate = today.plusDays(90)) =
        RankCard(id, group, bundle, position, prior, expires)

    private fun plan(
        cards: List<RankCard>,
        states: Map<String, ReadState> = emptyMap(),
        latest: String? = "2026-12-17",
        credits: Map<String, Double> = emptyMap(),
        s: Map<String, Double> = shares,
    ) = FeedRanker.plan(cards, states, latest, today, s, credits)

    @Test
    fun over1000PicksEachGroupIsWithinOneOfItsShare() {
        val cards = shares.keys.flatMap { g -> (0 until 1000).map { card("$g$it", g, position = it) } }
        val picks = plan(cards).unseen.take(1000)
        val total = shares.values.sum()
        val counts = HashMap<String, Int>()
        picks.forEachIndexed { i, slot ->
            val g = slot.cardId.take(1)
            counts[g] = (counts[g] ?: 0) + 1
            // The bound holds at every prefix, not only at 1000.
            for ((group, share) in shares) {
                val expected = (i + 1) * share / total
                assertTrue("$group after ${i + 1}", abs((counts[group] ?: 0) - expected) <= 1.0)
            }
        }
    }

    @Test
    fun emptyGroupSkipsItsTurnAndNothingIsLost() {
        val cards = listOf(card("a1", "A"), card("a2", "A"), card("d1", "D"))
        val order = plan(cards).unseen.map { it.cardId }
        assertEquals(setOf("a1", "a2", "d1"), order.toSet())
        assertEquals(3, order.size)
    }

    @Test
    fun groupMissingFromConfigGetsTheSmallestShareAndIsReported() {
        val cards = (0 until 20).map { card("a$it", "A", position = it) } + (0 until 20).map { card("x$it", "Unknown", position = it) }
        val p = plan(cards, s = mapOf("A" to 0.283, "D" to 0.075))
        assertEquals(setOf("Unknown"), p.unknownGroups)
        val firstTen = p.unseen.take(10).count { it.cardId.startsWith("x") }
        // 0.075 / (0.283 + 0.075) of 10 slots is about 2.
        assertTrue(firstTen in 1..3)
        assertEquals(40, p.unseen.size)
    }

    @Test
    fun noSharesAtAllStillOrdersEveryCard() {
        val p = plan(listOf(card("a", "A"), card("b", "B")), s = emptyMap())
        assertEquals(2, p.unseen.size)
    }

    @Test
    fun outputIsDeterministic() {
        val cards = shares.keys.flatMap { g -> (0 until 5).map { card("$g$it", g, position = it) } }
        assertEquals(plan(cards), plan(cards.shuffled(java.util.Random(7))))
    }

    @Test
    fun withinAGroupNewestBundleThenBundleOrderThenPrior() {
        val cards = listOf(
            card("old", "A", bundle = "2026-12-16", position = 0, prior = 9.0),
            card("new1", "A", position = 1, prior = 1.0),
            card("new0", "A", position = 0, prior = 0.5),
            card("new1b", "A", position = 1, prior = 2.0),
        )
        assertEquals(listOf("new0", "new1b", "new1", "old"), plan(cards).unseen.map { it.cardId })
    }

    @Test
    fun expiryAtTheBoundaryDay() {
        val cards = listOf(
            card("lastDay", "A", expires = today),
            card("past", "A", expires = today.minusDays(1)),
        )
        assertEquals(listOf("lastDay"), plan(cards).unseen.map { it.cardId })
    }

    @Test
    fun dismissedCardsAreOut() {
        val p = plan(listOf(card("a", "A"), card("b", "A")), states = mapOf("a" to ReadState(null, null, dismissed = true)))
        assertEquals(listOf("b"), p.unseen.map { it.cardId })
        assertTrue(p.seenToday.isEmpty())
    }

    @Test
    fun seenCardsStayUntilTheNextBundleThenDrop() {
        val cards = listOf(card("s1", "A"), card("s2", "B"), card("old", "A", bundle = "2026-12-16"), card("u", "C"))
        val states = mapOf(
            "s1" to ReadState(2_000, "2026-12-17", false),
            "s2" to ReadState(1_000, "2026-12-17", false),
            "old" to ReadState(500, "2026-12-16", false),
        )
        val p = plan(cards, states)
        assertEquals(listOf("s2", "s1"), p.seenToday)
        assertEquals(listOf("u"), p.unseen.map { it.cardId })

        // The next night's bundle arrives: everything seen drops off.
        val next = plan(cards + card("n", "A", bundle = "2026-12-18"), states, latest = "2026-12-18")
        assertTrue(next.seenToday.isEmpty())
        assertEquals(setOf("u", "n"), next.unseen.map { it.cardId }.toSet())
    }

    @Test
    fun creditsCarryOverBetweenDays() {
        val cards = listOf(card("a", "A"), card("b", "B"))
        val first = plan(cards, s = mapOf("A" to 1.0, "B" to 1.0)).unseen
        assertEquals("a", first[0].cardId)
        // Yesterday A was shown first: today B goes first.
        val today2 = plan(cards, s = mapOf("A" to 1.0, "B" to 1.0), credits = first[0].creditsAfter).unseen
        assertEquals("b", today2[0].cardId)
    }

    @Test
    fun creditsStayBounded() {
        val cards = listOf(card("a", "A")) + (0 until 50).map { card("d$it", "D", position = it) }
        val p = plan(cards)
        val last = p.unseen.last().creditsAfter
        assertTrue(last.values.all { abs(it) < 10.0 })
    }
}
