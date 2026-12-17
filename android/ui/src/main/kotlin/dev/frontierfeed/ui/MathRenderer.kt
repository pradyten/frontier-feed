package dev.frontierfeed.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.TextAutoSize
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp

/**
 * Draws a maths segment of a sentence. The slide and the source sheet only talk to this
 * interface, so a real TeX layout engine (RaTeX, spike S3 on #4) can replace the M1 version
 * without touching them.
 *
 * Faithfulness rule (S3): a formula is either typeset by a real layout engine or shown as its
 * raw LaTeX, never as a lossy linear form. A renderer that can't lay a formula out returns null
 * from [inline], and the raw LaTeX is shown in [fallbackStyle].
 */
interface MathRenderer {
    /** An inline item for [latex] (the text inside the delimiters), or null to use the fallback. */
    fun inline(latex: String): InlineTextContent?

    /** How raw LaTeX is set when [inline] returns null. */
    val fallbackStyle: SpanStyle
}

/**
 * M1: the raw LaTeX in IBM Plex Mono (architecture brief §11), as an inline item sized from the
 * number of characters (Plex Mono's advance is 600/1000 em). Long formulas, which an inline item
 * can't wrap, are set as a monospaced span that wraps like text.
 */
class MonospaceLatex(private val color: Color = Palette.Ink) : MathRenderer {
    override val fallbackStyle = SpanStyle(fontFamily = Fonts.Mono, color = color)

    override fun inline(latex: String): InlineTextContent? {
        if (latex.isBlank() || latex.length > MAX_INLINE_CHARS || '\n' in latex) return null
        val placeholder = Placeholder(
            width = (latex.length * ADVANCE_EM + PAD_EM).em,
            height = 1.3.em,
            placeholderVerticalAlign = PlaceholderVerticalAlign.TextCenter,
        )
        return InlineTextContent(placeholder) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                // Sized to the placeholder, which scales with the slide's text size (em).
                BasicText(
                    latex,
                    style = TextStyle(fontFamily = Fonts.Mono, color = color),
                    maxLines = 1,
                    softWrap = false,
                    autoSize = TextAutoSize.StepBased(minFontSize = 6.sp, maxFontSize = 40.sp, stepSize = 0.5.sp),
                )
            }
        }
    }

    companion object {
        const val ADVANCE_EM = 0.6
        const val PAD_EM = 0.2
        const val MAX_INLINE_CHARS = 24
    }
}
