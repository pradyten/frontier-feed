package dev.frontierfeed

import android.app.Application
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.work.Configuration
import androidx.work.DelegatingWorkerFactory
import androidx.work.WorkManager
import dev.frontierfeed.core.sync.GestureUploadScheduler
import dev.frontierfeed.core.sync.GestureUploadWorkerFactory
import dev.frontierfeed.core.sync.SyncScheduler
import dev.frontierfeed.core.sync.SyncWorkerFactory

class FrontierFeedApp : Application(), Configuration.Provider {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
        val wm = WorkManager.getInstance(this)
        SyncScheduler.schedulePeriodic(wm)
        GestureUploadScheduler.schedulePeriodic(wm)
        // The whole app (not one screen) went to the background: send the gestures just recorded.
        ProcessLifecycleOwner.get().lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStop(owner: LifecycleOwner) = GestureUploadScheduler.uploadNow(wm)
        })
    }

    /** WorkManager builds its workers through these factories, so they get their dependencies. */
    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder().setWorkerFactory(
            DelegatingWorkerFactory().apply {
                addFactory(SyncWorkerFactory { container.syncEngine() })
                addFactory(GestureUploadWorkerFactory { container.gestureUploader() })
            },
        ).build()
}
