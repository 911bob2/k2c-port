// SPDX-License-Identifier: AGPL-3.0-or-later
// The phone patcher app. Built by `python -m k2c patcherapp`, which fetches the pinned Gradle
// (no wrapper jar is kept in the repository) and prepares the generated folders the app reads.
pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories { google(); mavenCentral() }
}
rootProject.name = "k2c-android-patcher"
include(":app")
