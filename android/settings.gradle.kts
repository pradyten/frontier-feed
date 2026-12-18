pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode = RepositoriesMode.FAIL_ON_PROJECT_REPOS
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "frontier-feed"

include(":app")
include(":core:model")   // pure Kotlin: card and bundle types, card checks, set-up code parser
include(":core:r2")      // pure Kotlin: SigV4 signer and the R2 client
include(":core:data")    // Android: Room database, Keystore credential store
include(":core:sync")    // Android: bundle sync engine and its WorkManager worker
include(":core:ranking") // pure Kotlin: the feed order (field rotation, expiry, seen rules)
include(":ui")           // Android: theme, slide renderer, source sheet, feed (Compose)
