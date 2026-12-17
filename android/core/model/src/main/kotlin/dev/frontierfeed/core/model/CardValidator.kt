package dev.frontierfeed.core.model

import java.time.LocalDate
import java.time.format.DateTimeParseException

/**
 * The card rules a typed decode can't enforce on its own (issue #58 plan, section 5).
 *
 * Full JSON Schema validation runs in the JVM tests, not on the phone (the validator would add
 * Jackson to the APK). Together, the typed decode (required keys, types, enum values) and these
 * checks cover what the phone relies on. A card that fails is skipped; the rest of its bundle is
 * kept. Problems are short codes, never card text, so they are safe to count or log.
 */
object CardValidator {
    private val ID = Regex("^c1-[0-9a-f]{16}$")
    private val CONCEPT_ID = Regex("^(wikipedia|slug):.+$")
    private val SLIDE_ORDER = listOf(HookSlide::class, IdeaSlide::class, HowSlide::class, ResultSlide::class, DoorsSlide::class)

    fun problems(card: Card): List<String> {
        val p = mutableListOf<String>()
        if (card.schemaVersion != SUPPORTED_SCHEMA_VERSION) p += "schema_version"
        if (!ID.matches(card.id)) p += "id"
        if (card.group.isEmpty()) p += "group"
        if (card.promptVersion.isEmpty()) p += "prompt_version"
        if (card.whyPicked.reason.isEmpty()) p += "why_picked.reason"

        val created = date(card.created)
        val expires = date(card.expires)
        if (created == null) p += "created"
        if (expires == null) p += "expires"
        if (created != null && expires != null && !expires.isAfter(created)) p += "expires<=created"

        with(card.paper) {
            if (title.isEmpty()) p += "paper.title"
            if (authors.size > 3) p += "paper.authors"
            if (!https(url)) p += "paper.url"
        }
        card.figure?.let { if (!https(it.url)) p += "figure.url" }

        if (card.slides.map { it::class } != SLIDE_ORDER) {
            p += "slides.order"
        } else {
            val hook = card.slides[0] as HookSlide
            sentences(hook.headline, "hook.headline", p)
            sentences(hook.line, "hook.line", p)
            for (s in card.slides.subList(1, 4)) sentences((s as BodySlide).sentences, "body", p)
            val doors = card.slides[4] as DoorsSlide
            if (!https(doors.source.url)) p += "doors.source.url"
            if (doors.source.expertCoverage.any { !https(it.url) || it.outlet.isEmpty() }) p += "doors.expert_coverage"
            if (doors.connects.any { it.isEmpty() } || doors.questions.any { it.isEmpty() }) p += "doors.empty"
        }
        if (card.concepts.any { !CONCEPT_ID.matches(it.id) || it.name.isEmpty() }) p += "concepts"
        with(card.checks) {
            if (listOf(spanSupported, spanPartial, uncitedAttached, uncitedDeleted, trimmedSlides).any { it < 0 }) p += "checks"
        }
        return p.distinct()
    }

    private fun sentences(list: List<Sentence>, where: String, p: MutableList<String>) {
        if (list.isEmpty()) p += "$where.empty"
        for (s in list) {
            if (s.text.isEmpty()) p += "$where.text"
            if (s.citations.isEmpty()) p += "$where.uncited"   // every shipped sentence is cited
            for (c in s.citations) {
                if (c.start < 0 || c.end < 1 || c.citedText.isEmpty()) p += "$where.citation"
                if (c.docUrl != null && !https(c.docUrl)) p += "$where.citation.url"
                // Background text is Wikipedia's: the source sheet must show title and link.
                if (c.docKind == DocKind.BACKGROUND && (c.docUrl == null || c.docTitle.isEmpty())) p += "$where.citation.attribution"
            }
        }
    }

    private fun https(url: String) = url.startsWith("https://")

    private fun date(s: String): LocalDate? = try {
        LocalDate.parse(s)
    } catch (_: DateTimeParseException) {
        null
    }
}

const val SUPPORTED_SCHEMA_VERSION = "1"
