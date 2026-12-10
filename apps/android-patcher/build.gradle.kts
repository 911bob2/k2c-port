// SPDX-License-Identifier: AGPL-3.0-or-later
// Versions are pinned here and every downloaded artifact is checked against
// gradle/verification-metadata.xml.
buildscript {
    repositories { google(); mavenCentral() }
    dependencies {
        classpath("com.android.tools.build:gradle:9.3.3")
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:2.4.21")
        classpath("org.jetbrains.kotlin:compose-compiler-gradle-plugin:2.4.21")
    }
}

// `python -m k2c patcherapp` gives every work folder its own build output (-Pk2c.buildDir), so two
// builds at once (the unit suite's in a temporary folder and a device test's) never share an APK,
// a signing step or an incremental cache.
providers.gradleProperty("k2c.buildDir").orNull?.let { dir ->
    allprojects {
        layout.buildDirectory.set(file("$dir/${if (this == rootProject) "root" else name}"))
    }
}
