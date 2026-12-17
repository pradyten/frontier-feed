// Plugins are declared once here and applied in the modules that need them.
// Declaring the Kotlin JVM plugin with a version also sets the Kotlin version AGP's built-in
// Kotlin uses (AGP 9.0-9.5 would otherwise default to 2.2.10).
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.android.library) apply false
    alias(libs.plugins.kotlin.jvm) apply false
    alias(libs.plugins.kotlin.compose) apply false
    alias(libs.plugins.kotlin.serialization) apply false
    alias(libs.plugins.ksp) apply false
}
