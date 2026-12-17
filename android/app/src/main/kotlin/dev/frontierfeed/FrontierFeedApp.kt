package dev.frontierfeed

import android.app.Application
import androidx.work.Configuration
import androidx.work.WorkManager
import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.sync.SyncScheduler
import dev.frontierfeed.core.sync.SyncWorkerFactory

open class FrontierFeedApp : Application(), Configuration.Provider {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this, ::endpointFor)
        SyncScheduler.schedulePeriodic(WorkManager.getInstance(this))
    }

    /** R2's endpoint for a set-up code. Overridden only by the emulator test, to reach its fake server. */
    protected open fun endpointFor(payload: SetupPayload): String = payload.endpoint

    /** WorkManager builds its workers through this factory, so they get the sync engine. */
    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder().setWorkerFactory(SyncWorkerFactory { container.syncEngine() }).build()
}
