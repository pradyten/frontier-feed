package dev.frontierfeed.core.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/**
 * An AES-256 key that lives in the Android Keystore: the app can use it to encrypt and decrypt,
 * but the key material can't be read out of the Keystore. GCM only, with a random IV the
 * Keystore chooses on each encryption. No user-authentication requirement, because the
 * background sync has to read the credential while the phone is locked.
 *
 * Replaces androidx.security:security-crypto (EncryptedSharedPreferences), which is deprecated in
 * favour of using the Keystore directly.
 */
class KeystoreKeyProvider(private val alias: String = "ff-credentials-v1") : KeyProvider {
    private val store: KeyStore get() = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }

    override fun get(): SecretKey? = store.getKey(alias, null) as? SecretKey

    /** Synchronized so two callers (worker and UI) can't both create a key and lose one. */
    @Synchronized
    override fun getOrCreate(): SecretKey = get() ?: KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE).run {
        init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build(),
        )
        generateKey()
    }

    @Synchronized
    override fun delete() {
        val s = store
        if (s.containsAlias(alias)) s.deleteEntry(alias)
    }

    private companion object {
        const val ANDROID_KEYSTORE = "AndroidKeyStore"
    }
}
