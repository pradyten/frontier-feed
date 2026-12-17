package dev.frontierfeed.core.model

import kotlinx.serialization.json.Json

/** The one JSON configuration for everything the phone reads from storage. */
val CardJson: Json = Json {
    // Additive schema changes keep schema_version, so new fields must not break old apps.
    ignoreUnknownKeys = true
    // A slide's "kind" picks its Kotlin type (HookSlide, IdeaSlide, ...).
    classDiscriminator = "kind"
}
