package dev.frontierfeed

import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import java.security.MessageDigest
import java.time.LocalDate

/**
 * Test bundles made from schemas/examples/bundle.example.json (synthetic text only, packed into
 * the test APK as an asset): dates shifted, ids re-hashed so every card is unique.
 */
object TestBundles {
    private val example: JsonObject by lazy {
        val assets = InstrumentationRegistry.getInstrumentation().context.assets
        Json.parseToJsonElement(assets.open("bundle.example.json").use { it.readBytes().decodeToString() }).jsonObject
    }
    private val template get() = example.getValue("cards").jsonArray[0].jsonObject

    private fun cardId(date: String, i: Int): String {
        val h = MessageDigest.getInstance("SHA-256").digest("$date/$i".toByteArray())
        return "c1-" + h.take(8).joinToString("") { "%02x".format(it) }
    }

    private fun card(date: String, i: Int) = JsonObject(
        template + mapOf(
            "id" to JsonPrimitive(cardId(date, i)),
            "created" to JsonPrimitive(date),
            "expires" to JsonPrimitive(LocalDate.parse(date).plusDays(90).toString()),
        ),
    )

    /** [good] valid cards plus [bad] cards that fail the on-phone checks (a malformed id). */
    fun bundle(date: String, good: Int, bad: Int = 0): String {
        val cards = (0 until good).map { card(date, it) } +
            (0 until bad).map { JsonObject(card(date, 100 + it) + ("id" to JsonPrimitive("not-an-id"))) }
        return JsonObject(example + mapOf("run_date" to JsonPrimitive(date), "cards" to JsonArray(cards))).toString()
    }

    fun index(entries: List<Pair<String, Int>>): String = JsonObject(
        mapOf(
            "bundles" to JsonArray(
                entries.map { (d, n) ->
                    JsonObject(mapOf("date" to JsonPrimitive(d), "key" to JsonPrimitive("bundles/$d.json"), "cards" to JsonPrimitive(n)))
                },
            ),
        ),
    ).toString()
}
