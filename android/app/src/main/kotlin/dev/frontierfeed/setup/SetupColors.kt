package dev.frontierfeed.setup

import androidx.compose.ui.graphics.Color

/**
 * Status colours for the set-up checks and the renewal reminder. Not in design.md yet; chosen
 * dark enough for at least 6:1 text contrast on the ground (#FAFAF7) and on white (measured:
 * pass 6.2:1, fail 6.9:1). Each status also has a word, so colour is never the only cue.
 */
object SetupColors {
    val Pass = Color(0xFF1E6B3A)
    val Fail = Color(0xFFA4262C)
}
