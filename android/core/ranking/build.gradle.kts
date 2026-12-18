// Pure Kotlin (no Android): the feed order. M1: field rotation by shares, bundle order, expiry and
// the seen rules; M3 adds affinity and exploration. Tests run on the plain JVM.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin { jvmToolchain(17) }

dependencies {
    testImplementation(libs.junit)
}
