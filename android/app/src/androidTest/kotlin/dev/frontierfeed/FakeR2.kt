package dev.frontierfeed

import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.RecordedRequest

/**
 * A fake R2 on the emulator: path-style buckets in memory, tokens scoped like R2 account tokens
 * (by key id, to named buckets, read-only or read-write). Signatures aren't checked here; the
 * SigV4 vectors test does that. (A copy of core/sync's test FakeR2: test sources can't be shared
 * between modules without an extra module.)
 */
class FakeR2 : Dispatcher() {
    class Token(val buckets: Set<String>, val write: Boolean)

    val tokens = mutableMapOf<String, Token>()
    val objects = java.util.concurrent.ConcurrentHashMap<String, ByteArray>()
    val requests: MutableList<String> = java.util.Collections.synchronizedList(mutableListOf())

    override fun dispatch(request: RecordedRequest): MockResponse {
        val r = respond(request)
        requests += "${request.method} ${request.target} → ${r.code}"
        return r
    }

    private fun respond(request: RecordedRequest): MockResponse {
        val keyId = Regex("Credential=([^/]+)/").find(request.headers["Authorization"].orEmpty())?.groupValues?.get(1)
        val token = tokens[keyId] ?: return code(403)
        val path = request.target.substringBefore('?').removePrefix("/")
        val bucket = path.substringBefore('/')
        val id = "$bucket/${path.substringAfter('/', "")}"
        if (bucket !in token.buckets) return code(403)
        return when (request.method) {
            "GET" -> objects[id]?.let {
                MockResponse.Builder().code(200).addHeader("ETag", "\"${it.contentHashCode()}\"").body(it.decodeToString()).build()
            } ?: code(404)
            "PUT" -> if (!token.write) code(403) else { objects[id] = request.body?.toByteArray() ?: ByteArray(0); code(200) }
            "DELETE" -> if (!token.write) code(403) else { objects.remove(id); code(204) }
            else -> code(405)
        }
    }

    private fun code(c: Int) = MockResponse.Builder().code(c).build()
}
