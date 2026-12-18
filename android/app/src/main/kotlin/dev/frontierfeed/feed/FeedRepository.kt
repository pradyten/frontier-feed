package dev.frontierfeed.feed

import dev.frontierfeed.core.data.ReadingDao
import dev.frontierfeed.core.data.SyncStateEntity
import dev.frontierfeed.core.model.AppConfig
import dev.frontierfeed.core.model.Card
import dev.frontierfeed.core.model.CardJson
import dev.frontierfeed.core.model.GestureEvent
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.ranking.FeedRanker
import dev.frontierfeed.core.ranking.RankCard
import dev.frontierfeed.core.ranking.ReadState
import dev.frontierfeed.ui.FeedItem
import dev.frontierfeed.ui.Fit
import kotlinx.serialization.SerializationException
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import java.time.LocalDate
import java.time.format.DateTimeParseException

/**
 * Builds the feed from Room and writes gestures back (#59). Blocking: run it off the main thread
 * (the app uses one background thread for all writes, so they land in the order they happened).
 * Nothing here logs card text or gestures.
 */
class FeedRepository(
    private val dao: ReadingDao,
    private val config: AppConfig = AppConfig.DEFAULT,
    private val today: () -> LocalDate = { LocalDate.now() },
) {
    /** The feed for one app open. [creditsAfter] maps an unseen card to the rotation after it. */
    class Loaded(
        val items: List<FeedItem>,
        val firstUnseen: Int,
        val creditsAfter: Map<String, Map<String, Double>>,
        val latestBundle: String?,
        val showTapHint: Boolean,
    )

    private val creditsSerializer = MapSerializer(String.serializer(), Double.serializer())

    fun load(): Loaded {
        val rows = dao.cards()
        val cards = HashMap<String, Card>()
        val rank = ArrayList<RankCard>(rows.size)
        for (row in rows) {
            // Every stored card passed the checks at sync; a row that no longer decodes is skipped.
            val card = try {
                CardJson.decodeFromString(Card.serializer(), row.json)
            } catch (_: SerializationException) {
                null
            } catch (_: IllegalArgumentException) {
                null
            } ?: continue
            val expires = try {
                LocalDate.parse(row.expires)
            } catch (_: DateTimeParseException) {
                continue
            }
            cards[row.id] = card
            rank += RankCard(row.id, row.group, row.bundleDate, row.position, row.prior, expires)
        }
        val stateRows = dao.states().associateBy { it.cardId }
        val states = stateRows.mapValues { (_, s) -> ReadState(s.firstSeen, s.seenBundle, s.dismissed != null) }
        val latest = dao.latestBundleDate()
        val plan = FeedRanker.plan(rank, states, latest, today(), config.shares, loadCredits())

        val order = plan.seenToday + plan.unseen.map { it.cardId }
        val items = order.map { id -> FeedItem(cards.getValue(id), saved = stateRows[id]?.saved == true) }
        return Loaded(
            items = items,
            firstUnseen = plan.seenToday.size,
            creditsAfter = plan.unseen.associate { it.cardId to it.creditsAfter },
            latestBundle = latest,
            showTapHint = dao.syncValue(ReadingDao.TAP_HINT_SHOWN) == null,
        )
    }

    fun record(event: GestureEvent, loaded: Loaded) {
        val credits = if (event.kind == GestureKind.SHOWN) loaded.creditsAfter[event.cardId] else null
        dao.record(event, loaded.latestBundle, credits?.let { CardJson.encodeToString(creditsSerializer, it) })
    }

    fun tapHintShown() = dao.putSyncState(SyncStateEntity(ReadingDao.TAP_HINT_SHOWN, "1"))

    /**
     * Counts how slides fitted (plan §10's step-down rate): no text, just three counters. They
     * travel with the gesture upload in a later #59 PR.
     */
    fun countFit(fit: Fit) {
        val key = "fit_" + fit.name.lowercase()
        val now = dao.syncValue(key)?.toLongOrNull() ?: 0
        dao.putSyncState(SyncStateEntity(key, (now + 1).toString()))
    }

    private fun loadCredits(): Map<String, Double> {
        val json = dao.syncValue(ReadingDao.ROTATION_CREDITS) ?: return emptyMap()
        return try {
            CardJson.decodeFromString(creditsSerializer, json)
        } catch (_: SerializationException) {
            emptyMap()
        } catch (_: IllegalArgumentException) {
            emptyMap()
        }
    }
}
