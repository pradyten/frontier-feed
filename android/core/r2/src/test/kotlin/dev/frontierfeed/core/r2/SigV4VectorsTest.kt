package dev.frontierfeed.core.r2

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

/**
 * The hand-written signer must match botocore exactly, field by field, on every case in
 * sigv4_vectors.json (made by scripts/sigv4_vectors.py with fake credentials and a fixed clock).
 */
class SigV4VectorsTest {
    private val doc = Json.parseToJsonElement(
        requireNotNull(javaClass.getResource("/sigv4_vectors.json")).readText(),
    ).jsonObject

    private fun JsonObject.s(k: String) = getValue(k).jsonPrimitive.content

    @Test
    fun matchesBotocore() {
        val signer = SigV4Signer(doc.s("access_key_id"), doc.s("secret_access_key"), doc.s("region"), doc.s("service"))
        val cases = doc.getValue("cases").jsonArray
        assertTrue("expected at least 10 vectors", cases.size >= 10)
        for (c in cases.map { it.jsonObject }) {
            val name = c.s("name")
            val input = c.getValue("input").jsonObject
            val want = c.getValue("expected").jsonObject
            val uri = SigV4Signer.encodePath(input.s("bucket"), input.s("key"))
            assertEquals("$name: canonical_uri", want.s("canonical_uri"), uri)
            val got = signer.sign(
                method = input.s("method"),
                host = doc.s("host"),
                canonicalUri = uri,
                query = input.getValue("query").jsonArray.map { p -> p.jsonArray.let { it[0].jsonPrimitive.content to it[1].jsonPrimitive.content } },
                headers = input.getValue("headers").jsonObject.mapValues { it.value.jsonPrimitive.content },
                body = input.s("body").toByteArray(Charsets.UTF_8),
                time = Instant.parse(input.s("time")),
            )
            assertEquals("$name: canonical_query", want.s("canonical_query"), got.canonicalQuery)
            assertEquals("$name: canonical_request", want.s("canonical_request"), got.canonicalRequest)
            assertEquals("$name: string_to_sign", want.s("string_to_sign"), got.stringToSign)
            assertEquals("$name: x-amz-date", want.s("x_amz_date"), got.amzDate)
            assertEquals("$name: x-amz-content-sha256", want.s("x_amz_content_sha256"), got.contentSha256)
            assertEquals("$name: signature", want.s("signature"), got.signature)
            assertEquals("$name: authorization", want.s("authorization"), got.authorization)
        }
    }

    @Test
    fun signedToStringHidesTheSignature() {
        val s = SigV4Signer("id", "secret").sign("GET", "h", "/b", emptyList(), emptyMap(), ByteArray(0), Instant.EPOCH)
        assertTrue(!s.toString().contains(s.signature))
    }
}
