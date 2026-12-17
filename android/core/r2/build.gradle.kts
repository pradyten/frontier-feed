// Pure Kotlin (no Android): the SigV4 request signer and a small R2 (S3 API) client on OkHttp.
plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin { jvmToolchain(17) }

dependencies {
    api(libs.okhttp)
    testImplementation(libs.junit)
    testImplementation(libs.okhttp.mockwebserver3)
    testImplementation(libs.kotlinx.serialization.json)  // reads the botocore vectors file
}
