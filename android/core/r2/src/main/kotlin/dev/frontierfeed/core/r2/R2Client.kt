package dev.frontierfeed.core.r2

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.time.Instant

/** R2 bills by operation class (pricing page): A = writes and lists, B = reads. Deletes are free. */
enum class OpClass { A, B, FREE }

/** Counts R2 operations, so the phone's share of the free tier is visible (plan §4, metering). */
fun interface OpsMeter {
    fun count(op: OpClass)

    companion object {
        val NONE = OpsMeter { }
    }
}

/** An HTTP error from R2. Never carries the response body or any request secret. */
class R2Exception(val status: Int, val operation: String) : IOException("R2 $operation failed: HTTP $status") {
    /** 401/403: the token is wrong, revoked, expired or lacks the permission. */
    val isAuth: Boolean get() = status == 401 || status == 403
}

/**
 * A response body bigger than the client's cap. Not a network error: retrying won't help, so
 * callers treat the object as unusable instead of retrying.
 */
class ResponseTooLargeException(val operation: String, val limitBytes: Long) :
    IOException("R2 $operation response is over $limitBytes bytes")

sealed interface GetResult {
    class Found(val body: ByteArray, val etag: String?) : GetResult
    data object NotModified : GetResult
    data object NotFound : GetResult
}

class ListPage(val keys: List<String>, val nextContinuationToken: String?)

/**
 * The five R2 calls the phone needs (#58 plan, section 4): get, get-if-changed, put, list, delete.
 * One client per bucket and token. Calls block; run them off the main thread.
 *
 * Requests are path-style (https://<account>.r2.cloudflarestorage.com/<bucket>/<key>), region
 * "auto". Network failures surface as IOException; HTTP errors as [R2Exception]. A body over
 * [maxBodyBytes] throws [ResponseTooLargeException] without reading the rest, so a corrupt or
 * hostile object can't exhaust the phone's memory.
 */
class R2Client(
    endpoint: String,
    private val bucket: String,
    accessKeyId: String,
    secretAccessKey: String,
    private val http: OkHttpClient,
    private val clock: () -> Instant = Instant::now,
    private val meter: OpsMeter = OpsMeter.NONE,
    private val maxBodyBytes: Long = DEFAULT_MAX_BODY_BYTES,
) {
    private val base: HttpUrl = endpoint.trimEnd('/').toHttpUrl()
    private val signer = SigV4Signer(accessKeyId, secretAccessKey)

    /** GET an object. With [ifNoneMatch] (an ETag from an earlier GET), 304 → [GetResult.NotModified]. */
    fun get(key: String, ifNoneMatch: String? = null): GetResult {
        val extra = if (ifNoneMatch != null) mapOf("If-None-Match" to ifNoneMatch) else emptyMap()
        call("GET", key, emptyList(), extra, null, null, OpClass.B).use { r ->
            return when {
                r.code == 304 -> GetResult.NotModified
                r.code == 404 -> GetResult.NotFound
                r.isSuccessful -> GetResult.Found(readCapped(r, "get"), r.header("ETag"))
                else -> throw R2Exception(r.code, "get")
            }
        }
    }

    /** PUT an object; returns its ETag. */
    fun put(key: String, body: ByteArray, contentType: String = "application/json"): String? =
        call("PUT", key, emptyList(), emptyMap(), body, contentType, OpClass.A).use { r ->
            if (!r.isSuccessful) throw R2Exception(r.code, "put")
            r.header("ETag")
        }

    /** DELETE an object. Deleting a missing key succeeds (S3 semantics). */
    fun delete(key: String) {
        call("DELETE", key, emptyList(), emptyMap(), null, null, OpClass.FREE).use { r ->
            if (!r.isSuccessful) throw R2Exception(r.code, "delete")
        }
    }

    /** ListObjectsV2: one page of keys under [prefix]. */
    fun list(prefix: String, continuationToken: String? = null, maxKeys: Int = 1000): ListPage {
        val q = buildList {
            add("list-type" to "2")
            add("prefix" to prefix)
            add("max-keys" to maxKeys.toString())
            if (continuationToken != null) add("continuation-token" to continuationToken)
        }
        call("GET", "", q, emptyMap(), null, null, OpClass.A).use { r ->
            if (!r.isSuccessful) throw R2Exception(r.code, "list")
            return ListXml.parse(readCapped(r, "list").decodeToString())
        }
    }

    private fun readCapped(r: Response, operation: String): ByteArray {
        val body = r.body
        if (body.contentLength() > maxBodyBytes) throw ResponseTooLargeException(operation, maxBodyBytes)
        val source = body.source()
        // request(n) reads until n bytes are buffered or the body ends; true means it is too big.
        if (source.request(maxBodyBytes + 1)) throw ResponseTooLargeException(operation, maxBodyBytes)
        return source.readByteArray()
    }

    private fun call(
        method: String, key: String, query: List<Pair<String, String>>, extra: Map<String, String>,
        body: ByteArray?, contentType: String?, op: OpClass,
    ): Response {
        val path = SigV4Signer.encodePath(bucket, key)
        val headers = if (contentType != null) extra + ("Content-Type" to contentType) else extra
        val signed = signer.sign(method, hostHeader(base), path, query, headers, body ?: ByteArray(0), clock())
        val url = (base.toString().trimEnd('/') + path + (if (signed.canonicalQuery.isEmpty()) "" else "?" + signed.canonicalQuery)).toHttpUrl()
        val requestBody = when {
            body != null -> body.toRequestBody(contentType?.toMediaType())
            method == "PUT" -> ByteArray(0).toRequestBody(null)
            else -> null
        }
        val b = Request.Builder().url(url).method(method, requestBody)
        for ((k, v) in extra) b.header(k, v)
        for ((k, v) in signed.headers) b.header(k, v)
        meter.count(op)
        return http.newCall(b.build()).execute()
    }

    companion object {
        /** Bundles are a few hundred KB (estimated); 8 MB leaves ample room. */
        const val DEFAULT_MAX_BODY_BYTES: Long = 8L * 1024 * 1024

        /** The Host header OkHttp sends: host, plus ":port" when it isn't the scheme's default. */
        fun hostHeader(url: HttpUrl): String =
            if (url.port == HttpUrl.defaultPort(url.scheme)) url.host else "${url.host}:${url.port}"
    }
}

/** Just enough of ListObjectsV2's XML: the keys and the continuation token. */
internal object ListXml {
    private val KEY = Regex("<Key>(.*?)</Key>", RegexOption.DOT_MATCHES_ALL)
    private val NEXT = Regex("<NextContinuationToken>(.*?)</NextContinuationToken>", RegexOption.DOT_MATCHES_ALL)

    fun parse(xml: String) = ListPage(
        KEY.findAll(xml).map { unescape(it.groupValues[1]) }.toList(),
        NEXT.find(xml)?.groupValues?.get(1)?.let(::unescape),
    )

    private fun unescape(s: String) = s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"")
        .replace("&apos;", "'").replace("&amp;", "&")
}
