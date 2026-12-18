package dev.frontierfeed.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.TextAutoSize
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import dev.frontierfeed.core.model.BodySlide
import dev.frontierfeed.core.model.Card
import dev.frontierfeed.core.model.CardType
import dev.frontierfeed.core.model.Criticism
import dev.frontierfeed.core.model.DoorsSlide
import dev.frontierfeed.core.model.EvidenceLevel
import dev.frontierfeed.core.model.HookSlide
import dev.frontierfeed.core.model.HowSlide
import dev.frontierfeed.core.model.IdeaSlide
import dev.frontierfeed.core.model.Lane
import dev.frontierfeed.core.model.ResultSlide
import dev.frontierfeed.core.model.Slide

/** A tapped sentence: which card, which slide (1-based) and where it sits on the slide. */
data class SourceRequest(val card: Card, val slide: Int, val span: SentenceSpan)

/** What a carousel asks the feed to do. */
class CardActions(
    val onSentence: (SourceRequest) -> Unit,
    val onLongPress: (Card) -> Unit,
    val onSave: (Card) -> Unit,
    val onDeepDive: (Card) -> Unit,
    val onOpenPaper: (Card) -> Unit,
    val onOpenLink: (Card, url: String, coverage: Boolean) -> Unit,
    val onInfo: (title: String, body: String) -> Unit,
)

private val BodySize = 18.sp
private val BodyMin = 16.sp
private val HookSize = 17.sp
private val HookMin = 15.sp

/** One feed item: the 5-segment progress bar over a carousel of the card's slides. */
@Composable
fun CardCarousel(card: Card, state: FeedState, math: MathRenderer, actions: CardActions, modifier: Modifier = Modifier) {
    val pager = rememberPagerState(initialPage = state.pageFor(card.id).coerceIn(0, (card.slides.size - 1).coerceAtLeast(0))) {
        card.slides.size
    }
    LaunchedEffect(pager, card.id) {
        snapshotFlow { pager.settledPage }.collect { state.onSlideSettled(card.id, it) }
    }
    Column(
        modifier
            .fillMaxSize()
            .background(Palette.Ground)
            .pointerInput(card.id) { detectTapGestures(onLongPress = { actions.onLongPress(card) }) },
    ) {
        ProgressBar(current = pager.currentPage, count = card.slides.size)
        HorizontalPager(
            state = pager,
            modifier = Modifier.weight(1f).fillMaxWidth().testTag("slides-${card.id}"),
        ) { page ->
            SlideView(card, card.slides[page], page + 1, state, math, actions)
        }
    }
}

@Composable
private fun ProgressBar(current: Int, count: Int) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 20.dp, vertical = 12.dp)
            .semantics { contentDescription = "Slide ${current + 1} of $count" },
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        repeat(count) { i ->
            Box(
                Modifier
                    .weight(1f)
                    .height(3.dp)
                    .background(if (i <= current) Palette.Ink else Palette.Rule, RoundedCornerShape(2.dp)),
            )
        }
    }
}

@Composable
private fun SlideView(card: Card, slide: Slide, number: Int, state: FeedState, math: MathRenderer, actions: CardActions) {
    Column(Modifier.fillMaxSize().padding(horizontal = 20.dp).padding(bottom = 16.dp)) {
        when (slide) {
            is HookSlide -> HookView(card, slide, number, state, math, actions)
            is BodySlide -> {
                SlideLabel(label(slide))
                Spacer(Modifier.height(12.dp))
                SlideBody(
                    card, number, state, math, actions,
                    parts = bodyParts(slide),
                    size = BodySize, min = BodyMin,
                    modifier = Modifier.weight(1f),
                )
            }
            is DoorsSlide -> DoorsView(card, slide, state, actions)
        }
    }
}

/**
 * A body slide's text parts: its sentences, then (result slide only) the limits block from the
 * claims check (#38) as its own paragraph in the muted colour. The block's sentences carry their
 * own citations, so a tap opens their source like any other sentence.
 */
internal fun bodyParts(slide: BodySlide): List<Pair<List<dev.frontierfeed.core.model.Sentence>, SpanStyle?>> = buildList {
    add(slide.sentences to null)
    if (slide is ResultSlide && slide.limits.isNotEmpty()) add(slide.limits to LimitsStyle)
}

internal val LimitsStyle = SpanStyle(color = Palette.Muted)

private fun label(slide: BodySlide) = when (slide) {
    is IdeaSlide -> "THE IDEA"
    is HowSlide -> "HOW IT WORKS"
    is ResultSlide -> "WHAT IT SHOWS, AND ITS LIMITS"
}

@Composable
private fun SlideLabel(text: String, color: androidx.compose.ui.graphics.Color = Palette.Muted) {
    Text(text, fontFamily = Fonts.Mono, fontSize = 12.sp, color = color, letterSpacing = 0.06.em)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun androidx.compose.foundation.layout.ColumnScope.HookView(
    card: Card, slide: HookSlide, number: Int, state: FeedState, math: MathRenderer, actions: CardActions,
) {
    val field = FieldColors.of(card.group)
    // The figure area: the key statement (plain LaTeX in M1), else the field's tint and name.
    // Figures arrive with the figure download in a later #59 PR.
    Box(
        Modifier
            .fillMaxWidth()
            .weight(0.30f)
            .background(field.tint, RoundedCornerShape(12.dp))
            .padding(16.dp),
        contentAlignment = Alignment.Center,
    ) {
        val statement = card.keyStatement
        if (statement != null) {
            BasicText(
                statement,
                style = TextStyle(fontFamily = Fonts.Mono, color = Palette.Ink),
                autoSize = TextAutoSize.StepBased(minFontSize = 11.sp, maxFontSize = 20.sp, stepSize = 1.sp),
            )
        } else {
            Text(card.group, fontFamily = Fonts.Headline, fontWeight = FontWeight.SemiBold, fontSize = 22.sp, color = field.textColor)
        }
    }
    Spacer(Modifier.height(12.dp))
    SlideLabel(card.group.uppercase(), field.textColor)
    Spacer(Modifier.height(4.dp))
    Text(
        metadataLine(card),
        fontFamily = Fonts.Mono, fontSize = 12.sp, color = Palette.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis,
    )
    Spacer(Modifier.height(8.dp))
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        for (tag in tags(card)) Tag(tag)
        card.claimsNote?.let { note -> Tag("Note on claims", onClick = { actions.onInfo("Note on claims", note) }) }
    }
    if (state.hintCardId == card.id) {
        Spacer(Modifier.height(8.dp))
        Text("Tap any sentence to see its source", fontSize = 13.sp, color = Palette.Muted, fontFamily = Fonts.Body)
    }
    Spacer(Modifier.height(10.dp))
    SlideBody(
        card, number, state, math, actions,
        parts = listOf(
            slide.headline to SpanStyle(fontFamily = Fonts.Headline, fontWeight = FontWeight.Bold, fontSize = 1.55.em),
            slide.line to SpanStyle(color = Palette.Muted),
        ),
        size = HookSize, min = HookMin,
        modifier = Modifier.weight(0.70f),
    )
    ActionRow(card, state, actions)
}

private fun metadataLine(card: Card): String {
    val source = card.slides.filterIsInstance<DoorsSlide>().firstOrNull()?.source?.expertCoverage?.firstOrNull()?.outlet
    return listOfNotNull(card.paper.venue, card.paper.year?.toString(), source).joinToString(" · ")
}

private fun tags(card: Card): List<String> = buildList {
    add(
        when (card.evidence.level) {
            EvidenceLevel.PREPRINT -> "Preprint"
            EvidenceLevel.PEER_REVIEWED -> "Peer-reviewed"
        },
    )
    when (card.evidence.criticism) {
        Criticism.CAVEAT -> add("Caveat")
        Criticism.CONTESTED -> add("Contested")
        Criticism.DISPUTED -> add("Disputed")
        null -> Unit
    }
    when (card.type) {
        CardType.PAPER -> Unit
        CardType.REVIEW -> add("Review")
        CardType.CLASSIC -> add("Classic")
    }
    val lane = if (card.lane == Lane.FRESH) "Fresh" else "Proven"
    add("$lane · ${card.whyPicked.reason}")
    if (card.abstractOnly) add("Abstract only")
}

@Composable
private fun Tag(text: String, onClick: (() -> Unit)? = null) {
    val m = Modifier
        .border(1.dp, Palette.Rule, RoundedCornerShape(6.dp))
        .let { if (onClick != null) it.pointerInput(text) { detectTapGestures(onTap = { onClick() }) } else it }
        .padding(horizontal = 8.dp, vertical = 3.dp)
    Text(text, m, fontFamily = Fonts.Mono, fontSize = 11.sp, color = Palette.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
}

/**
 * The sentences of a slide as ONE text that never scrolls: it has two sizes, [size] and one
 * step down to [min], and reports which one it used (or that it still overflowed).
 * Tapping a sentence opens its source at once (no double-tap, decision 1 on #59).
 */
@Composable
private fun SlideBody(
    card: Card,
    slide: Int,
    state: FeedState,
    math: MathRenderer,
    actions: CardActions,
    parts: List<Pair<List<dev.frontierfeed.core.model.Sentence>, SpanStyle?>>,
    size: TextUnit,
    min: TextUnit,
    modifier: Modifier = Modifier,
) {
    val slideText = remember(card.id, slide) { buildSlideText(parts, math) }
    var layout by remember { mutableStateOf<TextLayoutResult?>(null) }
    var reported by remember { mutableStateOf<Fit?>(null) }
    BasicText(
        text = slideText.text,
        modifier = modifier
            .fillMaxWidth()
            .testTag("text-${card.id}-$slide")
            .semantics {
                customActions = slideText.spans.map { span ->
                    CustomAccessibilityAction("Show source: ${span.sentence.text.take(40)}") {
                        actions.onSentence(SourceRequest(card, slide, span))
                        true
                    }
                }
            }
            .pointerInput(card.id, slide) {
                detectTapGestures(
                    onTap = { pos -> hitSentence(layout, slideText, pos)?.let { actions.onSentence(SourceRequest(card, slide, it)) } },
                    onLongPress = { actions.onLongPress(card) },
                )
            },
        style = TextStyle(fontFamily = Fonts.Body, color = Palette.Ink, fontSize = size, lineHeight = 1.45.em),
        inlineContent = slideText.inlineContent,
        autoSize = TextAutoSize.StepBased(minFontSize = min, maxFontSize = size, stepSize = (size.value - min.value).sp),
        onTextLayout = { result ->
            layout = result
            val fit = when {
                result.hasVisualOverflow -> Fit.OVERFLOW
                result.layoutInput.style.fontSize.value < size.value -> Fit.STEPPED_DOWN
                else -> Fit.FULL
            }
            if (fit != reported) {
                reported = fit
                state.reportFit(card.id, slide, fit)
            }
        },
    )
}

/** The sentence under [pos], only when the touch is on a line's text (not the blank below). */
internal fun hitSentence(layout: TextLayoutResult?, text: SlideText, pos: Offset): SentenceSpan? {
    layout ?: return null
    if (pos.y < 0 || pos.y > layout.getLineBottom(layout.lineCount - 1)) return null
    val line = layout.getLineForVerticalPosition(pos.y)
    if (pos.x < layout.getLineLeft(line) || pos.x > layout.getLineRight(line)) return null
    return text.sentenceAt(layout.getOffsetForPosition(pos))
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun androidx.compose.foundation.layout.ColumnScope.DoorsView(card: Card, slide: DoorsSlide, state: FeedState, actions: CardActions) {
    SlideLabel("WHERE IT LEADS")
    Spacer(Modifier.height(14.dp))
    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(14.dp)) {
        if (slide.connects.isNotEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                SlideLabel("CONNECTS TO")
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (c in slide.connects) Tag(c)
                }
            }
        }
        if (slide.questions.isNotEmpty()) {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                SlideLabel("OPEN QUESTIONS")
                for (q in slide.questions) Text("· $q", fontFamily = Fonts.Body, fontSize = 16.sp, color = Palette.Ink, lineHeight = 1.4.em)
            }
        }
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            SlideLabel("SOURCE")
            LinkText(slide.source.text) { actions.onOpenLink(card, slide.source.url, false) }
            for (c in slide.source.expertCoverage) {
                LinkText("Expert coverage: ${c.outlet}") { actions.onOpenLink(card, c.url, true) }
            }
        }
    }
    ActionRow(card, state, actions)
}

@Composable
internal fun LinkText(text: String, onClick: () -> Unit) {
    Text(
        text,
        Modifier
            .heightIn(min = 44.dp)
            .pointerInput(text) { detectTapGestures(onTap = { onClick() }) }
            .padding(vertical = 10.dp),
        fontFamily = Fonts.Body, fontSize = 15.sp, color = Palette.Ink,
        textDecoration = androidx.compose.ui.text.style.TextDecoration.Underline,
    )
}

/** Save · Deep dive in Claude (ink-filled, the primary action) · Paper. */
@Composable
private fun ActionRow(card: Card, state: FeedState, actions: CardActions) {
    val saved = state.isSaved(card.id)
    Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton(onClick = { actions.onSave(card) }, contentPadding = ButtonDefaults.TextButtonContentPadding) {
            Text(if (saved) "Saved" else "Save", fontSize = 13.sp, fontFamily = Fonts.Body)
        }
        Button(
            onClick = { actions.onDeepDive(card) },
            modifier = Modifier.weight(1f),
            colors = ButtonDefaults.buttonColors(containerColor = Palette.Ink, contentColor = Palette.Surface),
        ) {
            Text("Deep dive in Claude", fontSize = 13.sp, fontFamily = Fonts.Body, maxLines = 1)
        }
        OutlinedButton(onClick = { actions.onOpenPaper(card) }, contentPadding = ButtonDefaults.TextButtonContentPadding) {
            Text("Paper", fontSize = 13.sp, fontFamily = Fonts.Body)
        }
    }
}
