package dev.frontierfeed.ui

import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.unit.em
import dev.frontierfeed.core.model.IdeaSlide
import dev.frontierfeed.core.model.ResultSlide
import dev.frontierfeed.core.model.Sentence
import dev.frontierfeed.core.model.SentenceRole
import dev.frontierfeed.core.model.Support
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Maths splitting, sentence ranges and hit-testing by offset, field contrast. Pure logic; run on
 * Robolectric only so Compose's text classes never hit an unmocked Android stub.
 */
@RunWith(RobolectricTestRunner::class)
class SlideTextTest {
    /** Inline for short formulas, fallback for long ones, like the M1 renderer. */
    private class FakeMath : MathRenderer {
        val seen = mutableListOf<String>()
        override val fallbackStyle = SpanStyle()
        override fun inline(latex: String): InlineTextContent? {
            seen += latex
            if (latex.length > 10) return null
            return InlineTextContent(Placeholder(1.em, 1.em, PlaceholderVerticalAlign.TextCenter)) {}
        }
    }

    private fun s(text: String) = Sentence(text, emptyList(), Support.SUPPORTED)
    private fun ranges(text: String) = mathRanges(text).map { text.substring(it.first, it.last + 1) }

    @Test
    fun extractorDollarsAreMaths() {
        assertEquals(listOf("\$x^2\$"), ranges("We set \$x^2\$ to zero."))
        assertEquals(listOf("\$a\$", "\$b_i\$"), ranges("Both \$a\$ and \$b_i\$ grow."))
        assertEquals(listOf("\\(E=mc^2\\)"), ranges("So \\(E=mc^2\\) holds."))
        assertEquals(listOf("\$x\$"), ranges("(\$x\$)"))
    }

    @Test
    fun pricesNeverOpenAMathsSpan() {
        assertTrue(ranges("It costs \$5 and \$10 per run.").isEmpty())
        assertTrue(ranges("It costs \$5.").isEmpty())
        assertTrue(ranges("Between \$5-\$10 a month.").isEmpty())
        assertTrue(ranges("A \$5 fee, then \$ signs.").isEmpty())
        assertTrue(ranges("Escaped \\\$x\\\$ stays text.").isEmpty())
        // A price before real maths: only the maths pairs.
        assertEquals(listOf("\$x\$"), ranges("Pay \$5 for \$x\$ units."))
    }

    @Test
    fun unclosedDelimitersArePlainText() {
        assertTrue(ranges("Half \$x open").isEmpty())
        assertTrue(ranges("Half \\(x open").isEmpty())
        assertTrue(ranges("\$\$").isEmpty())
    }

    @Test
    fun segmentsKeepEveryCharacter() {
        val text = "Let \$x\$ and \\(y\\) be."
        val segs = segments(text)
        assertEquals(text, segs.joinToString("") { it.source })
        assertEquals(listOf("x", "y"), segs.filterIsInstance<Segment.Math>().map { it.latex })
    }

    @Test
    fun sentencesAreOneTextWithRangesThatSurviveMaths() {
        val math = FakeMath()
        val st = buildSlideText(
            listOf(
                listOf(s("Head \$x\$ line."), s("Second.")) to null,
                listOf(s("A long \$\\sum_{i=1}^{n} a_i\$ here.")) to SpanStyle(),
            ),
            math,
        )
        val text = st.text.text
        // The inline item keeps the original characters, so the text reads the same.
        assertEquals("Head \$x\$ line. Second.\nA long \\sum_{i=1}^{n} a_i here.", text)
        assertEquals(1, st.inlineContent.size)
        assertEquals(listOf("x", "\\sum_{i=1}^{n} a_i"), math.seen)

        assertEquals(0, st.sentenceAt(0)!!.index)
        assertEquals(0, st.sentenceAt(text.indexOf("\$x\$"))!!.index)
        assertNull(st.sentenceAt(text.indexOf(" Second")))   // the gap between sentences
        assertEquals(1, st.sentenceAt(text.indexOf("Second"))!!.index)
        val third = st.sentenceAt(text.indexOf("long"))!!
        assertEquals(1, third.part)
        assertEquals(0, third.index)
        assertNull(st.sentenceAt(text.length + 5))
    }

    @Test
    fun theResultSlideShowsItsLimitsBlockAsItsOwnTappableParagraph() {
        val limit = Sentence("Only one sample was tested.", emptyList(), Support.SUPPORTED, role = SentenceRole.LIMITATION)
        val parts = bodyParts(ResultSlide(listOf(s("It kept its heat.")), listOf(limit)))
        assertEquals(2, parts.size)
        assertEquals(LimitsStyle, parts[1].second)
        val st = buildSlideText(parts, FakeMath())
        assertEquals("It kept its heat.\nOnly one sample was tested.", st.text.text)
        val hit = st.sentenceAt(st.text.text.indexOf("Only"))!!
        assertEquals(1, hit.part)
        assertEquals(SentenceRole.LIMITATION, hit.sentence.role)
        // other slides, and a result slide without a block, show their sentences only
        assertEquals(1, bodyParts(ResultSlide(listOf(s("A.")))).size)
        assertEquals(1, bodyParts(IdeaSlide(listOf(s("A.")))).size)
    }

    @Test
    fun everyFieldTextShadeHasEnoughContrast() {
        for ((group, c) in FieldColors.byGroup + ("neutral" to FieldColors.Neutral)) {
            for (ground in listOf(0xFFFAFAF7, 0xFFFFFFFF)) {
                val ratio = contrast(c.text, ground)
                assertTrue("$group text on ${ground.toString(16)}: $ratio", ratio >= 4.5)
            }
        }
        assertTrue(contrast(0xFF16181D, 0xFFFAFAF7) >= 4.5)
        assertTrue(contrast(0xFF5A5F6A, 0xFFFAFAF7) >= 4.5)
    }

    @Test
    fun healthColourIsTheChosenMagenta() {
        assertEquals(0xFFB5179E, FieldColors.of("AI in pharma and health").base)
        assertEquals(FieldColors.Neutral, FieldColors.of("A group with no colour"))
    }
}
