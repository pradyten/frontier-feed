package dev.frontierfeed.setup

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

class RenewalTest {
    private val expires = LocalDate.of(2027, 12, 17)

    @Test fun farAwayIsAQuietRenewByLine() {
        val l = Renewal.line(expires, LocalDate.of(2027, 1, 1))
        assertEquals("Renew storage access by 17 Dec 2027.", l.text)
        assertFalse(l.needsAction)
    }

    @Test fun thirtyDaysBeforeBecomesAReminder() {
        assertFalse(Renewal.line(expires, expires.minusDays(31)).needsAction)
        val l = Renewal.line(expires, expires.minusDays(30))
        assertTrue(l.needsAction)
        assertTrue(l.text, "in 30 days" in l.text && "17 Dec 2027" in l.text)
    }

    @Test fun oneDayIsSingular() {
        assertTrue("in 1 day." in Renewal.line(expires, expires.minusDays(1)).text)
    }

    @Test fun dueTodayAndPast() {
        assertTrue("today" in Renewal.line(expires, expires).text)
        val past = Renewal.line(expires, expires.plusDays(3))
        assertTrue(past.needsAction)
        assertTrue("was due" in past.text)
    }

    @Test fun rejectedTokensAskForANewSetUpWhateverTheDate() {
        val l = Renewal.line(expires, LocalDate.of(2027, 1, 1), rejected = true)
        assertTrue(l.needsAction)
        assertTrue("refused" in l.text)
    }
}
