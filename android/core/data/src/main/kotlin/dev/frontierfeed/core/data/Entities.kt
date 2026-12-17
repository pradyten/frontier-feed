package dev.frontierfeed.core.data

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey

/*
 * Room tables, schema version 1 (#58). #59 adds card_state and gesture; M2 the rest
 * (implementation plan section 5). Card text lives only in card.json, on the phone.
 */

/** One card, as the night's bundle delivered it (the original JSON, already checked). */
@Entity(tableName = "card")
data class CardEntity(
    @PrimaryKey val id: String,
    val json: String,
    val group: String,
    val lane: String,
    val prior: Double,
    val created: String,
    val expires: String,
    @ColumnInfo(name = "bundle_date") val bundleDate: String,
    @ColumnInfo(name = "abstract_only") val abstractOnly: Boolean,
    @ColumnInfo(name = "schema_version") val schemaVersion: String,
)

/** A bundle that has been fetched (and so is never fetched again). */
@Entity(tableName = "bundle")
data class BundleEntity(
    @PrimaryKey val date: String,
    val key: String,
    @ColumnInfo(name = "card_count") val cardCount: Int,
    @ColumnInfo(name = "skipped_count") val skippedCount: Int,
    /** Null when the bundle was readable; otherwise a short reason code (never card text). */
    val unusable: String?,
    @ColumnInfo(name = "fetched_at") val fetchedAt: Long,
)

/** Small sync bookkeeping: the index ETag, the last sync time, the last error kind. */
@Entity(tableName = "sync_state")
data class SyncStateEntity(@PrimaryKey val key: String, val value: String)

/** The phone's R2 operations per month ("YYYY-MM"), for the free-tier meter (plan §4). */
@Entity(tableName = "r2_ops")
data class R2OpsEntity(
    @PrimaryKey val month: String,
    @ColumnInfo(name = "class_a") val classA: Long,
    @ColumnInfo(name = "class_b") val classB: Long,
)
