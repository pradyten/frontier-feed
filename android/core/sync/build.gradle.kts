// Android library: the bundle sync engine (plain Kotlin, tested on the JVM against a fake R2)
// and the WorkManager worker that runs it.
plugins {
    alias(libs.plugins.android.library)
}

android {
    namespace = "dev.frontierfeed.core.sync"
    compileSdk = 37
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
}
