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
import java.security.ProviderException
import java.security.UnrecoverableKeyException
import java.time.LocalDate
import javax.crypto.AEADBadTagException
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
 * - Only a failure that is certainly permanent deletes the credential and gives [State.Lost]
 *   (the app asks for a re-scan): the key is missing or unrecoverable, the ciphertext fails its
 *   GCM tag check (wrong key or tampered file), or the content is malformed. A failure that may
 *   pass (a busy or crashed Keystore daemon, an I/O error) gives [State.Unavailable] and keeps
 *   everything, so a transient error never costs a re-scan. Cards and reading state (Room) are
 *   untouched either way.
 * - Nothing here logs, and the payload's toString() hides the secrets.
 * - Thread-safe: the background worker and the UI both use it. One process-wide lock covers
 *   every instance, because they all share the one file and Keystore entry.
 */
class CredentialStore(private val file: File, private val keys: KeyProvider) {

    sealed interface State {
        /** Never set up. */
        data object None : State
        /** There was a credential but it can never be read again: re-scan. */
        data object Lost : State
        /** It couldn't be read right now (Keystore or storage error); try again later. */
        data object Unavailable : State
        /** [rejected]: R2 answered 401/403 with it, so the app asks for a re-scan. */
        class Ready(val payload: SetupPayload, val rejected: Boolean) : State
    }

    /** Malformed file content: permanent. */
    private class BadFormat : Exception()

    fun load(): State = synchronized(LOCK) { loadLocked() }

    private fun loadLocked(): State {
        if (!file.exists()) return State.None
        val plain = try {
            val blob = file.readBytes()
            val key = keys.get() ?: return lose()
            decrypt(blob, key)
        } catch (_: BadFormat) {
            return lose()
        } catch (e: GeneralSecurityException) {
            return if (isPermanent(e)) lose() else State.Unavailable
        } catch (_: ProviderException) {   // the Keystore daemon failed; may work next time
            return State.Unavailable
        } catch (_: IOException) {
            return State.Unavailable
        }
        return try {
            val obj = Json.parseToJsonElement(plain.decodeToString()).jsonObject
            // Already checked when it was saved; an old expiry must still load (the app shows
            // the renewal line), so the date check is skipped here.
            val parsed = SetupPayload.parse(obj.getValue("p").jsonPrimitive.content, LocalDate.MIN)
            val payload = (parsed as? SetupPayload.ParseResult.Valid)?.payload ?: return lose()
            State.Ready(payload, obj["rejected"]?.jsonPrimitive?.boolean ?: false)
        } catch (_: RuntimeException) {   // decrypted but malformed: bad JSON or a missing field
            lose()
        } finally {
            plain.fill(0)
        }
    }

    private fun decrypt(blob: ByteArray, key: SecretKey): ByteArray {
        if (blob.size <= 2 || blob[0] != FORMAT) throw BadFormat()
        val ivLen = blob[1].toInt()
        if (ivLen !in 12..16 || blob.size <= 2 + ivLen) throw BadFormat()
        val iv = blob.copyOfRange(2, 2 + ivLen)
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(TAG_BITS, iv))
        return cipher.doFinal(blob, 2 + ivLen, blob.size - 2 - ivLen)
    }

    fun save(payload: SetupPayload) = synchronized(LOCK) { write(payload, rejected = false) }

    /** R2 refused the token (401/403): keep it for the status line, but stop syncing. */
    fun markRejected() = synchronized(LOCK) {
        val s = loadLocked()
        if (s is State.Ready) write(s.payload, rejected = true)
    }

    fun clear() = synchronized(LOCK) {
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
        private val LOCK = Any()

        /**
         * Errors after which the credential can never be decrypted again. Anything else (e.g.
         * KeyStoreException) is treated as passing. KeyPermanentlyInvalidatedException is an
         * InvalidKeyException that Android raises when the key was invalidated for good; it is
         * matched by name so this file needs no Android class.
         */
        internal fun isPermanent(e: GeneralSecurityException): Boolean =
            e is UnrecoverableKeyException || e is AEADBadTagException ||
                e.javaClass.name == "android.security.keystore.KeyPermanentlyInvalidatedException"
    }
}
