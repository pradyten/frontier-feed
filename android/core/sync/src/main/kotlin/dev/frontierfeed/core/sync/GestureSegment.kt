package dev.frontierfeed.core.sync

import dev.frontierfeed.core.data.GestureEntity
import dev.frontierfeed.core.model.DocKind
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.model.LeftDetail
import dev.frontierfeed.core.model.LongPressChoice
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Instant
import java.time.ZoneOffset
import java.util.UUID

/** R2 operations this UTC month so far, for the meters line (plan section 4). */
data class Meters(val month: String, val classA: Long, val classB: Long)

/**
 * The upload format for gestures: one JSONL segment per upload, matching
 * `schemas/gesture.schema.json` (#59). The schema is the contract with the job.
 *
 *     gestures/<device>/YYYY-MM-DD-<segment id>.jsonl
 *     {"type":"segment","format":1,"segment_id":…,"device":…,"created_at":…,"events":n}
 *     {"type":"gesture","id":…,"card_id":…,"kind":…,"slide":…,"at":…,"tz_offset_min":…, …}   × n
 *     {"type":"meters","month":"YYYY-MM","r2_class_a":…,"r2_class_b":…}                      optional
 *
 * Privacy: [sanitize] lets through only ids, enum values, numbers and booleans that fit the
 * schema, so a bug elsewhere can never put text into a segment.
 */
object GestureSegment {
    const val FORMAT = 1
    const val CONTENT_TYPE = "application/x-ndjson"

    private val UUID_RE = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    private val CARD_ID = Regex("^c1-[0-9a-f]{16}$")
    private val PROMPT_VERSION = Regex("^[A-Za-z0-9._-]{1,40}$")

    /** 2100-01-01 UTC in epoch ms: the schema's maximum for `at` and `created_at`. */
    const val MAX_AT_MS = 4_102_444_800_000L

    val KINDS: Set<String> = GestureKind.entries.map { it.wire }.toSet()
    val LONG_PRESS_DETAILS: Set<String> = LongPressChoice.entries.map { it.wire }.toSet()
    val LEFT_DETAILS: Set<String> = setOf(LeftDetail.BACKGROUND, LeftDetail.DISMISSED, LeftDetail.END)

    /** The citation doc kinds, by their JSON names in the card schema. */
    val SOURCE_DETAILS: Set<String> = DocKind.entries.map { it.name.lowercase() }.toSet()

    /**
     * The same gestures always get the same segment id (a name-based UUID of their ids), so if an
     * upload is retried with the same batch on the same UTC day (the key's date) it overwrites its
     * own object instead of adding one. Otherwise the job's dedup by gesture id covers the repeat.
     */
    fun segmentId(gestureIds: List<String>): String =
        UUID.nameUUIDFromBytes(gestureIds.joinToString("\n").toByteArray()).toString()

    fun key(deviceId: String, createdAtMillis: Long, segmentId: String): String {
        val date = Instant.ofEpochMilli(createdAtMillis).atZone(ZoneOffset.UTC).toLocalDate()
        return "gestures/$deviceId/$date-$segmentId.jsonl"
    }

    /**
     * The gesture as the schema allows it, or null when it can't be sent (a malformed id, an
     * unknown kind, a long press without a known choice, a left without a duration). Fields that
     * don't belong to the kind are dropped; an unknown detail is dropped, never sent.
     */
    fun sanitize(g: GestureEntity): GestureEntity? {
        if (!UUID_RE.matches(g.id) || !CARD_ID.matches(g.cardId) || g.kind !in KINDS) return null
        if (g.slide !in 1..5 || g.at !in 0..MAX_AT_MS || g.tzOffsetMin !in -840..840) return null
        val pv = g.promptVersion?.takeIf { PROMPT_VERSION.matches(it) }
        val base = g.copy(durationMs = null, quick = null, detail = null, sentence = null, promptVersion = pv)
        return when (g.kind) {
            GestureKind.LEFT.wire -> {
                val d = g.durationMs?.takeIf { it >= 0 } ?: return null
                base.copy(durationMs = d, quick = g.quick, detail = g.detail?.takeIf { it in LEFT_DETAILS })
            }
            GestureKind.LONG_PRESS.wire -> {
                val d = g.detail?.takeIf { it in LONG_PRESS_DETAILS } ?: return null
                base.copy(detail = d)
            }
            GestureKind.SOURCE_OPENED.wire ->
                base.copy(detail = g.detail?.takeIf { it in SOURCE_DETAILS }, sentence = g.sentence?.takeIf { it in 0..99 })
            else -> base
        }
    }

    /** One segment. [gestures] must already be sanitized and non-empty. */
    fun encode(deviceId: String, segmentId: String, createdAtMillis: Long, gestures: List<GestureEntity>, meters: Meters?): ByteArray {
        require(gestures.isNotEmpty()) { "a segment holds at least one gesture" }
        val out = StringBuilder()
        out.append(
            buildJsonObject {
                put("type", "segment")
                put("format", FORMAT)
                put("segment_id", segmentId)
                put("device", deviceId)
                put("created_at", createdAtMillis.coerceIn(0, MAX_AT_MS))   // a broken clock can't break the schema
                put("events", gestures.size)
            },
        ).append('\n')
        for (g in gestures) out.append(line(g)).append('\n')
        if (meters != null) {
            out.append(
                buildJsonObject {
                    put("type", "meters")
                    put("month", meters.month)
                    put("r2_class_a", meters.classA)
                    put("r2_class_b", meters.classB)
                },
            ).append('\n')
        }
        return out.toString().toByteArray()
    }

    private fun line(g: GestureEntity): JsonObject = buildJsonObject {
        put("type", "gesture")
        put("id", g.id)
        put("card_id", g.cardId)
        put("kind", g.kind)
        put("slide", g.slide)
        put("at", g.at)
        put("tz_offset_min", g.tzOffsetMin)
        g.durationMs?.let { put("duration_ms", it) }
        g.quick?.let { put("quick", it) }
        g.detail?.let { put("detail", it) }
        g.sentence?.let { put("sentence", it) }
        g.promptVersion?.let { put("prompt_version", it) }
    }
}
