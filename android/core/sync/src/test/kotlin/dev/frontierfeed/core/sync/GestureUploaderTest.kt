package dev.frontierfeed.core.sync

import dev.frontierfeed.core.data.GestureEntity
import dev.frontierfeed.core.r2.R2Client
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant
import java.util.concurrent.TimeUnit

/** The gesture uploader against a fake R2 (a local MockWebServer) and an in-memory outbox. */
class GestureUploaderTest {
    private val server = MockWebServer()
    private val device = "8d0b6f3e-2a4c-4e1b-9f7a-0c5d3e2b1a90"
    private val now = Instant.parse("2026-12-17T08:00:00Z").toEpochMilli()

    /** Status codes to answer PUTs with, in order; then 200. */
    private val putCodes = ArrayDeque<Int>()
    private val puts = mutableListOf<RecordedRequest>()

    private class FakeOutbox : GestureOutbox {
        val rows = linkedMapOf<String, GestureEntity>()
        var outcome: String? = null
        var failMark = false
        override fun pending(limit: Int) = rows.values.filter { !it.synced }.sortedWith(compareBy({ it.at }, { it.id })).take(limit)
        override fun markSynced(ids: List<String>) {
            if (failMark) throw IllegalStateException("killed")
            for (id in ids) rows[id] = rows.getValue(id).copy(synced = true)
        }
        override fun meters(month: String) = Meters(month, 3, 9)
        override fun recordOutcome(code: String, atMillis: Long) { outcome = code }
        fun add(vararg g: GestureEntity) = g.forEach { rows[it.id] = it }
        fun unsynced() = rows.values.count { !it.synced }
    }

    private val outbox = FakeOutbox()
    private var setUp = true
    private var unavailable = false

    private val creds = GestureCredentials {
        if (unavailable) throw CredentialUnavailableException()
        if (!setUp) null else R2Client(
            server.url("/").toString(), "ff-sync-dev", "00000000000000000000000000000fff", "0".repeat(64),
            OkHttpClient.Builder().readTimeout(5, TimeUnit.SECONDS).build(), { Instant.ofEpochMilli(now) },
        )
    }

    private fun uploader(batch: Int = 500, max: Int = 20) = GestureUploader(outbox, creds, { device }, { now }, batch, max)

    private fun g(n: Int, kind: String = "save") = GestureEntity(
        id = "00000000-0000-4000-8000-%012x".format(n), cardId = "c1-c57226d1c69854ac", kind = kind, slide = 1,
        at = now - 1000 + n, tzOffsetMin = 0, durationMs = null, quick = null, detail = null, sentence = null,
        promptVersion = "card_v7",
    )

    @Before fun setUpServer() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                synchronized(puts) { puts += request }
                val code = synchronized(putCodes) { putCodes.removeFirstOrNull() } ?: 200
                return MockResponse.Builder().code(code).addHeader("ETag", "\"e\"").build()
            }
        }
        server.start()
    }

    @After fun tearDown() = server.close()

    private fun bodyLines(r: RecordedRequest) = r.body!!.toByteArray().decodeToString().trimEnd('\n').split('\n')

    @Test fun uploadsOneSegmentThenMarksSent() {
        outbox.add(g(1), g(2), g(3))
        assertEquals(UploadOutcome.Uploaded(1, 3, 0), uploader().run())
        assertEquals(0, outbox.unsynced())
        assertEquals("uploaded", outbox.outcome)

        val r = puts.single()
        assertEquals("PUT", r.method)
        val id = GestureSegment.segmentId(listOf(g(1), g(2), g(3)).map { it.id })
        assertEquals("/ff-sync-dev/gestures/$device/2026-12-17-$id.jsonl", r.target)
        assertEquals(GestureSegment.CONTENT_TYPE, r.headers["Content-Type"])
        val lines = bodyLines(r)
        assertEquals(5, lines.size)   // header, 3 gestures, meters
        assertTrue(lines[0].contains("\"device\":\"$device\""))
        assertTrue(lines[4].contains("\"type\":\"meters\""))
    }

    @Test fun nothingToSendMakesNoRequest() {
        assertEquals(UploadOutcome.NothingToSend, uploader().run())
        assertTrue(puts.isEmpty())
    }

    @Test fun notSetUpSendsNothingAndKeepsTheQueue() {
        setUp = false
        outbox.add(g(1))
        assertEquals(UploadOutcome.NotSetUp, uploader().run())
        assertEquals(1, outbox.unsynced())
        assertEquals(null, outbox.outcome)
    }

    @Test fun anUnreadableCredentialRetries() {
        unavailable = true
        outbox.add(g(1))
        assertEquals(UploadOutcome.RetryLater("credential-unavailable"), uploader().run())
        assertEquals(1, outbox.unsynced())
    }

    @Test fun aServerErrorKeepsTheQueueAndRetries() {
        putCodes += 500
        outbox.add(g(1), g(2))
        assertEquals(UploadOutcome.RetryLater("http-500"), uploader().run())
        assertEquals(2, outbox.unsynced())
        // The next try sends the same batch under the same key.
        assertEquals(UploadOutcome.Uploaded(1, 2, 0), uploader().run())
        assertEquals(puts[0].target, puts[1].target)
    }

    @Test fun aRejectedTokenStopsWithoutRetryingOrMarking() {
        putCodes += 403
        outbox.add(g(1))
        assertEquals(UploadOutcome.Rejected, uploader().run())
        assertEquals(1, outbox.unsynced())
        assertEquals("rejected", outbox.outcome)
    }

    @Test fun anotherClientErrorIsRefusedWithoutRetryingOrMarking() {
        for ((i, code) in listOf(400, 413).withIndex()) {
            putCodes += code
            outbox.add(g(i + 1))
            assertEquals(UploadOutcome.Refused(code), uploader().run())
            assertEquals("refused", outbox.outcome)
        }
        assertEquals(2, outbox.unsynced())
    }

    @Test fun tooManyRequestsAndTimeoutsRetry() {
        putCodes += 429
        putCodes += listOf(408, 408)   // OkHttp itself retries a 408 once before giving it to us
        outbox.add(g(1))
        assertEquals(UploadOutcome.RetryLater("http-429"), uploader().run())
        assertEquals(UploadOutcome.RetryLater("http-408"), uploader().run())
        assertEquals(1, outbox.unsynced())
    }

    @Test fun twoPassesAtOnceDontOverlap() {
        outbox.add(*(1..50).map { g(it) }.toTypedArray())
        val results = java.util.Collections.synchronizedList(mutableListOf<UploadOutcome>())
        val threads = (1..2).map { Thread { results += uploader(batch = 10).run() } }
        threads.forEach { it.start() }
        threads.forEach { it.join() }
        // One pass sends everything; the other then finds the queue empty. No gesture is sent twice.
        assertEquals(setOf(UploadOutcome.Uploaded(5, 50, 0), UploadOutcome.NothingToSend), results.toSet())
        assertEquals(5, puts.size)
        assertEquals(0, outbox.unsynced())
    }

    @Test fun aNetworkFailureRetries() {
        outbox.add(g(1))
        server.close()
        assertEquals(UploadOutcome.RetryLater("network"), uploader().run())
        assertEquals(1, outbox.unsynced())
    }

    @Test fun killedAfterThePutTheSameSegmentIsSentAgainUnderTheSameKey() {
        outbox.add(g(1), g(2))
        outbox.failMark = true
        runCatching { uploader().run() }
        assertEquals(2, outbox.unsynced())
        outbox.failMark = false
        uploader().run()
        assertEquals(2, puts.size)
        assertEquals(puts[0].target, puts[1].target)
        assertEquals(bodyLines(puts[0]).drop(1), bodyLines(puts[1]).drop(1))   // same gestures, same ids
        assertEquals(0, outbox.unsynced())
    }

    @Test fun aLongQueueGoesInSeveralSegments() {
        outbox.add(*(1..7).map { g(it) }.toTypedArray())
        assertEquals(UploadOutcome.Uploaded(3, 7, 0), uploader(batch = 3).run())
        assertEquals(listOf(5, 5, 3), puts.map { bodyLines(it).size })   // header + gestures + meters
        assertEquals(0, outbox.unsynced())
    }

    @Test fun oneRunStopsAtMaxSegments() {
        outbox.add(*(1..7).map { g(it) }.toTypedArray())
        assertEquals(UploadOutcome.Uploaded(2, 6, 0), uploader(batch = 3, max = 2).run())
        assertEquals(1, outbox.unsynced())
    }

    @Test fun unsendableGesturesAreSkippedAndNeverBlockTheQueue() {
        outbox.add(g(1, kind = "fascinating"), g(2))
        assertEquals(UploadOutcome.Uploaded(1, 1, 1), uploader().run())
        assertEquals(0, outbox.unsynced())
        assertEquals(3, bodyLines(puts.single()).size)

        // A batch with nothing sendable is marked done without a request.
        outbox.add(g(3, kind = "fascinating"))
        assertEquals(UploadOutcome.Uploaded(0, 0, 1), uploader().run())
        assertEquals(1, puts.size)
    }
}
