package dev.frontierfeed.core.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/*
 * Kotlin types for schemas/card.schema.json (schema version 1).
 *
 * Property names follow the schema through @SerialName. SchemaDriftTest checks, on every CI run,
 * that each object here has exactly the schema's properties, that required ones have no default,
 * and that enum values match. Change the schema and these together.
 *
 * Unknown keys are ignored when decoding (CardJson), because additive schema changes keep
 * schema_version (implementation plan section 3).
 */

@Serializable
data class Bundle(
    @SerialName("schema_version") val schemaVersion: String,
    @SerialName("run_date") val runDate: String,
    val cards: List<Card>,
)

@Serializable
data class Card(
    @SerialName("schema_version") val schemaVersion: String,
    val id: String,
    val paper: Paper,
    val group: String,
    val subfield: String?,
    val type: CardType,
    val lane: Lane,
    @SerialName("why_picked") val whyPicked: WhyPicked,
    val evidence: Evidence,
    @SerialName("claims_note") val claimsNote: String?,
    @SerialName("abstract_only") val abstractOnly: Boolean,
    @SerialName("prior_score") val priorScore: Double,
    val created: String,
    val expires: String,
    val figure: Figure?,
    @SerialName("key_statement") val keyStatement: String?,
    val slides: List<Slide>,
    val concepts: List<Concept>,
    val topics: List<String>,
    val checks: Checks,
    @SerialName("prompt_version") val promptVersion: String,
    /** The claims-vs-evidence check (#38); optional in schema 1, on every card built after #38. */
    val claims: ClaimsCheck? = null,
)

@Serializable
data class ClaimsCheck(
    val verdict: ClaimsVerdict,
    /** Ranking downgrade; the prior score already has the penalty subtracted. */
    val downgrade: Boolean,
    @SerialName("limitations_stated") val limitationsStated: Int,
    @SerialName("limitations_shown") val limitationsShown: Int,
    /** Overstated, but the note couldn't be verified: downgraded with no note. Absent otherwise. */
    @SerialName("unverified_claim") val unverifiedClaim: Boolean? = null,
)

/** Clearly overstated cards are dropped by the job, so they never arrive. */
@Serializable
enum class ClaimsVerdict {
    @SerialName("supported") SUPPORTED,
    @SerialName("overstated") OVERSTATED,
    @SerialName("unclear") UNCLEAR,
}

@Serializable
enum class CardType { @SerialName("paper") PAPER, @SerialName("review") REVIEW, @SerialName("classic") CLASSIC }

@Serializable
enum class Lane { @SerialName("fresh") FRESH, @SerialName("proven") PROVEN }

@Serializable
data class Paper(
    val title: String,
    val authors: List<String>,
    @SerialName("et_al") val etAl: Boolean,
    val venue: String,
    val year: Int?,
    @SerialName("arxiv_id") val arxivId: String? = null,
    val doi: String? = null,
    @SerialName("openalex_id") val openalexId: String? = null,
    val url: String,
)

@Serializable
data class WhyPicked(val kind: PickKind, val reason: String)

@Serializable
enum class PickKind {
    @SerialName("expert") EXPERT,
    @SerialName("day0_judge") DAY0_JUDGE,
    @SerialName("proven") PROVEN,
    @SerialName("classic") CLASSIC,
}

@Serializable
data class Evidence(val level: EvidenceLevel, val criticism: Criticism?)

@Serializable
enum class EvidenceLevel { @SerialName("preprint") PREPRINT, @SerialName("peer-reviewed") PEER_REVIEWED }

/** The schema's enum also allows null; here that is a null [Evidence.criticism]. */
@Serializable
enum class Criticism { @SerialName("caveat") CAVEAT, @SerialName("contested") CONTESTED, @SerialName("disputed") DISPUTED }

@Serializable
data class Figure(val url: String, val caption: String)

@Serializable
data class Sentence(
    val text: String,
    val citations: List<Citation>,
    val support: Support,
    val inherited: Boolean? = null,
    /** Set only in the result slide's limits block (#38). */
    val role: SentenceRole? = null,
)

@Serializable
enum class SentenceRole { @SerialName("claims_note") CLAIMS_NOTE, @SerialName("limitation") LIMITATION }

@Serializable
enum class Support { @SerialName("supported") SUPPORTED, @SerialName("partial") PARTIAL }

@Serializable
data class Citation(
    @SerialName("doc_kind") val docKind: DocKind,
    @SerialName("doc_title") val docTitle: String,
    @SerialName("doc_url") val docUrl: String?,
    val start: Int,
    val end: Int,
    @SerialName("cited_text") val citedText: String,
)

@Serializable
enum class DocKind {
    @SerialName("paper") PAPER,
    @SerialName("metadata") METADATA,
    @SerialName("commentary") COMMENTARY,
    @SerialName("background") BACKGROUND,
}

/**
 * One of the five slides. The JSON field "kind" picks the type (CardJson sets it as the class
 * discriminator), so "kind" is not a Kotlin property.
 */
@Serializable
sealed interface Slide

@Serializable
@SerialName("hook")
data class HookSlide(val headline: List<Sentence>, val line: List<Sentence>) : Slide

/**
 * The idea, how and result slides share one shape. [limits] is the limits block from the
 * claims-vs-evidence check (#38): result slide only (CardValidator), shown below the result text
 * with its own word cap; empty when absent.
 */
@Serializable
sealed interface BodySlide : Slide {
    val sentences: List<Sentence>
    val limits: List<Sentence>
}

@Serializable
@SerialName("idea")
data class IdeaSlide(override val sentences: List<Sentence>, override val limits: List<Sentence> = emptyList()) : BodySlide

@Serializable
@SerialName("how")
data class HowSlide(override val sentences: List<Sentence>, override val limits: List<Sentence> = emptyList()) : BodySlide

@Serializable
@SerialName("result")
data class ResultSlide(override val sentences: List<Sentence>, override val limits: List<Sentence> = emptyList()) : BodySlide

@Serializable
@SerialName("doors")
data class DoorsSlide(
    val connects: List<String>,
    val questions: List<String>,
    val source: Source,
) : Slide

@Serializable
data class Source(
    val text: String,
    val url: String,
    @SerialName("expert_coverage") val expertCoverage: List<ExpertCoverage>,
)

@Serializable
data class ExpertCoverage(val outlet: String, val url: String)

@Serializable
data class Concept(
    val id: String,
    val name: String,
    val slide: ConceptSlide,
    @SerialName("status_used") val statusUsed: ConceptStatus,
)

@Serializable
enum class ConceptSlide {
    @SerialName("hook") HOOK,
    @SerialName("idea") IDEA,
    @SerialName("how") HOW,
    @SerialName("result") RESULT,
}

@Serializable
enum class ConceptStatus { @SerialName("full") FULL, @SerialName("reminder") REMINDER, @SerialName("skip") SKIP }

@Serializable
data class Checks(
    @SerialName("span_supported") val spanSupported: Int,
    @SerialName("span_partial") val spanPartial: Int,
    @SerialName("uncited_attached") val uncitedAttached: Int,
    @SerialName("uncited_deleted") val uncitedDeleted: Int,
    @SerialName("trimmed_slides") val trimmedSlides: Int,
    val rewritten: Boolean,
    @SerialName("gate_model") val gateModel: String,
    @SerialName("hook_model") val hookModel: String,
)
