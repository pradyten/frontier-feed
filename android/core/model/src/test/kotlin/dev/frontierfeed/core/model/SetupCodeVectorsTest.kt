package dev.frontierfeed.core.model

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

/**
 * The phone parses exactly what scripts/make_setup_qr.py writes. The same vectors file is checked
 * on the Python side (backend/tests/test_make_setup_qr.py), so the two can't drift apart.
 */
class SetupCodeVectorsTest {
    private val vectors = Json.parseToJsonElement(
        requireNotNull(javaClass.getResource("/setup_code_vectors.json")).readText(),
    ).jsonObject
    private val today = LocalDate.parse(vectors.getValue("today").jsonPrimitive.content)

    @Test fun scriptCodesParseAndReencodeByteForByte() {
        val valid = vectors.getValue("valid").jsonArray
        assertTrue(valid.isNotEmpty())
        for (v in valid.map { it.jsonObject }) {
            val code = v.getValue("code").jsonPrimitive.content
            val result = SetupPayload.parse(code, today)
            val p = (result as? SetupPayload.ParseResult.Valid)?.payload ?: error("${v["name"]}: $result")
            assertEquals(v.getValue("account").jsonPrimitive.content, p.accountId)
            val cards = v.getValue("cards").jsonArray.map { it.jsonPrimitive.content }
            assertEquals(BucketAccess(cards[0], cards[1], cards[2]), p.cards)
            val sync = v.getValue("sync").jsonArray.map { it.jsonPrimitive.content }
            assertEquals(BucketAccess(sync[0], sync[1], sync[2]), p.sync)
            assertEquals(LocalDate.parse(v.getValue("expires").jsonPrimitive.content), p.expires)
            assertEquals("the phone writes the same bytes the script does", code, p.encode())
        }
    }

    @Test fun badCodesGiveTheExpectedProblem() {
        for (v in vectors.getValue("invalid").jsonArray.map { it.jsonObject }) {
            val result = SetupPayload.parse(v.getValue("code").jsonPrimitive.content, today)
            assertEquals(
                v.toString(),
                SetupPayload.ParseResult.Invalid(SetupPayload.Problem.valueOf(v.getValue("problem").jsonPrimitive.content)),
                result,
            )
        }
    }
}
