package dev.frontierfeed.core.sync

import com.networknt.schema.InputFormat
import com.networknt.schema.SchemaLocation
import com.networknt.schema.SchemaRegistry
import com.networknt.schema.dialect.Dialects
import dev.frontierfeed.core.data.GestureEntity
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The segment format against schemas/gesture.schema.json (the contract with the job), the
 * privacy filter, and drift between the schema's enums and the Kotlin enums.
 */
class GestureSegmentTest {
    private val schemaText = requireNotNull(javaClass.getResource("/gesture.schema.json")).readText()
    private val schema = Json.parseToJsonElement(schemaText).jsonObject
    private val schemaId = schema.getValue("\$id").jsonPrimitive.content
    private val validator = SchemaRegistry.withDialect(Dialects.getDraft202012()) { it.schemas(mapOf(schemaId to schemaText)) }
        .getSchema(SchemaLocation.of(schemaId))

    private fun errors(line: String) = validator.validate(line, InputFormat.JSON)

    private val device = "8d0b6f3e-2a4c-4e1b-9f7a-0c5d3e2b1a90"

    private fun g(n: Int, kind: String = "save", slide: Int = 1, durationMs: Long? = null, quick: Boolean? = null,
                  detail: String? = null, sentence: Int? = null, pv: String? = "card_v7", cardId: String = "c1-c57226d1c69854ac") =
        GestureEntity(
            id = "00000000-0000-4000-8000-%012x".format(n), cardId = cardId, kind = kind, slide = slide,
            at = 1_797_505_200_000 + n, tzOffsetMin = -480, durationMs = durationMs, quick = quick, detail = detail,
            sentence = sentence, promptVersion = pv,
        )

    private fun gestureDef(): JsonObject = schema.getValue("\$defs").jsonObject.getValue("gesture").jsonObject

    private fun enumOf(node: JsonObject) = node.getValue("enum").jsonArray.map { it.jsonPrimitive.content }.toSet()

    @Test fun theExampleSegmentPassesTheSchema() {
        val example = requireNotNull(javaClass.getResource("/examples/gestures.example.jsonl")).readText()
        val lines = example.lines().filter { it.isNotBlank() }
        assertTrue(lines.size > 2)
        for (line in lines) assertTrue("$line: ${errors(line)}", errors(line).isEmpty())
    }

    @Test fun theValidatorRejectsText() {
        // Guards against a validator set-up that accepts everything.
        val line = String(GestureSegment.encode(device, GestureSegment.segmentId(listOf("x")), 0, listOf(g(1)), null))
            .lines()[1].replace("\"kind\":\"save\"", "\"kind\":\"save\",\"note\":\"some card text\"")
        assertTrue(errors(line).isNotEmpty())
    }

    @Test fun everyEncodedLinePassesTheSchema() {
        val all = listOf(
            g(1, "shown"), g(2, "slide_reached", slide = 3), g(3, "finished", slide = 5),
            g(4, "left", slide = 5, durationMs = 61_000, quick = false), g(5, "left", durationMs = 900, quick = true),
            g(6, "left", durationMs = 10, detail = "background"), g(7, "left", durationMs = 10, detail = "dismissed"),
            g(8, "left", durationMs = 10, detail = "end"), g(9, "save"), g(10, "unsave"), g(11, "open_paper"),
            g(12, "deep_dive"), g(13, "source_opened", slide = 2, detail = "background", sentence = 0),
            g(14, "source_opened", sentence = 4), g(15, "coverage_opened", slide = 5),
            g(16, "long_press", detail = "not_interesting"), g(17, "long_press", detail = "junk"),
            g(18, "long_press", detail = "already_know"), g(19, "long_press", detail = "explain_again"), g(20, pv = null),
        ).map { requireNotNull(GestureSegment.sanitize(it)) { "sanitize dropped ${it.kind}" } }
        val id = GestureSegment.segmentId(all.map { it.id })
        val text = String(GestureSegment.encode(device, id, 1_797_508_800_000, all, Meters("2026-12", 12, 40)))
        val lines = text.trimEnd('\n').split('\n')
        assertEquals(all.size + 2, lines.size)
        for (line in lines) assertTrue("$line: ${errors(line)}", errors(line).isEmpty())
        val header = Json.parseToJsonElement(lines[0]).jsonObject
        assertEquals(id, header.getValue("segment_id").jsonPrimitive.content)
        assertEquals(all.size, header.getValue("events").jsonPrimitive.content.toInt())
    }

    @Test fun sanitizeDropsWhatDoesntBelong() {
        // Fields that don't belong to the kind are removed.
        val save = GestureSegment.sanitize(g(1, "save", durationMs = 5, quick = true, detail = "junk", sentence = 2))!!
        assertNull(save.durationMs); assertNull(save.quick); assertNull(save.detail); assertNull(save.sentence)
        // An unknown detail is never sent.
        assertNull(GestureSegment.sanitize(g(2, "source_opened", detail = "Some passage title"))!!.detail)
        assertNull(GestureSegment.sanitize(g(3, "left", durationMs = 1, detail = "free text"))!!.detail)
        assertNull(GestureSegment.sanitize(g(4, pv = "card v7 (draft)"))!!.promptVersion)
        assertNull(GestureSegment.sanitize(g(5, "source_opened", sentence = 500))!!.sentence)
    }

    @Test fun sanitizeRefusesUnsendableGestures() {
        assertNull(GestureSegment.sanitize(g(1, "fascinating")))                       // double-tap was dropped
        assertNull(GestureSegment.sanitize(g(2, "long_press")))                        // no choice
        assertNull(GestureSegment.sanitize(g(3, "long_press", detail = "something")))
        assertNull(GestureSegment.sanitize(g(4, "left")))                              // no duration
        assertNull(GestureSegment.sanitize(g(5, slide = 0)))
        assertNull(GestureSegment.sanitize(g(6, cardId = "A paper title")))
        assertNull(GestureSegment.sanitize(g(7).copy(id = "not-a-uuid")))
        // A time the job couldn't place (past 2100, or before 1970) is never sent.
        assertNull(GestureSegment.sanitize(g(8).copy(at = 1_000_000_000_000_000_000)))
        assertNull(GestureSegment.sanitize(g(9).copy(at = GestureSegment.MAX_AT_MS + 1)))
        assertNull(GestureSegment.sanitize(g(10).copy(at = -1)))
        assertTrue(GestureSegment.sanitize(g(11).copy(at = GestureSegment.MAX_AT_MS)) != null)
    }

    @Test fun theTimeBoundMatchesTheSchema() {
        val props = gestureDef().getValue("properties").jsonObject
        val max = props.getValue("at").jsonObject.getValue("maximum").jsonPrimitive.content.toLong()
        assertEquals(GestureSegment.MAX_AT_MS, max)
        val header = schema.getValue("\$defs").jsonObject.getValue("segment").jsonObject.getValue("properties").jsonObject
        assertEquals(GestureSegment.MAX_AT_MS, header.getValue("created_at").jsonObject.getValue("maximum").jsonPrimitive.content.toLong())
        // A phone clock past 2100 still writes a header the schema accepts.
        val line = String(GestureSegment.encode(device, GestureSegment.segmentId(listOf("x")), Long.MAX_VALUE, listOf(g(1)), null)).lines()[0]
        assertTrue("$line: ${errors(line)}", errors(line).isEmpty())
    }

    @Test fun segmentIdIsStableForTheSameBatch() {
        val ids = listOf("a", "b", "c")
        assertEquals(GestureSegment.segmentId(ids), GestureSegment.segmentId(ids.toList()))
        assertNotEquals(GestureSegment.segmentId(ids), GestureSegment.segmentId(listOf("a", "b")))
        assertTrue(Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$").matches(GestureSegment.segmentId(ids)))
    }

    @Test fun keyIsUnderTheDevicesFolderWithTheUtcDate() {
        // 2026-12-17T23:30-08:00 is already the 18th in UTC.
        val at = java.time.OffsetDateTime.parse("2026-12-17T23:30:00-08:00").toInstant().toEpochMilli()
        assertEquals("gestures/$device/2026-12-18-abc.jsonl", GestureSegment.key(device, at, "abc"))
    }

    // --- drift: the schema's enums are the Kotlin enums ---

    @Test fun kindsMatchGestureKind() {
        val props = gestureDef().getValue("properties").jsonObject
        assertEquals(GestureSegment.KINDS, enumOf(props.getValue("kind").jsonObject))
    }

    @Test fun detailsMatchTheKotlinEnums() {
        val def = gestureDef()
        val all = enumOf(def.getValue("properties").jsonObject.getValue("detail").jsonObject)
        assertEquals(GestureSegment.LONG_PRESS_DETAILS + GestureSegment.LEFT_DETAILS + GestureSegment.SOURCE_DETAILS, all)
        val byKind = def.getValue("allOf").jsonArray.map { it.jsonObject }.mapNotNull { rule ->
            val kind = rule.getValue("if").jsonObject.getValue("properties").jsonObject.getValue("kind").jsonObject["const"]
                ?.jsonPrimitive?.content ?: return@mapNotNull null
            val detail = rule["then"]?.jsonObject?.get("properties")?.jsonObject?.get("detail")?.jsonObject ?: return@mapNotNull null
            kind to enumOf(detail)
        }.toMap()
        assertEquals(GestureSegment.LONG_PRESS_DETAILS, byKind["long_press"])
        assertEquals(GestureSegment.LEFT_DETAILS, byKind["left"])
        assertEquals(GestureSegment.SOURCE_DETAILS, byKind["source_opened"])
    }
}
