package dev.frontierfeed.core.r2

import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * AWS Signature Version 4 for R2's S3 API, following botocore's S3 rules (`S3SigV4Auth`), which
 * is what the nightly job uses against R2. Tested field by field against vectors botocore
 * produced (scripts/sigv4_vectors.py → src/test/resources/sigv4_vectors.json).
 *
 * The steps (AWS "Create a signed request"):
 * 1. Canonical request: method, URI-encoded path, sorted encoded query, the signed headers
 *    (lower-case names, trimmed values, sorted), their names, and the body's SHA-256.
 * 2. String to sign: algorithm, timestamp, scope (date/region/service/aws4_request) and the
 *    SHA-256 of the canonical request.
 * 3. Signing key: HMAC-SHA256 chained over "AWS4"+secret → date → region → service → "aws4_request".
 * 4. Signature: hex HMAC of the string to sign with that key, sent in the Authorization header.
 *
 * The body is always hashed for real (never UNSIGNED-PAYLOAD): the phone's payloads are small.
 * Nothing here logs; [Signed.toString] leaves out the signature.
 */
class SigV4Signer(
    private val accessKeyId: String,
    secretAccessKey: String,
    private val region: String = "auto",
    private val service: String = "s3",
) {
    private val secretBytes = ("AWS4$secretAccessKey").toByteArray(Charsets.UTF_8)

    /**
     * @param host the Host header exactly as it will be sent (with ":port" when not the default).
     * @param canonicalUri the already-encoded path, e.g. from [encodePath].
     * @param query raw (unencoded) query parameters; encoded and sorted here.
     * @param headers extra headers to sign (e.g. If-None-Match, Content-Type).
     */
    fun sign(
        method: String,
        host: String,
        canonicalUri: String,
        query: List<Pair<String, String>>,
        headers: Map<String, String>,
        body: ByteArray,
        time: Instant,
    ): Signed {
        val amzDate = AMZ_DATE.format(time)
        val day = amzDate.substring(0, 8)
        val contentSha = sha256Hex(body)

        val all = sortedMapOf<String, String>()
        for ((k, v) in headers) {
            val name = k.lowercase().trim()
            require(name !in all) { "duplicate header $name" }
            all[name] = trimAll(v)
        }
        all["host"] = host
        all["x-amz-date"] = amzDate
        all["x-amz-content-sha256"] = contentSha

        val canonicalQuery = canonicalQuery(query)
        val signedHeaders = all.keys.joinToString(";")
        val canonicalRequest = listOf(
            method.uppercase(),
            canonicalUri,
            canonicalQuery,
            all.entries.joinToString("\n") { "${it.key}:${it.value}" } + "\n",
            signedHeaders,
            contentSha,
        ).joinToString("\n")

        val scope = "$day/$region/$service/aws4_request"
        val stringToSign = listOf(ALGORITHM, amzDate, scope, sha256Hex(canonicalRequest.toByteArray(Charsets.UTF_8)))
            .joinToString("\n")

        var key = hmac(secretBytes, day)
        key = hmac(key, region)
        key = hmac(key, service)
        key = hmac(key, "aws4_request")
        val signature = hmac(key, stringToSign).toHex()

        val authorization = "$ALGORITHM Credential=$accessKeyId/$scope, SignedHeaders=$signedHeaders, Signature=$signature"
        return Signed(canonicalQuery, canonicalRequest, stringToSign, signature, authorization, amzDate, contentSha)
    }

    class Signed(
        val canonicalQuery: String,
        val canonicalRequest: String,
        val stringToSign: String,
        val signature: String,
        val authorization: String,
        val amzDate: String,
        val contentSha256: String,
    ) {
        /** The headers to add to the request, besides the extra ones that were signed. */
        val headers: Map<String, String>
            get() = mapOf("Authorization" to authorization, "x-amz-date" to amzDate, "x-amz-content-sha256" to contentSha256)

        override fun toString() = "Signed(amzDate=$amzDate)"
    }

    companion object {
        const val ALGORITHM = "AWS4-HMAC-SHA256"
        private val AMZ_DATE = DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'").withZone(ZoneOffset.UTC)
        private const val HEX = "0123456789ABCDEF"

        /** "/<bucket>/<key>" with the key encoded once, '/' kept (path-style, like botocore for R2). */
        fun encodePath(bucket: String, key: String): String =
            if (key.isEmpty()) "/$bucket" else "/$bucket/" + encode(key, keepSlash = true)

        /** Percent-encodes everything except A-Z a-z 0-9 - _ . ~ (and '/' when [keepSlash]). */
        fun encode(s: String, keepSlash: Boolean = false): String {
            val out = StringBuilder()
            for (b in s.toByteArray(Charsets.UTF_8)) {
                val c = b.toInt() and 0xff
                val ch = c.toChar()
                if (ch in 'A'..'Z' || ch in 'a'..'z' || ch in '0'..'9' || ch == '-' || ch == '_' || ch == '.' || ch == '~' ||
                    (keepSlash && ch == '/')
                ) {
                    out.append(ch)
                } else {
                    out.append('%').append(HEX[c shr 4]).append(HEX[c and 0xf])
                }
            }
            return out.toString()
        }

        /** Encoded key=value pairs, sorted by encoded key then value, joined with '&'. */
        fun canonicalQuery(query: List<Pair<String, String>>): String =
            query.map { encode(it.first) to encode(it.second) }
                .sortedWith(compareBy<Pair<String, String>> { it.first }.thenBy { it.second })
                .joinToString("&") { "${it.first}=${it.second}" }

        /** Trims and collapses runs of whitespace to one space (SigV4 "Trimall"). */
        private fun trimAll(v: String) = v.trim().split(Regex("\\s+")).filter { it.isNotEmpty() }.joinToString(" ")

        private fun hmac(key: ByteArray, msg: String): ByteArray {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(key, "HmacSHA256"))
            return mac.doFinal(msg.toByteArray(Charsets.UTF_8))
        }

        fun sha256Hex(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes).toHex()

        private fun ByteArray.toHex(): String = joinToString("") { "%02x".format(it) }
    }
}
