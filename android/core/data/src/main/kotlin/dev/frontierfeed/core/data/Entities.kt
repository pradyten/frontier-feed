package dev.frontierfeed.core.data

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/*
 * Room tables. Version 1 (#58); version 2 (#59) adds card.position, card_state and gesture; M2 the rest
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
    /** Its place in the bundle (the job's order). 0 for cards stored before version 2. */
    @ColumnInfo(defaultValue = "0") val position: Int = 0,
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

/**
 * The reader's history with one card (#59). A row exists once anything happened to the card.
 * Card text is never here: only times, slide numbers and flags.
 */
@Entity(tableName = "card_state")
data class CardStateEntity(
    @PrimaryKey @ColumnInfo(name = "card_id") val cardId: String,
    /** Epoch ms when its hook was first on screen; null while unseen. */
    @ColumnInfo(name = "first_seen") val firstSeen: Long? = null,
    /** The newest bundle on the phone at that moment: seen cards stay until a newer one arrives. */
    @ColumnInfo(name = "seen_bundle") val seenBundle: String? = null,
    /** The furthest slide reached, 1 to 5 (0 while unseen). M2's concept tracker reads it. */
    @ColumnInfo(name = "last_slide_reached") val lastSlideReached: Int = 0,
    val finished: Boolean = false,
    val saved: Boolean = false,
    /** "not_interesting" or "junk" when removed from the feed; null otherwise. */
    val dismissed: String? = null,
)

/**
 * One reading gesture ([dev.frontierfeed.core.model.GestureEvent]), written the moment it
 * happens and uploaded later (synced = true afterwards). No card text, ever.
 */
@Entity(tableName = "gesture", indices = [Index("synced")])
data class GestureEntity(
    @PrimaryKey val id: String,
    @ColumnInfo(name = "card_id") val cardId: String,
    val kind: String,
    val slide: Int,
    val at: Long,
    @ColumnInfo(name = "tz_offset_min") val tzOffsetMin: Int,
    @ColumnInfo(name = "duration_ms") val durationMs: Long?,
    val quick: Boolean?,
    val detail: String?,
    val sentence: Int?,
    @ColumnInfo(name = "prompt_version") val promptVersion: String?,
    val synced: Boolean = false,
)
