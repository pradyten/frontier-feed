package dev.frontierfeed.core.sync

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.ListenableWorker
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

/**
 * Runs one [GestureUploader] pass in the background. Retries (with backoff) only on network/server
 * errors, 408 and 429; a refused token or another 4xx ends the run (recorded for the status screen).
 */
class GestureUploadWorker(
    context: Context,
    params: WorkerParameters,
    private val uploader: GestureUploader,
) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        when (uploader.run()) {
            is UploadOutcome.RetryLater -> Result.retry()
            else -> Result.success()
        }
    }
}

/** Builds [GestureUploadWorker]s; returns null for other workers, so it sits in a DelegatingWorkerFactory. */
class GestureUploadWorkerFactory(private val uploader: () -> GestureUploader) : WorkerFactory() {
    override fun createWorker(appContext: Context, workerClassName: String, workerParameters: WorkerParameters): ListenableWorker? =
        if (workerClassName == GestureUploadWorker::class.java.name) GestureUploadWorker(appContext, workerParameters, uploader()) else null
}

/** Gestures upload every few hours, and once each time the app goes to the background. */
object GestureUploadScheduler {
    const val PERIODIC = "gesture-upload"
    const val NOW = "gesture-upload-now"
    const val INTERVAL_HOURS = 6L

    private val network = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    fun schedulePeriodic(wm: WorkManager) {
        val req = PeriodicWorkRequestBuilder<GestureUploadWorker>(INTERVAL_HOURS, TimeUnit.HOURS)
            .setConstraints(network)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        wm.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, req)
    }

    /**
     * KEEP: if an upload is already waiting (e.g. offline), another one adds nothing; the waiting
     * one drains the whole queue when it runs.
     */
    fun uploadNow(wm: WorkManager) {
        val req = OneTimeWorkRequestBuilder<GestureUploadWorker>()
            .setConstraints(network)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        wm.enqueueUniqueWork(NOW, ExistingWorkPolicy.KEEP, req)
    }
}
