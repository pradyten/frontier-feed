package dev.frontierfeed.core.sync

import dev.frontierfeed.core.model.BucketAccess
import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.r2.GetResult
import dev.frontierfeed.core.r2.R2Client
import dev.frontierfeed.core.r2.R2Exception
import dev.frontierfeed.core.r2.ResponseTooLargeException
import java.io.IOException
import java.time.Instant

/** The checks the set-up screen runs before it saves a code (#58 plan, section 3). */
enum class SetupCheck {
    /** The cards token can read the cards bucket (GET index.json; a 404 is fine). */
    CARDS_READ,
    /** The sync token can write, read back and delete a probe in the sync bucket. */
    SYNC_READ_WRITE,
    /** The cards token must fail a write to the cards bucket. */
    CARDS_READ_ONLY,
    /** Neither token can read the other token's bucket. */
    BUCKETS_SEPARATE,
}

/** Why a check failed. The set-up screen turns these into plain messages. */
enum class FailReason {
    /** R2 answered 401/403 to a call the token should be allowed to make. */
    TOKEN_REFUSED,
    /** R2 answered 404 to a write: the bucket in the code doesn't exist. */
    BUCKET_NOT_FOUND,
    /** The cards token could write (the probe it wrote was deleted again). */
    CARDS_TOKEN_CAN_WRITE,
    /** A token could read the other bucket. */
    TOKEN_REACHES_OTHER_BUCKET,
    /** The probe read back differently from what was written. */
    PROBE_MISMATCH,
    /** No answer from R2 (no connection, timeout). The later checks are skipped. */
    NETWORK,
    /** R2 answered with another error (5xx, unexpected 4xx). */
    SERVER_ERROR,
}

sealed interface CheckStatus {
    data object Pending : CheckStatus
    data object Passed : CheckStatus
    /** [httpStatus] is set for [FailReason.SERVER_ERROR]. */
    data class Failed(val reason: FailReason, val httpStatus: Int? = null) : CheckStatus
    /** Not run, because an earlier check couldn't reach R2. */
    data object Skipped : CheckStatus
}

/** Every check's status, in [SetupCheck] order. */
data class SetupReport(val checks: Map<SetupCheck, CheckStatus>) {
    val allPassed: Boolean get() = SetupCheck.entries.all { checks[it] == CheckStatus.Passed }

    companion object {
        fun pending() = SetupReport(SetupCheck.entries.associateWith { CheckStatus.Pending })
    }
}

/**
 * Runs the set-up checks against R2 with the tokens from a set-up code, before anything is saved.
 *
 * - Each check uses only the calls the phone needs anyway (get, put, delete). In total: three
 *   Class B reads and two Class A writes, one of which R2 refuses; deletes are free.
 * - The probe object is `setup-probe/<device id>.json` and holds only `{"probe":true,"at":…}`. It
 *   is deleted at once, also after a failed check.
 * - A network failure stops the run: the remaining checks show as skipped, nothing is saved, and
 *   the reader can try again.
 *
 * [client] makes a client for one key pair on one bucket; the bucket can differ from the key's own
 * (that's how [SetupCheck.BUCKETS_SEPARATE] asks R2 whether a token reaches the other bucket).
 * Calls block: run off the main thread.
 */
class SetupVerifier(
    private val client: (endpoint: String, keys: BucketAccess, bucket: String) -> R2Client,
    private val endpointFor: (SetupPayload) -> String = { it.endpoint },
    private val clock: () -> Instant = Instant::now,
) {
    /** Thrown inside a check when R2 can't be reached; ends the run. */
    private class Unreachable : Exception()

    fun verify(payload: SetupPayload, deviceId: String, onProgress: (SetupReport) -> Unit = {}): SetupReport {
        val endpoint = endpointFor(payload)
        val cards = client(endpoint, payload.cards, payload.cards.bucket)
        val sync = client(endpoint, payload.sync, payload.sync.bucket)
        val probeKey = "$PROBE_PREFIX$deviceId.json"

        val results = SetupReport.pending().checks.toMutableMap()
        val steps: List<Pair<SetupCheck, () -> CheckStatus>> = listOf(
            SetupCheck.CARDS_READ to { cardsRead(cards) },
            SetupCheck.SYNC_READ_WRITE to { syncReadWrite(sync, probeKey) },
            SetupCheck.CARDS_READ_ONLY to { cardsReadOnly(cards, probeKey) },
            SetupCheck.BUCKETS_SEPARATE to {
                val cardsOnSync = client(endpoint, payload.cards, payload.sync.bucket)
                val syncOnCards = client(endpoint, payload.sync, payload.cards.bucket)
                bucketsSeparate(cardsOnSync, syncOnCards)
            },
        )
        onProgress(SetupReport(results.toMap()))
        var reachable = true
        for ((check, run) in steps) {
            results[check] = if (!reachable) {
                CheckStatus.Skipped
            } else {
                try {
                    run()
                } catch (_: Unreachable) {
                    reachable = false
                    CheckStatus.Failed(FailReason.NETWORK)
                }
            }
            onProgress(SetupReport(results.toMap()))
        }
        return SetupReport(results.toMap())
    }

    private fun cardsRead(cards: R2Client): CheckStatus = r2 {
        try {
            when (cards.get(INDEX_KEY)) {
                is GetResult.Found, GetResult.NotFound, GetResult.NotModified -> CheckStatus.Passed
            }
        } catch (_: ResponseTooLargeException) {
            CheckStatus.Passed   // it could read it; the size is the sync's concern
        }
    }

    private fun syncReadWrite(sync: R2Client, key: String): CheckStatus = r2 {
        val body = """{"probe":true,"at":"${clock()}"}""".toByteArray()
        sync.put(key, body)
        try {
            val back = sync.get(key)
            if (back is GetResult.Found && back.body.contentEquals(body)) CheckStatus.Passed
            else CheckStatus.Failed(FailReason.PROBE_MISMATCH)
        } finally {
            sync.delete(key)
        }
    }

    private fun cardsReadOnly(cards: R2Client, key: String): CheckStatus {
        val wrote = try {
            cards.put(key, """{"probe":true}""".toByteArray())
            true
        } catch (e: R2Exception) {
            if (e.isAuth) return CheckStatus.Passed
            return serverError(e)
        } catch (_: IOException) {
            throw Unreachable()
        }
        if (wrote) runCatching { cards.delete(key) }   // best effort: it shouldn't have been able to
        return CheckStatus.Failed(FailReason.CARDS_TOKEN_CAN_WRITE)
    }

    private fun bucketsSeparate(cardsOnSync: R2Client, syncOnCards: R2Client): CheckStatus {
        for (c in listOf(cardsOnSync, syncOnCards)) {
            try {
                c.get(INDEX_KEY)
                // Any answer other than 401/403 (including 404: the bucket was searched) means the
                // token reaches that bucket.
                return CheckStatus.Failed(FailReason.TOKEN_REACHES_OTHER_BUCKET)
            } catch (e: R2Exception) {
                if (!e.isAuth) return serverError(e)
            } catch (_: ResponseTooLargeException) {
                return CheckStatus.Failed(FailReason.TOKEN_REACHES_OTHER_BUCKET)
            } catch (_: IOException) {
                throw Unreachable()
            }
        }
        return CheckStatus.Passed
    }

    /** Runs a check whose R2 calls should all succeed, mapping errors to a status. */
    private inline fun r2(block: () -> CheckStatus): CheckStatus = try {
        block()
    } catch (e: R2Exception) {
        when {
            e.isAuth -> CheckStatus.Failed(FailReason.TOKEN_REFUSED)
            e.status == 404 -> CheckStatus.Failed(FailReason.BUCKET_NOT_FOUND)
            else -> serverError(e)
        }
    } catch (_: IOException) {
        throw Unreachable()
    }

    private fun serverError(e: R2Exception) = CheckStatus.Failed(FailReason.SERVER_ERROR, e.status)

    companion object {
        const val INDEX_KEY = "index.json"
        const val PROBE_PREFIX = "setup-probe/"
    }
}
