package dev.frontierfeed.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import dev.frontierfeed.core.model.Citation
import dev.frontierfeed.core.model.DocKind
import dev.frontierfeed.core.model.LongPressChoice
import dev.frontierfeed.core.model.Support

internal fun docKindLabel(kind: DocKind) = when (kind) {
    DocKind.PAPER -> "Paper"
    DocKind.METADATA -> "Paper details"
    DocKind.COMMENTARY -> "Expert commentary"
    DocKind.BACKGROUND -> "Background"
}

internal fun isWikipedia(url: String?): Boolean =
    url != null && Regex("^https://[a-z-]+(\\.m)?\\.wikipedia\\.org/").containsMatchIn(url)

/**
 * The passage(s) a sentence rests on (#59 plan section 4). The one part of the app that scrolls,
 * because it isn't a slide. Passages come from the card JSON, so it works offline.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SourceSheet(
    request: SourceRequest,
    math: MathRenderer,
    onOpen: (Citation) -> Unit,
    onDismiss: () -> Unit,
) {
    val sentence = request.span.sentence
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Palette.Surface,
        modifier = Modifier.testTag("source-sheet"),
    ) {
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            val sentenceText = remember(sentence) { buildPassageText(sentence.text, math) }
            BasicText(
                sentenceText.text,
                style = TextStyle(fontFamily = Fonts.Body, fontSize = 17.sp, lineHeight = 1.45.em, color = Palette.Ink, fontWeight = FontWeight.Medium),
                inlineContent = sentenceText.inlineContent,
            )
            if (sentence.support == Support.PARTIAL) Note("This passage partly supports the sentence.")
            if (sentence.inherited == true) Note("This sentence rests on its slide's sources.")
            for (citation in sentence.citations) {
                HorizontalDivider(color = Palette.Rule)
                CitationBlock(citation, math, onOpen)
            }
        }
    }
}

@Composable
private fun CitationBlock(citation: Citation, math: MathRenderer, onOpen: (Citation) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(docKindLabel(citation.docKind).uppercase(), fontFamily = Fonts.Mono, fontSize = 11.sp, color = Palette.Muted)
        Text(citation.docTitle, fontFamily = Fonts.Body, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, color = Palette.Ink)
        val passage = remember(citation) { buildPassageText(citation.citedText, math) }
        BasicText(
            passage.text,
            style = TextStyle(fontFamily = Fonts.Body, fontSize = 15.sp, lineHeight = 1.5.em, color = Palette.Ink),
            inlineContent = passage.inlineContent,
        )
        if (citation.docKind == DocKind.BACKGROUND && isWikipedia(citation.docUrl)) {
            // The attribution CC BY-SA asks for (plan section 3).
            Text("From Wikipedia, CC BY-SA", fontFamily = Fonts.Body, fontSize = 13.sp, color = Palette.Muted)
        }
        if (citation.docUrl != null) LinkText("Open source") { onOpen(citation) }
    }
}

@Composable
private fun Note(text: String) {
    Text(text, fontFamily = Fonts.Body, fontSize = 13.sp, color = Palette.Muted)
}

/** design.md: Not interesting · Junk · Already know this · Explain this again · Cancel. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LongPressSheet(onChoice: (LongPressChoice) -> Unit, onDismiss: () -> Unit) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = Palette.Surface,
    ) {
        Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            for ((choice, label) in listOf(
                LongPressChoice.NOT_INTERESTING to "Not interesting",
                LongPressChoice.JUNK to "Junk",
                LongPressChoice.ALREADY_KNOW to "Already know this",
                LongPressChoice.EXPLAIN_AGAIN to "Explain this again",
            )) {
                SheetRow(label) { onChoice(choice) }
            }
            HorizontalDivider(color = Palette.Rule)
            SheetRow("Cancel", onDismiss)
        }
    }
}

@Composable
private fun SheetRow(label: String, onClick: () -> Unit) {
    TextButton(onClick = onClick, modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 8.dp)) {
        Text(label, Modifier.fillMaxWidth(), fontFamily = Fonts.Body, fontSize = 16.sp, color = Palette.Ink)
    }
}

/** A short text in a sheet (the card's note on its claims). */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InfoSheet(title: String, body: String, onDismiss: () -> Unit) {
    ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Palette.Surface) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp).padding(bottom = 24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, fontFamily = Fonts.Headline, fontWeight = FontWeight.SemiBold, fontSize = 20.sp, color = Palette.Ink)
            Text(body, fontFamily = Fonts.Body, fontSize = 15.sp, color = Palette.Ink)
        }
    }
}
