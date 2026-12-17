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

    @Test fun unknownBundleVersionIsUnusable() {
        assertEquals(DecodedBundle.Unusable("schema-version-2"), BundleDecoder.decode(bundleOf(goodCard, version = "2")))
    }

    @Test fun garbageIsUnusable() {
        assertTrue(BundleDecoder.decode("<html>".toByteArray()) is DecodedBundle.Unusable)
        assertTrue(BundleDecoder.decode("[]".toByteArray()) is DecodedBundle.Unusable)
    }
}
