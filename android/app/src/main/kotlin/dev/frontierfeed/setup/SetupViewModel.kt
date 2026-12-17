package dev.frontierfeed.setup

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.sync.SetupReport
import dev.frontierfeed.core.sync.SetupVerifier
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.time.LocalDate

/** What the set-up screen shows. Holds no secret: the code itself is never kept in this state. */
data class SetupUi(
    val step: Step = Step.ENTER,
    /** The paste field is open (the fallback when scanning isn't possible). */
    val pasteOpen: Boolean = false,
    /** A problem with the code, the scanner or saving, in plain words. */
    val message: String? = null,
    val report: SetupReport? = null,
    val renewal: Renewal.Line? = null,
) {
    enum class Step { ENTER, CHECKING, FAILED, DONE }
}

/**
 * The set-up flow: read a code (scanned or pasted) → parse it → run the four checks against R2 →
 * save it encrypted only if every check passed. A ViewModel survives screen rotation, so a check
 * in progress isn't started twice.
 */
class SetupViewModel(
    private val verifier: SetupVerifier,
    private val save: (SetupPayload) -> Unit,
    private val deviceId: () -> String,
    private val afterSave: () -> Unit = {},
    private val today: () -> LocalDate = LocalDate::now,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) : ViewModel() {
    private val state = MutableStateFlow(SetupUi())
    val ui: StateFlow<SetupUi> = state.asStateFlow()

    fun openPaste() = state.update { it.copy(pasteOpen = true) }

    fun scannerUnavailable() = state.update { it.copy(pasteOpen = true, message = SetupText.SCANNER_UNAVAILABLE) }

    fun startOver() = state.update { SetupUi(pasteOpen = it.pasteOpen) }

    /** A code from the scanner or the paste field. */
    fun submit(code: String) {
        if (state.value.step == SetupUi.Step.CHECKING) return
        val payload = when (val r = SetupPayload.parse(code, today())) {
            is SetupPayload.ParseResult.Invalid -> {
                state.update { it.copy(step = SetupUi.Step.ENTER, message = SetupText.problem(r.problem), report = null) }
                return
            }
            is SetupPayload.ParseResult.Valid -> r.payload
        }
        state.update { it.copy(step = SetupUi.Step.CHECKING, message = null, report = SetupReport.pending()) }
        viewModelScope.launch(io) {
            val report = verifier.verify(payload, deviceId()) { progress -> state.update { it.copy(report = progress) } }
            if (!report.allPassed) {
                state.update { it.copy(step = SetupUi.Step.FAILED, report = report) }
                return@launch
            }
            val saved = try {
                save(payload)
                true
            } catch (_: Exception) {   // Keystore or storage error; never shown in detail (no secrets)
                false
            }
            state.update {
                if (saved) it.copy(step = SetupUi.Step.DONE, report = report, renewal = Renewal.line(payload.expires, today()))
                else it.copy(step = SetupUi.Step.FAILED, report = report, message = SetupText.SAVE_FAILED)
            }
            if (saved) afterSave()
        }
    }
}
