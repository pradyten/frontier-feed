package dev.frontierfeed.setup

import dev.frontierfeed.core.model.SetupPayload
import dev.frontierfeed.core.sync.SetupVerifier
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

/**
 * The parts of the set-up flow that run before any network call. The full flow (paste → checks →
 * save → sync) runs on the emulator (EndToEndSyncTest).
 */
class SetupViewModelTest {
    private val saved = mutableListOf<SetupPayload>()
    private val vm = SetupViewModel(
        verifier = SetupVerifier(client = { _, _, _ -> error("no network call expected") }),
        save = { saved += it },
        deviceId = { "device" },
        today = { LocalDate.of(2026, 12, 17) },
    )

    @Test fun notACodeShowsAPlainMessageAndSavesNothing() {
        vm.submit("hello")
        assertEquals(SetupUi.Step.ENTER, vm.ui.value.step)
        assertEquals(SetupText.problem(SetupPayload.Problem.NOT_A_SETUP_CODE), vm.ui.value.message)
        assertTrue(saved.isEmpty())
    }

    @Test fun expiredCodeIsRefusedBeforeAnyCheck() {
        val code = """{"ff":1,"a":"0123456789abcdef0123456789abcdef","c":["ff-cards-dev","00000000000000000000000000000aaa","${"1".repeat(64)}"],""" +
            """"s":["ff-sync-dev","00000000000000000000000000000bbb","${"2".repeat(64)}"],"x":"2026-12-16"}"""
        vm.submit(code)
        assertEquals(SetupText.problem(SetupPayload.Problem.EXPIRED), vm.ui.value.message)
        assertTrue(saved.isEmpty())
    }

    @Test fun scannerUnavailableOpensThePasteField() {
        vm.scannerUnavailable()
        assertTrue(vm.ui.value.pasteOpen)
        assertEquals(SetupText.SCANNER_UNAVAILABLE, vm.ui.value.message)
        vm.startOver()
        assertTrue("the paste field stays open", vm.ui.value.pasteOpen)
        assertEquals(null, vm.ui.value.message)
    }

    @Test fun everyProblemAndFailureHasAMessage() {
        for (p in SetupPayload.Problem.entries) assertTrue(p.name, SetupText.problem(p).isNotBlank())
        for (r in dev.frontierfeed.core.sync.FailReason.entries) {
            assertTrue(r.name, SetupText.failure(dev.frontierfeed.core.sync.CheckStatus.Failed(r, 500)).isNotBlank())
        }
    }
}
