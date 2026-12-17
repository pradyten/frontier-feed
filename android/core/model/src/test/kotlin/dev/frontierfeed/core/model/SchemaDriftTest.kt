package dev.frontierfeed.core.model

import com.networknt.schema.InputFormat
import com.networknt.schema.SchemaLocation
import com.networknt.schema.SchemaRegistry
import com.networknt.schema.dialect.Dialects
import kotlinx.serialization.descriptors.SerialDescriptor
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
 * A new object or enum in the schema that isn't mapped here fails the test, so a schema change
 * can't slip past the app.
 */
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
