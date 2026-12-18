package dev.frontierfeed.core.sync

import dev.frontierfeed.core.data.GestureEntity
import dev.frontierfeed.core.r2.R2Client
import dev.frontierfeed.core.r2.R2Exception
import java.io.IOException
import java.time.Instant
import java.time.YearMonth
import java.time.ZoneOffset

/** The gesture table, as the uploader sees it (Room in the app, a fake in tests). */
interface GestureOutbox {
    /** Up to [limit] gestures not uploaded yet, oldest first. */
    fun pending(limit: Int): List<GestureEntity>

    /** Marks gestures uploaded, in one transaction. */
    fun markSynced(ids: List<String>)

    /** R2 operations in [month] ("YYYY-MM") so far, or null when none were counted. */
    fun meters(month: String): Meters?

    /** For the status screen (#60): how the last upload ended. */
    fun recordOutcome(code: String, atMillis: Long)
}

/** Access to the sync bucket (ff-sync) from the stored set-up code. */
fun interface GestureCredentials {
    /**
     * A client for the sync bucket, or null when the phone isn't set up.
     * @throws CredentialUnavailableException when it may be readable later: the upload retries.
     */
    fun syncClient(): R2Client?
}

sealed interface UploadOutcome {
    val code: String

    data object NotSetUp : UploadOutcome { override val code = "not-set-up" }
    data object NothingToSend : UploadOutcome { override val code = "nothing" }
    /** [skipped]: gestures that didn't fit the schema; marked done so they never block the queue. */
    data class Uploaded(val segments: Int, val gestures: Int, val skipped: Int) : UploadOutcome {
        override val code = "uploaded"
    }
    /** R2 refused the sync token (401/403). Gestures stay queued until the reader re-scans. */
    data object Rejected : UploadOutcome { override val code = "rejected" }
    /**
     * R2 refused the request itself with another 4xx (e.g. 400, 413): retrying the same request
     * won't help, so no backoff loop. Gestures stay queued; the next scheduled run tries again.
     */
    data class Refused(val status: Int) : UploadOutcome { override val code = "refused" }
    data class RetryLater(val reason: String) : UploadOutcome { override val code = "retry" }
}

/**
 * Uploads gestures not sent yet as JSONL segments to the sync bucket (#59 plan section 5).
 *
 * Each pass takes up to [batchSize] of the oldest unsent gestures, PUTs them as one segment, then
 * marks them sent. If the PUT succeeds and the marking doesn't (the app is killed in between), the
 * next pass sends them again: the same batch on the same UTC day gets the same segment key and
 * overwrites itself. A retry on a later day, or with more gestures added to the batch, writes a
 * new object; the job deduplicates gestures by id, which is the real guarantee. Repeats until the
 * queue is empty or [maxSegments].
 *
 * A 401/403 does not mark the whole set-up code rejected (that would stop card syncing too); it is
 * recorded and the gestures wait. Plain Kotlin, tested against a fake R2. Logs nothing.
 */
class GestureUploader(
    private val outbox: GestureOutbox,
    private val credentials: GestureCredentials,
    private val deviceId: () -> String,
    private val nowMillis: () -> Long = System::currentTimeMillis,
    private val batchSize: Int = 500,
    private val maxSegments: Int = 20,
) {
    /**
     * One pass. Passes never overlap in this process (the periodic and the "now" work can be due
     * together): a second one waits, then usually finds nothing left to send.
     */
    fun run(): UploadOutcome = synchronized(LOCK) {
        val outcome = upload()
        if (outcome != UploadOutcome.NotSetUp) outbox.recordOutcome(outcome.code, nowMillis())
        outcome
    }

    private fun upload(): UploadOutcome {
        if (outbox.pending(1).isEmpty()) return UploadOutcome.NothingToSend
        val client = try {
            credentials.syncClient()
        } catch (_: CredentialUnavailableException) {
            return UploadOutcome.RetryLater("credential-unavailable")
        } ?: return UploadOutcome.NotSetUp
        val device = deviceId()

        var segments = 0
        var sent = 0
        var skipped = 0
        try {
            while (segments < maxSegments) {
                val batch = outbox.pending(batchSize)
                if (batch.isEmpty()) break
                val ok = batch.mapNotNull(GestureSegment::sanitize)
                if (ok.isNotEmpty()) {
                    val now = nowMillis()
                    val id = GestureSegment.segmentId(ok.map { it.id })
                    val body = GestureSegment.encode(device, id, now, ok, outbox.meters(month(now)))
                    client.put(GestureSegment.key(device, now, id), body, GestureSegment.CONTENT_TYPE)
                    segments++
                }
                outbox.markSynced(batch.map { it.id })
                sent += ok.size
                skipped += batch.size - ok.size
            }
        } catch (e: R2Exception) {
            return when {
                e.isAuth -> UploadOutcome.Rejected
                e.status in 400..499 && e.status !in TRANSIENT_4XX -> UploadOutcome.Refused(e.status)
                else -> UploadOutcome.RetryLater("http-${e.status}")
            }
        } catch (_: IOException) {
            return UploadOutcome.RetryLater("network")
        }
        return UploadOutcome.Uploaded(segments, sent, skipped)
    }

    private companion object {
        val LOCK = Any()

        /** 408 Request Timeout and 429 Too Many Requests: worth retrying with backoff. */
        val TRANSIENT_4XX = setOf(408, 429)
    }

    private fun month(millis: Long) = YearMonth.from(Instant.ofEpochMilli(millis).atZone(ZoneOffset.UTC)).toString()
}
