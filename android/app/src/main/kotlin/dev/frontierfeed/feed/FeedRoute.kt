package dev.frontierfeed.feed

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import dev.frontierfeed.AppContainer
import dev.frontierfeed.core.model.GestureTracker
import dev.frontierfeed.ui.FeedScreen
import dev.frontierfeed.ui.FeedState
import dev.frontierfeed.ui.FeedTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * The feed when the phone has cards; [orElse] (the status screen, or #58's set-up) when it has
 * none yet. The feed is built once per app open, so cards never move while reading.
 */
@Composable
fun FeedOrElse(container: AppContainer, orElse: @Composable () -> Unit) {
    var feed by remember { mutableStateOf<FeedState?>(null) }
    var loaded by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        val repo = container.feedRepository
        val data = withContext(Dispatchers.IO) { repo.load() }
        if (data.items.isNotEmpty()) {
            val writes = container.readingWrites
            val fitted = HashSet<String>()
            feed = FeedState(
                items = data.items,
                firstUnseen = data.firstUnseen,
                tracker = GestureTracker(container.appConfig.quickSwipeMs),
                sink = { event -> writes.execute { repo.record(event, data) } },
                showTapHint = data.showTapHint,
                onTapHintShown = { writes.execute { repo.tapHintShown() } },
                // Once per card and slide per app open.
                onFit = { id, slide, fit -> if (fitted.add("$id/$slide")) writes.execute { repo.countFit(fit) } },
            )
        }
        loaded = true
    }
    val state = feed
    when {
        state != null -> FeedTheme { FeedScreen(state) }
        loaded -> orElse()
    }
}
