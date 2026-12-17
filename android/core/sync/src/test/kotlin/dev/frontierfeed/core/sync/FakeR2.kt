package dev.frontierfeed.core.sync

import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.RecordedRequest

/**
 * A fake R2 for tests: path-style buckets in memory, and tokens scoped like R2 account tokens
 * (by key id, to named buckets, read-only or read-write). It doesn't check signatures; the SigV4
 * vectors test does that. All keys are fake.
 */
class FakeR2 : Dispatcher() {
    class Token(val buckets: Set<String>, val write: Boolean)

    val tokens = mutableMapOf<String, Token>()
    val objects = mutableMapOf<String, ByteArray>()   // "bucket/key" → body
    val requests = mutableListOf<String>()            // "METHOD /bucket/key → status"

    /** Set to answer every request with this status (e.g. 500). */
    var forceStatus: Int? = null

    override fun dispatch(request: RecordedRequest): MockResponse {
        val status: Int
        val response = respond(request).also { status = it.code }
        synchronized(requests) { requests += "${request.method} ${request.target} → $status" }
        return response
    }

    private fun respond(request: RecordedRequest): MockResponse {
        forceStatus?.let { return MockResponse.Builder().code(it).build() }
        val keyId = Regex("Credential=([^/]+)/").find(request.headers["Authorization"].orEmpty())?.groupValues?.get(1)
        val token = tokens[keyId] ?: return code(403)
        val path = request.target.substringBefore('?').removePrefix("/")
        val bucket = path.substringBefore('/')
        val key = path.substringAfter('/', "")
        if (bucket !in token.buckets) return code(403)
        val id = "$bucket/$key"
        return when (request.method) {
            "GET" -> synchronized(objects) { objects[id] }?.let {
                MockResponse.Builder().code(200).addHeader("ETag", "\"${it.contentHashCode()}\"").body(it.decodeToString()).build()
            } ?: code(404)
            "PUT" -> if (!token.write) code(403) else {
                synchronized(objects) { objects[id] = request.body?.toByteArray() ?: ByteArray(0) }
                code(200)
            }
            "DELETE" -> if (!token.write) code(403) else {
                synchronized(objects) { objects.remove(id) }
                code(204)
            }
            else -> code(405)
        }
    }

    private fun code(c: Int) = MockResponse.Builder().code(c).build()
}
