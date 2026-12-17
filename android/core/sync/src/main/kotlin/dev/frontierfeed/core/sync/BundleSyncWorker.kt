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
import androidx.work.OutOfQuotaPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

/** Runs one [SyncEngine] pass in the background. Retries (with backoff) only on network/server errors. */
class BundleSyncWorker(
    context: Context,
    params: WorkerParameters,
    private val engine: SyncEngine,
) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        when (engine.run()) {
            is SyncOutcome.RetryLater -> Result.retry()
            else -> Result.success()
        }
    }
}

/** Builds workers with their dependencies (the app has no DI framework; see AppContainer). */
class SyncWorkerFactory(private val engine: () -> SyncEngine) : WorkerFactory() {
    override fun createWorker(appContext: Context, workerClassName: String, workerParameters: WorkerParameters): ListenableWorker? =
        if (workerClassName == BundleSyncWorker::class.java.name) BundleSyncWorker(appContext, workerParameters, engine()) else null
}

/** The two ways a sync starts: every few hours, and once when the app opens. */
object SyncScheduler {
    const val PERIODIC = "bundle-sync"
    const val NOW = "bundle-sync-now"

    /** A constant for now; moves to app-config.json in #59. */
    const val INTERVAL_HOURS = 6L

    private val network = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    fun schedulePeriodic(wm: WorkManager) {
        val req = PeriodicWorkRequestBuilder<BundleSyncWorker>(INTERVAL_HOURS, TimeUnit.HOURS)
            .setConstraints(network)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        wm.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, req)
    }

    /**
     * A one-time sync now. [replace]: cancel a pending or running one first. Set-up uses it, so a
     * sync that started before the code was saved (and found nothing to do) can't hold the slot.
     */
    fun syncNow(wm: WorkManager, replace: Boolean = false) {
        val req = OneTimeWorkRequestBuilder<BundleSyncWorker>()
            .setConstraints(network)
            .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        wm.enqueueUniqueWork(NOW, if (replace) ExistingWorkPolicy.REPLACE else ExistingWorkPolicy.KEEP, req)
    }
}
