package dev.frontierfeed.core.data

import dev.frontierfeed.core.model.SetupPayload
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.GeneralSecurityException
import java.time.LocalDate
import javax.crypto.Cipher
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Where the AES key comes from: the Android Keystore on the phone, a plain key in tests. */
interface KeyProvider {
    /** The key, or null if it doesn't exist (never created, or lost after an OS change). */
    fun get(): SecretKey?
    fun getOrCreate(): SecretKey
    fun delete()
}

/**
 * The two R2 tokens from the set-up code, encrypted at rest (#58 plan, section 3).
 *
 * - AES-256-GCM with a key from [KeyProvider] (on the phone: [KeystoreKeyProvider], a key that
 *   can't be exported from the Android Keystore). A fresh random IV on every write.
 * - One small file, written atomically (temp file, then rename), so a crash mid-write never
 *   leaves half a credential.
 * - If the key is gone or the file can't be decrypted, the file is deleted and the state is
 *   [State.Lost]: the app asks for a re-scan. Cards and reading state (Room) are untouched.
 * - Nothing here logs, and the payload's toString() hides the secrets.
 *
 * Not thread-safe on its own; the app keeps one instance and calls it from one place at a time.
 */
class CredentialStore(private val file: File, private val keys: KeyProvider) {

    sealed interface State {
        /** Never set up. */
        data object None : State
        /** There was a credential but it can no longer be read: re-scan. */
        data object Lost : State
        /** [rejected]: R2 answered 401/403 with it, so the app asks for a re-scan. */
        class Ready(val payload: SetupPayload, val rejected: Boolean) : State
    }

    fun load(): State {
        if (!file.exists()) return State.None
        return try {
            // Inside the try: the Keystore can throw (e.g. UnrecoverableKeyException) after an
            // OS or vendor change, and that must mean "re-scan", not a crash.
            val key = keys.get() ?: return lose()
            val blob = file.readBytes()
            require(blob.size > 2 && blob[0] == FORMAT) { "unknown format" }
            val ivLen = blob[1].toInt()
            require(ivLen in 12..16 && blob.size > 2 + ivLen) { "bad iv" }
            val iv = blob.copyOfRange(2, 2 + ivLen)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(TAG_BITS, iv))
            val plain = cipher.doFinal(blob, 2 + ivLen, blob.size - 2 - ivLen)
            val obj = Json.parseToJsonElement(plain.decodeToString()).jsonObject
            // Already checked when it was saved; an old expiry must still load (the app shows
            // the renewal line), so the date check is skipped here.
            val parsed = SetupPayload.parse(obj.getValue("p").jsonPrimitive.content, LocalDate.MIN)
            val payload = (parsed as? SetupPayload.ParseResult.Valid)?.payload ?: return lose()
            State.Ready(payload, obj["rejected"]?.jsonPrimitive?.boolean ?: false)
        } catch (_: GeneralSecurityException) {
            lose()
        } catch (_: RuntimeException) {   // malformed content: bad JSON, missing field, bad format
            lose()
        } catch (_: IOException) {
            lose()
        }
    }

    fun save(payload: SetupPayload) = write(payload, rejected = false)

    /** R2 refused the token (401/403): keep it for the status line, but stop syncing. */
    fun markRejected() {
        val s = load()
        if (s is State.Ready) write(s.payload, rejected = true)
    }

    fun clear() {
        file.delete()
        keys.delete()
    }

    private fun write(payload: SetupPayload, rejected: Boolean) {
        val plain = JsonObject(mapOf("p" to JsonPrimitive(payload.encode()), "rejected" to JsonPrimitive(rejected)))
            .toString().toByteArray()
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, keys.getOrCreate())   // the provider picks a random IV
        val iv = cipher.iv
        val sealed = cipher.doFinal(plain)
        plain.fill(0)
        val tmp = File(file.parentFile, file.name + ".tmp")
        tmp.writeBytes(byteArrayOf(FORMAT, iv.size.toByte()) + iv + sealed)
        Files.move(tmp.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
    }

    private fun lose(): State {
        file.delete()
        runCatching { keys.delete() }   // a broken Keystore must not turn "re-scan" into a crash
        return State.Lost
    }

    companion object {
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val TAG_BITS = 128
        private const val FORMAT: Byte = 1
    }
}
