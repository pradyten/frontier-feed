package dev.frontierfeed.ui

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.pager.VerticalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import dev.frontierfeed.core.model.Card
import dev.frontierfeed.core.model.GestureKind

/** The end-of-feed line (design.md): no spinner, no prompt to come back. */
const val END_LINE = "That's everything for today"

/**
 * The feed: a vertical pager of items, one per fling, each a carousel of the card's slides, and
 * the quiet end line after the last one. Cards seen earlier today sit before the opening page.
 */
@Composable
fun FeedScreen(
    state: FeedState,
    modifier: Modifier = Modifier,
    math: MathRenderer = remember { MonospaceLatex() },
    handoff: Handoff = rememberHandoff(),
) {
    val pager = rememberPagerState(initialPage = state.firstUnseen.coerceIn(0, state.items.size)) { state.items.size + 1 }
    // Page settles and content changes under the same page (a dismissed card) both start a visit.
    LaunchedEffect(pager, state) {
        snapshotFlow { pager.settledPage to state.items.getOrNull(pager.settledPage)?.card?.id }
            .collect { (page, _) -> state.onPageSettled(page) }
    }
    LifecycleEventEffect(Lifecycle.Event.ON_STOP) { state.onBackground() }
    LifecycleEventEffect(Lifecycle.Event.ON_START) { state.onForeground() }

    var source by remember { mutableStateOf<SourceRequest?>(null) }
    var longPress by remember { mutableStateOf<Card?>(null) }
    var info by remember { mutableStateOf<Pair<String, String>?>(null) }

    val actions = remember(state, handoff) {
        CardActions(
            onSentence = { req ->
                val kinds = req.span.sentence.citations.map { it.docKind.name.lowercase() }.distinct()
                state.record(req.card, GestureKind.SOURCE_OPENED, detail = kinds.singleOrNull(), sentence = req.span.index)
                source = req
            },
            onLongPress = { longPress = it },
            onSave = { state.toggleSave(it) },
            onDeepDive = { card ->
                state.record(card, GestureKind.DEEP_DIVE)
                handoff.deepDive(card.paper.title, card.paper.url)
            },
            onOpenPaper = { card ->
                state.record(card, GestureKind.OPEN_PAPER)
                handoff.open(card.paper.url)
            },
            onOpenLink = { card, url, coverage ->
                state.record(card, if (coverage) GestureKind.COVERAGE_OPENED else GestureKind.OPEN_PAPER)
                handoff.open(url)
            },
            onInfo = { title, body -> info = title to body },
        )
    }

    VerticalPager(
        state = pager,
        modifier = modifier.fillMaxSize().background(Palette.Ground).testTag("feed"),
        beyondViewportPageCount = 1,
        key = { page -> state.items.getOrNull(page)?.card?.id ?: "end" },
    ) { page ->
        val item = state.items.getOrNull(page)
        if (item == null) EndLine(state.seenCount > 0) else CardCarousel(item.card, state, math, actions)
    }

    source?.let { req ->
        SourceSheet(
            req, math,
            onOpen = { c -> c.docUrl?.let(handoff::open) },
            onDismiss = { source = null },
        )
    }
    longPress?.let { card ->
        LongPressSheet(
            onChoice = { choice ->
                longPress = null
                state.choose(card, choice)
            },
            onDismiss = { longPress = null },
        )
    }
    info?.let { (title, body) -> InfoSheet(title, body) { info = null } }
}

@Composable
private fun EndLine(hasSeen: Boolean) {
    Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(END_LINE, fontFamily = Fonts.Body, fontSize = 17.sp, color = Palette.Muted, textAlign = TextAlign.Center)
            if (hasSeen) {
                Text(
                    "Today's cards you've seen are above.",
                    fontFamily = Fonts.Body, fontSize = 14.sp, color = Palette.Muted, textAlign = TextAlign.Center,
                )
            }
        }
    }
}

/** Leaving the app: a link in the browser, or the deep-dive share to Claude. */
interface Handoff {
    fun open(url: String)

    /** Shares the paper's title and link only (decision 2 on #59). */
    fun deepDive(title: String, url: String)
}

/** The Claude app's package (its Play Store listing, checked 2026-12-17). */
const val CLAUDE_PACKAGE = "com.anthropic.claude"

@Composable
fun rememberHandoff(): Handoff {
    val context = LocalContext.current
    return remember(context) { IntentHandoff(context) }
}

/**
 * There is no documented link that opens a prefilled Claude chat, so the deep dive is a standard
 * Android text share aimed at the Claude app when it is installed, else the system share sheet.
 * The reader taps send in Claude. Failures never crash the feed.
 */
class IntentHandoff(private val context: Context) : Handoff {
    override fun open(url: String) {
        start(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    }

    override fun deepDive(title: String, url: String) {
        val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, "$title\n$url")
        val claude = Intent(send).setPackage(CLAUDE_PACKAGE)
        start(if (claude.resolveActivity(context.packageManager) != null) claude else Intent.createChooser(send, null))
    }

    private fun start(intent: Intent) {
        if (context !is Activity) intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            context.startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            // Nothing on the phone can open it; the gesture is still recorded.
        } catch (_: SecurityException) {
        }
    }
}
