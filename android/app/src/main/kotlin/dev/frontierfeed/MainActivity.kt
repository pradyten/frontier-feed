package dev.frontierfeed

import android.graphics.Color
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.work.WorkManager
import dev.frontierfeed.core.data.CredentialStore
import dev.frontierfeed.core.sync.SyncScheduler
import dev.frontierfeed.feed.FeedOrElse
import dev.frontierfeed.setup.Renewal
import dev.frontierfeed.setup.SetupColors
import dev.frontierfeed.setup.SetupScreen
import dev.frontierfeed.setup.SetupViewModel
import dev.frontierfeed.ui.FeedTheme
import dev.frontierfeed.ui.Palette
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.LocalDate

/**
 * The app's one activity:
 * - no usable set-up code saved → the set-up screen (#58);
 * - set up → the feed when the phone has cards (#59), else a plain status screen (renewal line,
 *   what's stored, "Sync now"). When renewal is due, or R2 refused the tokens, a quiet reminder
 *   line sits under the feed too (no notifications, DECISIONS 2026-11-30).
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        // Dark system-bar icons on the light ground, whatever the phone's dark-mode setting.
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.light(Color.TRANSPARENT, Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.light(Color.TRANSPARENT, Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        val container = (application as FrontierFeedApp).container
        val wm = WorkManager.getInstance(this)
        SyncScheduler.syncNow(wm)   // a sync whenever the app opens
        setContent {
            FeedTheme {
                Surface(Modifier.fillMaxSize(), color = Palette.Ground) { App(container, wm) }
            }
        }
    }
}

/** Which screen to show, from the stored credential. */
private sealed interface Screen {
    data object Loading : Screen
    /** [canGoBack]: a usable code is already saved (the reader chose "Set up again"). */
    data class Setup(val notice: String?, val canGoBack: Boolean = false) : Screen
    data class Ready(val state: CredentialStore.State) : Screen
}

@Composable
private fun App(container: AppContainer, wm: WorkManager) {
    var screen by remember { mutableStateOf<Screen>(Screen.Loading) }
    var reload by remember { mutableIntStateOf(0) }
    LaunchedEffect(reload) {
        val state = withContext(Dispatchers.IO) { container.credentials.load() }
        screen = when (state) {
            CredentialStore.State.None -> Screen.Setup(null)
            CredentialStore.State.Lost ->
                Screen.Setup("The saved storage access can no longer be read on this phone. Scan the code again; your cards stay.")
            else -> Screen.Ready(state)
        }
    }
    when (val s = screen) {
        Screen.Loading -> Unit
        is Screen.Setup -> {
            val vm = viewModel {
                SetupViewModel(
                    verifier = container.setupVerifier(),
                    save = container.credentials::save,
                    deviceId = container.deviceId::get,
                    afterSave = { SyncScheduler.syncNow(wm, replace = true) },
                )
            }
            val ui by vm.ui.collectAsState()
            BackHandler(enabled = s.canGoBack) { vm.startOver(); reload++ }
            SetupScreen(ui, vm, s.notice, onFinished = { vm.startOver(); reload++ })
        }
        is Screen.Ready -> {
            val line = when (val st = s.state) {
                is CredentialStore.State.Ready -> Renewal.line(st.payload.expires, LocalDate.now(), st.rejected)
                else -> Renewal.Line("Storage access can't be read right now. The app will try again.", false)
            }
            val setUpAgain = { screen = Screen.Setup(null, canGoBack = true) }
            Column(Modifier.fillMaxSize()) {
                // The feed is built once per app open; after set-up it is rebuilt (reload).
                Box(Modifier.weight(1f).then(if (line.needsAction) Modifier.consumeWindowInsets(WindowInsets.navigationBars) else Modifier)) {
                    key(reload) {
                        FeedOrElse(container) {
                            StatusScreen(container, line, onSync = { SyncScheduler.syncNow(wm) }, onSetUpAgain = setUpAgain)
                        }
                    }
                }
                if (line.needsAction) ReminderBar(line.text, setUpAgain)
            }
        }
    }
}

/** The renewal reminder under the feed: one quiet line and a way to set up again. */
@Composable
private fun ReminderBar(text: String, onSetUpAgain: () -> Unit) {
    Column(Modifier.fillMaxWidth().background(Palette.Surface).navigationBarsPadding()) {
        HorizontalDivider(color = Palette.Rule)
        Text(text, color = SetupColors.Fail, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp))
        TextButton(onClick = onSetUpAgain, modifier = Modifier.padding(horizontal = 8.dp).heightIn(min = 48.dp)) { Text("Set up again") }
    }
}

@Composable
private fun StatusScreen(container: AppContainer, line: Renewal.Line, onSync: () -> Unit, onSetUpAgain: () -> Unit) {
    var bundles by remember { mutableIntStateOf(0) }
    var cards by remember { mutableIntStateOf(0) }
    var refresh by remember { mutableIntStateOf(0) }
    LaunchedEffect(refresh) {
        withContext(Dispatchers.IO) {
            val dao = container.database.feedDao()
            bundles = dao.bundleCount()
            cards = dao.cardCount()
        }
    }
    Column(
        Modifier.fillMaxSize().safeDrawingPadding().padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text("Frontier Feed", style = MaterialTheme.typography.headlineSmall)
        if (!line.needsAction) Text(line.text, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text("$bundles bundles, $cards cards on this phone. New cards show here after the next sync.")
        Button(onClick = { onSync(); refresh++ }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Sync now") }
        OutlinedButton(onClick = onSetUpAgain, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Set up again") }
    }
}
