package dev.frontierfeed.core.sync

import dev.frontierfeed.core.model.BucketAccess
import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.r2.R2Client
import mockwebserver3.MockWebServer
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.util.concurrent.TimeUnit

/** The set-up checks against a fake R2 with scoped tokens. All keys are fake. */
class SetupVerifierTest {
    private val server = MockWebServer()
    private val r2 = FakeR2()
    private val cardsKey = "0000000000000000000000000000c0de"
    private val syncKey = "00000000000000000000000000005c0d"
    private val device = "6f1c2a3b-0000-4000-8000-000000000001"
    private val payload = SetupPayload(
        "0123456789abcdef0123456789abcdef",
        BucketAccess("ff-cards-dev", cardsKey, "1".repeat(64)),
        BucketAccess("ff-sync-dev", syncKey, "2".repeat(64)),
        LocalDate.of(2027, 12, 17),
    )
    private val http = OkHttpClient.Builder().readTimeout(5, TimeUnit.SECONDS).build()
    private fun verifier(endpoint: String = server.url("/").toString()) = SetupVerifier(
        client = { e, keys, bucket ->
            R2Client(e, bucket, keys.accessKeyId, keys.secretAccessKey, http, { Instant.parse("2026-12-17T08:00:00Z") })
        },
        endpointFor = { endpoint },
        clock = { Instant.parse("2026-12-17T08:00:00Z") },
    )

    @Before fun setUp() {
        server.dispatcher = r2
        server.start()
        r2.tokens[cardsKey] = FakeR2.Token(setOf("ff-cards-dev"), write = false)
        r2.tokens[syncKey] = FakeR2.Token(setOf("ff-sync-dev"), write = true)
    }

    @After fun tearDown() = server.close()

    private fun run(): SetupReport = verifier().verify(payload, device)

    @Test fun correctlyScopedTokensPassAndLeaveNoProbe() {
        val progress = mutableListOf<SetupReport>()
        val report = verifier().verify(payload, device) { progress += it }
        assertTrue(report.checks.toString(), report.allPassed)
        assertTrue("the probe is deleted", r2.objects.isEmpty())
        assertEquals("one update before the checks, one per check", 5, progress.size)
        assertEquals(SetupReport.pending(), progress.first())
        assertTrue(r2.requests.any { it.startsWith("PUT /ff-cards-dev/setup-probe/$device.json → 403") })
    }

    @Test fun indexPresentStillPasses() {
        r2.objects["ff-cards-dev/index.json"] = """{"bundles":[]}""".toByteArray()
        assertTrue(run().allPassed)
    }

    @Test fun cardsTokenThatCanWriteIsRefusedAndItsProbeDeleted() {
        r2.tokens[cardsKey] = FakeR2.Token(setOf("ff-cards-dev"), write = true)
        val report = run()
        assertEquals(CheckStatus.Failed(FailReason.CARDS_TOKEN_CAN_WRITE), report.checks[SetupCheck.CARDS_READ_ONLY])
        assertFalse(report.allPassed)
        assertTrue("the probe written with the cards token is deleted", r2.objects.isEmpty())
    }

    @Test fun readOnlySyncTokenFails() {
        r2.tokens[syncKey] = FakeR2.Token(setOf("ff-sync-dev"), write = false)
        assertEquals(CheckStatus.Failed(FailReason.TOKEN_REFUSED), run().checks[SetupCheck.SYNC_READ_WRITE])
    }

    @Test fun revokedCardsTokenFails() {
        r2.tokens.remove(cardsKey)
        val report = run()
        assertEquals(CheckStatus.Failed(FailReason.TOKEN_REFUSED), report.checks[SetupCheck.CARDS_READ])
        // A revoked token also can't write or reach the other bucket, so those still pass.
        assertEquals(CheckStatus.Passed, report.checks[SetupCheck.CARDS_READ_ONLY])
    }

    @Test fun cardsTokenReachingTheSyncBucketFails() {
        r2.tokens[cardsKey] = FakeR2.Token(setOf("ff-cards-dev", "ff-sync-dev"), write = false)
        assertEquals(CheckStatus.Failed(FailReason.TOKEN_REACHES_OTHER_BUCKET), run().checks[SetupCheck.BUCKETS_SEPARATE])
    }

    @Test fun syncTokenReachingTheCardsBucketFails() {
        r2.tokens[syncKey] = FakeR2.Token(setOf("ff-sync-dev", "ff-cards-dev"), write = true)
        val report = run()
        assertEquals(CheckStatus.Failed(FailReason.TOKEN_REACHES_OTHER_BUCKET), report.checks[SetupCheck.BUCKETS_SEPARATE])
        assertEquals(CheckStatus.Passed, report.checks[SetupCheck.SYNC_READ_WRITE])
    }

    @Test fun serverErrorCarriesTheStatus() {
        r2.forceStatus = 500
        val report = run()
        assertEquals(CheckStatus.Failed(FailReason.SERVER_ERROR, 500), report.checks[SetupCheck.CARDS_READ])
        assertFalse(report.allPassed)
    }

    @Test fun unreachableStorageSkipsTheRest() {
        // Port 1 on this machine: nothing listens there, so the connection is refused.
        val report = verifier("http://127.0.0.1:1/").verify(payload, device)
        assertEquals(CheckStatus.Failed(FailReason.NETWORK), report.checks[SetupCheck.CARDS_READ])
        for (c in listOf(SetupCheck.SYNC_READ_WRITE, SetupCheck.CARDS_READ_ONLY, SetupCheck.BUCKETS_SEPARATE)) {
            assertEquals(CheckStatus.Skipped, report.checks[c])
        }
    }
}
