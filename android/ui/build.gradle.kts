// Android library (Compose): the theme from docs/design.md, the bundled fonts, the generic slide
// renderer, the source sheet, the long-press sheet and the feed (#59).
plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "dev.frontierfeed.ui"
    // Compose BOM 2026.12.00 needs Android 17's first minor SDK (37.1) to compile against.
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }
    defaultConfig { minSdk = 35 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
    // Compose UI tests run on the JVM through Robolectric; they need the app's resources (fonts).
    testOptions { unitTests { isIncludeAndroidResources = true } }
    // UI tests use the repo's synthetic example bundle (schemas/examples/bundle.example.json).
    sourceSets.getByName("test").resources.srcDir(rootProject.file("../schemas"))
}

dependencies {
    api(project(":core:model"))
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.foundation)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.lifecycle.runtime.compose)

    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
    testImplementation(platform(libs.androidx.compose.bom))
    testImplementation(libs.androidx.compose.ui.test.junit4)
    // Registers the empty activity that Compose tests host their content in.
    debugImplementation(libs.androidx.compose.ui.test.manifest)
}
