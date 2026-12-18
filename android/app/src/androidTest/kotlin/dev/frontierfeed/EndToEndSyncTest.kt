package dev.frontierfeed

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ActivityScenario
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.ListenableWorker
import androidx.work.testing.TestListenableWorkerBuilder
import dev.frontierfeed.core.data.CredentialStore
import dev.frontierfeed.core.sync.BundleSyncWorker
import dev.frontierfeed.core.sync.SyncWorkerFactory
import dev.frontierfeed.setup.SetupTags
import kotlinx.coroutines.runBlocking
import mockwebserver3.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.time.LocalDate

/**
 * End to end on an emulator, with no secrets (#58 check 2): paste a set-up code → the four checks
 * run against a local fake R2 → the code is saved encrypted → the sync worker downloads 7 test
 * bundles into Room, skipping the bad cards → the feed opens. All keys are fake and nothing leaves the emulator.
 */
@RunWith(AndroidJUnit4::class)
class EndToEndSyncTest {
    @get:Rule val compose = createEmptyComposeRule()

    private val server = MockWebServer()
    private val r2 = FakeR2()
    private val app get() = ApplicationProvider.getApplicationContext<FrontierFeedApp>()

    private val cardsKey = "0000000000000000000000000000c0de"
    private val syncKey = "00000000000000000000000000005c0d"
    private val today = LocalDate.now()

    /** 7 nights within the window, one with 2 bad cards, plus one too old to fetch. */
    private val nights = (6 downTo 0).map { today.minusDays(it.toLong()).toString() }
    private val good = nights.mapIndexed { i, d -> d to 2 + i % 2 }.toMap()
    private val badNight = nights[3]
    private val oldNight = today.minusDays(120).toString()

    @Before fun setUp() {
        server.dispatcher = r2
        server.start()
        FakeEndpoint.url = server.url("/").toString()
        r2.tokens[cardsKey] = FakeR2.Token(setOf("ff-cards-dev"), write = false)
        r2.tokens[syncKey] = FakeR2.Token(setOf("ff-sync-dev"), write = true)
        r2.objects["ff-cards-dev/index.json"] =
            TestBundles.index(listOf(oldNight to 2) + nights.map { it to good.getValue(it) }).toByteArray()
        r2.objects["ff-cards-dev/bundles/$oldNight.json"] = TestBundles.bundle(oldNight, 2).toByteArray()
        for (d in nights) {
            r2.objects["ff-cards-dev/bundles/$d.json"] =
                TestBundles.bundle(d, good.getValue(d), bad = if (d == badNight) 2 else 0).toByteArray()
        }
        // A clean phone: no saved code, no cards.
        app.container.credentials.clear()
        app.container.database.clearAllTables()
    }

    @After fun tearDown() {
        FakeEndpoint.url = "http://127.0.0.1:1/"
        server.close()
    }

    private fun setupCode() =
        """{"ff":1,"a":"0123456789abcdef0123456789abcdef",""" +
            """"c":["ff-cards-dev","$cardsKey","${"1".repeat(64)}"],""" +
            """"s":["ff-sync-dev","$syncKey","${"2".repeat(64)}"],"x":"${today.plusDays(365)}"}"""

    @Test fun pasteCheckSaveAndSync() {
        ActivityScenario.launch(MainActivity::class.java).use {
            // 1. Paste the code and run the checks.
            compose.onNodeWithText("Paste the code instead").performClick()
            compose.onNodeWithTag(SetupTags.PASTE_FIELD).performTextInput(setupCode())
            compose.onNodeWithText("Check and save").performClick()
            compose.waitUntil(timeoutMillis = 30_000) {
                compose.onAllNodesWithTag(SetupTags.DONE).fetchSemanticsNodes().isNotEmpty()
            }
            assertEquals(4, compose.onAllNodesWithText("Passed").fetchSemanticsNodes().size)

            // 2. The code was saved, encrypted, and the probes behaved like R2's scopes.
            val saved = app.container.credentials.load() as CredentialStore.State.Ready
            assertEquals("ff-cards-dev", saved.payload.cards.bucket)
            assertFalse(saved.rejected)
            assertTrue(r2.requests.toString(), r2.requests.any { it.startsWith("PUT /ff-cards-dev/setup-probe/") && it.endsWith("403") })
            assertTrue("the sync probe is deleted", r2.objects.keys.none { it.startsWith("ff-sync-dev/setup-probe/") })

            // 3. Run the sync worker, built the way WorkManager builds it in the app.
            val worker = TestListenableWorkerBuilder<BundleSyncWorker>(app)
                .setWorkerFactory(SyncWorkerFactory { app.container.syncEngine() })
                .build()
            assertEquals(ListenableWorker.Result.success(), runBlocking { worker.doWork() })

            // 4. Room holds the 7 nights' valid cards; bad cards and the old night are left out.
            val dao = app.container.database.feedDao()
            assertEquals(nights.toSet(), dao.bundleDates().toSet())
            assertEquals(good.values.sum(), dao.cardCount())
            assertEquals(2, dao.skippedCardCount())
            assertFalse(r2.requests.any { oldNight in it && "bundles/" in it })

            // 5. Continue: the phone now has cards, so the feed (#59) opens with one of them.
            compose.onNodeWithText("Continue").performClick()
            val aCard = SemanticsMatcher("a card's slides") {
                it.config.getOrNull(SemanticsProperties.TestTag)?.startsWith("slides-c1-") == true
            }
            compose.waitUntil(timeoutMillis = 15_000) { compose.onAllNodes(aCard).fetchSemanticsNodes().isNotEmpty() }
        }
    }
}
