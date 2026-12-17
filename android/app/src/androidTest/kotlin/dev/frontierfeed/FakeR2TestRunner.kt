package dev.frontierfeed

import android.app.Application
import android.content.Context
import androidx.test.runner.AndroidJUnitRunner
import dev.frontierfeed.core.model.SetupPayload

/** Starts the app under test with [FakeR2TestApp] instead of [FrontierFeedApp]. */
class FakeR2TestRunner : AndroidJUnitRunner() {
    override fun newApplication(cl: ClassLoader?, className: String?, context: Context?): Application =
        super.newApplication(cl, FakeR2TestApp::class.java.name, context)
}

/** Where the test's fake R2 listens. Until a test sets it, R2 calls go nowhere (port 1). */
object FakeEndpoint {
    @Volatile var url: String = "http://127.0.0.1:1/"
}

/** The app, with every R2 call pointed at the test's local fake server; never at the internet. */
class FakeR2TestApp : FrontierFeedApp() {
    override fun endpointFor(payload: SetupPayload): String = FakeEndpoint.url
}
