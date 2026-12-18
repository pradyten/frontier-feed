package dev.frontierfeed.core.sync

import dev.frontierfeed.core.model.BundleRef
import dev.frontierfeed.core.model.DecodedBundle
import dev.frontierfeed.core.r2.R2Client
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.util.concurrent.TimeUnit

/** The sync engine against a fake R2 (a local MockWebServer) and an in-memory store. */
class SyncEngineTest {
    private val server = MockWebServer()
    private val today = LocalDate.of(2026, 12, 17)

    /** path → response; anything else is a 404. */
    private val routes = mutableMapOf<String, () -> MockResponse>()
    private val seen = mutableListOf<RecordedRequest>()

    private class FakeStore : SyncStore {
        var etag: String? = null
        val bundles = mutableMapOf<String, DecodedBundle>()
        val cardIds = mutableSetOf<String>()
        var outcome: String? = null
        override fun indexEtag() = etag
        override fun setIndexEtag(etag: String?) { this.etag = etag }
        override fun storedBundleDates() = bundles.keys.toSet()
        override fun storeBundle(ref: BundleRef, decoded: DecodedBundle, fetchedAtMillis: Long) {
            bundles[ref.date] = decoded
            if (decoded is DecodedBundle.Ok) cardIds += decoded.cards.map { it.card.id }
        }
        override fun recordOutcome(outcome: String, atMillis: Long) { this.outcome = outcome }
    }

    private inner class FakeCreds(var setUp: Boolean = true) : SyncCredentials {
        var rejected = false
        override fun cardsClient(): R2Client? = if (!setUp || rejected) null else R2Client(
            server.url("/").toString(), "ff-cards-dev", "00000000000000000000000000000fff", "0".repeat(64),
            OkHttpClient.Builder().readTimeout(5, TimeUnit.SECONDS).build(), { Instant.parse("2026-12-17T08:00:00Z") },
        )
        override fun markRejected() { rejected = true }
    }

    private val store = FakeStore()
    private val creds = FakeCreds()
    private val engine get() = SyncEngine(store, creds, { today }, { 0L })

    private fun ok(body: String, etag: String? = null) = MockResponse.Builder().code(200).body(body)
        .apply { if (etag != null) addHeader("ETag", etag) }.build()

    @Before fun setUp() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                synchronized(seen) { seen += request }
                return routes[request.target]?.invoke() ?: MockResponse.Builder().code(404).build()
            }
        }
        server.start()
    }

    @After fun tearDown() = server.close()

    private fun paths() = synchronized(seen) { seen.map { it.target } }

    @Test fun notSetUpDoesNothing() {
        creds.setUp = false
        assertEquals(SyncOutcome.NotSetUp, engine.run())
        assertTrue(paths().isEmpty())
        assertNull(store.outcome)
    }

    @Test fun firstSyncStoresBundlesInTheWindowAndSkipsBadCards() {
        routes["/ff-cards-dev/index.json"] = {
            ok(TestBundles.index("2026-08-01" to 2, "2026-12-15" to 3, "2026-12-16" to 2, "2026-12-17" to 1), "\"i1\"")
        }
        routes["/ff-cards-dev/bundles/2026-12-15.json"] = { ok(TestBundles.bundle("2026-12-15", good = 3)) }
        routes["/ff-cards-dev/bundles/2026-12-16.json"] = { ok(TestBundles.bundle("2026-12-16", good = 2, bad = 1)) }
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok("{\"schema_version\":\"9\",\"run_date\":\"2026-12-17\",\"cards\":[]}") }

        assertEquals(
            SyncOutcome.Synced(bundles = 2, cards = 5, skippedCards = 1, unusableBundles = 0, deferredBundles = 1),
            engine.run(),
        )
        assertEquals("the newer-version bundle isn't stored", setOf("2026-12-15", "2026-12-16"), store.bundles.keys)
        assertEquals(5, store.cardIds.size)
        assertEquals("1|\"i1\"", store.etag)
        assertEquals("synced", store.outcome)
        assertFalse("outside the 90-day window: never fetched", paths().any { "2026-08-01" in it })
    }

    @Test fun unusableBundleIsStoredAndNotRefetched() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-17" to 1), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok("<html>not json</html>") }
        assertEquals(SyncOutcome.Synced(1, 0, 0, 1), engine.run())
        assertTrue(store.bundles.getValue("2026-12-17") is DecodedBundle.Unusable)
    }

    @Test fun deferredBundleIsFetchedAgainAfterAnAppUpdate() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-17" to 1), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok("{\"schema_version\":\"9\",\"run_date\":\"2026-12-17\",\"cards\":[]}") }
        engine.run()
        assertTrue(store.bundles.isEmpty())
        // An older app version stored a tag for schema 0: this app ignores it and re-reads the index.
        store.etag = "0|\"i1\""
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok(TestBundles.bundle("2026-12-17", good = 1)) }
        seen.clear()
        assertEquals(SyncOutcome.Synced(1, 1, 0, 0), engine.run())
        assertNull("stale tag not sent", seen.first().headers["If-None-Match"])
    }

    @Test fun oversizedBundleIsUnusableNotRetried() {
        val small = object : SyncCredentials {
            override fun cardsClient(): R2Client = R2Client(
                server.url("/").toString(), "ff-cards-dev", "00000000000000000000000000000fff", "0".repeat(64),
                OkHttpClient(), { Instant.parse("2026-12-17T08:00:00Z") }, maxBodyBytes = 4096,
            )
            override fun markRejected() = Unit
        }
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-17" to 1), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok(" ".repeat(5000)) }
        assertEquals(SyncOutcome.Synced(1, 0, 0, 1), SyncEngine(store, small, { today }, { 0L }).run())
        assertEquals(DecodedBundle.Unusable("too-large"), store.bundles.getValue("2026-12-17"))
    }

    @Test fun unavailableCredentialRetries() {
        val engine = SyncEngine(store, object : SyncCredentials {
            override fun cardsClient(): R2Client? = throw CredentialUnavailableException()
            override fun markRejected() = error("must not be called")
        }, { today }, { 0L })
        assertEquals(SyncOutcome.RetryLater("credential-unavailable"), engine.run())
        assertTrue(paths().isEmpty())
    }

    @Test fun unchangedIndexIs304() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-16" to 2), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-16.json"] = { ok(TestBundles.bundle("2026-12-16", good = 2)) }
        engine.run()
        routes["/ff-cards-dev/index.json"] = { MockResponse.Builder().code(304).build() }
        assertEquals(SyncOutcome.UpToDate, engine.run())
        assertEquals("\"i1\"", seen.last().headers["If-None-Match"])
    }

    @Test fun onlyNewBundlesAreFetched() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-16" to 2), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-16.json"] = { ok(TestBundles.bundle("2026-12-16", good = 2)) }
        routes["/ff-cards-dev/bundles/2026-12-17.json"] = { ok(TestBundles.bundle("2026-12-17", good = 4)) }
        engine.run()
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-16" to 2, "2026-12-17" to 4), "\"i2\"") }
        seen.clear()
        assertEquals(SyncOutcome.Synced(1, 4, 0, 0), engine.run())
        assertEquals(listOf("/ff-cards-dev/index.json", "/ff-cards-dev/bundles/2026-12-17.json"), paths())
        assertEquals(6, store.cardIds.size)
    }

    @Test fun serverErrorRetriesAndKeepsTheOldEtag() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-16" to 2), "\"i1\"") }
        routes["/ff-cards-dev/bundles/2026-12-16.json"] = { MockResponse.Builder().code(503).build() }
        assertEquals(SyncOutcome.RetryLater("http-503"), engine.run())
        assertNull("the index isn't marked done", store.etag)
        assertTrue(store.bundles.isEmpty())

        routes["/ff-cards-dev/bundles/2026-12-16.json"] = { ok(TestBundles.bundle("2026-12-16", good = 2)) }
        assertEquals(SyncOutcome.Synced(1, 2, 0, 0), engine.run())
    }

    @Test fun authErrorMarksTheCredentialRejected() {
        routes["/ff-cards-dev/index.json"] = { MockResponse.Builder().code(403).build() }
        assertEquals(SyncOutcome.Rejected, engine.run())
        assertTrue(creds.rejected)
        assertEquals(SyncOutcome.NotSetUp, engine.run())   // stops calling R2 until a re-scan
    }

    @Test fun networkFailureRetries() {
        server.close()
        assertEquals(SyncOutcome.RetryLater("network"), engine.run())
    }

    @Test fun nothingPublishedYet() {
        assertEquals(SyncOutcome.UpToDate, engine.run())   // index.json is a 404
    }

    @Test fun brokenIndexIsReportedNotRetried() {
        routes["/ff-cards-dev/index.json"] = { ok("<html>oops</html>", "\"bad\"") }
        assertEquals(SyncOutcome.IndexUnreadable, engine.run())
        assertNull(store.etag)
    }

    @Test fun bundleGoneSinceTheIndexIsNotAnError() {
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index("2026-12-16" to 2), "\"i1\"") }
        assertEquals(SyncOutcome.UpToDate, engine.run())
        assertTrue(store.bundles.isEmpty())
    }

    @Test fun sevenTestBundles() {
        val dates = (0 until 7).map { today.minusDays(it.toLong()).toString() }
        routes["/ff-cards-dev/index.json"] = { ok(TestBundles.index(*dates.map { it to 3 }.toTypedArray()), "\"i7\"") }
        for (d in dates) routes["/ff-cards-dev/bundles/$d.json"] = { ok(TestBundles.bundle(d, good = 3)) }
        assertEquals(SyncOutcome.Synced(7, 21, 0, 0), engine.run())
        assertEquals(21, store.cardIds.size)
    }
}
