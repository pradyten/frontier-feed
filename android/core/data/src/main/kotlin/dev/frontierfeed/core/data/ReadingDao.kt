package dev.frontierfeed.core.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Transaction
import dev.frontierfeed.core.model.GestureEvent
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.model.LongPressChoice

/**
 * Reading state and gestures (#59). Blocking: callers run it off the main thread.
 *
 * [record] writes one gesture and its effect on card_state in one transaction, the moment it
 * happens, so a killed app loses nothing.
 */
@Dao
abstract class ReadingDao {
    @Query("SELECT * FROM card")
    abstract fun cards(): List<CardEntity>

    @Query("SELECT * FROM card_state")
    abstract fun states(): List<CardStateEntity>

    @Query("SELECT * FROM card_state WHERE card_id = :cardId")
    abstract fun state(cardId: String): CardStateEntity?

    /** The newest night that delivered at least one card. */
    @Query("SELECT MAX(date) FROM bundle WHERE card_count > 0")
    abstract fun latestBundleDate(): String?

    @Query("SELECT value FROM sync_state WHERE `key` = :key")
    abstract fun syncValue(key: String): String?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    abstract fun putSyncState(row: SyncStateEntity)

    @Query("SELECT * FROM gesture ORDER BY at, id")
    abstract fun gestures(): List<GestureEntity>

    @Query("SELECT COUNT(*) FROM gesture WHERE synced = 0")
    abstract fun unsyncedCount(): Int

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    abstract fun insertGesture(gesture: GestureEntity)

    @Query("INSERT OR IGNORE INTO card_state (card_id, last_slide_reached, finished, saved) VALUES (:cardId, 0, 0, 0)")
    abstract fun ensureState(cardId: String)

    @Query("UPDATE card_state SET first_seen = :at, seen_bundle = :bundle WHERE card_id = :cardId AND first_seen IS NULL")
    abstract fun markSeen(cardId: String, at: Long, bundle: String?): Int

    @Query("UPDATE card_state SET last_slide_reached = MAX(last_slide_reached, :slide) WHERE card_id = :cardId")
    abstract fun reachSlide(cardId: String, slide: Int)

    @Query("UPDATE card_state SET finished = 1 WHERE card_id = :cardId")
    abstract fun setFinished(cardId: String)

    @Query("UPDATE card_state SET saved = :saved WHERE card_id = :cardId")
    abstract fun setSaved(cardId: String, saved: Boolean)

    @Query("UPDATE card_state SET dismissed = :reason WHERE card_id = :cardId")
    abstract fun setDismissed(cardId: String, reason: String)

    /**
     * Stores [event] and applies it to card_state.
     *
     * @param latestBundle the newest bundle now, stamped on a card when it is first seen.
     * @param rotationCredits the ranker's credits after this card's slot (JSON), kept only when
     *   this is the card's first showing, so the rotation carries over to the next day.
     */
    @Transaction
    open fun record(event: GestureEvent, latestBundle: String?, rotationCredits: String? = null) {
        insertGesture(event.toEntity())
        ensureState(event.cardId)
        when (event.kind) {
            GestureKind.SHOWN -> {
                val first = markSeen(event.cardId, event.atMillis, latestBundle) == 1
                if (first && rotationCredits != null) putSyncState(SyncStateEntity(ROTATION_CREDITS, rotationCredits))
                reachSlide(event.cardId, event.slide)
            }
            GestureKind.SLIDE_REACHED -> reachSlide(event.cardId, event.slide)
            GestureKind.FINISHED -> setFinished(event.cardId)
            GestureKind.SAVE -> setSaved(event.cardId, true)
            GestureKind.UNSAVE -> setSaved(event.cardId, false)
            GestureKind.LONG_PRESS -> {
                val choice = LongPressChoice.entries.firstOrNull { it.wire == event.detail }
                if (choice != null && choice.removesCard) setDismissed(event.cardId, choice.wire)
            }
            else -> Unit
        }
    }

    companion object {
        /** sync_state key: the field rotation's running credits, JSON object group -> credit. */
        const val ROTATION_CREDITS = "rotation_credits"

        /** sync_state key: "1" once the "Tap any sentence" hint has been shown. */
        const val TAP_HINT_SHOWN = "tap_hint_shown"
    }
}

fun GestureEvent.toEntity() = GestureEntity(
    id = id, cardId = cardId, kind = kind.wire, slide = slide, at = atMillis, tzOffsetMin = tzOffsetMin,
    durationMs = durationMs, quick = quick, detail = detail, sentence = sentence, promptVersion = promptVersion,
)
