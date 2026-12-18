// Android library: the bundle sync engine (plain Kotlin, tested on the JVM against a fake R2)
// and the WorkManager worker that runs it.
plugins {
    alias(libs.plugins.android.library)
}

android {
    namespace = "dev.frontierfeed.core.sync"
    // Compose BOM 2026.12.00 needs Android 17's first minor SDK (37.1) to compile against.
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }
    defaultConfig { minSdk = 35 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    // Test bundles are made from the repo's schemas/examples/bundle.example.json.
    sourceSets.getByName("test").resources.srcDir(rootProject.file("../schemas"))
}

dependencies {
    api(project(":core:model"))
    api(project(":core:r2"))
    api(project(":core:data"))
    api(libs.androidx.work.runtime)
    implementation(libs.kotlinx.coroutines.core)
    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver3)
    testImplementation(libs.json.schema.validator)
    testImplementation(libs.robolectric)
}
