package dev.frontierfeed.core.model

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** One bad card is skipped and counted; the rest of the bundle is kept. */
class BundleDecoderTest {
    private val example = Json.parseToJsonElement(Resources.example).jsonObject
    private val goodCard = example.getValue("cards").jsonArray[0].jsonObject

    private fun bundleOf(vararg cards: JsonElement, version: String = "1") = JsonObject(
        example + mapOf("schema_version" to JsonPrimitive(version), "cards" to JsonArray(cards.toList())),
    ).toString().toByteArray()

    private fun JsonObject.with(key: String, value: JsonElement) = JsonObject(this + (key to value))
    private fun JsonObject.without(key: String) = JsonObject(this - key)

    private fun skippedFor(bad: JsonElement): Int {
        val r = BundleDecoder.decode(bundleOf(goodCard, bad)) as DecodedBundle.Ok
        assertEquals("the good card is always kept", 1, r.cards.size)
        return r.skipped
    }

    @Test fun goodCardIsKeptWithItsJson() {
        val r = BundleDecoder.decode(bundleOf(goodCard)) as DecodedBundle.Ok
        assertEquals(1, r.cards.size)
        assertEquals(Json.parseToJsonElement(r.cards[0].json), goodCard)
    }

    @Test fun unknownKeysAreIgnored() {
        val r = BundleDecoder.decode(bundleOf(goodCard.with("added_later", JsonPrimitive("x")))) as DecodedBundle.Ok
        assertEquals(0, r.skipped)
    }

    @Test fun badId() = assertEquals(1, skippedFor(goodCard.with("id", JsonPrimitive("c1-XYZ"))))
    @Test fun missingRequiredKey() = assertEquals(1, skippedFor(goodCard.without("checks")))
    @Test fun unknownEnumValue() = assertEquals(1, skippedFor(goodCard.with("lane", JsonPrimitive("stale"))))
    @Test fun unknownCardSchemaVersion() = assertEquals(1, skippedFor(goodCard.with("schema_version", JsonPrimitive("2"))))
    @Test fun notAnObject() = assertEquals(1, skippedFor(JsonPrimitive("card")))
    @Test fun expiresBeforeCreated() = assertEquals(1, skippedFor(goodCard.with("expires", JsonPrimitive("2026-01-01"))))
    @Test fun httpPaperUrl() = assertEquals(1, skippedFor(goodCard.with("paper",
        JsonObject(goodCard.getValue("paper").jsonObject + ("url" to JsonPrimitive("http://example.org/x"))))))

    @Test fun slidesOutOfOrder() {
        val slides = goodCard.getValue("slides").jsonArray
        val swapped = JsonArray(listOf(slides[0], slides[2], slides[1], slides[3], slides[4]))
        assertEquals(1, skippedFor(goodCard.with("slides", swapped)))
    }

    @Test fun unknownSlideKind() {
        val slides = goodCard.getValue("slides").jsonArray.toMutableList()
        slides[1] = slides[1].jsonObject.with("kind", JsonPrimitive("aside"))
        assertEquals(1, skippedFor(goodCard.with("slides", JsonArray(slides))))
    }

    @Test fun uncitedSentence() {
        val slides = goodCard.getValue("slides").jsonArray.toMutableList()
        val idea = slides[1].jsonObject
        val sentences = idea.getValue("sentences").jsonArray.toMutableList()
        sentences[0] = sentences[0].jsonObject.with("citations", JsonArray(emptyList()))
        slides[1] = idea.with("sentences", JsonArray(sentences))
        assertEquals(1, skippedFor(goodCard.with("slides", JsonArray(slides))))
    }

    @Test fun backgroundCitationNeedsItsLink() {
        val slides = goodCard.getValue("slides").jsonArray.toMutableList()
        val idea = slides[1].jsonObject
        val sentences = idea.getValue("sentences").jsonArray.toMutableList()
        val s = sentences[0].jsonObject
        val c = s.getValue("citations").jsonArray[0].jsonObject
        check(c.getValue("doc_kind") == JsonPrimitive("background")) { "example changed: pick a background citation" }
        sentences[0] = s.with("citations", JsonArray(listOf(c.with("doc_url", kotlinx.serialization.json.JsonNull))))
        slides[1] = idea.with("sentences", JsonArray(sentences))
        assertEquals(1, skippedFor(goodCard.with("slides", JsonArray(slides))))
    }

    // ---- the claims check (#38): limits block, roles, claims record -----------------------------

    private val claimsCard = example.getValue("cards").jsonArray[1].jsonObject

    @Test fun limitsBlockRolesAndClaimsRecordDecode() {
        val r = BundleDecoder.decode(bundleOf(claimsCard)) as DecodedBundle.Ok
        val card = r.cards.single().card
        val result = card.slides[3] as ResultSlide
        assertEquals(listOf(SentenceRole.CLAIMS_NOTE, SentenceRole.LIMITATION), result.limits.map { it.role })
        assertTrue(result.sentences.all { it.role == null })
        assertEquals(ClaimsVerdict.OVERSTATED, card.claims?.verdict)
        assertEquals(true, card.claims?.downgrade)
        assertEquals(card.claimsNote, result.limits[0].text)
        // a card without the check has no block and no record
        val plain = (BundleDecoder.decode(bundleOf(goodCard)) as DecodedBundle.Ok).cards.single().card
        assertTrue((plain.slides[3] as ResultSlide).limits.isEmpty() && plain.claims == null)
    }

    @Test fun limitsBlockOffTheResultSlideIsRefused() {
        val slides = claimsCard.getValue("slides").jsonArray.toMutableList()
        slides[1] = slides[1].jsonObject.with("limits", slides[3].jsonObject.getValue("limits"))
        assertEquals(1, skippedFor(claimsCard.with("slides", JsonArray(slides))))
    }

    @Test fun uncitedLimitIsRefused() {
        val slides = claimsCard.getValue("slides").jsonArray.toMutableList()
        val result = slides[3].jsonObject
        val limits = result.getValue("limits").jsonArray.toMutableList()
        limits[0] = limits[0].jsonObject.with("citations", JsonArray(emptyList()))
        slides[3] = result.with("limits", JsonArray(limits))
        assertEquals(1, skippedFor(claimsCard.with("slides", JsonArray(slides))))
    }

        // ---- schema limits (SchemaLimits) --------------------------------------------------------

    /** Sets the value at [path] (object keys and array indices) inside the good card. */
    private fun edit(e: JsonElement, path: List<Any>, value: JsonElement): JsonElement =
        if (path.isEmpty()) value else when (val k = path[0]) {
            is String -> JsonObject(e.jsonObject + (k to edit(e.jsonObject[k] ?: kotlinx.serialization.json.JsonNull, path.drop(1), value)))
            is Int -> JsonArray(e.jsonArray.toMutableList().also { it[k] = edit(it[k], path.drop(1), value) })
            else -> error("bad path")
        }

    /** Skipped count for a bundle holding only [card]: 0 if it is kept, 1 if it is refused. */
    private fun alone(card: JsonElement) = (BundleDecoder.decode(bundleOf(card)) as DecodedBundle.Ok).skipped

    private fun s(n: Int, prefix: String = "") = JsonPrimitive(prefix + "x".repeat(n - prefix.length))

    /** At the limit the card is kept; one code point over, it is skipped. */
    private fun limit(path: List<Any>, max: Int, prefix: String = "") {
        assertEquals("$path at $max", 0, alone(edit(goodCard, path, s(max, prefix))))
        assertEquals("$path at ${max + 1}", 1, alone(edit(goodCard, path, s(max + 1, prefix))))
    }

    @Test fun textLimits() {
        limit(listOf("group"), 2000)
        limit(listOf("paper", "title"), 2000)
        limit(listOf("why_picked", "reason"), 2000)
        limit(listOf("slides", 1, "sentences", 0, "text"), 600)
        limit(listOf("slides", 0, "headline", 0, "text"), 600)
        limit(listOf("slides", 1, "sentences", 0, "citations", 0, "cited_text"), 4000)
        limit(listOf("slides", 4, "connects", 0), 200)
        limit(listOf("slides", 4, "questions", 0), 300)
        limit(listOf("slides", 4, "source", "text"), 600)
        limit(listOf("claims_note"), 600)
        limit(listOf("key_statement"), 1000)
        limit(listOf("paper", "venue"), 300)
        limit(listOf("paper", "url"), 2000, prefix = "https://")
        limit(listOf("slides", 4, "source", "url"), 2000, prefix = "https://")
    }

    @Test fun figureCaptionLimit() {
        val withFigure = goodCard.with("figure", JsonObject(mapOf("url" to JsonPrimitive("https://example.org/f.png"), "caption" to s(600))))
        assertEquals(0, alone(withFigure))
        assertEquals(1, alone(edit(withFigure, listOf("figure", "caption"), s(601))))
    }

    @Test fun lengthsCountCodePointsNotUtf16Units() {
        // 600 emoji are 1200 UTF-16 units but 600 code points: within the 600 limit.
        val emoji = JsonPrimitive("\uD83D\uDE00".repeat(600))
        assertEquals(0, alone(edit(goodCard, listOf("slides", 1, "sentences", 0, "text"), emoji)))
    }

    @Test fun emptyRequiredText() {
        assertEquals(1, skippedFor(edit(goodCard, listOf("slides", 4, "connects", 0), JsonPrimitive(""))))
        assertEquals(1, skippedFor(edit(goodCard, listOf("slides", 1, "sentences", 0, "citations", 0, "cited_text"), JsonPrimitive(""))))
    }

    @Test fun badDates() {
        assertEquals(1, skippedFor(goodCard.with("created", JsonPrimitive("2026-12-7"))))
        assertEquals(1, skippedFor(goodCard.with("expires", JsonPrimitive("2027-02-30"))))
    }

    @Test fun badRunDateMakesTheBundleUnusable() {
        val b = JsonObject(example + mapOf("run_date" to JsonPrimitive("yesterday"), "cards" to JsonArray(listOf(goodCard))))
        assertEquals(DecodedBundle.Unusable("bad-run-date"), BundleDecoder.decode(b.toString().toByteArray()))
    }

    @Test fun unknownBundleVersionIsDeferredNotUnusable() {
        assertEquals(DecodedBundle.UnsupportedVersion("2"), BundleDecoder.decode(bundleOf(goodCard, version = "2")))
    }

    @Test fun garbageIsUnusable() {
        assertTrue(BundleDecoder.decode("<html>".toByteArray()) is DecodedBundle.Unusable)
        assertTrue(BundleDecoder.decode("[]".toByteArray()) is DecodedBundle.Unusable)
    }
}
