package dev.frontierfeed

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.work.WorkManager
import dev.frontierfeed.core.data.CredentialStore
import dev.frontierfeed.core.sync.SyncScheduler
import dev.frontierfeed.feed.FeedOrElse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * A placeholder screen for the first build: it shows whether the app is set up and how many
 * bundles and cards are stored, until the phone has cards; then the feed (#59). The set-up screen
 * (QR scan or paste, with the three token checks) comes in the next PR for #58.
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val container = (application as FrontierFeedApp).container
        val wm = WorkManager.getInstance(this)
        SyncScheduler.syncNow(wm)   // a sync whenever the app opens
        setContent {
            MaterialTheme {
                Surface(Modifier.fillMaxSize()) {
                    FeedOrElse(container) { StatusScreen(container) { SyncScheduler.syncNow(wm) } }
                }
            }
        }
    }
}

@Composable
private fun StatusScreen(container: AppContainer, onSync: () -> Unit) {
    var setUp by remember { mutableStateOf("…") }
    var bundles by remember { mutableIntStateOf(0) }
    var cards by remember { mutableIntStateOf(0) }
    var refresh by remember { mutableIntStateOf(0) }
    LaunchedEffect(refresh) {
        withContext(Dispatchers.IO) {
            setUp = when (val s = container.credentials.load()) {
                CredentialStore.State.None -> "Not set up yet"
                CredentialStore.State.Lost -> "Storage access was lost: set up again"
                CredentialStore.State.Unavailable -> "Storage access can't be read right now; it will retry"
                is CredentialStore.State.Ready ->
                    if (s.rejected) "Storage refused the token: set up again" else "Set up (renew by ${s.payload.expires})"
            }
            val dao = container.database.feedDao()
            bundles = dao.bundleCount()
            cards = dao.cardCount()
        }
    }
    Column(Modifier.padding(24.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Frontier Feed", style = MaterialTheme.typography.headlineSmall)
        Text(setUp)
        Text("$bundles bundles, $cards cards on this phone")
        Button(onClick = { onSync(); refresh++ }) { Text("Sync now") }
    }
}
