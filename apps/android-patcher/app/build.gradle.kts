// SPDX-License-Identifier: AGPL-3.0-or-later
import groovy.json.JsonSlurper

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// What `python -m k2c patcherapp` prepares before it runs Gradle: the launchers and the tool
// bundle's programs (jniLibs/<abi>/lib*.so), and the tool archive with its id and notices (assets/).
val generated: File = providers.gradleProperty("k2c.generated").orNull?.let { file(it) }
    ?: layout.buildDirectory.dir("k2c").get().asFile
val abis: List<String> = (providers.gradleProperty("k2c.abis").orNull ?: "x86_64,arm64-v8a").split(",").filter { it.isNotBlank() }
val patcherVersion: String = providers.gradleProperty("k2c.version").orNull ?: "0.1.3"
val patcherCode: Int = (providers.gradleProperty("k2c.versionCode").orNull ?: "1").toInt()
val keyStore: String? = providers.gradleProperty("k2c.keystore").orNull
val keyPass: String? = providers.gradleProperty("k2c.keystorePassword").orNull
val signingAlias: String = providers.gradleProperty("k2c.keyAlias").orNull ?: "k2c"
// The patch this patcher carries, the game version it is for, and the public key (X.509, base64)
// that a downloaded patch bundle must be signed with. No key: no downloaded patch is accepted.
val patchVersion: String = providers.gradleProperty("k2c.patchVersion").orNull ?: "0.1.2"
val gameVersion: String = providers.gradleProperty("k2c.gameVersion").orNull ?: "2.5.0"
val patchKey: String = providers.gradleProperty("k2c.patchKey").orNull ?: ""
val releaseUrl: String = providers.gradleProperty("k2c.releaseUrl").orNull ?: ""
// The version check's default: on for players; "off" for test builds, which must ask no real server.
val updateCheck: Boolean = (providers.gradleProperty("k2c.updateCheck").orNull ?: "on") != "off"
// The browser target is offered only when a build says so: off until it is proven on a device.
val browserTarget: Boolean = (providers.gradleProperty("k2c.browser").orNull ?: "off") == "on"

android {
    namespace = "org.k2c.patcher"
    compileSdk = 36
    defaultConfig {
        applicationId = "org.k2c.patcher"
        minSdk = 28
        targetSdk = 36
        versionCode = patcherCode
        versionName = patcherVersion
        ndk { abiFilters += abis }
        // The public server of the project; self-hosters type their own in step 4.
        buildConfigField("String", "DEFAULT_SERVER", "\"k2c.911bob.dev\"")
        // A release.json address asked before https://SERVER/release.json. Empty in the project's
        // builds: the check asks the server the player builds for (docs/patchers/patcher-versions.md).
        buildConfigField("String", "RELEASE_URL", "\"$releaseUrl\"")
        buildConfigField("boolean", "UPDATE_CHECK", updateCheck.toString())
        buildConfigField("boolean", "BROWSER_TARGET", browserTarget.toString())
        buildConfigField("String", "PATCH_VERSION", "\"$patchVersion\"")
        buildConfigField("String", "GAME_VERSION", "\"$gameVersion\"")
        buildConfigField("String", "PATCH_KEY", "\"$patchKey\"")
    }
    if (keyStore != null && keyPass != null) {
        signingConfigs.create("k2c") {
            storeFile = file(keyStore)
            storePassword = keyPass
            keyAlias = signingAlias
            keyPassword = keyPass
        }
    }
    buildTypes {
        debug {
            if (keyStore != null && keyPass != null) signingConfig = signingConfigs.getByName("k2c")
        }
        release {
            // Not shrunk: the Steam library finds classes by name.
            isMinifyEnabled = false
            if (keyStore != null && keyPass != null) signingConfig = signingConfigs.getByName("k2c")
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    sourceSets.getByName("main") {
        jniLibs.srcDir(File(generated, "jniLibs"))
        assets.srcDir(File(generated, "assets"))
    }
    packaging {
        // The tools are programs named lib*.so: they must be unpacked at install (the only place
        // an app may run a program from) and must not be stripped or touched.
        jniLibs {
            useLegacyPackaging = true
            keepDebugSymbols += "**/*.so"
        }
        // Compressed code: the download is half the size, at the price of Android unpacking it at install.
        dex { useLegacyPackaging = true }
        resources.excludes += listOf("/META-INF/{AL2.0,LGPL2.1}", "META-INF/DEPENDENCIES", "DebugProbesKt.bin",
            "META-INF/INDEX.LIST", "META-INF/*.kotlin_module", "META-INF/versions/**", "META-INF/LICENSE*", "META-INF/NOTICE*")
    }
    androidResources {
        // The tool archive is compressed already and is read as a stream.
        noCompress += listOf("xz", "id")
    }
    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.17.0")
    implementation("androidx.activity:activity-compose:1.13.0")
    implementation("androidx.compose.ui:ui:1.11.2")
    implementation("androidx.compose.foundation:foundation:1.11.2")
    implementation("androidx.compose.material3:material3:1.4.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.10.0")
    implementation("androidx.documentfile:documentfile:1.1.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0")

    // The Steam library and what it needs at run time: one pinned list (steam-libs.json), no
    // transitive resolution, so nothing arrives that the list does not name.
    @Suppress("UNCHECKED_CAST")
    val steam = JsonSlurper().parse(file("steam-libs.json")) as Map<String, Any>
    @Suppress("UNCHECKED_CAST")
    for (lib in steam["libraries"] as List<Map<String, String>>) {
        val kind = if (lib.getValue("file").endsWith(".aar")) "@aar" else ""
        implementation("${lib["group"]}:${lib["module"]}:${lib["version"]}$kind") { isTransitive = false }
    }

    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlin:kotlin-test-junit:2.4.21")
    testImplementation("org.json:json:20250517")
}
