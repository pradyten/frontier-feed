package dev.frontierfeed.core.sync

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import java.security.MessageDigest
import java.time.LocalDate

/**
 * Test bundles made from schemas/examples/bundle.example.json (synthetic text only): dates
 * shifted, ids re-hashed so every card is unique.
 */
object TestBundles {
    private val example: JsonObject = Json.parseToJsonElement(
        requireNotNull(TestBundles::class.java.getResource("/examples/bundle.example.json")).readText(),
    ).jsonObject
    private val template = example.getValue("cards").jsonArray[0].jsonObject

    fun cardId(date: String, i: Int): String {
        val h = MessageDigest.getInstance("SHA-256").digest("$date/$i".toByteArray())
        return "c1-" + h.take(8).joinToString("") { "%02x".format(it) }
    }

    fun card(date: String, i: Int): JsonObject {
        val d = LocalDate.parse(date)
        return JsonObject(
            template + mapOf(
                "id" to JsonPrimitive(cardId(date, i)),
                "created" to JsonPrimitive(date),
                "expires" to JsonPrimitive(d.plusDays(90).toString()),
            ),
        )
    }

    /** A bundle of [good] valid cards plus [bad] cards that fail the checks (a bad id). */
    fun bundle(date: String, good: Int, bad: Int = 0): String {
        val cards = (0 until good).map { card(date, it) } +
            (0 until bad).map { JsonObject(card(date, 100 + it) + ("id" to JsonPrimitive("not-an-id"))) }
        return JsonObject(
            example + mapOf("run_date" to JsonPrimitive(date), "cards" to JsonArray(cards)),
        ).toString()
    }

    fun index(vararg dates: Pair<String, Int>): String = JsonObject(
        mapOf(
            "bundles" to JsonArray(
                dates.map { (d, n) ->
                    JsonObject(mapOf("date" to JsonPrimitive(d), "key" to JsonPrimitive("bundles/$d.json"), "cards" to JsonPrimitive(n)))
                },
            ),
        ),
    ).toString()
}
