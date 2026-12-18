package dev.frontierfeed.core.model

import com.networknt.schema.InputFormat
import com.networknt.schema.SchemaLocation
import com.networknt.schema.SchemaRegistry
import com.networknt.schema.dialect.Dialects
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.descriptors.PolymorphicKind
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.descriptors.SerialKind
import kotlinx.serialization.descriptors.StructureKind
import kotlinx.serialization.descriptors.elementNames
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Keeps the Kotlin card model and schemas/card.schema.json in step (#58).
 *
 * 1. The example bundle passes full JSON Schema validation (draft 2020-12) and decodes with the
 *    Kotlin model with no card skipped.
 * 2. Every object in the schema maps to a Kotlin type with exactly the same property names;
 *    schema-required properties have no Kotlin default; required nullability matches.
 * 3. Every enum in the schema has the same values as its Kotlin enum.
 * 4. Every property's JSON type (string, integer, number, boolean, array, object, null), and its
 *    array items' type, matches the Kotlin type.
 * 5. Every constraint keyword (maxLength, minLength, pattern, format, minItems, maxItems,
 *    minimum) matches [SchemaLimits], which CardValidator enforces on the phone; and the schema
 *    uses no keyword this test doesn't know, so a new kind of constraint can't slip past either.
 * A new object or enum in the schema that isn't mapped here fails the test, so a schema change
 * can't slip past the app.
 */
@OptIn(ExperimentalSerializationApi::class)
class SchemaDriftTest {
    private val schema: JsonObject = Json.parseToJsonElement(Resources.schema).jsonObject
    private val defs = schema.obj("\$defs")

    @Test
    fun exampleBundlePassesTheSchema() {
        val id = schema.getValue("\$id").jsonPrimitive.content
        val registry = SchemaRegistry.withDialect(Dialects.getDraft202012()) { it.schemas(mapOf(id to Resources.schema)) }
        val validator = registry.getSchema(SchemaLocation.of(id))
        val errors = validator.validate(Resources.example, InputFormat.JSON) {
            it.executionConfig { c -> c.formatAssertionsEnabled(true) }
        }
        assertTrue("schema errors: $errors", errors.isEmpty())
    }

    @Test
    fun validatorRejectsABrokenBundle() {
        // Guards against a validator set-up that silently accepts everything.
        val id = schema.getValue("\$id").jsonPrimitive.content
        val registry = SchemaRegistry.withDialect(Dialects.getDraft202012()) { it.schemas(mapOf(id to Resources.schema)) }
        val broken = Resources.example.replaceFirst("\"lane\": \"fresh\"", "\"lane\": \"stale\"")
        check(broken != Resources.example) { "example changed: update this test's replacement" }
        assertTrue(registry.getSchema(SchemaLocation.of(id)).validate(broken, InputFormat.JSON).isNotEmpty())
    }

    @Test
    fun exampleBundleDecodesWithNoCardSkipped() {
        val decoded = BundleDecoder.decode(Resources.example.toByteArray()) as DecodedBundle.Ok
        val count = Json.parseToJsonElement(Resources.example).jsonObject.getValue("cards").jsonArray.size
        assertTrue(count > 0)
        assertEquals(0, decoded.skipped)
        assertEquals(count, decoded.cards.size)
    }

    private val card get() = defs.obj("card")
    private val cardProps get() = card.obj("properties")

    /** JSON pointer of every schema object node → the Kotlin type it must match. */
    private val objects: Map<String, Pair<JsonObject, SerialDescriptor>>
        get() = mapOf(
            "#" to (schema to Bundle.serializer().descriptor),
            "#/\$defs/card" to (card to Card.serializer().descriptor),
            "#/\$defs/card/properties/why_picked" to (cardProps.obj("why_picked") to WhyPicked.serializer().descriptor),
            "#/\$defs/card/properties/evidence" to (cardProps.obj("evidence") to Evidence.serializer().descriptor),
            "#/\$defs/card/properties/claims" to (cardProps.obj("claims") to ClaimsCheck.serializer().descriptor),
            "#/\$defs/card/properties/figure/oneOf/1" to
                (cardProps.obj("figure").getValue("oneOf").jsonArray[1].jsonObject to Figure.serializer().descriptor),
            "#/\$defs/paper" to (defs.obj("paper") to Paper.serializer().descriptor),
            "#/\$defs/sentence" to (defs.obj("sentence") to Sentence.serializer().descriptor),
            "#/\$defs/citation" to (defs.obj("citation") to Citation.serializer().descriptor),
            "#/\$defs/hook_slide" to (defs.obj("hook_slide") to HookSlide.serializer().descriptor),
            "#/\$defs/body_slide" to (defs.obj("body_slide") to IdeaSlide.serializer().descriptor),
            "#/\$defs/doors_slide" to (defs.obj("doors_slide") to DoorsSlide.serializer().descriptor),
            "#/\$defs/doors_slide/properties/source" to
                (defs.obj("doors_slide").obj("properties").obj("source") to Source.serializer().descriptor),
            "#/\$defs/doors_slide/properties/source/properties/expert_coverage/items" to
                (defs.obj("doors_slide").obj("properties").obj("source").obj("properties").obj("expert_coverage").obj("items")
                    to ExpertCoverage.serializer().descriptor),
            "#/\$defs/concept" to (defs.obj("concept") to Concept.serializer().descriptor),
            "#/\$defs/checks" to (defs.obj("checks") to Checks.serializer().descriptor),
        )

    @Test
    fun everySchemaObjectIsMapped() {
        val found = mutableSetOf<String>()
        walk(schema, "#") { ptr, node ->
            if (node["type"] == JsonPrimitive("object") && "properties" in node) found += ptr
        }
        assertEquals("schema objects vs Kotlin types", found, objects.keys)
    }

    @Test
    fun propertiesMatch() {
        val problems = mutableListOf<String>()
        for ((ptr, pair) in objects) {
            val (node, desc) = pair
            // A slide's "kind" is the class discriminator, not a property.
            val isSlide = ptr.endsWith("_slide")
            val props = node.obj("properties").keys.filterNot { isSlide && it == "kind" }.toSet()
            val required = node["required"]?.jsonArray?.map { it.jsonPrimitive.content }?.toSet().orEmpty()
            val names = desc.elementNames.toSet()
            if (props != names) problems += "$ptr: schema ${props - names} missing in Kotlin, Kotlin ${names - props} not in schema"
            for (name in props intersect names) {
                val i = desc.getElementIndex(name)
                val req = name in required
                if (req == desc.isElementOptional(i)) problems += "$ptr.$name: required=$req but Kotlin optional=${desc.isElementOptional(i)}"
                val nullable = nullable(node.obj("properties").obj(name))
                if (req && nullable != desc.getElementDescriptor(i).isNullable) {
                    problems += "$ptr.$name: schema nullable=$nullable, Kotlin nullable=${desc.getElementDescriptor(i).isNullable}"
                }
            }
        }
        assertTrue(problems.joinToString("\n"), problems.isEmpty())
    }

    /** JSON pointer of every schema enum → its Kotlin enum's serial names. */
    private val enums: Map<String, Set<String>>
        get() = mapOf(
            "#/\$defs/card/properties/type" to names(CardType.serializer().descriptor),
            "#/\$defs/card/properties/lane" to names(Lane.serializer().descriptor),
            "#/\$defs/card/properties/why_picked/properties/kind" to names(PickKind.serializer().descriptor),
            "#/\$defs/card/properties/evidence/properties/level" to names(EvidenceLevel.serializer().descriptor),
            "#/\$defs/card/properties/evidence/properties/criticism" to names(Criticism.serializer().descriptor),
            "#/\$defs/sentence/properties/support" to names(Support.serializer().descriptor),
            "#/\$defs/sentence/properties/role" to names(SentenceRole.serializer().descriptor),
            "#/\$defs/card/properties/claims/properties/verdict" to names(ClaimsVerdict.serializer().descriptor),
            "#/\$defs/citation/properties/doc_kind" to names(DocKind.serializer().descriptor),
            "#/\$defs/body_slide/properties/kind" to setOf(
                IdeaSlide.serializer().descriptor.serialName,
                HowSlide.serializer().descriptor.serialName,
                ResultSlide.serializer().descriptor.serialName,
            ),
            "#/\$defs/concept/properties/slide" to names(ConceptSlide.serializer().descriptor),
            "#/\$defs/concept/properties/status_used" to names(ConceptStatus.serializer().descriptor),
        )

    @Test
    fun enumsMatch() {
        val found = mutableMapOf<String, Set<String>>()
        walk(schema, "#") { ptr, node ->
            val e = node["enum"] as? JsonArray ?: return@walk
            found[ptr] = e.filter { it != JsonNull }.map { it.jsonPrimitive.content }.toSet()
        }
        assertEquals(found, enums)
    }

    @Test
    fun slideKindsMatch() {
        val schemaKinds = mutableSetOf<String>()
        for (name in listOf("hook_slide", "doors_slide")) {
            schemaKinds += defs.obj(name).obj("properties").obj("kind").getValue("const").jsonPrimitive.content
        }
        schemaKinds += enums.getValue("#/\$defs/body_slide/properties/kind")
        // A sealed type's descriptor lists its subclasses' serial names under element 1 ("value").
        val kotlinKinds = Slide.serializer().descriptor.getElementDescriptor(1).elementNames.toSet()
        assertEquals(schemaKinds, kotlinKinds)
    }

    @Test
    fun schemaVersionMatches() {
        assertEquals(SUPPORTED_SCHEMA_VERSION, schema.obj("properties").obj("schema_version").getValue("const").jsonPrimitive.content)
        assertEquals(SUPPORTED_SCHEMA_VERSION, cardProps.obj("schema_version").getValue("const").jsonPrimitive.content)
    }

    // ---- types --------------------------------------------------------------------------------

    @Test
    fun typesMatch() {
        val problems = mutableListOf<String>()
        for ((ptr, pair) in objects) {
            val (node, desc) = pair
            val required = node["required"]?.jsonArray?.map { it.jsonPrimitive.content }?.toSet().orEmpty()
            for ((name, prop) in node.obj("properties")) {
                if (name !in desc.elementNames) continue   // reported by propertiesMatch
                val d = desc.getElementDescriptor(desc.getElementIndex(name))
                val schemaT = schemaTypes(prop.jsonObject)
                // An optional property is absent rather than null in the schema; Kotlin models
                // "absent" as a nullable with a default.
                var kotlinT = kotlinTypes(d)
                if (name !in required) kotlinT = kotlinT - "null"
                if (schemaT != kotlinT) problems += "$ptr.$name: schema $schemaT, Kotlin $kotlinT"
                if ("array" in schemaT) {
                    val itemsT = itemTypes(resolve(prop.jsonObject))
                    val kotlinItemsT = kotlinTypes(d.getElementDescriptor(0))
                    if (itemsT != kotlinItemsT) problems += "$ptr.$name[]: schema $itemsT, Kotlin $kotlinItemsT"
                }
            }
        }
        assertTrue(problems.joinToString("\n"), problems.isEmpty())
    }

    private fun resolve(node: JsonObject): JsonObject {
        val ref = (node["\$ref"] as? JsonPrimitive)?.content ?: return node
        require(ref.startsWith("#/\$defs/")) { "unexpected ref $ref" }
        return resolve(defs.obj(ref.removePrefix("#/\$defs/")))
    }

    private fun schemaTypes(node: JsonObject): Set<String> {
        val n = resolve(node)
        val out = mutableSetOf<String>()
        when (val t = n["type"]) {
            is JsonPrimitive -> out += t.content
            is JsonArray -> t.forEach { out += it.jsonPrimitive.content }
            else -> Unit
        }
        (n["const"] as? JsonPrimitive)?.let { out += jsonType(it) }
        (n["enum"] as? JsonArray)?.forEach { out += jsonType(it) }
        for (k in listOf("oneOf", "anyOf")) (n[k] as? JsonArray)?.forEach { out += schemaTypes(it.jsonObject) }
        check(out.isNotEmpty()) { "no type for $n" }
        return out
    }

    /** The items' types: from "items", or the union of "prefixItems" when items is false. */
    private fun itemTypes(array: JsonObject): Set<String> = when (val items = array["items"]) {
        is JsonObject -> schemaTypes(items)
        else -> array.getValue("prefixItems").jsonArray.flatMap { schemaTypes(it.jsonObject) }.toSet()
    }

    private fun jsonType(e: JsonElement): String = when {
        e == JsonNull -> "null"
        (e as JsonPrimitive).isString -> "string"
        e.content == "true" || e.content == "false" -> "boolean"
        else -> "number"
    }

    private fun kotlinTypes(d: SerialDescriptor): Set<String> {
        val t = when (d.kind) {
            PrimitiveKind.STRING, SerialKind.ENUM -> "string"
            PrimitiveKind.INT, PrimitiveKind.LONG, PrimitiveKind.SHORT, PrimitiveKind.BYTE -> "integer"
            PrimitiveKind.DOUBLE, PrimitiveKind.FLOAT -> "number"
            PrimitiveKind.BOOLEAN -> "boolean"
            StructureKind.LIST -> "array"
            StructureKind.CLASS, StructureKind.OBJECT, PolymorphicKind.SEALED -> "object"
            else -> "unknown:${d.kind}"
        }
        return if (d.isNullable) setOf(t, "null") else setOf(t)
    }

    // ---- constraints ---------------------------------------------------------------------------

    /** Keywords that constrain values; each must match [SchemaLimits] (and so CardValidator). */
    private val constraintKeywords = setOf("maxLength", "minLength", "pattern", "format", "minItems", "maxItems", "minimum")

    /** Structural keywords this test understands. A keyword in neither set fails [noUnknownKeywords]. */
    private val structuralKeywords = setOf(
        "\$schema", "\$id", "\$ref", "\$defs", "title", "description", "type", "properties", "required",
        "additionalProperties", "items", "prefixItems", "oneOf", "enum", "const", "if", "then",
    )

    /**
     * Every constraint in the schema, by JSON pointer. minLength 1 and minimum 0/1 are the
     * validator's "not empty" and "not negative" checks; the rest come from [SchemaLimits].
     */
    private val expectedConstraints: Map<String, Map<String, String>> = with(SchemaLimits) {
        val nonEmptyMax = { max: Int -> mapOf("minLength" to "1", "maxLength" to "$max") }
        val date = mapOf("format" to DATE_FORMAT)
        mapOf(
            "#/properties/run_date" to date,
            "#/\$defs/text" to nonEmptyMax(TEXT_MAX),
            "#/\$defs/url" to mapOf("maxLength" to "$URL_MAX", "pattern" to URL_PATTERN),
            "#/\$defs/card/properties/id" to mapOf("pattern" to ID_PATTERN),
            "#/\$defs/card/properties/claims_note" to mapOf("maxLength" to "$CLAIMS_NOTE_MAX"),
            "#/\$defs/card/properties/created" to date,
            "#/\$defs/card/properties/expires" to date,
            "#/\$defs/card/properties/figure/oneOf/1/properties/caption" to mapOf("maxLength" to "$CAPTION_MAX"),
            "#/\$defs/card/properties/key_statement" to mapOf("maxLength" to "$KEY_STATEMENT_MAX"),
            "#/\$defs/card/properties/slides" to mapOf("minItems" to "$SLIDES", "maxItems" to "$SLIDES"),
            "#/\$defs/paper/properties/authors" to mapOf("maxItems" to "$AUTHORS_MAX"),
            "#/\$defs/paper/properties/venue" to mapOf("maxLength" to "$VENUE_MAX"),
            "#/\$defs/sentence/properties/text" to nonEmptyMax(SENTENCE_MAX),
            "#/\$defs/sentence/properties/citations" to mapOf("minItems" to "1"),
            "#/\$defs/citation/properties/start" to mapOf("minimum" to "0"),
            "#/\$defs/citation/properties/end" to mapOf("minimum" to "1"),
            "#/\$defs/citation/properties/cited_text" to nonEmptyMax(CITED_TEXT_MAX),
            "#/\$defs/citation/then/properties/doc_title" to mapOf("minLength" to "1"),
            "#/\$defs/sentences" to mapOf("minItems" to "1"),
            "#/\$defs/doors_slide/properties/connects/items" to nonEmptyMax(CONNECTS_MAX),
            "#/\$defs/doors_slide/properties/questions/items" to nonEmptyMax(QUESTIONS_MAX),
            "#/\$defs/doors_slide/properties/source/properties/text" to mapOf("maxLength" to "$SOURCE_TEXT_MAX"),
            "#/\$defs/concept/properties/id" to mapOf("pattern" to CONCEPT_ID_PATTERN),
        ) + listOf("span_supported", "span_partial", "uncited_attached", "uncited_deleted", "trimmed_slides")
            .associate { "#/\$defs/checks/properties/$it" to mapOf("minimum" to "0") } +
            listOf("limitations_stated", "limitations_shown")
                .associate { "#/\$defs/card/properties/claims/properties/$it" to mapOf("minimum" to "0") }
    }

    @Test
    fun constraintsMatchTheValidatorsLimits() {
        val found = mutableMapOf<String, Map<String, String>>()
        schemaWalk(schema, "#") { ptr, node ->
            val c = node.filterKeys { it in constraintKeywords }.mapValues { it.value.jsonPrimitive.content }
            if (c.isNotEmpty()) found[ptr] = c
        }
        assertEquals(expectedConstraints, found)
    }

    @Test
    fun noUnknownKeywords() {
        val unknown = mutableSetOf<String>()
        schemaWalk(schema, "#") { ptr, node ->
            for (k in node.keys) if (k !in constraintKeywords && k !in structuralKeywords) unknown += "$ptr: $k"
        }
        assertTrue("schema keywords this test doesn't check: $unknown", unknown.isEmpty())
    }

    /** Visits schema nodes only (not the names inside "properties" or "$defs"). */
    private fun schemaWalk(e: JsonElement, ptr: String, visit: (String, JsonObject) -> Unit) {
        val node = e as? JsonObject ?: return   // e.g. "items": false
        visit(ptr, node)
        for (k in listOf("properties", "\$defs")) {
            (node[k] as? JsonObject)?.forEach { (name, sub) -> schemaWalk(sub, "$ptr/$k/$name", visit) }
        }
        for (k in listOf("items", "additionalProperties", "if", "then")) node[k]?.let { schemaWalk(it, "$ptr/$k", visit) }
        for (k in listOf("oneOf", "prefixItems")) {
            (node[k] as? JsonArray)?.forEachIndexed { i, sub -> schemaWalk(sub, "$ptr/$k/$i", visit) }
        }
    }

    // ---- helpers ------------------------------------------------------------------------------

    private fun names(d: SerialDescriptor) = d.elementNames.toSet()

    private fun nullable(prop: JsonObject): Boolean {
        val type = prop["type"]
        if (type is JsonArray && JsonPrimitive("null") in type) return true
        if ((prop["enum"] as? JsonArray)?.contains(JsonNull) == true) return true
        val oneOf = prop["oneOf"] as? JsonArray
        return oneOf?.any { it.jsonObject["type"] == JsonPrimitive("null") } == true
    }

    private fun walk(e: JsonElement, ptr: String, visit: (String, JsonObject) -> Unit) {
        when (e) {
            is JsonObject -> {
                visit(ptr, e)
                for ((k, v) in e) walk(v, "$ptr/$k", visit)
            }
            is JsonArray -> e.forEachIndexed { i, v -> walk(v, "$ptr/$i", visit) }
            else -> Unit
        }
    }

    private fun JsonObject.obj(key: String): JsonObject = getValue(key).jsonObject
}
