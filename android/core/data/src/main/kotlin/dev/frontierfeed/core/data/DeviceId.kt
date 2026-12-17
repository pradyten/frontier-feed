package dev.frontierfeed.core.data

import java.io.File
import java.util.UUID

/**
 * A random id for this install, made once (#58 plan, section 3). It names this phone's folders in
 * the sync bucket. Not a secret, so it is stored in plain text, apart from the credential, and a
 * re-scan keeps it.
 */
class DeviceId(private val file: File) {
    @Synchronized
    fun get(): String {
        if (file.exists()) {
            val v = file.readText().trim()
            if (UUID_RE.matches(v)) return v
        }
        val id = UUID.randomUUID().toString()
        file.writeText(id)
        return id
    }

    private companion object {
        val UUID_RE = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    }
}
