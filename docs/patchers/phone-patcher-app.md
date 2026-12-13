# The phone patcher app

The patcher is an Android app (`org.k2c.patcher`, source in `apps/android-patcher/`) that builds the port
on the phone itself, from the player's own copy of the game: no PC. This page describes the app as it
is now. The Android build runs in it from start to finish: the game copy, the build tools, Unity's
parts, a measurement of the device, the ten stages of `k2c/phonebuild.py`, and the signed APK
handed to Android's installer.

It has two layers. The **engine** is Java and is the earlier stages' work: the foreground service,
the pipeline, the signing key, the Steam sign-in and download (see
[phone-patcher-steam.md](phone-patcher-steam.md)). The **screens** are Kotlin with Jetpack Compose
and Material 3 and follow the five steps of [phone-patcher-flow.md](phone-patcher-flow.md); they
reach the engine through one small facade (`Engine.kt`). Versions and patch bundles are described
in [patcher-versions.md](patcher-versions.md). What is stubbed or unverified is listed at the end.

## Build and test

```
python -m k2c patcherapp                                   # dist/k2c-patcher-debug.apk (debuggable test build)
python -m k2c patcherapp --install emulator-5554           # build and install
python -m k2c patcherapp --unit-tests                      # also the app's own unit tests (JVM, no device)
python -m k2c patcherapp --release --out dist/k2c-patcher.apk --patch-key PUBLIC.pem --release-url URL \
    --keystore RELEASE.p12 --key-alias ALIAS                # password from K2C_PATCHER_KEY_PASS, else asked for
python -m k2c patcherapp --release --test-signing         # a release variant with the throwaway key, for tests only
python -m unittest tests.unit.test_patcherapp tests.unit.test_patcherbundle tests.unit.test_patchbundle
python -m k2c.patcherbundle parts                          # once per game version: the parts only a PC can make
python -m k2c.patcherbundle build --abi x86_64             # the tool bundle (programs and one archive)
python -m k2c patcherapp --tools --abi x86_64              # the APK with the build tools inside
python -m k2c patcherapp --depot-list DEPOT --game-version 2.5.3 --steam-manifest STEAM/depotcache/701162_<manifest>.manifest   # k2c/data/depot-<manifest>.json from a copy that matches Steam's manifest
K2C_PATCHER_APP=1 K2C_DEVICE=emulator-5554 python -m unittest tests.integration.test_patcher_app -v
K2C_PATCHER_APP=1 K2C_PATCHER_TOOLS=1 K2C_PATCHER_REAL=1 K2C_DEVICE=emulator-5554 \
    python -m unittest tests.integration.test_patcher_app.RealBuildInTheApp -v    # the real build; needs the game copy in the app
```

**Gradle, without binaries in the repository.** The project is an ordinary Gradle project
(`settings.gradle.kts`, `build.gradle.kts`, `app/build.gradle.kts`), but there is no wrapper jar:
`k2c/patcherapp.py` downloads the pinned Gradle distribution (9.7.0, SHA-256 checked) into the
ignored `tools/gradle/` and runs it with a JDK 17. Android Gradle plugin 9.3.3 (its built-in
Kotlin 2.4.21), Compose `ui` and `foundation` 1.11.2, Material 3 1.4.0, compileSdk and targetSdk
36, minSdk 28, ABIs `arm64-v8a` and `x86_64`. Every artifact Gradle downloads, plugins included,
is checked against `gradle/verification-metadata.xml` (SHA-256; write it anew with
`--write-verification` after changing a version, and read the difference before keeping it).
`gradle.properties` holds Gradle to 2 GB of heap, one worker and no parallel work.

**Builds at once stay apart.** Everything Gradle writes for a build goes into the build's work
folder (`--work`, default `work/patcher-app/`): its build output in `gradle-build/` (the APK under
`app/outputs/apk/`, the JVM tests' results under `app/test-results/`), its project cache in
`gradle-project/` and Kotlin's folder in `gradle-kotlin/`; the throwaway signing key is the work
folder's own (`debug-key/`). The `Build` test of `tests.unit.test_patcherapp` runs a real Gradle
build in a temporary work folder, so it can run while a device test builds and installs from
`work/patcher-app/`. Before this, both wrote to `apps/android-patcher/app/build/`: a unit suite
run during a device test left the device test an APK signed with the unit test's temporary key
(Android then refused the update, `INSTALL_FAILED_UPDATE_INCOMPATIBLE`) or broke Kotlin's
incremental cache (`Incremental compilation failed`, `EOFException`). That was also the cause of
an earlier failure in the wider unit suite that had no explanation then. `BuildsKeptApart` in the
same file checks the folders without running Gradle.

What cannot come from the source tree is laid out by the script in `work/patcher-app/generated/`
and handed to Gradle as `-Pk2c.generated=`: the three small native programs (built with the NDK's
clang) and the tool bundle's programs as `jniLibs/<abi>/lib*.so`, the tool archive and its notices
as assets, and `depot.json` (the expected files of the game copy). The Steam client's libraries
(JavaSteam and what it needs) are the 33 artifacts pinned in `app/steam-libs.json`, taken as
non-transitive dependencies so that nothing arrives that the list does not name.

The debug and the release variant differ in two things: the debug one is debuggable (the test
switches below work only there) and its manifest overlay (`app/src/debug/AndroidManifest.xml`)
exports the service so that tests can start a run without the screen. In the release variant the
service is not exported. The debug variant is signed with a throwaway key under
`work/patcher-app/debug-key/`, never with the key that signs the port. The release variant is
signed with the project's release key: `--keystore` names a PKCS#12 file and `--key-alias` the entry (both
needed); the password comes from the environment variable `K2C_PATCHER_KEY_PASS` or, when that is
unset, from a prompt, and never appears on a command line or in a log (the script checks the file
with `keytool -list` and hands the password to Gradle and keytool through the environment). Without
`--keystore` the release variant is refused, unless `--test-signing` asks for the throwaway key on
purpose. The build's report (printed as JSON when the script ends) names the key used (`release` or `test`), the alias
and the signing certificate's SHA-256. The script makes no release key; it is made separately (docs/release-checklist.md, E). The
release variant is not shrunk (the Steam library finds classes by name).

The launcher icon is an adaptive icon: three layers (background, foreground, monochrome) at five
densities under `app/src/main/res/mipmap-*/`, scaled from the chosen design
(`design/icons/chosen/`). They are the only image files of the app and are listed in
`.k2c-guard-allow`.

## Structure

Under `apps/android-patcher/`:

| File | What it is |
|---|---|
| `settings.gradle.kts`, `build.gradle.kts`, `gradle.properties`, `gradle/verification-metadata.xml` | the Gradle project and the checksums of what it downloads |
| `app/build.gradle.kts` | the app: versions, signing, the generated folder, the pinned Steam libraries |
| `app/src/main/AndroidManifest.xml` | one activity, one foreground service (`specialUse`, not exported), the installer's receiver; `extractNativeLibs="true"` |
| `app/src/debug/AndroidManifest.xml` | the test build's one difference: the service can be started from outside |
| `app/src/main/assets/pipeline.json` | the stages of the real build, as data |
| `app/src/main/assets/pipeline-standin.json` | the list that runs the stand-in tool; the screen tests use it (`pipeline=standin`); its stages that stand for converting and packing name a made-up file per item (`--names 1`), of very different lengths, as the real stages name theirs |
| `app/src/main/assets/device_classes.json`, `estimate.json` | device classes and their limits; the known work of every stage, for the estimate |
| `app/src/main/assets/estimate-standin.json` | the stand-in list's estimate figures (sample 1 s, every stage at its stand-in time) |
| `app/src/main/assets/NOTICES-patcher.txt` | the app's licence and source address, the credit to the Morphe manager, and the third-party libraries of its code (AndroidX, Jetpack Compose, kotlinx, the Steam library and what it needs) with version, licence and home page, each with the copyright lines its own jar, `.aar` or POM states (or marked "unverified" where they state none), the libraries' NOTICE files, and the full text of every licence once (Apache-2.0, MIT, BSD-3-Clause, BSD-2-Clause, 0BSD, and the Bouncy Castle Licence as bcprov states it): the build leaves the jars' own licence files out of the APK, so this file carries them. Written by `python -m k2c.notices --patcher` from `apps/site/design/licences.json` (group `patcher`) and `apps/site/design/patcher-licences.json` (the texts and lines, read from the libraries in Gradle's cache by `python -m k2c.notices --collect-patcher`; the BSD-2-Clause and 0BSD texts, which no library carries, from the SPDX License List in `apps/site/design/licence-texts/`), shown in About |
| `app/src/main/assets/pipeline-phonebuild-test.json` | a stage list for testing the `@phonebuild` command type |
| **Screens (Kotlin)** `app/src/main/kotlin/org/k2c/patcher/` | |
| `MainActivity.kt` | the activity, and `PatcherModel`: which screen is shown, the run as the screens see it, the test switches |
| `Engine.kt` | the facade over the Java engine: start, resume, cancel, the run as plain values, Steam, install, key, log |
| `Vitals.kt` | the technical panel's readings, sampled once a second off the main thread: the tools' memory now and at its peak, free memory, swap, processor use, running compilers, heat, storage, the item rate |
| `Settings.kt` | the player's answers (`Choices`), what is built and installed (`BuildRecord`), version comparison (`Versions`) |
| `ServerCheck.kt` | step 4: the typed address as relay and HTTP address, and the question to `/healthz` |
| `DepotImport.kt` | the "download it yourself" step: a zip or a folder is copied in, every file hashed and compared with `depot.json`; a copy that matches gets the check's record, one taken with "Use anyway" the player's word |
| `Updates.kt` | the version check (`ReleaseCheck`) and patch bundles (`PatchBundle`: signature, manifest, unpacking) |
| `ui/Theme.kt`, `ui/Parts.kt`, `ui/App.kt` | Material 3 themes (system, light, dark, black; the phone's colours on Android 12 and later), shared building blocks, the routing between screens |
| `ui/Progress.kt`, `Waves.kt` | the wavy progress indicators (ring, bar, busy mark) in the style of Material 3's expressive ones, drawn on a canvas (Material 3's own need version 1.5 and Compose 1.12); `Waves` is their geometry, tested on the PC |
| `Sizes.kt` | every size, speed and counter the screens show, in one form: binary units, whole KB and MB, GB with one decimal ("148 MB", "2.9 GB", "0.8 / 2.7 GB", "235 / 1,366") |
| `ui/Flow.kt` | home and steps 1 to 4 |
| `ui/Build.kt` | step 5: before the build, the progress ring, the technical panel, Details (stages and log) |
| `ui/More.kt` | Result, Advanced, About |
| `Wording.kt` | sentences built from numbers: the build time range, the check's "N files differ", counts |
| `app/src/test/kotlin/.../*Test.kt` | unit tests of the rules that need no device (110 on 2026-12-13, one of them skipped on Windows, where an ordinary account cannot make symbolic links), among them `CopyCheckTest` (the game copy's check, its record and the spare place for it, the player's word, the copy's version, when step 3 is ready, which copies may be deleted, what a download that does not match deletes and says, the stage plan after the record) and `DepotDownloadTest` (the download's record across manifests, the prune, its case rule and links) |
| **Engine (Java)** `app/src/main/java/org/k2c/patcher/` | |
| `PatchService.java` | owns a run: foreground notification with progress, wake lock, resume after a kill, cancel; a run can be limited to the download stages (`only`); the plan of a fresh run (which stages are left out, which reads the game copy's record and a patch bundle) is made on the run's worker thread, never on the main thread |
| `Pipeline.java` | the engine: runs each stage's command as a child process, reads its progress, measures it |
| `RunState.java`, `Runs.java` | the run's record (with its kind: `build`, `prepare` or `measure`) and where its files are |
| `StagePlan.java`, `StageInputs.java`, `StageRecord.java` | which stages a run can leave out: each stage's fingerprint, the values of its inputs on this device, and the record of what ran last (`files/stages.json`) |
| `StageDef.java`, `DeviceCheck.java`, `Estimate.java` | readers of the JSON files; the estimate of the time left |
| `LocalDepot.java` | the game copies on the device, the pin they must match (`depot.json`, or the test build's `depot_list`), and which copy a build uses (one that passed the check first) |
| `CopyCheck.java`, `GameVersion.java` | the check of a copy against the pin (full SHA-256 check, its record `.k2c-checked.json`, the player's word `.k2c-use-anyway.json`) and the copy's version for the messages (the assembly's constant, else Info.plist, as `k2c/gameversion.py`); no Android classes |
| `SteamSource.java`, `RealSteamSource.java`, `TokenVault.java` | the Steam sign-in as the screens see it; the kept sign-in, sealed with an Android Keystore key |
| `SteamSignIn.java`, `SteamBackend.java`, `JavaSteamBackend.java` | the sign-in's steps, ownership and download above the wire; the interface to Steam; Steam through JavaSteam |
| `DepotDownload.java`, `Redactor.java` | the download's bookkeeping (resume, verification, free space, a record that never carries a file across manifests, the prune of what the manifests do not list); the only way a line reaches the Steam log |
| `FakeSteamBackend.java` | a made-up Steam for the tests; in the app only the debuggable build can switch it on |
| `SigningKey.java`, `InstallReceiver.java` | the signing key (made on the device, export and import); hands an APK to Android's installer |
| `Tools.java` | the build tools on the device: unpacks the tool archive once, makes the links to the programs, knows every tool's environment (see [phone-patcher-bundle.md](phone-patcher-bundle.md)) |
| `PhoneBuildConfig.java` | writes the run's settings as the build's Python reads them (`files/run/phonebuild.json`); DLC only for a run whose copy came from the Steam sign-in |
| `PatchOverlay.java` | where a downloaded patch bundle lies once it is checked, and whether a build uses it |
| `DebugTool.java` | test build only: runs named tools inside the app from a spec file, without the screen |
| **Beside the app** | |
| `native/k2crun.c`, `k2cdotnet.c`, `standin.c` | the launcher every tool is started through; the starter of .NET programs; the stand-in tool |
| `native/calibrate_sample.cpp` | the C++ file the `calibrate` stage compiles to measure the device |
| `keygen/.../KeyGenEnv.java` | the bundle's key maker without its password on the command line |
| `javatest/.../SteamTests.java` | tests of the Steam side on the PC (not part of the app) |
| `app/steam-libs.json` | the pinned third-party libraries |
| `k2c/patcherapp.py` | the build, and the same data rules in Python for the PC-side tools and tests |
| `k2c/patchbundle.py` | makes, signs and checks patch bundles and writes `release.json` |
| `k2c/data/depot-<manifest>.json` | names, sizes and SHA-256 sums of the files a build reads from the game copy (no content) |

The big files a player may want to see or delete are in a public folder (`Shared.java`):

```
Download/K2C_Patcher/game/                the game copy (2.6 GB); "game-2" after "Download again"
Download/K2C_Patcher/game.import/         a copy the player is bringing, until it is checked and accepted
Download/K2C_Patcher/k2c-port-<v>.apk     the built game, named by "game_version-port_version" of its report
Download/K2C_Patcher/game.k2cweb          the browser file
Download/K2C_Patcher/.nomedia             keeps the game's pictures and sounds out of the media apps
```

Everything else stays in the app's private storage:

```
files/run/state.json     the run's record, rewritten as it goes on
files/run/work/          scratch space of the tools; removed when the run is done or cancelled
files/run/logs/<id>.log  one log per stage; stage-<id>.json (what a build stage measured); estimate.csv;
                         results.log (where the end of a build put its results)
files/out/               the build's output before it moves (k2c-port.apk, game.k2cweb), and
                         k2c-port.json (the build's report, which stays here)
files/stages.json        the fingerprint of every stage that last ended well, and the measured speed
files/keys/              the signing key
files/tools/             the unpacked tool bundle (372 MB)
files/unity/             Unity's parts, fetched once and kept (174 MB for x86_64)
files/patch/current/     a downloaded patch bundle with bundle.zip and bundle.sig, used only while it passes PatchOverlay's check
shared_prefs/storage.xml the game folder's name, and whether this install made it
```

The work folder holds symbolic links (into the game copy and the tools) and the tools are programs:
shared storage has neither links nor the executable bit, so neither moves. The links from the work
folder into `Download/K2C_Patcher/game` work: the link lives in private storage. Android 11 and later
let the app make and read its own files there by path with no permission; a file it did not make
(an earlier install's, or another app's) it cannot read, and cannot replace under the same name.
Checked on the Android 16 emulator (device test 10a): after `adb uninstall` and
a new install the app's own earlier files are unreadable; after an uninstall that keeps the app's
data (`-k`, what Android offers for this app: `hasFragileUserData`) they stay readable. Android 9
and 10 could not be tried here (no such system image was available). The
app then says so (`Shared.hidden`: folders seen, no file readable, not made by this install) and
offers "All files access" (`MANAGE_EXTERNAL_STORAGE`, declared, asked for only then) or "Download
again" into `game-2`. Android 9 and 10 need `WRITE_EXTERNAL_STORAGE` (declared up to API 29, asked
on the Storage screen) and `requestLegacyExternalStorage` for 10; without it everything stays
private (the game copy in `files/depot`, the results in `files/out`). The test switch
`storage_private=1` keeps everything private (the device tests that read files with `run-as` use
it; test 10 uses the public folder).

A finished APK or browser file goes from `files/out` to the public folder through `Shared.publish`:
a rename where it can, else a copy under a `.k2c-move` temporary name that is renamed when it is
complete. Where the public folder cannot be used, the file stays in `files/out`.

The Storage screen (menu, **Storage**; Result, **Free space**) lists the game files (the copy a
build uses), other game copies (an old copy in another of the app's folders, which a build does
not use; listed only once the copy in use has passed the check or was chosen anyway, before that
every copy counts as the game files), the APK, the browser file, a stopped build's work folder, the tools and Unity's parts,
each with its size and a
Delete that first says what it frees and costs (`Storage.kt`). Deleting the game files, the tools or
Unity's parts forgets the records of the stages that made them and of everything built on them, so
the next run makes them again. The signing key is never listed.

## Screens

The wording of every screen is set in [phone-patcher-flow.md](phone-patcher-flow.md); the
texts are short on purpose.

**One look for every screen.** `ui/Theme.kt` holds the colour schemes (light, dark, black, and the
phone's own colours on Android 12 and later), `ui/Parts.kt` the parts every screen is made of, and
`ui/Icons.kt` the icons, drawn in code (no image files). A screen is a top bar (on steps 1 to 5
"Step N of 5" and a bar of five segments), its content, and its buttons at the bottom, which stay
above the navigation bar, the gesture handle and the keyboard. A message that matters is a coloured
box with an icon (information, done, warning, error); a state is a small pill ("Waiting",
"Downloading", "Done", "Failed"). Two buttons side by side stack when the system font is large.
The status bar follows the app's theme, not the system's.

**Home.** One card: the game, its state ("Not built yet", "Building, 37%", "The build stopped",
"Downloading, 12%", "The download stopped", "Up to date", "Patch 0.1.1 available", "DLC
changed", and for a run of both targets with one half finished "Ready to install" or "Browser file
ready"), what is built and what is installed (`GAME-PATCH`), the DLC of the last build ("DLC in
this build: Norse Lands." or "No DLC in this build."; from its report's `owned_dlc`), and when the
account now owns other DLC than that build (a build from Steam), one line such as "Your account
now owns Norse Lands. Build again to add it.", and the next thing to do (Start; Show the build; Show the
download; Resume and Start over; Update, Build again, Install or Install again). **Update** opens step 5
only when no download of the last build's target would run again (`Engine.downloadsReady`, the stage
plan) and the game copy has passed the check or has the player's word to use it anyway (read from
the check's files only, never hashing); otherwise it opens step 3. Step 3 says Done by the same test, and step 5 with a download
missing shows "Some downloads for this build are missing. Step 3 fetches them." and **Go to step 3**:
a build never downloads. A second box appears when a newer patcher
exists, when a newer patch needs a newer patcher ("Patch 0.2.0 needs patcher 0.3.0 or newer. You
have 0.2.0."; the patch is then not downloaded), or, in red with Start, Build again and Update off,
when the release file says this patcher is too old to build ("This patcher is too old. Get patcher
0.3.0 to build; you have 0.2.0."; [patcher-versions.md](patcher-versions.md), "Which patch works
with which patcher"). The menu leads to Advanced, **Details and log**, and About.

1. **What do you want to build?** The Android game, a browser build, or both, and the storage the
   choice needs against what is free (read off the screen's thread; Next waits for it). The
   browser build is offered when the app was built with the browser switch
   (`BuildConfig.BROWSER_TARGET`), which `python -m k2c patcherapp` and `python -m k2c release`
   turn on unless given `--no-browser`. Built without it, "Browser build" and "Both" show "Not in
   this version yet." and cannot be chosen, a stored choice reads as the Android game, and the
   service never starts a run for those targets.
2. **Sign in to Steam.** Account name, password (with a button that shows it), then Steam Guard.
   The keyboard's Next and Go move on and send. "Your password goes to Steam only and is not
   saved." While Steam waits for the approval in the Steam app, the form gives way to "Approve the
   sign-in in your Steam app, or type the code it shows.", the code field and **Cancel sign-in**;
   for a code by e-mail or from the app, the Steam Guard box and the same field. After the sign-in
   the screen shows what the account owns; the sign-in is kept, sealed. Each visit to the step asks
   Steam again what the account owns (`SteamSignIn.ownedNow`: the licence list of the open session,
   which Steam renews after a purchase, else a sign-in with the kept token), with **Check again**
   for another look; a DLC bought or refunded since then shows at once, and `owned.json`, which the
   build reads, is rewritten. When Steam cannot be reached, the last list stays with "Steam could
   not be reached. This is what the account owned at the last check." Not while a run's download
   uses the sign-in (it reads the licences itself). **Sign out** asks first ("Sign out of Steam?"). Below the form: **I want to download it myself.** How the sign-in
   survives leaving the app is in "The Steam sign-in" below.
   - **Download it yourself.** How to open the Steam console on Windows, Mac and Linux, the
     `download_depot 701160 701162 <manifest>` command (each command has a Copy button), where
     Steam puts the folder, and how to bring it over. **Choose zip** opens Android's file picker
     (`OPEN_DOCUMENT`) and reads the zip as a stream; **Choose folder** opens the folder picker
     (`OPEN_DOCUMENT_TREE`) and copies the files one by one. The check belongs to the app, not to
     the screen: it goes on when the player looks elsewhere, and its outcome stands at the top of
     the screen, where the player comes back from the picker. While it runs: "Checking files, 812
     of 1,240". A match: "This is Kingdom Two Crowns 2.5.3. All files match." A copy that is
     something else: "This is not the Mac version of Kingdom Two Crowns." with **Choose again**. A
     copy with other files: "3 files differ from version 2.5.3 and 1 is missing. The build may
     fail, or the game may not work." (singular and plural as the numbers need), **Show files**,
     **Choose again** (the same picker as last time) and **Use anyway**, which asks once more
     ("Build with files that did not pass the check?", with the warning that co-op players with
     the supported version will refuse it) before it accepts and keeps the player's word for that
     copy (`.k2c-use-anyway.json`); the result screen then says that the game was built from a copy
     that did not pass the check. A copy that matched gets the check's record (`.k2c-checked.json`)
     at once, so step 3 does not hash it again. A copy already on the device shows as what it is:
     checked ("Kingdom Two Crowns 2.5.3 is already on this device. All files match."), of another
     version or failed its check, used anyway (these with **Delete it (SIZE)**), or not checked yet
     ("A game copy is on this device. It has not been checked yet: the check runs in step 3.", no
     delete: it may be the right copy). Under an
     accepted copy stands the line: "DLC
     ownership can't be verified this way. You won't be able to access DLC content. To play with
     your DLC, go back and sign in with Steam." A build from such a copy enables no DLC
     (`PhoneBuildConfig`), and there is no list to tick.
3. **Download.** Rows with their own state pill: the game (from Steam, or "The copy you brought to
   this phone."), Unity's engine parts, and, while it happens, unpacking the build tools
   (or checking the browser tools); a running row shows a bar and "812 of 2,800 MB". The Unity
   row carries "These files come from Unity under Unity's terms.", a link to the terms and the
   **I agree** box; Download stays disabled until it is ticked, and that box is the only place that
   records the agreement. Android 13 and later ask for notifications here, at the first Download;
   when they are off the screen says that Android shows no progress meanwhile. The step is a run
   of the engine limited to the download stages. A download that stops shows a red box "Stopped
   at: <the stage>" with the reason and **Details** and **Share log** inside it; the game's row
   says how much is already there ("130 of 2,800 MB already here"), and **Retry** fetches only the
   rest. A failure the connection cannot cause (the Steam library refusing an argument) says "The
   download stopped on an error inside the app. Share the log." instead of blaming the connection,
   and the download does not try the same request again. When there is neither a game copy nor a
   sign-in, the button is **Back to step 2**. The game's row checks the copy against `depot.json`
   ("Checking", "checking the game files 120 / 211") the first time and after any change; a copy
   of another version stops the step with its version and what differs, the button **Back to step
   2**, and **Delete the old copy (SIZE)** and **Build with it anyway** (behind a warning) under the
   reason (phone-patcher-flow.md, "The copy must be the supported version"). The build screen
   shows the same two when a build stops there.
4. **Server.** The relay's address, `k2c.911bob.dev` unless the player hosts their own, and
   **Check** (also the keyboard's Done), which asks the server's `/healthz` and says "Reachable,
   version X." or "No answer from this address." A server that does not answer can still be used;
   the screen says what that means.
5. **Build.** Before: what the build does and how long it takes on this device, the offer of a
   newer patch if there is one, a line about the charger, and a card that asks Android to exempt
   the app from battery limits (it goes away when the player comes back from the setting with the
   exemption given). The time is not shown until it rests on a measurement: when this phone has
   not been measured yet (or the tools changed), opening the step starts a short run of the stages
   `tools` and `calibrate` (kind `measure`) and the line reads "Measuring this phone…" with a bar;
   Start waits for it. Then: "It takes about 10 to 15 minutes on this device." (`Wording.buildTime`:
   0.85 to 1.25 times the estimate when it rests on the sample or on a finished build, 0.5 to 1.6
   times for the device class's guess; whole minutes up to 10, then steps of 5 and 10, half-hours
   above 90 minutes). The build then leaves out `calibrate`, which has just run. On a phone with
   little memory a dialog says so ("The build runs one piece at a time. It can take several
   hours.") and asks to continue. While building: a ring with the overall percentage and the time
   left, its done part a wave that travels while the tools report (so a slow stage still looks
   alive) and lies still when they stop; the stage's name with its step ("7 / 11") and its share
   in pills, a wavy bar for the stage (a gliding wave when the stage has no count), and the item it
   is on (a file name, shortened in the middle) with its counter ("235 / 937") in a slot of fixed
   width, every line one line high so nothing moves as names and figures change; elapsed time
   ("resumed 2×" after Android stopped the app, and "Resuming…" while it starts again); three small
   cards (memory of the tools now and at its peak with a graph of the last minute, processor use
   with the last seconds as columns, storage written); the running stage's last log lines in a card
   of fixed height (a tap opens Details); and the **technical panel**, label above value: free
   memory, swap, compilers running, heat, free storage and the item rate, updated once a second.
   Every size is written one way (`Sizes`). A
   failed stage shows a red box "Stopped at: <the stage>" with the reason (no exit code) and the
   log links, and **Try again**. In a run of both targets a failed stage stops only the stages
   built on it: the other half goes on to its end, in either order. When one half is finished, a
   green box says so ("The Android game is finished and can be installed. Only the browser build
   stopped.", with Install; or "The browser file is finished. Only the Android build stopped."),
   the button reads "Try the browser build again" (or "Try the Android build again") and runs only
   the stages not done, and the end notification names the finished half. **Stop and start over** asks, deletes what was built so far and
   goes back to step 1 with the answers and the downloads kept. The arrow at the top and the
   system's Back both lead home, whose card then says "Building, 37%" and leads back; the build
   goes on in the service. The screen's menu also has **Stop and delete downloads** ("Stop the
   build and delete downloads?"): it stops the run and deletes what was built, the game copy and
   Unity's parts. The notification of a build has no stop button (one tap there must not end an
   hour of work); a download's notification has **Stop**, which keeps what was fetched.

**Details** (from the build, from a failure, from the result, and from the home menu) lists the
stages of the last run with their state, time and peak memory (a stage left out says "Not run:
unchanged since the last build."), says "Nothing has run yet." before any run, and shows the live
log in a monospaced face, with Copy log, Export log and Share log.

**Result.** "Your game is ready." with the DLC it has ("DLC in this build: ..."), a warning when the game was built from a copy
that did not pass the check (`files/out/k2c-copy.json`, written when a build ends), Install (Install again when this version is installed);
Android's own confirmation follows. The first time, a dialog asks to allow installs from this app
and opens the setting; coming back with it allowed goes on with the install without a second tap.
What Android's installer says (installed, cancelled, refused) shows as soon as it says it. Save
file for the browser build (Android's file picker), Home; the signing key with its fingerprint,
why to keep a copy, Export and Import; the log (Details, Export log, Share log); Build again.

**Advanced.** Theme and colours; how generic code is compiled; compilers at once; the version
check (on or off, its address, Check now, the patch in use, remove a downloaded patch); delete
downloads; delete built files (both off while a run goes on).

**About.** Versions, what the app is and is not, the licence, the credit "Inspired by the Morphe
manager. No code of theirs is included." (the feel of the app follows theirs), and the licences of
the build tools inside (`NOTICES-patcher.txt` and the tool bundle's notices).

The run belongs to the service, not to the screen: the app can be closed, and the notification shows
the overall progress. If Android kills the process, it restarts the service, which takes the run up
from `state.json`. Where the app opens: always the home screen. A run that failed, or one whose
process died and the service has not come back for 2 s (the app was force-stopped or crashed, or
the phone restarted: "The build is paused"), is never taken up by the app: the home card offers
**Resume** (the run goes on from where it stopped, on its own screen, with the answers it was started
with) and **Start over**, which first asks "Start over?" ("This deletes the unfinished build and what
it made so far. Your downloads stay.", or for a download "This ends the unfinished download. What was
downloaded so far stays on the phone.") and then opens step 1. After an ordinary kill Android starts
the service again by itself and the run goes on, as before. Only step 5's measurement (a few
seconds) is taken up by the app, on step 5. A tap on a notification opens what it
is about. Coming back to the app from elsewhere never moves the player to another screen. After
Android closed the app, the screens the player had open come back.

### The Steam sign-in

The sign-in of step 2 belongs to the app's model (`SteamLogin.kt`), not to the screen, so going
back, opening "download it myself", turning the phone or switching to the Steam app or the mail
app does not end it. While Steam waits for the player (the approval or a code), a foreground
service (`SignInService`, type `specialUse`) shows "Steam sign-in is open" and keeps the process
alive; a tap on it opens step 2. The app looks for the approval for as long as Steam keeps the
request open, and gives up after 15 minutes with "Steam's sign-in request ran out of time. Sign in
again." If Android closes the app anyway, the next start says on the home screen, and again on
step 2 (the notice's link **Sign in again**), "Android closed the patcher while you were away, so
the sign-in was lost. Sign in again; Steam sends a new request."
Every visit to step 2 reads the kept sign-in again: if a download found it expired (and deleted
it), the screen says "Steam no longer accepts the kept sign-in. Sign in again." instead of showing
a sign-in that is gone. The download signs in again with the kept token whenever the connection of
the sign-in has dropped meanwhile.

### Versions and patch bundles in the app

The patcher is built with a patch version (`k2c/build.py`'s `PORT_VERSION`), the game version it
is for, and the public key patch bundles must be signed with (`--patch-key`; without one the app
accepts no downloaded patch). `python -m k2c.patchbundle make` writes a bundle (`patch.json`,
`parts/`, `k2c/`: the same files the tool archive carries for a patch, a few megabytes), its
detached ECDSA P-256 signature and `release.json`.

The app asks for `release.json` at most once in 24 hours, with the stored ETag, at the address of
Advanced (none is built into the project's builds) and then at `https://SERVER/release.json`, the
server it builds for: a self-hoster's players ask the self-hoster's server; the check sends nothing about the player, is silent when it fails,
and can be switched off. The app reads the release file's canonical form (the one
`apps/site/release.json` and the mod's `VersionRules.cs` use): the patch on offer is
`games["<game version>"]` (`patch`, `protocol`, `min_patcher`, `note`, `bundle` with `url`,
`bytes`, `sha256` (both required for a download), an optional `signature` and `key_id`), the patcher's own update is
`patcher.android.version` (its page `patcher.page`, else `patcher.android.url`), the oldest
patcher still allowed to build `patcher.android.min_version`, else `patcher.min_version`
(`Compat` in `Updates.kt`). A newer patch that this patcher can apply (`min_patcher`) shows on the
home card and in step 5 ("Update and build"). A kept answer counts only when it came from an
address the check asks now; after the server or the release address changed, the next start asks
at once. Update is refused while a build runs, and before any request when the app has no patch
key, when the release file gives no `bundle.bytes` or `bundle.sha256`, or when its `bundle.key_id`
names another key. It downloads at most `bundle.bytes` bytes; the file must have exactly that size
and SHA-256 before anything else happens. Then the signature is verified over the whole file with
the app's key (the release file's signature, else the one at the bundle's address plus `.sig`), and
the bundle is unpacked beside the current patch. Its manifest must name this app's game version, be
a newer patch than the one the app carries (numbers only; `0.2.1-dev` is older than `0.2.1`), need
no newer patcher, speak the app's co-op protocol or a newer one, and name the patch the release file
offers; every file is compared with the manifest. Only then is it put in place
(`files/patch/current`, with `bundle.zip` and `bundle.sig` kept beside the files and `patch.json`
written last). The first use in each process (the app's start, a build) checks the installed bundle
again with the same rule (`PatchOverlay`), the signature and every file's SHA-256 with it: one that
fails is removed, with a line in the Android log saying why, and the app builds with its own patch;
while a build runs it is only not used. A build then reads its `parts` from there and finds its
`k2c` package first on `PYTHONPATH`. The PC patcher takes the same bundle the same way
([patcher-versions.md](patcher-versions.md), "Patch bundles in the PC patcher").

## The pipeline

A stage in `pipeline.json`:

| Key | Meaning |
|---|---|
| `id`, `title` | name in files and on screen |
| `weight` | its share of the overall bar, relative to the other stages of the run |
| `resumable` | whether an interrupted run of it can go on where it stopped |
| `targets` | `android`, `web` or both: which runs include it |
| `needs` | ids of earlier stages whose results it reads |
| `command` | `@tool:<name>` (the program `libk2c<name>.so` in the app's native library directory), `@builtin:<name>` (done by the app, below) or `@phonebuild:<stage>` (a stage of the build's Python), then arguments; `${out}`, `${work}`, `${jobs}`, `${depot}` are filled in |
| `inputs` | what outside the stage list it reads: `game`, `patch`, `tools`, `abi`, `options`, `device` (any other name is refused, by the app and by `patcherapp.load_pipeline`) |
| `outputs` | files the stage leaves that outlast the run (`${files}`, `${unity}`, `${tools}`, `${abi}`, `${depot}` filled in); a stage without `outputs` always runs |

**Running only what changed.** Each stage gets a fingerprint: the SHA-256 of its definition, the
values of its `inputs` on this device, and the fingerprints of the stages it `needs`. The values
(`StageInputs.java`): `game` is where the copy comes from, the pin (the expected copy's version,
manifest and the hash of its list), the copy on the device (its folder, the size and time of its
marker and of its `Info.plist`), the state of its check (`checked`, `anyway` or `unchecked`) and,
for a Steam copy, the owned DLC. The check's own files do not change which copy it is; writing the
record moves the state from `unchecked` to `checked` while `source` runs, and a stage records the
fingerprint its inputs have when it ends, so the next run finds `source` unchanged
(`CopyCheckTest`); `patch` the downloaded patch's version and the SHA-256 of its `patch.json`,
or the one inside the app; `tools` the tool bundle's id and the app's version; `abi`; `options`
the target, relay, generics and DLC; `device` the build fingerprint and memory. A stage that ended
well writes its fingerprint to `files/stages.json`; a stage that starts first forgets its own and
those of every stage built on it. When a run starts (`StagePlan.skippable`), a stage is left out
when it has `outputs`, all of them are there, its fingerprint is the recorded one and no stage it
needs runs. The log then says "not run; nothing it reads has changed since it last ran, and what
it made is still there", the stage counts as done, and neither the bar nor the estimate counts it.
A newer patch therefore re-runs the build's own stages but not `source`, `tools`, `unity` or
`calibrate`. The build's own stages (`patch` ... `sign`) keep their results in the work folder,
which goes after every run, so they have no `outputs` and always run.

The stages of `pipeline.json`, in order:

| Stage | Command | What it does |
|---|---|---|
| `source` | `@builtin:source` | the game copy, checked against `depot.json`: one already on the device that passed (from its record, or a full SHA-256 check), or the download from Steam over it; a copy of another version stops it with exit code 7 (exit code 8: the app has no list) |
| `tools` | `@builtin:tools` | unpacks the tool bundle on first use (a new bundle replaces the old one) and makes the links to the programs |
| `unity` | `@builtin:unity` | `python -m k2c.unityfetch ensure --out files/unity --abi <abi>`: checks Unity's parts against the list of expected sums the bundle carries and fetches what is missing from Unity. It refuses (exit code 6) until the player has agreed in the consent dialog; with the parts already there it needs neither consent nor network |
| `calibrate` | `@builtin:calibrate` | compiles the sample file three times and keeps the best time: the device's speed for the estimate |
| `patch` ... `sign` | `@phonebuild:<stage>` | the ten stages of [phone-patcher-build.md](phone-patcher-build.md): `patch`, `link-managed`, `convert`, `compile` (resumable), `link-native`, `shaders`, `data`, `java`, `package`, `sign`. The app makes its signing key before `sign` |
| `finish` | `@builtin:finish` | names the signed APK `files/out/k2c-port.apk` and its report `k2c-port.json`, then moves the APK to `Download/K2C_Patcher/k2c-port-<version>.apk` (older ones there are deleted first); the result screen installs that file through `PackageInstaller` |
| `webtools` | `@builtin:webtools` | browser targets only, in step 3 after `unity`: `python -m k2c.webtools ensure` links node and wasm-opt and starts each once to check that its libraries load (phone-patcher-bundle.md) |
| `web-patch` ... `web-bundle` | `@phoneweb:<stage>` | the eleven stages of [phone-patcher-web.md](phone-patcher-web.md), after `finish` in a run of both; `web-bundle` leaves `files/out/game.k2cweb`, which the end of the run moves to `Download/K2C_Patcher/game.k2cweb` |

`tools` comes before `unity` because the fetch runs under the bundled Python. The game is built
for the device's own ABI; a test switch (`abi`) chooses the other one.

Android lets an app run programs only from its installed native library directory, so tools are
shipped as `lib/<abi>/lib*.so` and the manifest keeps `extractNativeLibs="true"`. Every tool is
started through `libk2crun.so`, which asks the kernel to kill the tool when the app's process dies,
prints the tool's process id and then becomes the tool.

**Protocol** (the tool's standard output, one line each; standard error is merged in):

```
@pid <n>                            printed by the launcher
@progress <done> <total> <text>     total 0: one long step without counts
```

Every other line goes to the stage's log. Exit code 0 is success. `k2c/nativebuild.py` and the other
real tools print the same `@progress` lines (`patcherapp.progress_line`, `patcherapp.parse_progress`).

**Environment of a tool:** `K2C_JOBS`, `K2C_DEVICE_CLASS`, `K2C_DISK_BACKED_HEAP` (0 or 1),
`K2C_CONVERT_HEAP_MB`, `K2C_WORK`, `K2C_OUT`, `K2C_RESUME_DONE` (items an interrupted run of this
stage had reached), `TMPDIR` and `HOME` (the work folder), `LD_LIBRARY_PATH` (the native library
directory).

**Stages of the build's Python.** `@phonebuild:<stage>` runs
`libk2cpython.so -m k2c.phonebuild stage <stage> --config files/run/phonebuild.json` under the bundled
Python, with Python's environment from the tool bundle and the signing key's password in
`K2C_KS_PASS` (never in the file or on the command line). The settings file is written anew before
every such stage (`PhoneBuildConfig.java`): the game copy, Unity's parts (`files/unity`), the tool
folders, the shipped parts (a downloaded patch's, when one is in place), the work and output folders,
the ABI, the owned DLC from `files/steam/owned.json` (only for a run whose copy came from the Steam
sign-in; a copy the player brought enables none; no switch or list can add any), `use_anyway` (true
only when the copy did not pass the app's check and the player chose to build with it; the build
stops on a copy of another game version unless it is true), the relay, and from the device class the job count, the memory the
compilers may use (reported memory less 2.5 GB), the low-memory flag and "full" generics. One stage
per call; exit code 0 is success; a killed resumable stage is called again with `K2C_RESUME_DONE`.
`@builtin:tools` unpacks the tool bundle and must come before the first such stage. After each
stage the app copies the stage's own record (`work/stages/<id>.json`: seconds, peak memory of its
process tree, bytes written, least free storage) to `logs/stage-<id>.json` and shows that peak.
Intermediate files are deleted as soon as no later stage reads them (`keep_intermediates` is
off), and the work folder goes when the run is done. `pipeline-phonebuild-test.json` runs the
same command type against the stand-in `k2c.phonebuild` of the bundle.

**Saving and resuming.** The record is written after every stage, and during a stage every 25 items
or 5 seconds. After a kill, stages that were done stay done; the interrupted stage is started again,
with `K2C_RESUME_DONE` set if it is resumable. A tool left running by a dead process is stopped
first. Each stage records its time, its start count and the peak memory of its tool (`VmHWM`, read
once a second).

## The estimate of the time left

`estimate.json` holds the known work of every stage, measured on the reference device, and a
kind per stage; `Estimate.java` scales it by the device's **factor**:

| Kind | Time on this device |
|---|---|
| `cpu` | reference seconds x factor |
| `parallel` (the compile) | reference processor-seconds x factor / (compilers at once x 0.9) |
| `io` | reference seconds x (1 + (factor - 1) x 0.5) |
| `fixed` | reference seconds |

The factor comes from the best source there is at the moment:

1. **before the measurement:** the device class's guess (`class_factor`);
2. **after the `calibrate` stage:** the best of three compiles of the sample file, over the
   reference device's time for the same file (`reference.sample_ms`);
3. **once processor-bound stages are done** (at least 20 reference seconds of them): what those
   stages really took over what the reference says, which also carries heat and other load.

A running stage counts by its own progress (`done / total`). The stage figures with full generic
sharing (`s_full`, `cpu_s_full`) are used unless the run chose default generics. Every few
seconds the app appends a line to `logs/estimate.csv`
(`active_ms, overall, left_ms, factor, factor_from, stage, done, total`), which is how the
accuracy below was measured. Stages a run leaves out count nothing. A stage list has its own
figures (`estimate-<name>.json`; the stand-in list's are `estimate-standin.json`); a list without
figures shows no time.

The factor outlasts the run in `files/stages.json`: the sample's after `calibrate`, and after a
finished build the factor from its stages, so the next estimate on step 5 rests on this phone's
last build. The record goes with the tools' or the device's fingerprint (`calibrate` reads both).

## Device classes

`device_classes.json`, read by the app and by `patcherapp.device_class()`. Memory is what the device
reports (a "4 GB" phone reports about 3.7 GB). These are proposals until measured on phones.

| Class | Reported memory | Compilers at once (at most) | Big single steps | Converter heap | Warning |
|---|---|---|---|---|---|
| low-end | up to 4.5 GB (phones sold as 4 GB or less) | 3 | keep their memory on storage | 1024 MB | yes: "is slow here and can take several hours" |
| mid-range | up to 8.5 GB (6 and 8 GB phones) | 6 | in memory | 2048 MB | no |
| high-end | above | 8 | in memory | 4096 MB | no |

Jobs are the smallest of: the class's limit, the cores minus one, and what the memory pays for after
a reserve: `floor((memory - 2.5 GB) / 0.35 GB)`, at least 1. One compiler needs 0.11 GiB (median)
to 0.22 GiB (99 of 100 files) on this game's code, and the build's driver holds a file back while
the running compilers' estimated need is over the budget; 0.35 GB a job leaves room for that. The
three emulator profiles give 3, 5 and 7 jobs. Free storage asked for: 14 GB for the Android game.

The emulator profiles used for testing (`test_patcher` started with `-memory` and `-cores`):
low 4096 MB and 4 cores, mid 8192 MB and 6 cores, high 12288 MB and 8 cores.

## The signing key

Made on the device when the first APK is signed: RSA 2048 with a self-signed certificate (written by
hand in DER, the platform has no public certificate builder), kept as PKCS#12 in `files/keys/`. An
exported file is PKCS#12 locked with a password the player chooses (at least 8 characters); import
replaces the key on the device. The result screen shows the certificate's SHA-256.

## Measured: the whole build inside the app

Emulator `test_patcher` (Android 16, x86_64, Play image, no root), game 2.5.0, target x86_64, full
generic sharing unless noted. The figures are kept as measurements of the build's work. The run is started from the app (the test build's
service takes the start without the screen); the game copy was in `files/depot` beforehand.

### Low-end profile (4 GB, 4 cores: class low, 3 compilers at once)

All 15 stages in one go, **517 s (8 min 37 s)**, no resume. The APK (3,020,787,889 bytes, signature
schemes v2 and v3 verified) was then installed **from the app through `PackageInstaller`**: handed
to Android after 46 s, Android's confirmation tapped, installed after 71 s
(`installerPackageName=org.k2c.patcher`). The play part of the `device` suite passed on it (start by
touch, five nights, save, kill, continue: 287 s, no crash).

| Stage | Seconds | Peak memory of its processes | Written |
|---|---:|---:|---:|
| `source` | 0 | | |
| `tools` (unpacking a new bundle) | 13 | | 372 MB |
| `unity` (check; 33 small files fetched from Unity) | 9 | 60 MiB | |
| `calibrate` (best of three: 3,882 ms) | 12 | 319 MiB | |
| `patch` | 10 | 401 MiB | 15 MiB |
| `link-managed` | 25 | 917 MiB | 62 MiB |
| `convert` | 57 | 2,400 MiB | 702 MiB |
| `compile` | 271 | 795 MiB | 292 MiB |
| `link-native` | 2 | 724 MiB | 94 MiB |
| `shaders` | 30 | 603 MiB | 2 MiB |
| `data` | 2 | 348 MiB | 305 MiB |
| `java` | 5 | 188 MiB | |
| `package` | 29 | 26 MiB | 2,881 MiB |
| `sign` | 52 | 211 MiB | 2,881 MiB |
| `finish` | 0 | | |

Peak memory of the run: 2,400 MiB (the converter). Lowest `MemAvailable` on the device 127 MiB, swap
left 1,689 MiB. **Storage inside the app's sandbox:** the run's folders (`files/run`, `files/out`)
peaked at 5.81 GiB during `sign` (the unsigned and the signed APK side by side); with the game copy
(2.60 GiB), Unity's parts (0.16) and the tools (0.36) that is **8.93 GiB**. The result alone is
2.8 GiB, and installing it needs that much again outside the sandbox.

**With the public folder** (2026-12-08, the same low profile, own files in
`Download/K2C_Patcher/game`, the PC busy with other builds): 672 s of building (0:11:12 on the result
screen); a build of the version just before, on the same day and PC, took 723 s. Stage seconds: patch
14, link-managed 28, convert 79, compile 311, link-native 2, shaders 35, data 3, java 5, package 61,
sign 103, finish 32. Only `finish` is new work: 32 s to copy the 2.8 GiB APK into
`Download/K2C_Patcher` (a rename cannot cross into shared storage). Peak memory 2,431 MiB (convert).
Free storage on the device fell by at most 5.78 GiB below what it was after the game copy was in
place, which includes Unity's parts and the tools unpacked on step 3; with the game copy that is
about 8.4 GiB in all. The total is about what it was before; what changes is where it is: 2.6 GiB of
game copy and the 2.8 GiB result are now in a folder the player sees and can empty. The APK was
installed (130 s) and the game started to its campaign picker.

### The three profiles

One clean build each, full generic sharing. The low run is the one above; the mid and high runs
used the final estimate data. The emulator reports 6 cores for the high profile although it was
started with `-cores 8`, so mid and high ran the same five compilers; the high run was made while
the PC had 2.6 GB of commit left, which is the likely reason it is slower than mid.

| | low (4 GB, 4 cores) | mid (8 GB, 6 cores) | high (12 GB, 6 cores reported) |
|---|---:|---:|---:|
| device class, compilers at once | low, 3 | mid, 5 | high, 5 |
| `tools` / `unity` / `calibrate` | 13 / 9 / 12 s | 16 / 1 / 15 s | 16 / 10 / 19 s |
| `patch` / `link-managed` | 10 / 25 s | 11 / 25 s | 12 / 30 s |
| `convert` | 57 s | 53 s | 67 s |
| `compile` / `link-native` | 271 / 2 s | 170 / 1 s | 173 / 2 s |
| `shaders` / `data` / `java` | 30 / 2 / 5 s | 27 / 2 / 4 s | 29 / 2 / 5 s |
| `package` / `sign` | 29 / 52 s | 44 / 66 s | 50 / 68 s |
| **total** | **517 s** | **435 s** | **482 s** |
| peak memory (the converter) | 2,400 MiB | 2,605 MiB | 2,545 MiB |
| peak memory during `compile` | 795 MiB | 1,390 MiB | 1,348 MiB |
| lowest `MemAvailable` on the device | 127 MiB | 3,818 MiB | 7,634 MiB |
| peak storage in the sandbox | 8.93 GiB | 8.90 GiB | 8.95 GiB |
| estimate at 10 % / 50 % / 90 % of the run | see below | -7 % / -3 % / -3 % | +5 % / +5 % / -3 % |

Only the low run's APK was installed and played.

### Kill and resume

A second low-profile build, default generics, with the app killed twice (`kill -9` of its process):

| Killed | What happened |
|---|---|
| 38 s into `convert` (not resumable) | Android started the service again; the app took the run up from `state.json` 3 s later, by itself. `convert` ran again from the start: 176 s, 2,585 MiB |
| in `compile` at 484 of 1,363 files | back by itself after 3 s; the stage's second attempt ("from item 484") found the objects of the first and compiled the 877 that were missing in 165 s |

The run finished: 866 s of building (916 s by the clock), APK 3,083,165,873 bytes, both signature
schemes verified. This APK was not installed. With default generics the converter left the device
with no available memory and 527 MiB of swap, which is why full sharing stays the default on the
low class.

**Unity's parts only from the fetcher.** Before this run `files/unity` was deleted, so the `unity`
stage fetched everything inside the app (through a local mirror of Unity's download folder, so
that reruns cost Unity nothing): 51.1 MB in 17 requests, 24 s, 61 MiB, 2,419 files for one ABI. In
the first low run the stage had fetched the 33 small files straight from Unity (9 s).

### Accuracy of the estimate

How far the predicted total (time so far plus "time left") was from the real one, read from
`logs/estimate.csv`:

| Run | at 10 % | at 50 % | at 90 % |
|---|---:|---:|---:|
| low, first run, **before** the reference figures were set (sample time a placeholder, a running stage timed by its counter) | +108 % | +82 % | +6 % |
| low, the same run replayed with the final figures and rule (they were set from this run, so this is no test) | 0 % | +8 % | 0 % |
| low, the run with two kills, live | +8 % | +11 % | -1 % |
| mid, live | -7 % | -3 % | -3 % |
| high, live | +5 % | +5 % | -3 % |
| low, a later clean run (556 s; started by the integration test), live | -12 % | -5 % | -5 % |
| low, the run after that, on a PC that was busy with something else: every stage about 1.6 times slower (818 s), live | -4 % | -6 % | -4 % |

Before the sample has been compiled (the first 30 s or so) the estimate is the class's guess, which
is made for phones and is several times too long on this emulator (+97 % to +512 %). The last row
shows what the third source of the factor is for: the sample said 1.07, the stages that had
finished said 1.65, and the estimate followed them. All of this is one emulator on one PC: whether
the sample predicts a phone's build as well is not known.

### A fault these runs found

When a build ended, the app removed its work folder with a delete that followed symbolic links.
The work folder links to Unity's `libil2cpp` and `external` folders and to the compiler's header
folder, so every finished build emptied those: the next build then had Unity's sources fetched
again (the checksum check of the `unity` stage noticed and repaired it) and stopped in `calibrate`,
because clang had lost its headers. `Runs.delete` now removes a link and never follows it. Checked
after the high-profile build and after two more builds in a row on the low profile, each started
from the finished state of the one before without unpacking the tools again: clang's header folder
(245 entries), the tool folder (4,043 files) and Unity's parts (2,419 files) were complete each time.

### The same build, started from the screens

One run on the low-end profile, driven by touch from the home card to the installed game
with the test
build that carries the tools (112.4 MB for one ABI):

- **Step 2, own files.** The PC's depot folder zipped as a player would (262 files, 2.93 GB) and
  put into the app's storage; the app copied in the 211 files a build reads and hashed them against
  `depot.json` in 45 s: "This is Kingdom Two Crowns 2.5.0. All files match."
- **Step 3.** The box ticked on the screen, then Download: tools unpacked and Unity's parts fetched
  through the local mirror in 41 s.
- **Step 4.** The address of a stand-in on the PC typed in; Check answered "Reachable, version stand-in."
- **Step 5.** The screen said "This turns the game's code into an app for this phone. It takes about 48 min on this device." That is the guess for a low-end phone before anything
  is measured, and this emulator runs on desktop cores; once the build ran, the ring said "about
  8 min left" at 12 %. The warning for a phone with little memory was shown and confirmed. The
  build took **667 s** (11 min 7 s), no resume; stage seconds: calibrate 17, patch 11, link-managed 26, convert 72, compile 406, link-native 3, shaders 32, data 3, java 5, package 24, sign 67. The compile
  stage took 406 s against 271 s in the run above: the screen was read and photographed during
  it. The technical panel read, in the compile stage: "524 MB now · 2,401 MB peak · 1,934 MB free", processor 74 % of 4 cores, 3 compilers running of 3. APK 3,020,787,889 bytes,
  the same size as the run above.
- **Result.** "Your game is ready." Install handed the APK to Android after 65 s; Android's
  confirmation was tapped; installed after 90 s (`installerPackageName=org.k2c.patcher`, signature scheme 3). The home card then read:
  "Up to date", "Built 2.5.0-0.1.0 on Dec 8, 2026", "Installed 0.1.0".
- **Play.** The play part of the `device` suite on that game: PASS in 258 s (27 of 27 touch steps, five nights, save, kill, continue, no crash).

### Again from the reorganised tree (2026-12-08)

The same walk on the same profile, with every shipped part remade from the tree after the folders
moved (tool bundle, parts, patch tool, shell; test build 112.5 MB), base game, no DLC.

- **Step 2, own files.** "This is Kingdom Two Crowns 2.5.0. All files match." after 55 s.
- **Step 3.** Nothing was fetched before the box was ticked; then 39 s.
- **Step 5.** The screen now measures first ("Measuring this phone…", 15 s) and then said "It takes
  about 7 to 15 minutes on this device." The build took **665 s**, no resume; stage seconds:
  patch 11, link-managed 25, convert 79, compile 344, link-native 3, shaders 34, data 3, java 5,
  package 61, sign 97. Peak memory 2,255 MiB (convert); the panel showed "2,249 MB peak". APK
  3,021,169,168 bytes.
- **Result.** Handed to Android after 105 s, installed after 124 s. The home card then read
  "Installed 2.5.0-0.1.0".
- **Play.** PASS in 222 s (27 of 27 touch steps, day 1 to 6, save, kill, continue, no crash). The
  build's report and the running game both say: no DLC.

### A real phone (trial build 3, 2026-12-08)

The first whole build on a phone: a test phone, arm64, 15 GB of memory, class high, 7 compilers at
once, figures from its exported log. The Android half ended well in **376 s** of active time
(about 6 min 16 s): patch 4, link-managed 16, convert 61 (peak 2.67 GiB), compile 216 (1,058
files), link-native 3, shaders 46, data 4, java 3, package 4, sign 19. APK 2.81 GiB. That is faster
than the low-end emulator profile (517 to 665 s) in every stage but the shaders: the phone's storage
makes package and sign (2.8 GB written twice) about seven and three times faster than the
emulator's disk image. The browser half of that run ("Both") failed (exit 7): that version had no
browser stages. A run with both outputs now keeps the half that finished.

### The browser build and "Both" (emulator, low-end profile, 2026-12-08)

One browser build by touch: 767 s, `game.k2cweb` 1,687,848,544 bytes in `Download/K2C_Patcher/`,
peak 2,511 MiB (`web-data`), 3.9 GiB of storage at the build's peak; the file passes the PC's
bundle, site and web play tests. Then one run of "Both" by touch: 1,459 s (Android half 638 s, browser half 803 s), both results in `Download/K2C_Patcher/`, 6.8 GiB of storage at the build's peak. Install from the result screen: Android's installer took it in 80 s (`versionName` 2.5.0-0.1.0, x86_64); the game started to its campaign choice (`PortActivity`, Unity's log running, the DLC campaigns locked: no DLC on the own-files route). Figures per stage are in
[phone-patcher-web.md](phone-patcher-web.md).

## What is stubbed or not verified

- **The browser target** was built inside the app on the x86_64 emulator only (above), never on an
  arm64 phone; what else is not proven for it is listed in phone-patcher-web.md.
- **Steam sign-in and download** were tested with a real account on a real phone
  (2026-12-10; the steps are in [phone-patcher-steam.md](phone-patcher-steam.md)). The
  automated tests drive the screens against the made-up Steam of the test build.
- **Update re-runs only what changed, but that is little.** A patch-only update leaves out
  `source`, `tools`, `unity` and `calibrate` (the device test checks it with the stand-in list);
  the ten stages of the build itself always run, because their results live in the work folder,
  which goes after every run. Keeping them between runs would cost several GB of storage.
- **The pickers** are driven by the device test with a made-up copy (a zip and a folder in
  Downloads, checked against a made-up hash list through the debug switch `depot_list`), never
  with the real game: the real copy's check runs through `import_zip`, which feeds the same code
  a file path.
- **Not driven by a test:** the battery card's system dialog, the link to Unity's terms, the theme
  choice other than light and dark by the system setting.
- **The release variant** was built and its manifest read (the service is not exported and the
  app is not debuggable); it was not installed or run. `k2c/patcherapp.py` signs it with the
  release PKCS#12 key (above); that key is not made, so only the refusal and the option parsing are
  tested.
- **The version check's first address is empty** in the project's builds
  (patcher-versions.md, "The version check"): the app asks only `https://SERVER/release.json`
  unless a release address is typed on Advanced. The game's own notice of a new patch is the mod's
  work and is not part of the patcher.
- **A real kill in the real build** was not repeated from the new screens: kill and resume is
  proven for the engine with the real build (above) and for the new screens with the stand-in
  list (the device test kills the app in the stand-in convert stage and again in the compile
  stage; each time Android restarts the service by itself, the build goes on, the reopened app
  and the home card show it, and only one tool process is left).
- **Only the low profile** was run from the new screens.
- **arm64** was never run: the emulator is x86_64. The `abi` switch and the arm64 bundle exist.
- **The stand-in tool** and its stage list remain for the screen tests only.
- The stored key's password lies beside it in private storage; sealing it with an Android Keystore
  key, as the port does for its device token, is not done.
- Times on phones are unknown: every figure here is from an emulator on desktop processor cores.

Test switches (intent extras of `MainActivity`): `auto=1` starts a build at once, `target`,
`source`, `screen` (open this screen: `home`, `target`, `signin`, `manual`, `download`, `server`,
`build`, `details`, `result`, `advanced`, `about`), `fake_speed` (multiplies the stand-in's
durations), `fail_stage` and `fail_at` (one failure), `fake_ram_gib` (another device class),
`hold_still` (seconds the screens draw nothing that moves, so `uiautomator dump` finds them idle),
`steam_fake` (1: the made-up Steam of `FakeSteamBackend`, debuggable build only; 0: the real one
again; either way a kept sign-in is deleted; the account name typed chooses what the made-up Steam
does, listed at the top of `FakeSteamBackend.java`: `wrong`, `guard`, `email`, `approve`,
`slowapprove` (the approval a minute later, to leave the app meanwhile), `cut` and `broken` (a
download that stops), `offline`, `throttled`, `notowned`), `steam_probe` (1: connect to the real Steam as
nobody and write the game's public facts to `files/steam/probe.json`), `pipeline` (the stage list
`pipeline-<name>.json` instead of `pipeline.json`; `-` goes back), `phonebuild_fake` (1: the
bundle's stand-in build module), `relay`, `generics` (`full` or `default`), `abi` (build for the other ABI),
`unity_consent` (1: as if the player had ticked the box, for runs started without the screen),
`unity_mirror` (another address for Unity's installers), `release_url` (where `release.json` is
asked for; `-` for nowhere), `import_zip` (a zip in the app's own storage that the "download it
yourself" step takes as if it had been picked), `depot_list` (the path of a hash list the app can
read, which the copy check of step 2 and of the source stage uses instead of `depot.json`, or
`fake-steam` for the list of the made-up Steam's depot; the picker test puts one for its made-up
copy in the app's storage, and the screen tests one for the skeleton copy they build from).
`pipeline`, `phonebuild_fake`, `abi`, `unity_consent`, `unity_mirror`, `steam_fake`,
`release_url`, `import_zip` and `depot_list` are honoured by the debuggable build only. No switch
enables DLC: a test run gets DLC only from the made-up Steam's licence list, through the sign-in. The screens' Compose test tags are exposed as resource ids, which is how
the device test finds a button or reads a line. The screen tests name the stand-in list
(`pipeline=standin`). The test build's service also takes the build's switches with
`am start-foreground-service ... -a org.k2c.patcher.action.START` and runs tool specs with
`-a org.k2c.patcher.action.DEBUG_TOOL`, so tests need no screen.
