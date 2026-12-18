package dev.frontierfeed.core.model

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/** A card that passed decoding and [CardValidator], with its original JSON for storage. */
class ValidCard(val card: Card, val json: String)

sealed interface DecodedBundle {
    /** [skipped] counts cards that failed to decode or validate, or had an unknown schema version. */
    data class Ok(val runDate: String, val cards: List<ValidCard>, val skipped: Int) : DecodedBundle

    /** The bundle as a whole couldn't be read: not JSON or the wrong shape. Never refetched. */
    data class Unusable(val reason: String) : DecodedBundle

    /**
     * Written with a schema version this app doesn't know (a newer job). Not stored, so it is
     * fetched again once an app update understands it.
     */
    data class UnsupportedVersion(val version: String) : DecodedBundle
}

/**
 * Decodes a bundle one card at a time, so one bad card never costs the rest of the night.
 * Reasons are short codes, never card text.
 */
object BundleDecoder {
    fun decode(bytes: ByteArray): DecodedBundle {
        val root: JsonObject = try {
            CardJson.parseToJsonElement(bytes.decodeToString()) as? JsonObject
        } catch (_: SerializationException) {
            null
        } ?: return DecodedBundle.Unusable("not-json-object")

        val version = root.string("schema_version") ?: return DecodedBundle.Unusable("no-schema-version")
        if (version != SUPPORTED_SCHEMA_VERSION) return DecodedBundle.UnsupportedVersion(version)
        val runDate = root.string("run_date") ?: return DecodedBundle.Unusable("no-run-date")
        if (!SchemaLimits.isDate(runDate)) return DecodedBundle.Unusable("bad-run-date")
        val cards = root["cards"] as? JsonArray ?: return DecodedBundle.Unusable("no-cards")

        val ok = mutableListOf<ValidCard>()
        var skipped = 0
        for (element in cards) {
            val card = decodeCard(element)
            if (card == null) skipped++ else ok += card
        }
        return DecodedBundle.Ok(runDate, ok, skipped)
    }

    private fun decodeCard(element: JsonElement): ValidCard? {
        val obj = element as? JsonObject ?: return null
        if (obj.string("schema_version") != SUPPORTED_SCHEMA_VERSION) return null
        val card = try {
            CardJson.decodeFromJsonElement(Card.serializer(), obj)
        } catch (_: SerializationException) {
            return null
        } catch (_: IllegalArgumentException) {
            return null
        }
        if (CardValidator.problems(card).isNotEmpty()) return null
        return ValidCard(card, obj.toString())
    }

    private fun JsonObject.string(key: String): String? =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.jsonPrimitive?.contentOrNull
}
