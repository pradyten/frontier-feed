package dev.frontierfeed.ui

import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import dev.frontierfeed.core.model.Sentence

/** A sentence's place in a slide's text: which part it came from, its index there, its characters. */
data class SentenceSpan(val part: Int, val index: Int, val range: IntRange, val sentence: Sentence)

/**
 * A slide body (or a passage): ONE text, so each sentence stays a single tap target. Maths parts
 * are [InlineTextContent] drawn by a [MathRenderer]; their characters in [text] are the original
 * LaTeX (with delimiters), which accessibility and copy use.
 */
class SlideText(
    val text: AnnotatedString,
    val spans: List<SentenceSpan>,
    val inlineContent: Map<String, InlineTextContent>,
) {
    /** The sentence holding character [offset], or null (a gap between sentences, or nothing). */
    fun sentenceAt(offset: Int): SentenceSpan? = spans.firstOrNull { offset in it.range }
}

/** A piece of sentence text: plain, or maths (the LaTeX inside the delimiters). */
sealed interface Segment {
    val source: String

    data class Plain(override val source: String) : Segment
    data class Math(val latex: String, override val source: String) : Segment
}

/**
 * Builds slide text. Sentences of one part flow as a paragraph (joined by a space); parts are
 * separated by a line break (the hook's headline, then its line). Each part can carry its own
 * style (sizes in em, so the slide's one-step auto-size scales them together).
 */
fun buildSlideText(parts: List<Pair<List<Sentence>, SpanStyle?>>, math: MathRenderer): SlideText {
    val spans = mutableListOf<SentenceSpan>()
    val inline = LinkedHashMap<String, InlineTextContent>()
    val text = buildAnnotatedString {
        parts.forEachIndexed { p, (sentences, style) ->
            if (p > 0) append("\n")
            val partStart = length
            sentences.forEachIndexed { i, s ->
                if (i > 0) append(" ")
                val start = length
                appendSegments(s.text, math, inline)
                spans += SentenceSpan(p, i, start until length, s)
            }
            if (style != null) addStyle(style, partStart, length)
        }
    }
    return SlideText(text, spans, inline)
}

/** A passage (the source sheet's cited text) with the same maths handling. */
fun buildPassageText(passage: String, math: MathRenderer): SlideText {
    val inline = LinkedHashMap<String, InlineTextContent>()
    val text = buildAnnotatedString { appendSegments(passage, math, inline) }
    return SlideText(text, emptyList(), inline)
}

private fun AnnotatedString.Builder.appendSegments(text: String, math: MathRenderer, inline: MutableMap<String, InlineTextContent>) {
    for (seg in segments(text)) {
        when (seg) {
            is Segment.Plain -> append(seg.source)
            is Segment.Math -> {
                val content = math.inline(seg.latex)
                if (content != null) {
                    val id = "math${inline.size}"
                    inline[id] = content
                    // The placeholder covers the original characters, so offsets stay sentence-true.
                    appendInlineContent(id, seg.source)
                } else {
                    withStyle(math.fallbackStyle) { append(seg.latex) }
                }
            }
        }
    }
}

/** Splits text into plain and maths segments ([mathRanges]). */
fun segments(text: String): List<Segment> {
    val out = mutableListOf<Segment>()
    var cursor = 0
    for (r in mathRanges(text)) {
        if (r.first > cursor) out += Segment.Plain(text.substring(cursor, r.first))
        val source = text.substring(r.first, r.last + 1)
        val latex = if (source.startsWith("$")) source.substring(1, source.length - 1) else source.substring(2, source.length - 2)
        out += Segment.Math(latex, source)
        cursor = r.last + 1
    }
    if (cursor < text.length) out += Segment.Plain(text.substring(cursor))
    return out
}

/**
 * Character ranges of inline maths, delimiters included: `$...$` and `\(...\)`.
 *
 * Only dollar pairs shaped like the ones the extractor writes (`extract.py` writes " $tex$ ",
 * with the LaTeX trimmed) count, so a price never opens a maths span:
 * - the opening `$` is at the start or after whitespace or an opening bracket, and the next
 *   character is not a space;
 * - the closing `$` follows a non-space character and is not followed by a digit;
 * - there is no `$` in between, and `\$` is a literal dollar sign.
 * "$5 and $10", "costs $5." and "$5-$10" therefore stay plain text.
 */
fun mathRanges(text: String): List<IntRange> {
    val out = mutableListOf<IntRange>()
    var i = 0
    while (i < text.length) {
        val c = text[i]
        when {
            c == '\\' && text.startsWith("\\(", i) -> {
                val end = text.indexOf("\\)", i + 2)
                if (end > i + 2) {
                    out += i..(end + 1)
                    i = end + 2
                    continue
                }
            }
            c == '\\' -> {
                i += 2   // an escaped character, e.g. \$
                continue
            }
            c == '$' && opens(text, i) -> {
                val end = nextDollar(text, i + 1)
                if (end > i + 1 && closes(text, end)) {
                    out += i..end
                    i = end + 1
                    continue
                }
            }
        }
        i++
    }
    return out
}

private fun opens(text: String, i: Int): Boolean {
    val before = if (i == 0) ' ' else text[i - 1]
    val after = text.getOrNull(i + 1) ?: return false
    return (before.isWhitespace() || before in "([{") && !after.isWhitespace() && after != '$'
}

private fun closes(text: String, j: Int): Boolean {
    val before = text[j - 1]
    val after = text.getOrNull(j + 1)
    return !before.isWhitespace() && (after == null || !after.isDigit())
}

private fun nextDollar(text: String, from: Int): Int {
    var j = from
    while (j < text.length) {
        if (text[j] == '\\') {
            j += 2
            continue
        }
        if (text[j] == '$') return j
        j++
    }
    return -1
}

/** WCAG 2 contrast ratio of two opaque ARGB colours. */
fun contrast(a: Long, b: Long): Double {
    fun lin(c: Long): Double {
        val v = c / 255.0
        return if (v <= 0.03928) v / 12.92 else Math.pow((v + 0.055) / 1.055, 2.4)
    }
    fun lum(x: Long) = 0.2126 * lin((x shr 16) and 0xFF) + 0.7152 * lin((x shr 8) and 0xFF) + 0.0722 * lin(x and 0xFF)
    val (hi, lo) = listOf(lum(a), lum(b)).sortedDescending()
    return (hi + 0.05) / (lo + 0.05)
}
