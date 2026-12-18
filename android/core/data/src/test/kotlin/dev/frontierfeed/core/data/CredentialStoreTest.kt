package dev.frontierfeed.core.data

import dev.frontierfeed.core.model.SetupPayload
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.LocalDate
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/**
 * The store's logic on the JVM, with a software AES key standing in for the Keystore key (the
 * Keystore itself only exists on a device; that part is checked on the phone, check 4 on #58).
 */
class CredentialStoreTest {
    @get:Rule val tmp = TemporaryFolder()

    private class SoftKeys : KeyProvider {
        var key: SecretKey? = null
        override fun get() = key
        override fun getOrCreate() = key ?: KeyGenerator.getInstance("AES").apply { init(256) }.generateKey().also { key = it }
        override fun delete() { key = null }
    }

    private val secret = "0".repeat(60) + "beef"
    private val code = """{"ff":1,"a":"0123456789abcdef0123456789abcdef",""" +
        """"c":["ff-cards","00000000000000000000000000000aaa","$secret"],""" +
        """"s":["ff-sync","00000000000000000000000000000bbb","$secret"],"x":"2027-12-17"}"""
    private val payload = (SetupPayload.parse(code, LocalDate.of(2026, 12, 17)) as SetupPayload.ParseResult.Valid).payload

    private val keys = SoftKeys()
    private val file get() = tmp.root.resolve("credentials.bin")
    private fun store() = CredentialStore(file, keys)

    @Test fun noneUntilSaved() = assertEquals(CredentialStore.State.None, store().load())

    @Test fun roundTripSurvivesANewInstance() {
        store().save(payload)
        val s = store().load() as CredentialStore.State.Ready   // a new instance: like an app restart
        assertEquals(payload.cards, s.payload.cards)
        assertEquals(payload.sync, s.payload.sync)
        assertEquals(payload.expires, s.payload.expires)
        assertFalse(s.rejected)
    }

    @Test fun fileIsEncrypted() {
        store().save(payload)
        val bytes = file.readBytes()
        val text = String(bytes, Charsets.ISO_8859_1)
        assertFalse(text.contains(secret))
        assertFalse(text.contains("ff-cards"))
        assertFalse(tmp.root.resolve("credentials.bin.tmp").exists())
    }

    @Test fun freshIvOnEveryWrite() {
        store().save(payload)
        val first = file.readBytes()
        store().save(payload)
        val second = file.readBytes()
        assertFalse(first.contentEquals(second))
        assertArrayEquals(first.copyOfRange(0, 2), second.copyOfRange(0, 2))   // same format and IV length
    }

    @Test fun rejectedFlagPersists() {
        store().save(payload)
        store().markRejected()
        assertTrue((store().load() as CredentialStore.State.Ready).rejected)
        store().save(payload)   // a re-scan clears it
        assertFalse((store().load() as CredentialStore.State.Ready).rejected)
    }

    @Test fun lostKeyMeansRescan() {
        store().save(payload)
        keys.key = null   // as if the Keystore entry vanished after an OS change
        assertEquals(CredentialStore.State.Lost, store().load())
        assertFalse(file.exists())
        assertEquals(CredentialStore.State.None, store().load())
    }

    @Test fun wrongKeyMeansRescan() {
        store().save(payload)
        keys.key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        assertEquals(CredentialStore.State.Lost, store().load())
        assertFalse(file.exists())
    }

    @Test fun tamperedFileMeansRescan() {
        store().save(payload)
        val b = file.readBytes()
        b[b.size - 1] = (b[b.size - 1].toInt() xor 1).toByte()
        file.writeBytes(b)
        assertEquals(CredentialStore.State.Lost, store().load())
    }

    @Test fun garbageFileMeansRescan() {
        keys.getOrCreate()
        file.writeBytes(byteArrayOf(9, 9, 9))
        assertEquals(CredentialStore.State.Lost, store().load())
    }

    private fun throwingKeys(e: () -> Throwable) = object : KeyProvider {
        override fun get(): SecretKey? = throw e()
        override fun getOrCreate(): SecretKey = throw e()
        override fun delete() {}
    }

    @Test fun unrecoverableKeyMeansRescan() {
        store().save(payload)
        val s = CredentialStore(file, throwingKeys { java.security.UnrecoverableKeyException("gone") })
        assertEquals(CredentialStore.State.Lost, s.load())
        assertFalse(file.exists())
    }

    @Test fun transientKeystoreErrorKeepsTheCredential() {
        store().save(payload)
        val before = file.readBytes()
        for (e in listOf<() -> Throwable>(
            { java.security.KeyStoreException("busy") },
            { java.security.ProviderException("keystore daemon died") },
        )) {
            assertEquals(CredentialStore.State.Unavailable, CredentialStore(file, throwingKeys(e)).load())
            assertArrayEquals(before, file.readBytes())
        }
        assertEquals(payload.cards, (store().load() as CredentialStore.State.Ready).payload.cards)   // still there
    }

    @Test fun ioErrorKeepsTheCredential() {
        store().save(payload)
        // A file that exists but can't be read: a directory in its place makes readBytes() fail.
        val dirFile = tmp.root.resolve("as-dir")
        dirFile.mkdir()
        assertEquals(CredentialStore.State.Unavailable, CredentialStore(dirFile, keys).load())
        assertTrue(dirFile.exists())
        assertTrue(keys.key != null)
    }

    @Test fun markRejectedDoesNothingWhileUnavailable() {
        store().save(payload)
        val before = file.readBytes()
        CredentialStore(file, throwingKeys { java.security.KeyStoreException("busy") }).markRejected()
        assertArrayEquals(before, file.readBytes())
        assertFalse((store().load() as CredentialStore.State.Ready).rejected)
    }

    @Test fun concurrentUseIsSafe() {
        store().save(payload)
        val s = store()
        val threads = (1..8).map { i ->
            Thread {
                repeat(50) { if (i % 2 == 0) s.save(payload) else assertTrue(s.load() is CredentialStore.State.Ready) }
            }
        }
        val errors = java.util.Collections.synchronizedList(mutableListOf<Throwable>())
        threads.forEach { t -> t.setUncaughtExceptionHandler { _, e -> errors += e }; t.start() }
        threads.forEach { it.join() }
        assertTrue(errors.toString(), errors.isEmpty())
    }

    @Test fun clearRemovesFileAndKey() {
        store().save(payload)
        store().clear()
        assertFalse(file.exists())
        assertEquals(null, keys.key)
    }

    @Test fun deviceIdIsStable() {
        val f = tmp.root.resolve("device_id")
        val a = DeviceId(f).get()
        assertEquals(a, DeviceId(f).get())
        assertTrue(Regex("^[0-9a-f-]{36}$").matches(a))
    }
}
