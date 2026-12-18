package dev.frontierfeed.core.model

import java.time.LocalDate
import java.time.format.DateTimeParseException

/**
 * The size and format limits from schemas/card.schema.json that [CardValidator] enforces on the
 * phone. SchemaDriftTest compares every constraint keyword in the schema (maxLength, minLength,
 * pattern, format, minItems, maxItems, minimum) with these values, so a limit can't change in
 * the schema without changing here too.
 *
 * Lengths count Unicode code points, as JSON Schema's maxLength does (not UTF-16 chars).
 */
object SchemaLimits {
    /** `$defs/text`: required prose such as group, title, reason, outlet, concept name. */
    const val TEXT_MAX = 2000
    /** `$defs/url`. */
    const val URL_MAX = 2000
    const val URL_PATTERN = "^https://"
    const val ID_PATTERN = "^c1-[0-9a-f]{16}$"
    const val CONCEPT_ID_PATTERN = "^(wikipedia|slug):.+$"
    const val SENTENCE_MAX = 600
    const val CITED_TEXT_MAX = 4000
    const val CONNECTS_MAX = 200
    const val QUESTIONS_MAX = 300
    const val SOURCE_TEXT_MAX = 600
    const val CAPTION_MAX = 600
    const val CLAIMS_NOTE_MAX = 600
    const val KEY_STATEMENT_MAX = 1000
    const val VENUE_MAX = 300
    const val AUTHORS_MAX = 3
    const val SLIDES = 5
    const val DATE_FORMAT = "date"

    fun length(s: String): Int = s.codePointCount(0, s.length)

    /** JSON Schema's "date" format: a full RFC 3339 date, yyyy-mm-dd. */
    fun isDate(s: String): Boolean = DATE.matches(s) && try {
        LocalDate.parse(s)
        true
    } catch (_: DateTimeParseException) {
        false
    }

    private val DATE = Regex("^\\d{4}-\\d{2}-\\d{2}$")
}
