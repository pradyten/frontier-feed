package dev.frontierfeed.core.sync

import dev.frontierfeed.core.data.BundleEntity
import dev.frontierfeed.core.data.CardEntity
import dev.frontierfeed.core.data.FeedDao
import dev.frontierfeed.core.data.SyncStateEntity
import dev.frontierfeed.core.model.BundleRef
import dev.frontierfeed.core.model.DecodedBundle
import dev.frontierfeed.core.r2.OpClass
import dev.frontierfeed.core.r2.OpsMeter
import java.time.YearMonth
import java.time.ZoneOffset

/** [SyncStore] on the Room database. */
class RoomSyncStore(private val dao: FeedDao) : SyncStore {
    override fun indexEtag() = dao.syncValue(INDEX_ETAG)?.takeIf { it.isNotEmpty() }

    override fun setIndexEtag(etag: String?) = dao.putSyncState(SyncStateEntity(INDEX_ETAG, etag ?: ""))

    override fun storedBundleDates() = dao.bundleDates().toSet()

    override fun storeBundle(ref: BundleRef, decoded: DecodedBundle, fetchedAtMillis: Long) {
        val cards = (decoded as? DecodedBundle.Ok)?.cards.orEmpty().mapIndexed { i, v ->
            val c = v.card
            CardEntity(
                id = c.id, json = v.json, group = c.group, lane = c.lane.name.lowercase(), prior = c.priorScore,
                created = c.created, expires = c.expires, bundleDate = ref.date, abstractOnly = c.abstractOnly,
                schemaVersion = c.schemaVersion, position = i,
            )
        }
        val bundle = BundleEntity(
            date = ref.date, key = ref.key, cardCount = cards.size,
            skippedCount = (decoded as? DecodedBundle.Ok)?.skipped ?: 0,
            unusable = (decoded as? DecodedBundle.Unusable)?.reason,
            fetchedAt = fetchedAtMillis,
        )
        dao.storeBundle(bundle, cards)
    }

    override fun recordOutcome(outcome: String, atMillis: Long) {
        dao.putSyncState(SyncStateEntity(LAST_OUTCOME, outcome))
        dao.putSyncState(SyncStateEntity(LAST_SYNC_AT, atMillis.toString()))
    }

    companion object {
        const val INDEX_ETAG = "index_etag"
        const val LAST_OUTCOME = "last_outcome"
        const val LAST_SYNC_AT = "last_sync_at"
    }
}

/** Counts the phone's R2 operations per UTC month in the r2_ops table. */
class RoomOpsMeter(private val dao: FeedDao, private val nowMillis: () -> Long = System::currentTimeMillis) : OpsMeter {
    override fun count(op: OpClass) {
        val month = YearMonth.from(java.time.Instant.ofEpochMilli(nowMillis()).atZone(ZoneOffset.UTC)).toString()
        when (op) {
            OpClass.A -> dao.addOps(month, 1, 0)
            OpClass.B -> dao.addOps(month, 0, 1)
            OpClass.FREE -> Unit
        }
    }
}
