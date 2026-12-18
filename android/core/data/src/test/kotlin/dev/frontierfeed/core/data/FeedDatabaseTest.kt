package dev.frontierfeed.core.data

import android.database.sqlite.SQLiteDatabase
import androidx.room.Room
import dev.frontierfeed.core.model.GestureEvent
import dev.frontierfeed.core.model.GestureKind
import dev.frontierfeed.core.model.LongPressChoice
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import java.io.File

/**
 * Room on Robolectric's real SQLite: the 1 -> 2 auto-migration on a database built from the
 * committed version-1 schema, and how gestures change card_state.
 */
@RunWith(RobolectricTestRunner::class)
class FeedDatabaseTest {
    private val context = RuntimeEnvironment.getApplication()
    private lateinit var file: File
    private var db: FeedDatabase? = null

    @Before
    fun setUp() {
        file = File(context.cacheDir, "feed-test.db").also { it.delete() }
    }

    @After
    fun tearDown() {
        db?.close()
        file.delete()
    }

    /** A version-1 database exactly as #58's app created it, with one stored card. */
    private fun createVersion1() {
        val schema = requireNotNull(javaClass.getResource("/dev.frontierfeed.core.data.FeedDatabase/1.json")).readText()
        val database = Json.parseToJsonElement(schema).jsonObject.getValue("database").jsonObject
        val raw = SQLiteDatabase.openOrCreateDatabase(file, null)
        for (entity in database.getValue("entities").jsonArray) {
            val e = entity.jsonObject
            val table = e.getValue("tableName").jsonPrimitive.content
            raw.execSQL(e.getValue("createSql").jsonPrimitive.content.replace("\${TABLE_NAME}", table))
        }
        for (q in database.getValue("setupQueries").jsonArray) raw.execSQL(q.jsonPrimitive.content)
        raw.execSQL(
            "INSERT INTO card (id, json, `group`, lane, prior, created, expires, bundle_date, abstract_only, schema_version) " +
                "VALUES ('c1', '{}', 'AI and ML', 'fresh', 3.4, '2026-12-07', '2027-03-07', '2026-12-07', 1, '1')",
        )
        raw.execSQL("INSERT INTO bundle (date, `key`, card_count, skipped_count, unusable, fetched_at) VALUES ('2026-12-07', 'k', 1, 0, NULL, 0)")
        raw.version = 1
        raw.close()
    }

    private fun open(): FeedDatabase =
        Room.databaseBuilder(context, FeedDatabase::class.java, file.absolutePath).allowMainThreadQueries().build().also { db = it }

    private fun event(kind: GestureKind, slide: Int = 1, detail: String? = null, id: String = kind.wire + slide + detail) =
        GestureEvent(id, "c1", kind, slide, atMillis = 5_000, tzOffsetMin = 60, promptVersion = "v7", detail = detail)

    @Test
    fun migratesVersion1AndKeepsCards() {
        createVersion1()
        val dao = open().readingDao()
        val card = dao.cards().single()
        assertEquals("c1", card.id)
        assertEquals(0, card.position)
        assertEquals("2026-12-07", dao.latestBundleDate())
        assertTrue(dao.states().isEmpty())
        assertEquals(0, dao.unsyncedCount())
    }

    @Test
    fun gesturesUpdateCardState() {
        createVersion1()
        val dao = open().readingDao()

        dao.record(event(GestureKind.SHOWN), latestBundle = "2026-12-07", rotationCredits = """{"AI and ML":-0.5}""")
        var s = dao.state("c1")!!
        assertEquals(5_000L, s.firstSeen)
        assertEquals("2026-12-07", s.seenBundle)
        assertEquals(1, s.lastSlideReached)
        assertEquals("""{"AI and ML":-0.5}""", dao.syncValue(ReadingDao.ROTATION_CREDITS))

        // A second showing keeps the first-seen time and doesn't move the rotation again.
        dao.record(event(GestureKind.SHOWN, id = "again"), latestBundle = "2026-12-08", rotationCredits = "{}")
        s = dao.state("c1")!!
        assertEquals("2026-12-07", s.seenBundle)
        assertEquals("""{"AI and ML":-0.5}""", dao.syncValue(ReadingDao.ROTATION_CREDITS))

        dao.record(event(GestureKind.SLIDE_REACHED, 4), null)
        dao.record(event(GestureKind.SLIDE_REACHED, 2), null)
        assertEquals(4, dao.state("c1")!!.lastSlideReached)

        dao.record(event(GestureKind.FINISHED, 5), null)
        dao.record(event(GestureKind.SAVE), null)
        assertTrue(dao.state("c1")!!.finished)
        assertTrue(dao.state("c1")!!.saved)
        dao.record(event(GestureKind.UNSAVE), null)
        assertEquals(false, dao.state("c1")!!.saved)

        dao.record(event(GestureKind.LONG_PRESS, detail = LongPressChoice.ALREADY_KNOW.wire), null)
        assertNull(dao.state("c1")!!.dismissed)
        dao.record(event(GestureKind.LONG_PRESS, detail = LongPressChoice.JUNK.wire), null)
        assertEquals("junk", dao.state("c1")!!.dismissed)

        assertEquals(9, dao.unsyncedCount())
    }

    @Test
    fun theSameEventIsStoredOnce() {
        createVersion1()
        val dao = open().readingDao()
        dao.record(event(GestureKind.SAVE, id = "x"), null)
        dao.record(event(GestureKind.SAVE, id = "x"), null)
        assertEquals(1, dao.gestures().size)
    }

    @Test
    fun savedStateSurvivesReopening() {
        createVersion1()
        open().readingDao().record(event(GestureKind.SAVE), null)
        db!!.close()
        assertTrue(open().readingDao().state("c1")!!.saved)
    }
}
