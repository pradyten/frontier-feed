// Pure Kotlin (no Android): card and bundle types, the on-phone card checks and the set-up code
// parser. Tests run on the plain JVM.
plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
}

kotlin { jvmToolchain(17) }

dependencies {
    api(libs.kotlinx.serialization.json)
    testImplementation(libs.junit)
    testImplementation(libs.json.schema.validator)
}

// The schema and its example are read straight from the repo's schemas/ folder, so the tests
// always check the same files the backend writes against (no copied fixture to drift).
sourceSets["test"].resources.srcDir(rootProject.file("../schemas"))
