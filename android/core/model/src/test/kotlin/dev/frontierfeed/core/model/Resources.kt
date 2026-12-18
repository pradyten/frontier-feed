package dev.frontierfeed.core.model

/** Files from the repo's schemas/ folder (added to the test resources in build.gradle.kts). */
object Resources {
    fun text(path: String): String =
        requireNotNull(Resources::class.java.getResource("/$path")) { "missing test resource $path" }.readText()

    val schema: String get() = text("card.schema.json")
    val example: String get() = text("examples/bundle.example.json")
}
