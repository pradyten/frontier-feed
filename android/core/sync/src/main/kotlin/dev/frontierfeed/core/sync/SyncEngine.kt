package dev.frontierfeed.core.sync

import dev.frontierfeed.core.model.BundleDecoder
import dev.frontierfeed.core.model.BundleIndex
import dev.frontierfeed.core.model.BundleRef
import dev.frontierfeed.core.model.CardJson
import dev.frontierfeed.core.model.DecodedBundle
import dev.frontierfeed.core.model.SUPPORTED_SCHEMA_VERSION
import dev.frontierfeed.core.r2.GetResult
import dev.frontierfeed.core.r2.R2Client
import dev.frontierfeed.core.r2.R2Exception
import dev.frontierfeed.core.r2.ResponseTooLargeException
import kotlinx.serialization.SerializationException
import java.io.IOException
import java.time.LocalDate
import java.time.format.DateTimeParseException

/** What the engine needs from storage on the phone (Room in the app, a fake in tests). */
interface SyncStore {
    fun indexEtag(): String?
    fun setIndexEtag(etag: String?)
    fun storedBundleDates(): Set<String>
    /** Stores a bundle record and its valid cards in one transaction. */
    fun storeBundle(ref: BundleRef, decoded: DecodedBundle, fetchedAtMillis: Long)
    /** Bookkeeping for the status screen: when the last sync ended and how. */
    fun recordOutcome(outcome: String, atMillis: Long)
}

/** The stored credential exists but couldn't be read just now (e.g. a Keystore hiccup). */
class CredentialUnavailableException : Exception("credential unavailable")

/** Access to the cards bucket from the stored set-up code. */
interface SyncCredentials {
    /**
     * A client for the cards bucket, or null when not set up, lost, or rejected by R2.
     * @throws CredentialUnavailableException when it may be readable later: the sync retries.
     */
    fun cardsClient(): R2Client?
    /** R2 answered 401/403: stop syncing until the reader re-scans. */
    fun markRejected()
}

sealed interface SyncOutcome {
    val code: String

    data object NotSetUp : SyncOutcome { override val code = "not-set-up" }
    data object UpToDate : SyncOutcome { override val code = "up-to-date" }
    /** [deferredBundles]: written for a newer app (unknown schema version); fetched again after an update. */
    data class Synced(
        val bundles: Int,
        val cards: Int,
        val skippedCards: Int,
        val unusableBundles: Int,
        val deferredBundles: Int = 0,
    ) : SyncOutcome {
        override val code = "synced"
    }
    data object Rejected : SyncOutcome { override val code = "rejected" }
    data object IndexUnreadable : SyncOutcome { override val code = "index-unreadable" }
    /** A network or server error: try again later with backoff. */
    data class RetryLater(val reason: String) : SyncOutcome { override val code = "retry" }
}

/**
 * One bundle sync (#58 plan, section 5):
 * 1. No usable credential → nothing to do (success, so WorkManager doesn't retry forever).
 * 2. GET index.json with If-None-Match set to the stored ETag; 304 → up to date.
 * 3. For each bundle within the window (default 90 days) not stored yet: GET it, decode and check
 *    it one card at a time, store the valid cards and the bundle record together.
 * 4. Only after every bundle is stored is the index ETag saved, so an interrupted sync re-reads
 *    the index next time instead of thinking it is done.
 * Network and 5xx errors → [SyncOutcome.RetryLater]; 401/403 → the credential is marked rejected;
 * an unusable bundle is recorded (never retried in a loop).
 *
 * Plain Kotlin (no Android), so it is tested on the JVM against a fake R2 server.
 * Logs nothing; outcomes are codes and counts, never card text.
 */
class SyncEngine(
    private val store: SyncStore,
    private val credentials: SyncCredentials,
    private val today: () -> LocalDate = LocalDate::now,
    private val nowMillis: () -> Long = System::currentTimeMillis,
    private val windowDays: Long = 90,
) {
    fun run(): SyncOutcome {
        val outcome = sync()
        if (outcome != SyncOutcome.NotSetUp) store.recordOutcome(outcome.code, nowMillis())
        return outcome
    }

    private fun sync(): SyncOutcome {
        val client = try {
            credentials.cardsClient()
        } catch (_: CredentialUnavailableException) {
            return SyncOutcome.RetryLater("credential-unavailable")
        } ?: return SyncOutcome.NotSetUp
        return try {
            syncWith(client)
        } catch (e: R2Exception) {
            if (e.isAuth) {
                credentials.markRejected()
                SyncOutcome.Rejected
            } else {
                SyncOutcome.RetryLater("http-${e.status}")
            }
        } catch (_: IOException) {
            SyncOutcome.RetryLater("network")
        }
    }

    private fun syncWith(client: R2Client): SyncOutcome {
        val indexResult = try {
            client.get(INDEX_KEY, storedEtag())
        } catch (_: ResponseTooLargeException) {
            return SyncOutcome.IndexUnreadable
        }
        val (indexBytes, etag) = when (val r = indexResult) {
            GetResult.NotModified -> return SyncOutcome.UpToDate
            GetResult.NotFound -> return SyncOutcome.UpToDate   // nothing published yet
            is GetResult.Found -> r.body to r.etag
        }
        val index = try {
            CardJson.decodeFromString(BundleIndex.serializer(), indexBytes.decodeToString())
        } catch (_: SerializationException) {
            return SyncOutcome.IndexUnreadable
        } catch (_: IllegalArgumentException) {
            return SyncOutcome.IndexUnreadable
        }

        val oldest = today().minusDays(windowDays)
        val have = store.storedBundleDates()
        val wanted = index.bundles
            .filter { it.date !in have }
            .filter { ref -> parseDate(ref.date)?.let { !it.isBefore(oldest) } ?: false }
            .sortedBy { it.date }

        var bundles = 0
        var cards = 0
        var skipped = 0
        var unusable = 0
        var deferred = 0
        for (ref in wanted) {
            val decoded = try {
                when (val r = client.get(ref.key)) {
                    is GetResult.Found -> BundleDecoder.decode(r.body)
                    else -> continue   // gone since the index was written (retention); not an error
                }
            } catch (_: ResponseTooLargeException) {
                DecodedBundle.Unusable("too-large")
            }
            if (decoded is DecodedBundle.UnsupportedVersion) {
                deferred++   // not stored: an app update can read it later
                continue
            }
            store.storeBundle(ref, decoded, nowMillis())
            bundles++
            when (decoded) {
                is DecodedBundle.Ok -> { cards += decoded.cards.size; skipped += decoded.skipped }
                is DecodedBundle.Unusable -> unusable++
                is DecodedBundle.UnsupportedVersion -> Unit
            }
        }
        store.setIndexEtag(etag?.let { "$SUPPORTED_SCHEMA_VERSION|$it" })
        return if (bundles == 0 && deferred == 0) SyncOutcome.UpToDate
        else SyncOutcome.Synced(bundles, cards, skipped, unusable, deferred)
    }

    /**
     * The stored index ETag is tagged with the schema version this app reads. After an app update
     * that reads a newer version, the tag differs, so the index is fetched again in full and
     * bundles deferred for their version are picked up.
     */
    private fun storedEtag(): String? {
        val tagged = store.indexEtag() ?: return null
        val prefix = "$SUPPORTED_SCHEMA_VERSION|"
        return if (tagged.startsWith(prefix)) tagged.removePrefix(prefix) else null
    }

    private fun parseDate(s: String): LocalDate? = try {
        LocalDate.parse(s)
    } catch (_: DateTimeParseException) {
        null
    }

    companion object {
        const val INDEX_KEY = "index.json"
    }
}
