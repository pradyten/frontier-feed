package dev.frontierfeed.setup

import android.app.Activity
import android.view.WindowManager
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import dev.frontierfeed.core.sync.CheckStatus
import dev.frontierfeed.core.sync.SetupCheck
import dev.frontierfeed.core.sync.SetupReport
import dev.frontierfeed.ui.Palette

/** Test tags, used by the emulator test to find the paste field and buttons. */
object SetupTags {
    const val PASTE_FIELD = "setup-paste-field"
    const val DONE = "setup-done"
}

/**
 * The set-up screen: scan the QR code the owner's script shows (or paste the code), watch the four
 * checks run, then continue to the app. Nothing is saved until every check has passed.
 */
@Composable
fun SetupScreen(ui: SetupUi, vm: SetupViewModel, notice: String?, onFinished: () -> Unit) {
    val context = LocalContext.current
    SecureWindow()   // no screenshots or app-switcher thumbnail while a code may be on screen

    Column(
        Modifier.fillMaxSize().safeDrawingPadding().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text("Set up Frontier Feed", style = MaterialTheme.typography.headlineSmall)

        when (ui.step) {
            SetupUi.Step.ENTER -> {
                notice?.let { Problem(it) }
                Text(
                    "On your computer, run scripts/make_setup_qr.py. It checks your two storage tokens and shows a QR code. Scan it here.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                ui.message?.let { Problem(it) }
                Button(
                    onClick = {
                        CodeScanner.scan(context, onCode = vm::submit, onCancel = {}, onUnavailable = vm::scannerUnavailable)
                    },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) { Text("Scan set-up code") }
                if (ui.pasteOpen) PasteField(onSubmit = vm::submit)
                else OutlinedButton(onClick = vm::openPaste, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                    Text("Paste the code instead")
                }
            }

            SetupUi.Step.CHECKING -> {
                Text("Checking the tokens with storage…", color = MaterialTheme.colorScheme.onSurfaceVariant)
                LinearProgressIndicator(Modifier.fillMaxWidth())
                ui.report?.let { Checks(it) }
            }

            SetupUi.Step.FAILED -> {
                Problem(ui.message ?: "Some checks failed, so nothing was saved.")
                ui.report?.let { Checks(it) }
                Button(onClick = vm::startOver, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Try again") }
            }

            SetupUi.Step.DONE -> {
                Text(
                    "Set up. The tokens are stored encrypted on this phone.",
                    modifier = Modifier.testTag(SetupTags.DONE).semantics { liveRegion = LiveRegionMode.Polite },
                )
                ui.report?.let { Checks(it) }
                ui.renewal?.let {
                    Text(it.text, color = if (it.needsAction) SetupColors.Fail else MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Button(onClick = onFinished, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) { Text("Continue") }
            }
        }
    }
}

@Composable
private fun PasteField(onSubmit: (String) -> Unit) {
    // The code holds secrets: hidden as dots, and a password keyboard, which doesn't learn or
    // suggest what's typed. The text is dropped from this field once it's submitted.
    var text by remember { mutableStateOf("") }
    OutlinedTextField(
        value = text,
        onValueChange = { text = it },
        label = { Text("Set-up code") },
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
        singleLine = true,
        modifier = Modifier.fillMaxWidth().testTag(SetupTags.PASTE_FIELD),
    )
    Button(
        onClick = { val code = text; text = ""; onSubmit(code) },
        enabled = text.isNotBlank(),
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
    ) { Text("Check and save") }
}

@Composable
private fun Problem(message: String) {
    Text(message, color = SetupColors.Fail, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
}

@Composable
private fun Checks(report: SetupReport) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        HorizontalDivider(color = Palette.Rule)
        for (check in SetupCheck.entries) {
            val status = report.checks[check] ?: CheckStatus.Pending
            Row(Modifier.fillMaxWidth()) {
                Text(
                    SetupText.status(status),
                    fontWeight = FontWeight.SemiBold,
                    color = when (status) {
                        CheckStatus.Passed -> SetupColors.Pass
                        is CheckStatus.Failed -> SetupColors.Fail
                        else -> MaterialTheme.colorScheme.onSurfaceVariant
                    },
                    modifier = Modifier.width(72.dp),
                )
                Column(Modifier.weight(1f)) {
                    Text(SetupText.label(check))
                    if (status is CheckStatus.Failed) {
                        Text(SetupText.failure(status), color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
        HorizontalDivider(color = Palette.Rule)
    }
}

/** Sets FLAG_SECURE while this screen is shown, and clears it when the screen goes. */
@Composable
private fun SecureWindow() {
    val activity = LocalContext.current as? Activity ?: return
    DisposableEffect(activity) {
        activity.window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { activity.window.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }
    }
}
