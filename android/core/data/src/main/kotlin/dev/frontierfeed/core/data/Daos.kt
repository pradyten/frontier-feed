package dev.frontierfeed.core.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Transaction

/** Blocking DAOs: callers run them off the main thread (the sync worker runs on Dispatchers.IO). */
@Dao
abstract class FeedDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    abstract fun insertCards(cards: List<CardEntity>)

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    abstract fun insertBundle(bundle: BundleEntity)

    /** A bundle and its cards land together or not at all. */
    @Transaction
    open fun storeBundle(bundle: BundleEntity, cards: List<CardEntity>) {
        insertCards(cards)
        insertBundle(bundle)
    }

    @Query("SELECT date FROM bundle")
    abstract fun bundleDates(): List<String>

    @Query("SELECT COUNT(*) FROM card")
    abstract fun cardCount(): Int

    @Query("SELECT COUNT(*) FROM bundle")
    abstract fun bundleCount(): Int

    /** Cards dropped by the on-phone checks, over all stored bundles. */
    @Query("SELECT COALESCE(SUM(skipped_count), 0) FROM bundle")
    abstract fun skippedCardCount(): Int

    @Query("SELECT value FROM sync_state WHERE `key` = :key")
    abstract fun syncValue(key: String): String?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    abstract fun putSyncState(row: SyncStateEntity)

    @Query("INSERT OR IGNORE INTO r2_ops (month, class_a, class_b) VALUES (:month, 0, 0)")
    abstract fun ensureMonth(month: String)

    @Query("UPDATE r2_ops SET class_a = class_a + :a, class_b = class_b + :b WHERE month = :month")
    abstract fun bump(month: String, a: Long, b: Long)

    @Transaction
    open fun addOps(month: String, a: Long, b: Long) {
        ensureMonth(month)
        bump(month, a, b)
    }

    @Query("SELECT * FROM r2_ops WHERE month = :month")
    abstract fun ops(month: String): R2OpsEntity?
}
