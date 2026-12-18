package dev.frontierfeed

import dev.frontierfeed.core.data.CredentialStore
import dev.frontierfeed.core.r2.R2Client
import dev.frontierfeed.core.sync.CredentialUnavailableException
import dev.frontierfeed.core.sync.GestureUploader
import dev.frontierfeed.core.sync.RoomGestureOutbox
import dev.frontierfeed.core.sync.RoomOpsMeter
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit

// No logging interceptor: requests carry signatures. One client for every upload.
private val uploadHttp: OkHttpClient by lazy { OkHttpClient.Builder().callTimeout(60, TimeUnit.SECONDS).build() }

/**
 * The gesture uploader (#59), built from the container's database, credential and device id.
 * Uses the set-up code's read-write token on the sync bucket; the cards token is never used here.
 */
fun AppContainer.gestureUploader() = GestureUploader(
    outbox = RoomGestureOutbox(database),
    credentials = {
        when (val state = credentials.load()) {
            is CredentialStore.State.Ready -> {
                if (state.rejected) {
                    null
                } else {
                    val s = state.payload.sync
                    R2Client(state.payload.endpoint, s.bucket, s.accessKeyId, s.secretAccessKey, uploadHttp, meter = RoomOpsMeter(database.feedDao()))
                }
            }
            CredentialStore.State.Unavailable -> throw CredentialUnavailableException()
            CredentialStore.State.None, CredentialStore.State.Lost -> null
        }
    },
    deviceId = { deviceId.get() },
)
