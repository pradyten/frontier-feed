package dev.frontierfeed.core.sync

import dev.frontierfeed.core.data.FeedDatabase
import dev.frontierfeed.core.data.GestureEntity
import dev.frontierfeed.core.data.SyncStateEntity

/**
 * [GestureOutbox] on the Room database's gesture table. Blocking: run it off the main thread.
 *
 * Plain SQL through Room's connection rather than a new DAO, so this slice needs no change to
 * the database class; the queries touch only the gesture table's own columns.
 */
class RoomGestureOutbox(private val db: FeedDatabase) : GestureOutbox {
    override fun pending(limit: Int): List<GestureEntity> {
        val out = mutableListOf<GestureEntity>()
        db.query(
            "SELECT id, card_id, kind, slide, at, tz_offset_min, duration_ms, quick, detail, sentence, prompt_version " +
                "FROM gesture WHERE synced = 0 ORDER BY at, id LIMIT ?",
            arrayOf(limit),
        ).use { c ->
            while (c.moveToNext()) {
                out += GestureEntity(
                    id = c.getString(0),
                    cardId = c.getString(1),
                    kind = c.getString(2),
                    slide = c.getInt(3),
                    at = c.getLong(4),
                    tzOffsetMin = c.getInt(5),
                    durationMs = if (c.isNull(6)) null else c.getLong(6),
                    quick = if (c.isNull(7)) null else c.getInt(7) != 0,
                    detail = if (c.isNull(8)) null else c.getString(8),
                    sentence = if (c.isNull(9)) null else c.getInt(9),
                    promptVersion = if (c.isNull(10)) null else c.getString(10),
                    synced = false,
                )
            }
        }
        return out
    }

    override fun markSynced(ids: List<String>) {
        if (ids.isEmpty()) return
        db.runInTransaction {
            val w = db.openHelper.writableDatabase
            // SQLite allows 999 bound parameters per statement on old versions; stay well under.
            for (chunk in ids.chunked(500)) {
                val marks = chunk.joinToString(",") { "?" }
                w.execSQL("UPDATE gesture SET synced = 1 WHERE id IN ($marks)", chunk.toTypedArray())
            }
        }
    }

    override fun meters(month: String): Meters? =
        db.feedDao().ops(month)?.let { Meters(month, it.classA, it.classB) }

    override fun recordOutcome(code: String, atMillis: Long) {
        db.feedDao().putSyncState(SyncStateEntity(LAST_OUTCOME, code))
        db.feedDao().putSyncState(SyncStateEntity(LAST_AT, atMillis.toString()))
    }

    companion object {
        const val LAST_OUTCOME = "gesture_upload_outcome"
        const val LAST_AT = "gesture_upload_at"
    }
}
