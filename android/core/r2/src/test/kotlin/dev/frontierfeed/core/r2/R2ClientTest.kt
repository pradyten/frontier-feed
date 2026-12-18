package dev.frontierfeed.core.r2

import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.time.Instant

/** The client against a local fake server: what goes over the wire is what was signed. */
class R2ClientTest {
    private val server = MockWebServer()
    private val now = Instant.parse("2026-12-17T08:30:00Z")
    private val keyId = "00000000000000000000000000000fff"
    private val secret = "0".repeat(64)
    private val ops = mutableListOf<OpClass>()
    private lateinit var client: R2Client

    @Before fun setUp() {
        server.start()
        client = R2Client(server.url("/").toString(), "ff-cards", keyId, secret, OkHttpClient(), { now }, { ops += it })
    }

    @After fun tearDown() = server.close()

    /** Re-signs the request the server received and checks it against its Authorization header. */
    private fun assertSignatureValid(r: RecordedRequest, extraSigned: List<String> = emptyList()) {
        val auth = r.headers["Authorization"]!!
        val signedNames = Regex("SignedHeaders=([^,]+)").find(auth)!!.groupValues[1].split(";")
        assertEquals((listOf("host", "x-amz-content-sha256", "x-amz-date") + extraSigned).sorted(), signedNames)
        val extra = extraSigned.associateWith { r.headers[it]!! }
        val path = r.target.substringBefore('?')
        val query = r.url.queryParameterNames.flatMap { n -> r.url.queryParameterValues(n).map { n to (it ?: "") } }
        val again = SigV4Signer(keyId, secret).sign(
            r.method, r.headers["Host"]!!, path, query, extra, r.body?.toByteArray() ?: ByteArray(0), now,
        )
        assertEquals(again.authorization, auth)
        assertEquals(again.contentSha256, r.headers["x-amz-content-sha256"])
    }

    @Test fun getFound() {
        server.enqueue(MockResponse.Builder().code(200).addHeader("ETag", "\"e1\"").body("{\"bundles\":[]}").build())
        val r = client.get("index.json") as GetResult.Found
        assertEquals("{\"bundles\":[]}", r.body.decodeToString())
        assertEquals("\"e1\"", r.etag)
        val req = server.takeRequest()
        assertEquals("GET", req.method)
        assertEquals("/ff-cards/index.json", req.target)
        assertSignatureValid(req)
        assertEquals(listOf(OpClass.B), ops)
    }

    private fun capped(max: Long) = R2Client(server.url("/").toString(), "ff-cards", keyId, secret, OkHttpClient(), { now }, maxBodyBytes = max)

    @Test fun bodyAtTheCapIsRead() {
        server.enqueue(MockResponse.Builder().code(200).body("x".repeat(100)).build())
        assertEquals(100, (capped(100).get("b.json") as GetResult.Found).body.size)
    }

    @Test fun oversizedBodyIsRefused() {
        server.enqueue(MockResponse.Builder().code(200).body("x".repeat(101)).build())   // Content-Length known
        assertThrows(ResponseTooLargeException::class.java) { capped(100).get("b.json") }
        server.enqueue(MockResponse.Builder().code(200).chunkedBody("x".repeat(101), 10).build())   // length unknown
        assertThrows(ResponseTooLargeException::class.java) { capped(100).get("b.json") }
    }

    @Test fun getIfNoneMatchIsSignedAndGives304() {
        server.enqueue(MockResponse.Builder().code(304).build())
        assertEquals(GetResult.NotModified, client.get("index.json", ifNoneMatch = "\"e1\""))
        val req = server.takeRequest()
        assertEquals("\"e1\"", req.headers["If-None-Match"])
        assertSignatureValid(req, listOf("if-none-match"))
    }

    @Test fun notFoundAndAuthErrors() {
        server.enqueue(MockResponse.Builder().code(404).build())
        assertEquals(GetResult.NotFound, client.get("missing.json"))
        server.enqueue(MockResponse.Builder().code(403).body("<Error>AccessDenied</Error>").build())
        val e = runCatching { client.get("index.json") }.exceptionOrNull() as R2Exception
        assertTrue(e.isAuth)
        assertTrue("no response body in the message", !e.message!!.contains("AccessDenied"))
        server.enqueue(MockResponse.Builder().code(500).build())
        val e5 = runCatching { client.get("index.json") }.exceptionOrNull() as R2Exception
        assertEquals(500, e5.status)
        assertTrue(!e5.isAuth)
    }

    @Test fun putSendsTheSignedBodyAndContentType() {
        server.enqueue(MockResponse.Builder().code(200).addHeader("ETag", "\"p1\"").build())
        val body = """{"probe":true,"é":"☕"}""".toByteArray()
        assertEquals("\"p1\"", client.put("setup-probe/dev 1.json", body))
        val req = server.takeRequest()
        assertEquals("PUT", req.method)
        assertEquals("/ff-cards/setup-probe/dev%201.json", req.target)
        assertEquals("application/json", req.headers["Content-Type"])
        assertArrayEquals(body, req.body!!.toByteArray())
        assertSignatureValid(req, listOf("content-type"))
        assertEquals(listOf(OpClass.A), ops)
    }

    @Test fun keysAreEncodedOnceOnTheWire() {
        server.enqueue(MockResponse.Builder().code(200).body("x").build())
        client.get("gestures/dev 1/naïve~file(1)+a=b&c.jsonl")
        val req = server.takeRequest()
        assertEquals("/ff-cards/gestures/dev%201/na%C3%AFve~file%281%29%2Ba%3Db%26c.jsonl", req.target)
        assertSignatureValid(req)
    }

    @Test fun deleteIsFree() {
        server.enqueue(MockResponse.Builder().code(204).build())
        client.delete("setup-probe/x.json")
        val req = server.takeRequest()
        assertEquals("DELETE", req.method)
        assertSignatureValid(req)
        assertEquals(listOf(OpClass.FREE), ops)
    }

    @Test fun listParsesKeysAndToken() {
        val xml = """<?xml version="1.0" encoding="UTF-8"?>
            <ListBucketResult><Name>ff-cards</Name><Contents><Key>state/a&amp;b.json</Key></Contents>
            <Contents><Key>state/c.json</Key></Contents><IsTruncated>true</IsTruncated>
            <NextContinuationToken>1a+b/c==</NextContinuationToken></ListBucketResult>"""
        server.enqueue(MockResponse.Builder().code(200).body(xml).build())
        val page = client.list("state/dev 1/", continuationToken = "t0")
        assertEquals(listOf("state/a&b.json", "state/c.json"), page.keys)
        assertEquals("1a+b/c==", page.nextContinuationToken)
        val req = server.takeRequest()
        assertEquals("/ff-cards?continuation-token=t0&list-type=2&max-keys=1000&prefix=state%2Fdev%201%2F", req.target)
        assertSignatureValid(req)

        server.enqueue(MockResponse.Builder().code(200).body("<ListBucketResult></ListBucketResult>").build())
        val last = client.list("x/")
        assertTrue(last.keys.isEmpty())
        assertNull(last.nextContinuationToken)
    }

    @Test fun hostHeaderOmitsDefaultPort() {
        assertEquals("abc.r2.cloudflarestorage.com", R2Client.hostHeader(okhttp3.HttpUrl.Builder().scheme("https").host("abc.r2.cloudflarestorage.com").build()))
        assertEquals("localhost:8080", R2Client.hostHeader(okhttp3.HttpUrl.Builder().scheme("http").host("localhost").port(8080).build()))
    }
}
