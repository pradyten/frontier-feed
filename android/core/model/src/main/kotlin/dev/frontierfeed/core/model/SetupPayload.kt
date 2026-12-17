package dev.frontierfeed.core.model

import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.LocalDate
import java.time.format.DateTimeParseException

/**
 * Storage access for one bucket: the bucket name and an R2 API token's S3 key pair.
 * toString() never shows the secret, so a credential can't leak into a log or a crash report.
 */
class BucketAccess(val bucket: String, val accessKeyId: String, val secretAccessKey: String) {
    override fun toString() = "BucketAccess(bucket=$bucket, accessKeyId=${accessKeyId.take(4)}…, secret=<redacted>)"
    override fun equals(other: Any?) = other is BucketAccess && other.bucket == bucket &&
        other.accessKeyId == accessKeyId && other.secretAccessKey == secretAccessKey
    override fun hashCode() = (bucket + accessKeyId + secretAccessKey).hashCode()
}

/**
 * What the set-up QR code (or the pasted set-up code) carries (#58 plan, section 3):
 *
 *     {"ff":1,"a":"<account id>","c":["ff-cards","<key id>","<secret>"],
 *      "s":["ff-sync","<key id>","<secret>"],"x":"2027-12-17"}
 *
 * [cards] is a read-only token on the cards bucket, [sync] a read-write token on the sync bucket.
 * [expires] is the date the owner chose for the tokens; the app reminds 30 days before it. If the
 * R2 token form has no hard expiry, it is a rotation reminder, not a limit (plan review on #58).
 * Bucket names travel in the code, so the same app can point at the dev buckets.
 */
class SetupPayload(
    val accountId: String,
    val cards: BucketAccess,
    val sync: BucketAccess,
    val expires: LocalDate,
) {
    /** https://<account id>.r2.cloudflarestorage.com (R2's S3 API endpoint; region "auto"). */
    val endpoint: String get() = "https://$accountId.r2.cloudflarestorage.com"

    fun encode(): String = buildJsonObject {
        put("ff", VERSION)
        put("a", accountId)
        put("c", triple(cards))
        put("s", triple(sync))
        put("x", expires.toString())
    }.toString()

    private fun triple(b: BucketAccess) = buildJsonArray {
        add(JsonPrimitive(b.bucket)); add(JsonPrimitive(b.accessKeyId)); add(JsonPrimitive(b.secretAccessKey))
    }

    override fun toString() = "SetupPayload(cards=$cards, sync=$sync, expires=$expires)"

    companion object {
        const val VERSION = 1

        /** Characters; a real code is about 300. */
        const val MAX_LENGTH = 1024
        private val KEYS = setOf("ff", "a", "c", "s", "x")

        private val ACCOUNT_ID = Regex("^[0-9a-f]{32}$")
        // S3/R2 bucket names: 3-63 lowercase letters, digits and hyphens, not starting/ending with '-'.
        private val BUCKET = Regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
        // R2 shows a 32-character Access Key ID and a 64-character Secret Access Key. Checked
        // loosely (letters and digits, sensible lengths) so a format change at Cloudflare isn't a
        // hard failure; the set-up probes against R2 are the real test.
        private val KEY_ID = Regex("^[A-Za-z0-9]{16,128}$")
        private val SECRET = Regex("^[A-Za-z0-9/+=]{32,128}$")

        /** Parses and checks a set-up code. [today] is the phone's date, for the expiry check. */
        fun parse(text: String, today: LocalDate): ParseResult {
            // A real code is about 300 bytes. Anything far bigger is refused before any parsing.
            if (text.length > MAX_LENGTH) return ParseResult.Invalid(Problem.TOO_LONG)
            val root = try {
                CardJson.parseToJsonElement(text.trim()) as? JsonObject
            } catch (_: SerializationException) {
                null
            } ?: return ParseResult.Invalid(Problem.NOT_A_SETUP_CODE)

            // Version 1 has exactly these fields; anything else means a different or newer code.
            if (!KEYS.containsAll(root.keys)) return ParseResult.Invalid(Problem.UNKNOWN_FIELD)
            val ff = (root["ff"] as? JsonPrimitive)?.takeIf { !it.isString }?.content?.toIntOrNull()
                ?: return ParseResult.Invalid(Problem.NOT_A_SETUP_CODE)
            if (ff != VERSION) return ParseResult.Invalid(Problem.UNSUPPORTED_VERSION)

            val account = root.str("a")?.takeIf { ACCOUNT_ID.matches(it) }
                ?: return ParseResult.Invalid(Problem.BAD_ACCOUNT_ID)
            val cards = access(root["c"]) ?: return ParseResult.Invalid(Problem.BAD_CARDS_TOKEN)
            val sync = access(root["s"]) ?: return ParseResult.Invalid(Problem.BAD_SYNC_TOKEN)
            if (cards.bucket == sync.bucket) return ParseResult.Invalid(Problem.SAME_BUCKET)
            val expires = try {
                LocalDate.parse(root.str("x") ?: return ParseResult.Invalid(Problem.BAD_EXPIRY))
            } catch (_: DateTimeParseException) {
                return ParseResult.Invalid(Problem.BAD_EXPIRY)
            }
            if (expires.isBefore(today)) return ParseResult.Invalid(Problem.EXPIRED)
            return ParseResult.Valid(SetupPayload(account, cards, sync, expires))
        }

        private fun access(e: Any?): BucketAccess? {
            val arr = e as? JsonArray ?: return null
            if (arr.size != 3) return null
            val parts = arr.map { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content ?: return null }
            val (bucket, keyId, secret) = parts
            if (!BUCKET.matches(bucket) || !KEY_ID.matches(keyId) || !SECRET.matches(secret)) return null
            return BucketAccess(bucket, keyId, secret)
        }

        private fun JsonObject.str(key: String) = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content
    }

    sealed interface ParseResult {
        data class Valid(val payload: SetupPayload) : ParseResult
        data class Invalid(val problem: Problem) : ParseResult
    }

    /** Why a code was refused. The set-up screen turns these into plain messages. */
    enum class Problem {
        TOO_LONG,
        NOT_A_SETUP_CODE,
        UNKNOWN_FIELD,
        UNSUPPORTED_VERSION,
        BAD_ACCOUNT_ID,
        BAD_CARDS_TOKEN,
        BAD_SYNC_TOKEN,
        SAME_BUCKET,
        BAD_EXPIRY,
        EXPIRED,
    }
}
