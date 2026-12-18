// Android library: the Room database and the Keystore-backed credential store.
plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.ksp)
}

android {
    namespace = "dev.frontierfeed.core.data"
    // Compose BOM 2026.12.00 needs Android 17's first minor SDK (37.1) to compile against.
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }
    defaultConfig { minSdk = 35 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    // FeedDatabaseTest builds a real version-1 database from the committed schema file.
    sourceSets.getByName("test").resources.srcDir("$projectDir/schemas")
}

ksp {
    // The schema JSON (table layout, no data) is committed so later migrations can be tested.
    arg("room.schemaLocation", "$projectDir/schemas")
}

dependencies {
    api(project(":core:model"))
    api(libs.androidx.room.runtime)
    ksp(libs.androidx.room.compiler)
    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
}
