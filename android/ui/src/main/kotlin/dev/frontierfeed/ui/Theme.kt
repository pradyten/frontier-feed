package dev.frontierfeed.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.ExperimentalTextApi
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight

/** design.md "Visual direction": light, daylight reading. */
object Palette {
    val Ground = Color(0xFFFAFAF7)
    val Ink = Color(0xFF16181D)
    val Muted = Color(0xFF5A5F6A)
    val Rule = Color(0xFFE4E4DE)
    val Surface = Color(0xFFFFFFFF)
}

/**
 * A field's colour (design.md) and the darker shade used for coloured text. Every text shade
 * keeps at least 4.5:1 contrast on the ground and on white (FieldColorsTest).
 */
data class FieldColor(val base: Long, val text: Long) {
    val baseColor get() = Color(base)
    val textColor get() = Color(text)

    /** The light tint behind the hook figure: 12% of the field colour over the ground. */
    val tint: Color get() = Color(mix(base, 0xFFFAFAF7, 0.12))

    companion object {
        private fun mix(a: Long, b: Long, share: Double): Long {
            fun ch(c: Long, shift: Int) = (c shr shift) and 0xFF
            fun one(shift: Int) = Math.round(ch(a, shift) * share + ch(b, shift) * (1 - share))
            return 0xFF000000 or (one(16) shl 16) or (one(8) shl 8) or one(0)
        }
    }
}

/**
 * Field group (the card's `group`, as the job writes it) to colour. Text shades are the base
 * darkened until contrast is at least 5:1 (a margin over 4.5:1), computed once and fixed here.
 * "Space, astrophysics and cosmology" is the active space group's name in pipeline.yaml; it uses
 * design.md's "Space and aerospace" colour.
 */
object FieldColors {
    val Neutral = FieldColor(0xFF5A5F6A, 0xFF5A5F6A)

    val byGroup: Map<String, FieldColor> = mapOf(
        "AI and ML" to FieldColor(0xFF0C8DA0, 0xFF0A7686),
        "Robotics and self-driving" to FieldColor(0xFFF0601E, 0xFFB64917),
        // Decision 4 on #59: magenta.
        "AI in pharma and health" to FieldColor(0xFFB5179E, 0xFFB5179E),
        "Space, astrophysics and cosmology" to FieldColor(0xFF1A87D9, 0xFF1670B4),
        "Space and aerospace" to FieldColor(0xFF1A87D9, 0xFF1670B4),
        "Quantum" to FieldColor(0xFF6A4CFF, 0xFF694BFC),
        // Paused fields (DECISIONS 2026-12-06), ready for when they return.
        "Theory of computation" to FieldColor(0xFF4C5BD4, 0xFF4C5BD4),
        "Condensed matter" to FieldColor(0xFFC2367A, 0xFFBE3578),
        "Astrophysics" to FieldColor(0xFF2A3290, 0xFF2A3290),
        "High-energy physics" to FieldColor(0xFFE0482B, 0xFFC13E25),
        "Pure maths" to FieldColor(0xFF0F9B6E, 0xFF0C7A57),
        "Applied maths" to FieldColor(0xFF7A9A0F, 0xFF5D750B),
        "Chips" to FieldColor(0xFFD98E04, 0xFF946103),
        "Interfaces" to FieldColor(0xFFA35C3D, 0xFF9E593B),
    )

    /** A group with no colour gets the neutral grey, never a crash. */
    fun of(group: String): FieldColor = byGroup[group] ?: Neutral
}

/**
 * Bundled fonts (no downloadable fonts: the feed must work offline). All SIL OFL 1.1, copied
 * from github.com/google/fonts at commit ff5f6bc (2026-12-17); licence texts in
 * android/ui/fonts-licences/. Bricolage Grotesque and IBM Plex Sans are variable fonts; only
 * Plex Mono's regular and medium are bundled.
 */
@OptIn(ExperimentalTextApi::class)
object Fonts {
    private fun variable(res: Int, weight: Int) =
        Font(res, FontWeight(weight), variationSettings = FontVariation.Settings(FontVariation.weight(weight)))

    val Headline = FontFamily(
        variable(R.font.bricolage_grotesque, 600),
        variable(R.font.bricolage_grotesque, 700),
    )
    val Body = FontFamily(
        variable(R.font.ibm_plex_sans, 400),
        variable(R.font.ibm_plex_sans, 500),
        variable(R.font.ibm_plex_sans, 600),
    )
    val Mono = FontFamily(
        Font(R.font.ibm_plex_mono_regular, FontWeight.Normal),
        Font(R.font.ibm_plex_mono_medium, FontWeight.Medium),
    )
}

@Composable
fun FeedTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = lightColorScheme(
            primary = Palette.Ink,
            onPrimary = Palette.Surface,
            background = Palette.Ground,
            onBackground = Palette.Ink,
            surface = Palette.Surface,
            onSurface = Palette.Ink,
            onSurfaceVariant = Palette.Muted,
            outline = Palette.Rule,
            outlineVariant = Palette.Rule,
        ),
        content = content,
    )
}
