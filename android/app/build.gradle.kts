plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "dev.frontierfeed"
    // Compose BOM 2026.12.00 needs Android 17's first minor SDK (37.1) to compile against.
    compileSdk {
        version = release(37) { minorApiLevel = 1 }
    }

    defaultConfig {
        applicationId = "dev.frontierfeed"
        minSdk = 35       // one current phone (plan review on #58)
        targetSdk = 36
        versionCode = 1
        versionName = "0.1.0"
        // Starts the emulator test with its own Application, which points R2 at a local fake.
        testInstrumentationRunner = "dev.frontierfeed.FakeR2TestRunner"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures { compose = true }

    // The emulator test makes its bundles from the repo's synthetic example bundle.
    sourceSets.getByName("androidTest").assets.directories.add(rootProject.file("../schemas/examples").path)
}

dependencies {
    implementation(project(":core:sync"))
    implementation(project(":core:ranking"))
    implementation(project(":ui"))
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.play.services.code.scanner)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.ui.tooling.preview)
    debugImplementation(libs.androidx.compose.ui.tooling)

    testImplementation(libs.junit)

    // Emulator test (android-emulator.yml): no secrets, a local fake R2.
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.work.testing)
    androidTestImplementation(libs.okhttp.mockwebserver3)
    androidTestImplementation(libs.junit)
}
