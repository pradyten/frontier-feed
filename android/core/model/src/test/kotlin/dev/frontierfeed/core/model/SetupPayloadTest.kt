package dev.frontierfeed.core.model

import dev.frontierfeed.core.model.SetupPayload.ParseResult
import dev.frontierfeed.core.model.SetupPayload.Problem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

/** Set-up code parsing. All values are fake. */
class SetupPayloadTest {
    private val today = LocalDate.of(2026, 12, 17)
    private val account = "0123456789abcdef0123456789abcdef"
    private val keyId = "00000000000000000000000000000aaa"
    private val secret = "0".repeat(60) + "beef"

    private fun code(
        ff: String = "1", a: String = account,
        c: String = """["ff-cards","$keyId","$secret"]""",
        s: String = """["ff-sync","$keyId","$secret"]""",
        x: String = "\"2027-12-17\"",
    ) = """{"ff":$ff,"a":"$a","c":$c,"s":$s,"x":$x}"""

    private fun problem(text: String) = (SetupPayload.parse(text, today) as ParseResult.Invalid).problem

    @Test fun validCode() {
        val p = (SetupPayload.parse(code(), today) as ParseResult.Valid).payload
        assertEquals("ff-cards", p.cards.bucket)
        assertEquals("ff-sync", p.sync.bucket)
        assertEquals(LocalDate.of(2027, 12, 17), p.expires)
        assertEquals("https://$account.r2.cloudflarestorage.com", p.endpoint)
    }

    @Test fun roundTrip() {
        val p = (SetupPayload.parse(code(), today) as ParseResult.Valid).payload
        val again = (SetupPayload.parse(p.encode(), today) as ParseResult.Valid).payload
        assertEquals(p.cards, again.cards)
        assertEquals(p.sync, again.sync)
        assertEquals(p.expires, again.expires)
    }

    @Test fun devBucketsAndSurroundingWhitespace() {
        val text = "  " + code(c = """["ff-cards-dev","$keyId","$secret"]""", s = """["ff-sync-dev","$keyId","$secret"]""") + "\n"
        assertTrue(SetupPayload.parse(text, today) is ParseResult.Valid)
    }

    @Test fun expiryTodayIsStillValid() = assertTrue(SetupPayload.parse(code(x = "\"2026-12-17\""), today) is ParseResult.Valid)

    @Test fun refusals() {
        assertEquals(Problem.NOT_A_SETUP_CODE, problem("hello"))
        assertEquals(Problem.NOT_A_SETUP_CODE, problem("""{"a":"$account"}"""))
        assertEquals(Problem.NOT_A_SETUP_CODE, problem(code(ff = "\"1\"")))
        assertEquals(Problem.UNSUPPORTED_VERSION, problem(code(ff = "2")))
        assertEquals(Problem.BAD_ACCOUNT_ID, problem(code(a = "not-an-account")))
        assertEquals(Problem.BAD_ACCOUNT_ID, problem(code(a = account.uppercase())))
        assertEquals(Problem.BAD_CARDS_TOKEN, problem(code(c = """["ff-cards","$keyId"]""")))
        assertEquals(Problem.BAD_CARDS_TOKEN, problem(code(c = """["FF_Cards","$keyId","$secret"]""")))
        assertEquals(Problem.BAD_CARDS_TOKEN, problem(code(c = """["ff-cards","short","$secret"]""")))
        assertEquals(Problem.BAD_SYNC_TOKEN, problem(code(s = """["ff-sync","$keyId","not a secret"]""")))
        assertEquals(Problem.SAME_BUCKET, problem(code(s = """["ff-cards","$keyId","$secret"]""")))
        assertEquals(Problem.BAD_EXPIRY, problem(code(x = "\"next year\"")))
        assertEquals(Problem.BAD_EXPIRY, problem(code(x = "20271217")))
        assertEquals(Problem.EXPIRED, problem(code(x = "\"2026-12-16\"")))
    }

    @Test fun oversizedInputIsRefusedBeforeParsing() {
        assertTrue(code().length < SetupPayload.MAX_LENGTH)
        assertEquals(Problem.TOO_LONG, problem(code() + " ".repeat(SetupPayload.MAX_LENGTH)))
        // Deeply nested junk is refused on length alone, never handed to the JSON parser.
        assertEquals(Problem.TOO_LONG, problem("[".repeat(100_000)))
    }

    @Test fun unknownFieldsAreRefused() {
        val extra = code().dropLast(1) + ""","debug":true}"""
        assertEquals(Problem.UNKNOWN_FIELD, problem(extra))
        assertEquals(Problem.UNKNOWN_FIELD, problem("""{"ff":1,"endpoint":"https://example.org"}"""))
    }

    @Test fun toStringNeverShowsTheSecret() {
        val p = (SetupPayload.parse(code(), today) as ParseResult.Valid).payload
        assertFalse(p.toString().contains(secret))
        assertFalse(p.cards.toString().contains(secret))
        assertFalse(p.toString().contains(keyId))
    }
}
