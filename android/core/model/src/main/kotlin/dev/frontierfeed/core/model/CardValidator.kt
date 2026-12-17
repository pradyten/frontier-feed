package dev.frontierfeed.core.model

import java.time.LocalDate

/**
 * The card rules a typed decode can't enforce on its own (issue #58 plan, section 5).
 *
 * Full JSON Schema validation runs in the JVM tests, not on the phone (the validator would add
 * Jackson to the APK). Together, the typed decode (required keys, types, enum values) and these
 * checks cover what the phone relies on. A card that fails is skipped; the rest of its bundle is
 * kept. Problems are short codes, never card text, so they are safe to count or log.
 */
object CardValidator {
    private val ID = Regex(SchemaLimits.ID_PATTERN)
    private val CONCEPT_ID = Regex(SchemaLimits.CONCEPT_ID_PATTERN)
    private val SLIDE_ORDER = listOf(HookSlide::class, IdeaSlide::class, HowSlide::class, ResultSlide::class, DoorsSlide::class)

    fun problems(card: Card): List<String> {
        val p = mutableListOf<String>()
        if (card.schemaVersion != SUPPORTED_SCHEMA_VERSION) p += "schema_version"
        if (!ID.matches(card.id)) p += "id"
        text(card.group, "group", p)
        text(card.whyPicked.reason, "why_picked.reason", p)
        text(card.promptVersion, "prompt_version", p)
        max(card.claimsNote, SchemaLimits.CLAIMS_NOTE_MAX, "claims_note", p)
        max(card.keyStatement, SchemaLimits.KEY_STATEMENT_MAX, "key_statement", p)

        val created = card.created.takeIf(SchemaLimits::isDate)?.let(LocalDate::parse)
        val expires = card.expires.takeIf(SchemaLimits::isDate)?.let(LocalDate::parse)
        if (created == null) p += "created"
        if (expires == null) p += "expires"
        if (created != null && expires != null && !expires.isAfter(created)) p += "expires<=created"

        with(card.paper) {
            text(title, "paper.title", p)
            if (authors.size > SchemaLimits.AUTHORS_MAX) p += "paper.authors"
            max(venue, SchemaLimits.VENUE_MAX, "paper.venue", p)
            url(url, "paper.url", p)
        }
        card.figure?.let {
            url(it.url, "figure.url", p)
            max(it.caption, SchemaLimits.CAPTION_MAX, "figure.caption", p)
        }

        if (card.slides.size != SchemaLimits.SLIDES || card.slides.map { it::class } != SLIDE_ORDER) {
            p += "slides.order"
        } else {
            val hook = card.slides[0] as HookSlide
            sentences(hook.headline, "hook.headline", p)
            sentences(hook.line, "hook.line", p)
            for (s in card.slides.subList(1, 4)) sentences((s as BodySlide).sentences, "body", p)
            // the limits block (#38): result slide only; absent (empty) or cited sentences
            for (s in card.slides.subList(1, 3)) if ((s as BodySlide).limits.isNotEmpty()) p += "limits.not_result"
            val limits = (card.slides[3] as ResultSlide).limits
            if (limits.isNotEmpty()) sentences(limits, "limits", p)
            val doors = card.slides[4] as DoorsSlide
            url(doors.source.url, "doors.source.url", p)
            max(doors.source.text, SchemaLimits.SOURCE_TEXT_MAX, "doors.source.text", p)
            for (e in doors.source.expertCoverage) {
                url(e.url, "doors.expert_coverage.url", p)
                text(e.outlet, "doors.expert_coverage.outlet", p)
            }
            for (c in doors.connects) bounded(c, SchemaLimits.CONNECTS_MAX, "doors.connects", p)
            for (q in doors.questions) bounded(q, SchemaLimits.QUESTIONS_MAX, "doors.questions", p)
        }
        for (c in card.concepts) {
            if (!CONCEPT_ID.matches(c.id)) p += "concepts.id"
            text(c.name, "concepts.name", p)
        }
        card.claims?.let { if (it.limitationsStated < 0 || it.limitationsShown < 0) p += "claims" }
        with(card.checks) {
            if (listOf(spanSupported, spanPartial, uncitedAttached, uncitedDeleted, trimmedSlides).any { it < 0 }) p += "checks"
        }
        return p.distinct()
    }

    private fun sentences(list: List<Sentence>, where: String, p: MutableList<String>) {
        if (list.isEmpty()) p += "$where.empty"
        for (s in list) {
            bounded(s.text, SchemaLimits.SENTENCE_MAX, "$where.text", p)
            if (s.citations.isEmpty()) p += "$where.uncited"   // every shipped sentence is cited
            for (c in s.citations) {
                if (c.start < 0 || c.end < 1) p += "$where.citation"
                bounded(c.citedText, SchemaLimits.CITED_TEXT_MAX, "$where.citation.cited_text", p)
                c.docUrl?.let { url(it, "$where.citation.url", p) }
                // Background text is Wikipedia's: the source sheet must show title and link.
                if (c.docKind == DocKind.BACKGROUND && (c.docUrl == null || c.docTitle.isEmpty())) p += "$where.citation.attribution"
            }
        }
    }

    /** `$defs/text`: 1..TEXT_MAX code points. */
    private fun text(s: String, where: String, p: MutableList<String>) = bounded(s, SchemaLimits.TEXT_MAX, where, p)

    /** A required string: 1..[max] code points. */
    private fun bounded(s: String, max: Int, where: String, p: MutableList<String>) {
        if (s.isEmpty()) p += "$where.empty"
        if (SchemaLimits.length(s) > max) p += "$where.too_long"
    }

    /** An optional or possibly-empty string: at most [max] code points. */
    private fun max(s: String?, max: Int, where: String, p: MutableList<String>) {
        if (s != null && SchemaLimits.length(s) > max) p += "$where.too_long"
    }

    /** `$defs/url`: https only, at most URL_MAX code points. */
    private fun url(s: String, where: String, p: MutableList<String>) {
        if (!s.startsWith("https://")) p += where
        if (SchemaLimits.length(s) > SchemaLimits.URL_MAX) p += "$where.too_long"
    }
}

const val SUPPORTED_SCHEMA_VERSION = "1"
