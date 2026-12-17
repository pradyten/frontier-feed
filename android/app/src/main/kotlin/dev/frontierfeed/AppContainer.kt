package dev.frontierfeed

import android.content.Context
import dev.frontierfeed.core.data.CredentialStore
import dev.frontierfeed.core.data.DeviceId
import dev.frontierfeed.core.data.FeedDatabase
import dev.frontierfeed.core.data.KeystoreKeyProvider
import dev.frontierfeed.core.model.AppConfig
import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.r2.R2Client
import dev.frontierfeed.core.sync.CredentialUnavailableException
import dev.frontierfeed.core.sync.RoomOpsMeter
import dev.frontierfeed.core.sync.RoomSyncStore
import dev.frontierfeed.core.sync.SetupVerifier
import dev.frontierfeed.core.sync.SyncCredentials
import dev.frontierfeed.core.sync.SyncEngine
import dev.frontierfeed.feed.FeedRepository
import okhttp3.OkHttpClient
import java.io.File
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * Manual dependency injection: the app's few long-lived objects, made once in [FrontierFeedApp].
 * (A DI framework like Hilt would add a plugin and code generation for about ten objects.)
 *
 * [endpointFor] is where R2 lives for a set-up code: always the code's own R2 endpoint in the
 * app. Only the emulator test's Application subclass points it at a local fake server.
 */
class AppContainer(context: Context, private val endpointFor: (SetupPayload) -> String = { it.endpoint }) {
    val database: FeedDatabase = FeedDatabase.open(context)
    val credentials = CredentialStore(File(context.filesDir, "credentials.bin"), KeystoreKeyProvider())
    val deviceId = DeviceId(File(context.filesDir, "device_id"))

    // No logging interceptor: requests carry signatures and responses carry card text.
    private val http = OkHttpClient.Builder().callTimeout(60, TimeUnit.SECONDS).build()

    private val syncCredentials = object : SyncCredentials {
        override fun cardsClient(): R2Client? {
            val s = when (val state = credentials.load()) {
                is CredentialStore.State.Ready -> state
                CredentialStore.State.Unavailable -> throw CredentialUnavailableException()
                CredentialStore.State.None, CredentialStore.State.Lost -> return null
            }
            if (s.rejected) return null
            val c = s.payload.cards
            return R2Client(endpointFor(s.payload), c.bucket, c.accessKeyId, c.secretAccessKey, http, meter = RoomOpsMeter(database.feedDao()))
        }

        override fun markRejected() = credentials.markRejected()
    }

    /** Built-in defaults until cards/app-config.json is read (a later #59 PR). */
    val appConfig: AppConfig = AppConfig.DEFAULT
    val feedRepository by lazy { FeedRepository(database.readingDao(), appConfig) }

    /** One background thread for reading-state writes, so gestures land in the order they happened. */
    val readingWrites: ExecutorService = Executors.newSingleThreadExecutor()

    fun syncEngine() = SyncEngine(RoomSyncStore(database.feedDao()), syncCredentials)

    /** The set-up checks; their R2 calls count towards the phone's operation meter too. */
    fun setupVerifier() = SetupVerifier(
        client = { endpoint, keys, bucket ->
            R2Client(endpoint, bucket, keys.accessKeyId, keys.secretAccessKey, http, meter = RoomOpsMeter(database.feedDao()))
        },
        endpointFor = endpointFor,
    )
}
