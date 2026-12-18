package dev.frontierfeed

import android.app.Application
import androidx.work.Configuration
import androidx.work.WorkManager
import dev.frontierfeed.core.sync.SyncScheduler
import dev.frontierfeed.core.sync.SyncWorkerFactory

class FrontierFeedApp : Application(), Configuration.Provider {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        SyncScheduler.schedulePeriodic(WorkManager.getInstance(this))
    }

    /** WorkManager builds its workers through this factory, so they get the sync engine. */
    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder().setWorkerFactory(SyncWorkerFactory { container.syncEngine() }).build()
}
