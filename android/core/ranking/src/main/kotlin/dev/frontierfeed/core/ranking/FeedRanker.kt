package dev.frontierfeed.core.ranking

import java.time.LocalDate

/** What the ranker needs to know about a stored card (never its text). */
data class RankCard(
    val id: String,
    val group: String,
    /** The night's bundle it came in, "YYYY-MM-DD". */
    val bundleDate: String,
    /** Its place in that bundle (the job's order). */
    val position: Int,
    val prior: Double,
    /** Unseen cards leave the feed after this day (90 days after creation). */
    val expires: LocalDate,
)

/** The reader's history with a card, from the card_state table. */
data class ReadState(
    /** When its hook was first on screen, or null when never seen. */
    val firstSeenMillis: Long?,
    /** The newest bundle on the phone when it was first seen. */
    val seenBundle: String?,
    /** Removed with "Not interesting" or "Junk". */
    val dismissed: Boolean,
)

/** One unseen card's place in the feed, with the rotation credits to keep once it is shown. */
data class Slot(val cardId: String, val creditsAfter: Map<String, Double>)

/**
 * The feed for one app open.
 *
 * @param seenToday cards already seen since the newest bundle arrived, in the order they were
 *   first seen. They sit before [unseen], reachable by swiping back (decision 3 on #59).
 * @param unseen the rest, in rotation order. The feed opens on the first of these.
 * @param unknownGroups groups on cards that have no share in the config (counted, never dropped).
 */
data class FeedPlan(
    val seenToday: List<String>,
    val unseen: List<Slot>,
    val unknownGroups: Set<String>,
)

/**
 * The M1 feed order (#59 plan section 6).
 *
 * - **Out:** dismissed cards, and cards past their `expires` day.
 * - **Seen today:** a card seen while the newest bundle was already on the phone stays reachable
 *   until a newer bundle arrives. After that it drops off the feed (a saved card stays on the
 *   phone for Saved, M2).
 * - **Unseen:** smooth weighted round-robin over the groups by their shares. Each group keeps a
 *   running credit; at every slot the groups that still have cards gain their share, the one
 *   with the most credit takes the slot and pays back the total. A group with no cards left
 *   skips its turn, so the quality bar is never lowered to fill a share. Credits carry over
 *   between days (the caller stores [Slot.creditsAfter] when a card is shown).
 * - **Within a group:** newest bundle first, then the bundle's own order, then prior score.
 * - A group missing from [shares] gets the smallest share there is.
 */
object FeedRanker {
    fun plan(
        cards: List<RankCard>,
        states: Map<String, ReadState>,
        latestBundle: String?,
        today: LocalDate,
        shares: Map<String, Double>,
        credits: Map<String, Double>,
    ): FeedPlan {
        val live = cards.filter { c ->
            val s = states[c.id]
            s?.dismissed != true && !today.isAfter(c.expires)
        }
        val (seen, unseen) = live.partition { states[it.id]?.firstSeenMillis != null }

        val seenToday = seen
            .filter { latestBundle != null && states.getValue(it.id).seenBundle == latestBundle }
            .sortedWith(compareBy({ states.getValue(it.id).firstSeenMillis }, { it.id }))
            .map { it.id }

        val known = shares.filterValues { it > 0 }
        val smallest = known.values.minOrNull() ?: 1.0
        val unknownGroups = unseen.map { it.group }.filter { it !in known }.toSet()
        val weights = known + unknownGroups.associateWith { smallest }

        val queues = unseen
            .groupBy { it.group }
            .mapValues { (_, list) ->
                ArrayDeque(
                    list.sortedWith(
                        compareByDescending<RankCard> { it.bundleDate }
                            .thenBy { it.position }
                            .thenByDescending { it.prior }
                            .thenBy { it.id },
                    ),
                )
            }

        val credit = HashMap(credits)
        val slots = ArrayList<Slot>(unseen.size)
        repeat(unseen.size) {
            val eligible = queues.filterValues { it.isNotEmpty() }.keys.sorted()
            val total = eligible.sumOf { weights.getValue(it) }
            for (g in eligible) credit[g] = (credit[g] ?: 0.0) + weights.getValue(g)
            // Ties go to the alphabetically first group, so the order is deterministic.
            val best = eligible.maxWith(compareBy<String> { credit.getValue(it) }.thenByDescending { it })
            credit[best] = credit.getValue(best) - total
            slots += Slot(queues.getValue(best).removeFirst().id, HashMap(credit))
        }
        return FeedPlan(seenToday, slots, unknownGroups)
    }
}
