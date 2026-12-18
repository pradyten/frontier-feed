package dev.frontierfeed.core.sync

import androidx.room.Room
import dev.frontierfeed.core.data.FeedDatabase
import dev.frontierfeed.core.data.GestureEntity
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment

/** The outbox on a real Room database (Robolectric's SQLite). */
@RunWith(RobolectricTestRunner::class)
class RoomGestureOutboxTest {
    private val db = Room.inMemoryDatabaseBuilder(RuntimeEnvironment.getApplication(), FeedDatabase::class.java)
        .allowMainThreadQueries().build()
    private val outbox = RoomGestureOutbox(db)

    @After fun tearDown() = db.close()

    private fun g(n: Int, at: Long, kind: String = "save") = GestureEntity(
        id = "00000000-0000-4000-8000-%012x".format(n), cardId = "c1-c57226d1c69854ac", kind = kind, slide = 2,
        at = at, tzOffsetMin = 60, durationMs = if (kind == "left") 1500 else null, quick = if (kind == "left") true else null,
        detail = null, sentence = null, promptVersion = "card_v7",
    )

    @Test fun pendingIsOldestFirstAndRoundTripsEveryColumn() {
        val dao = db.readingDao()
        dao.insertGesture(g(2, at = 200))
        dao.insertGesture(g(1, at = 300, kind = "left"))
        dao.insertGesture(g(3, at = 100).copy(sentence = 4, detail = "paper", promptVersion = null))
        val pending = outbox.pending(10)
        assertEquals(listOf(3, 2, 1).map { "00000000-0000-4000-8000-%012x".format(it) }, pending.map { it.id })
        assertEquals(g(1, at = 300, kind = "left"), pending[2])
        assertEquals(4, pending[0].sentence)
        assertEquals("paper", pending[0].detail)
        assertNull(pending[0].promptVersion)
        assertEquals(2, outbox.pending(2).size)
    }

    @Test fun markSyncedRemovesFromPending() {
        val dao = db.readingDao()
        (1..1200).forEach { dao.insertGesture(g(it, at = it.toLong())) }
        outbox.markSynced(outbox.pending(1100).map { it.id })   // more than one chunk of 500
        assertEquals(100, outbox.pending(1000).size)
        assertEquals(1200, dao.gestures().size)
        assertEquals(0, dao.unsyncedCount() - 100)
    }

    @Test fun metersAndOutcome() {
        assertNull(outbox.meters("2026-12"))
        db.feedDao().addOps("2026-12", 2, 5)
        assertEquals(Meters("2026-12", 2, 5), outbox.meters("2026-12"))
        outbox.recordOutcome("uploaded", 42)
        assertEquals("uploaded", db.feedDao().syncValue(RoomGestureOutbox.LAST_OUTCOME))
        assertEquals("42", db.feedDao().syncValue(RoomGestureOutbox.LAST_AT))
    }
}
