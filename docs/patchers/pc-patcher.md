# The PC patcher

The aim: a desktop patcher a player downloads and
runs with nothing else installed (no Unity, no Android SDK, no JDK, no .NET SDK, no Python) that makes
the Android APK and the browser build (`game.k2cweb`) from the player's own Steam copy.

It is the phone's pipeline run on a desktop. `k2c/phonebuild.py` (stages and contract in
[phone-patcher-build.md](phone-patcher-build.md)) already needs none of those installs: the mod is
prebuilt on our side, the patch step is our own tool, Unity's tools run on a plain .NET runtime, the
compile driver is ours, the Java side needs a compiler and a dexer as jars. `k2c/pcpatcher.py` is the
front end and `k2c/pctools.py` gets desktop builds of the same tools. Neither edits the phone build or
the developer's build (`python -m k2c build`), which stays what it is.

Windows x64 is built and tested. Linux x64 is built and tested for the APK ("Linux x64" below);
macOS is described under "macOS (not built)"; nothing was built for it.

## What the player downloads, and what the patcher fetches

**The patcher itself: 67 MB as a zip, 159 MB unpacked** (66,634,110 and 158,548,086 bytes,
2,378 files; measured 2026-12-09 on the release file after the window became a front end of the
console program; before that 73.6 and 155.6 MB with the same parts, 75 and 153 MB on 2026-12-08,
62 and 135 MB before the window, 58 and 121 MB before the browser parts).

| Part | Size | What |
|---|---:|---|
| `K2C_Patcher_cli.exe`, `K2C_Patcher_gui.exe` and `_internal/` | 77 MB (30 MB in the zip) | the two programs (0.40 MB each, 0.24 and 0.26 MB in the zip: PyInstaller's starter and the entry script; the code is in `_internal/`) and what they share: Python 3.14 with tkinter (9 MB) for the window, the pipeline's packages (UnityPy, lz4, texture2ddecoder; for the browser build the ASTC encoder; no FMOD: `fmod_toolkit` and `pyfmodex`, which UnityPy's audio export imports, are left out, and the packaging refuses a folder with an FMOD file in it), the `k2c` package, all the Python code as `.pyc` files. Made with PyInstaller 6.22 (one folder; "Packaging" below). Before the split each `.exe` was 7.6 MB (7.4 MB in the zip) with its own copy of the code: the programs took 73.8 MB unpacked and 37.4 MB in the zip, now 76.7 and 30.4 MB (uncompressed `.pyc` files are larger on disk than the archive was, and smaller in the zip than two archives) |
| `parts/phonepatch/` | 71 MB | the patch tool, published self-contained for win-x64 (it brings its own .NET runtime) |
| `parts/lib/` | 4.7 MB | `libk2c_rtc.so` for arm64-v8a and x86_64 (direct connections) |
| `parts/mod/` | 0.4 MB | the prebuilt mod for game 2.5.3 and the patch plans |
| `parts/web/` | 0.75 MB | the browser build's own: the mod prebuilt for `K2CTarget=web` against the WebGL player's engine assemblies (`mod/`, with the same plans), the port's JavaScript libraries (`lib/`: four `.jslib`, one `.jspre`) and the game page (`page/`) |
| `parts/java/`, `shell.apk`, `apk/` | 0.2 MB | the port's own classes as dex, the key maker, the manifest and resources, the licence notices |
| `parts/unity-manifest.json`, `parts/game-2.5.3.json` | 0.5 MB | expected sums of Unity's files and of the game's files (names and hashes only) |

The parts are made on our side by `python -m k2c.pcpatcher parts --out <folder> --tools <folder>` (it
needs the developer's tools: the .NET SDK, a JDK, aapt2, and the game copy; it builds the mod and the
patch tool from copies of the sources so the checkout's own build folders are not touched). The mod and
the patch tool are compiled without debug information and the direct-connection library with its
folders mapped (`-ffile-prefix-map`), so no part names a folder of the PC that made it; `k2c release`
and `k2c.patchbundle` refuse files that do (`k2c/buildpaths.py`).

**Fetched on first run: 229 MB, about 30 seconds on this connection, 0.57 GB on disk.** Nothing is
installed; everything lands in the patcher's own folder (`%LOCALAPPDATA%\k2c-patcher\tools`).

| Tool | From | Downloaded | Kept | Licence |
|---|---|---:|---:|---|
| clang, lld, the Android sysroot for API 25, the compiler runtime, `glslc` | Google's NDK r27c, `android-ndk-r27c-windows.zip` (781.5 MB), **by byte range** | 85.9 MB in 16 requests | 250 MB, 2,896 files | Android SDK licence; the files themselves Apache-2.0 with LLVM exception, BSD, MIT |
| `d8.jar`, `apksigner.jar` | Android build-tools 36, `build-tools_r36_windows.zip` (58.7 MB), by byte range | 14.8 MB | 19 MB | Android SDK licence; both Apache-2.0 |
| `android.jar` | platform 36, `platform-36_r02.zip` (65.9 MB), by byte range | 26.9 MB | 27 MB | Android SDK licence |
| a Java runtime | Eclipse Temurin 17.0.21.1+2 JRE, the zip from Adoptium's GitHub release | 43.9 MB | 126 MB | GPL-2.0 with Classpath exception |
| the Eclipse Java compiler 4.6.1 | Maven Central | 2.4 MB | 2.4 MB | EPL-1.0 |
| Unity's parts for arm64 | Unity's two installers, by byte range (`k2c.unityfetch`) | 49.8 MB | 147 MB | Unity's terms |
| the Windows runtime of Unity's tools and the small files around them | Unity's editor installer, by byte range (`pctools.fetch_unity_host_runtime`) | 5.8 MB | 10 MB | Unity's terms |

How the byte-range fetch works: Google's archives are ordinary zip files on a server that answers
range requests. The table of contents at the end is read first (1.2 MB for the NDK), then only the
ranges of the wanted members, neighbours in one request. No archive is ever stored. Each package is
pinned three ways: the address, the archive's size, and a SHA-256 over the wanted members' names,
sizes and CRC-32 as the archive lists them; each member's bytes are checked against its CRC-32 as it
is unpacked. On this PC all 2,896 NDK files, both jars and `android.jar` came out byte-identical to
the installed SDK's copies. The whole downloads (JRE, ecj) are checked against a pinned SHA-256.

A second run downloads nothing: each package's folder records what it holds.

**For the browser build: 232 MB on first run, 0.82 GB on disk** (measured, `--target web` from an
empty patcher folder). Nothing from Google is fetched for it.

| Tool | From | Downloaded | Kept | Licence |
|---|---|---:|---:|---|
| Unity's tools (`il2cpp`, `UnityLinker`, `libil2cpp`), as for the APK | Unity's editor installer, by byte range | 36.6 MB | 0.1 GB | Unity's terms |
| the WebGL player's engine archives, JavaScript libraries, engine assemblies and default resources; Unity's Emscripten 3.1.39 for Windows (clang 17, `wasm-ld`, `llvm-objcopy`, node, Python 3.7, `wasm-opt`, the Emscripten driver and its prebuilt system libraries); `InternalCallRegistrationWriter` | Unity's WebGL Build Support installer (952 MB), by byte range: 2,073 of its 14,578 files, checked against `k2c/data/unity-manifest-webgl-6000.3.8f1.json`; the writer from the editor installer | 155.2 MB | 579 MB | Unity's terms; Emscripten, LLVM, node, Python and binaryen under their own licences (their notices come with them) |
| the Windows runtime of Unity's tools | Unity's editor installer, as for the APK | 4.9 MB | 10 MB | Unity's terms |
| an audio encoder | FFmpeg 8.1, gyan.dev's essentials build, `ffmpeg-8.1-essentials_build.zip` (108.8 MB) from the publisher's GitHub release, by byte range: `bin/ffmpeg.exe`, `LICENSE`, `README.txt` | 35.5 MB | 97 MB | GPL-3.0 |

With `--target both` the APK's tools and the browser build's share the folder: Unity's tools and
their Windows runtime are fetched once, so the second target downloads only the WebGL parts and
the encoder ("`--target both`" below).

### Why no .NET download, and no .NET SDK

Unity's `il2cpp` and `UnityLinker` are .NET 8 programs. Unity's Windows editor installer carries
the .NET runtime they run on, in the same folder. `k2c.unityfetch` leaves those files out (a phone
cannot use them); the PC patcher fetches the ten it needs (`UnityLinker.exe`, `il2cpp.exe`,
`coreclr.dll`, `clrjit.dll` and six more, 4.8 MB) and runs Unity's tools exactly as Unity ships
them. The patch tool is ours and brings its own runtime.

### Why the NDK and not a smaller clang

The build needs four things that belong together: a clang that targets Android, lld, the NDK's
sysroot (bionic's headers, the C++ runtime archives, the API-25 start files and stubs) and the
compiler runtime (`libclang_rt.builtins`, `libunwind.a`). The official LLVM release for Windows is
a larger download than what the range fetch takes from the NDK (86 MB), is a different clang than
the one the build is tested with, and would still need the last two from the NDK. So the NDK is the
one source: 2,896 of its files, 250 MB of its 2.3 GB.

### Redistribution

The NDK, build-tools and platform packages are listed by Google under the Android SDK licence.
Its section 3.4 forbids copying and redistributing the SDK "except to the extent required by
applicable third party licenses", and 3.5 says components under an open-source licence are governed
by that licence alone (search summary of developer.android.com/sdk/terms and the copies in AOSP;
the current wording was not re-read in full). clang, lld, bionic, d8 and apksigner are open source
and could be passed on under their own licences with their notices; `android.jar` and the package
as Google assembles it are less clear. The patcher sidesteps the question: these files come from
Google to the player's machine, after the player agrees (`--accept-terms`, step 3 of the wizard),
and are no part of what we hand out. The same holds for Unity's files.

## The five steps

`K2C_Patcher_gui.exe`, the window a player double-clicks, shows the phone patcher's five steps as
screens (see "The window" below); `K2C_Patcher_cli.exe wizard` asks the same steps on the console
([phone-patcher-flow.md](phone-patcher-flow.md), same wording rules); `K2C_Patcher_cli.exe build`
takes the same answers as options and asks nothing. All three run the same engine functions, in the
console program: the window starts it for each job ("The window and the console program" below).
On Linux the two programs are `k2c-patcher-gui` and `k2c-patcher`; the commands in this document
are written `k2c-patcher ...` and are the same on Windows with `K2C_Patcher_cli.exe`.

| Step | PC patcher |
|---|---|
| 1. What to build | 1 Android game, 2 Browser build (`game.k2cweb`), 3 Both. The free-space line follows the choice: "Needs about 12 GB free." for the APK, about 11 GB for the browser build, about 21 GB for both |
| 2. The game | (a) the Mac copy Steam already has on this computer, found by `k2c.steam` (an installed Mac game or `steamapps/content/app_701160/depot_701162`); (b) "download it yourself": the same Steam-console instructions as the phone (`download_depot 701160 701162 8192917642263231940`), then the folder or a zip of it; (c) "sign in with Steam" (`build --steam`, option 1 of the wizard's step 2): the patcher signs in, downloads the Mac version into its own folder and enables the DLC the account's licences name; see "Steam sign-in" below. Every copy is checked against the shipped list (`parts/game-<version>.json`): first its game version, then the SHA-1 of the 211 files the build reads. The verdicts (`check_source`): all match (`ok`); another or an unknown game version (`other-version`: "This is Kingdom Two Crowns 2.5.0; this patcher builds version 2.5.3. Sign in with Steam in the patcher to download version 2.5.3, or download it yourself in the Steam console: download_depot 701160 701162 <manifest>", the manifest from the list); the list's version with changed or missing files (`differs`: "N files differ ... and M are missing"); "This is not the Mac version" (`not-the-game`, no bypass). `other-version` and `differs` build only with `--use-anyway` (the wizard and the window ask); a bypass is recorded in the build report (`source.check` "bypassed") and goes to the stages as the configuration's `use_anyway` (see "Another game version" below) |
| 3. Download | the tables above, after "I agree": for the APK Unity's terms and the Android SDK licence; for the browser build Unity's terms and FFmpeg's GPL, with Unity's WebGL parts and its compiler for the browser named and sized (about 155 MB of the 230) |
| 4. Server | default `k2c.911bob.dev`; a host, host:port or `wss://` address, optionally `KEY@` in front for a closed server (the key is not built in); `https://<host>/healthz` is read (`service`, `version`, `protocol`, `open`) and the lines of the phone patcher's step 4 are shown (docs/patchers/phone-patcher-flow.md); no answer does not stop the build |
| 5. Build | the APK's ten stages or the browser build's eleven, each in a process of its own; one line per stage with a count and "about N min left"; Ctrl+C stops, the same command goes on from the stage it stopped in (the compile from the file) |

**Another game version.** A copy that did not pass the check (`other-version` or `differs`) stops
step 2 with "the game files are of another version than this patcher builds" or "the game files
did not pass the check", and "Use --use-anyway to build with them all the same." With the
player's word (`--use-anyway`, "2 Use it anyway" in the wizard, "Use these files anyway" in the
window) the build goes on: the console says "warning: building with game version 2.5.0 all the
same, as asked: the game may not work, and co-op players with 2.5.3 will refuse it.", and
`prepare_source` passes `use_anyway: true` into the stages' configuration
(`build_config`, `web_build_config`), because the stages check the copy's game version against
the parts' themselves ([phone-patcher-build.md](phone-patcher-build.md), "The copy's version").
Without that word a copy of another version that no list covers (`unchecked`) is stopped there,
before the first stage's work.

**Delete the old copy.** When the copy that did not pass the check is one the patcher keeps in its
own folder (`own_copy`: the sign-in's download `steam\depot\`, or an unpacked zip `depot\`), the
wizard offers a third answer, "3 Delete the old copy (2.9 GB)", and the window a third button,
"Delete the old copy (2.9 GB)", with the folder's size; the button asks first ("Delete the old copy
(2.9 GB)? It is the game copy in the patcher's folder; the files are deleted for good.", Delete or
Cancel, with Cancel focused). `build --delete-old-copy` does the same
without a question (not together with `--use-anyway`); without it, the console names the option.
The deletion (`delete_copy`) removes that folder, and for the sign-in's download also
`owned.json`, then stops with "Deleted the old copy (2.9 GB). Sign in with Steam to download
version 2.5.3, or give a copy of version 2.5.3." A folder the player gave is never offered and
never deleted, nor the zip itself. Tests: `tests/unit/test_pcpatcher.py`
(`OtherVersionTests`), `tests/unit/test_pcengine.py` (`DeleteAnswerTests`, through the console
program), `tests/unit/test_pcgui.py` (`DeleteOffer`, a hidden window).

**DLC.** Neither the command line nor `pcpatcher.build()` has a way to name DLC. A copy found
through Steam's own manifest gets what the manifest lists (`SteamCopy.owned_dlc_app_ids`, the
developer's build's rule; for this game that is none, see phone-patcher-flow.md); a copy given as
a folder or a zip (the "download it yourself" route) builds the base game, and the wizard says so
with the phone's line ("DLC ownership can't be verified this way. ..."). A signed-in download gets
exactly what the account's licences name, from the sign-in of the same run (below), or, in the
window, from the sign-in of its step 2: there the build is called with `signed_in=True` and reads the
list from the `owned.json` that sign-in wrote next to the checked download (no second sign-in; no
`owned.json`, or one that is not the game's, and the build stops and asks for a new sign-in). Unit
tests (`test_dlc_comes_only_from_the_copys_own_steam_manifest_or_the_sign_in`,
`tests/unit/test_pcsteam.py` and `tests/unit/test_pcgui.py`) hold this.

## The window

`k2c/pcgui.py`, packaged as `K2C_Patcher_gui.exe` (Linux: `k2c-patcher-gui`); from source
`python -m k2c pcgui`. tkinter only (it ships with Python), no new dependency. It does no work
itself: every job runs in the console program (below).

**Screens.** A start screen (what you need, the free space, the last result if it is still there,
and at its foot the version check's line when a newer patcher or patch exists: "Patcher 0.2.0 is
available. You have 0.1.0." with "Open the release page", opened only by a click; for a newer patch
this patcher can apply "Patch 0.1.1 is available. You have 0.1.0." with **Update**, which downloads,
checks and installs it (the line shows the download's progress, then "Patch 0.1.1 is installed.
Builds use it from now on.", or the reason it was refused and "The patcher keeps building patch 0.1.0."; Start
is off while it runs); when the release file says this patcher is too old to build, that line is in
the error colour and Start is off; "Version check" below), then "Step N of 5" with a bar of five segments, Back and one primary button (Enter presses it):

| Screen | What it shows |
|---|---|
| 1 What to build | three cards: Android game, Browser file, Both, each with one line and the free-space line |
| 2 Your copy of the game | three routes as cards: "Sign in with Steam" (account name, masked password, "Your password goes to Steam only and is not saved."; then a Steam Guard code field or "approve in the Steam app", the owned DLC sentence, the download's progress), "Use the copy on this PC" (only when `find_source()` found one), "I have the files" (a folder or zip picker, the self-download steps folded with a Copy button, the phone's DLC sentence). Then the file check's progress and its verdict; files that differ show the first names, a copy of another game version says both versions and how to get the right one; both then "Use these files anyway" / "Choose another copy", and for a copy in the patcher's own folder also "Delete the old copy (2.9 GB)" |
| 3 Downloads | what is fetched and from whom, the licence links, "I agree to these terms"; Next stays off until it is ticked, and nothing is fetched before the build starts |
| 4 Server | the default address filled in, a line on `KEY@host`, Check; the answer is shown, no answer does not stop the build |
| 5 Build | where to save (Browse), the time estimate, the free space of both drives when they differ, "Use less memory" (on by itself below `LOW_MEMORY_BELOW_MB` of commit headroom), Start the build |
| Building | a ring with the percent and "about N min left", the stage list (done, running, waiting, with seconds), the elapsed time, Details (the log), Stop (asks first) |
| Result | the file, its size, Show in folder, what to do with an APK or a browser file, the signing-key reminder with Show the key folder, Build something else, Close |
| Failure | a red box with the reason in plain words, Save log, Copy log; Retry goes on from the stage that failed ("Go on" after Stop) |

**The engine.** The work is `pcpatcher.find_source`, `prepare_source`, `check_server` and `build`,
the functions the console uses, through a `Console` whose `event(kind, **fields)` says what a line
says as data (the console's own does nothing): `plan`, `stage`, `progress`, `process`, `output` from
`run_stages`; `check`, `verdict`, `game`, `download`, `unpack` from step 2 and the tool fetch;
`phase` (source, server, tools) from `build`. The window runs none of them (next section); each job
is a worker thread that posts the job's lines and events to a queue the window reads every 50 ms.
The window's state is a plain class (`Flow`) that the unit tests drive without a display.

### The window and the console program

The package has two programs, and the code once (Packaging, below):

| Program | What it is |
|---|---|
| `K2C_Patcher_cli.exe` (Linux `k2c-patcher`) | the patcher: a console program with every command (`wizard`, `build`, `provision`, `source`, `server`, `updates`), the stages (`stage`), and the window's jobs (`frontend <job>`, hidden from `--help`) |
| `K2C_Patcher_gui.exe` (Linux `k2c-patcher-gui`) | the window alone (windowed, no console, the patcher's icon). It imports `k2c.pcgui` and, for their texts and the checks of what is typed, `pcpatcher`, `pcsteam`, `layout`, `version` and `androidsdk`: nothing that fetches or builds (a unit test lists the modules it loads) |

For each job (find the copy Steam has, the version check, a patch's Update, step 2, the server check, the build) the window starts
`K2C_Patcher_cli.exe frontend <job>` beside itself (from a checkout `python -m k2c.pcpatcher
frontend <job>`) with `CREATE_NO_WINDOW` on Windows, so it gets a console that is never shown, and
in a session of its own elsewhere. One process per job: the job's life is the process's, a job
that fails leaves nothing behind in the window, and Stop is the end of that one process tree.

**The protocol** (`k2c/pcengine.py`; version 3 since the `patch` job, 2026-12-10; version 2 since the
version check's job and event, 2026-12-09; version 1 before): JSON objects, one per line, UTF-8.

| Way | Message | Meaning |
|---|---|---|
| program to window | `{"event": "hello", "protocol": 3, "version": …}` | first; the window refuses another protocol ("use the two programs of one package") |
| window to program | `{"protocol": 3, "spec": …, "args": …}` | first line on stdin: the engine (`real`, or `stand-in` for the self-test and the tests) and the job's arguments (the route and files, the server text, the build's choices, `force` for `updates`) |
| program to window | `{"event": "line", "text": …}`, `{"event": "moving", "text": …}` | the console's lines |
| program to window | `{"event": "engine", "kind": …, "fields": {…}}` | the engine's events, as above |
| program to window | `{"event": "ask", "id": n, "prompt": …, "secret": …}` | a question of the Steam sign-in (account, password, Steam Guard code, approval) |
| program to window | `{"event": "decide", "id": n, "checked": {…}}` | files that did not pass the check: use them anyway? `checked.delete` (`{"bytes": n}`) when the copy is in the patcher's own folder and may be deleted instead |
| program to window | `{"event": "update", "notice": {"text", "page", "patcher", "patch", "game", "have_patcher", "have_patch", "too_old", "needs_patcher", "update", "offer"}}` | the `updates` job: a newer patcher or patch, or (`too_old` true) a patcher too old to build; the window shows `text`, keeps `page` only when it is an `https://` address, starts no build while `too_old` is true, and shows Update when `update` is true. The job's result is the same notice, or null |
| program to window | `{"event": "engine", "kind": "download", …}`, then `{"event": "result", "value": {"patch", "text"}}` | the `patch` job (Update): the bundle on offer in the kept release file, downloaded, checked and installed (`k2c.pcpatches`); a refusal ends it with `error` and the reason. The window sends no address: the console program takes the offer from the release file itself |
| window to program | `{"answer": n, "value": …}` or `{"answer": n, "eof": true}` | the answer, or none (the job ends as stopped) |
| window to program | `{"answer": n, "value": false, "delete": true}` | to a `decide` that offered it: delete the old copy (a console program that does not know `delete` reads a plain no); the protocol's number is unchanged |
| window to program | `{"stop": true}` | Stop; the end of stdin says the same |
| window to program | `{"release": name}` | the stand-in engine's holds (the self-test takes a picture there) |
| program to window | `{"event": "result", "value": …}`, `{"event": "stopped"}`, `{"event": "error", "kind": "tool" \| "eof" \| "crash", "text": …, "trace": …}` | last |

The program takes its stdin and stdout for the protocol alone: it keeps copies of the two that
programs it starts do not inherit, makes the null device its stdin and stderr its stdout, so a stage,
a tool or a stray `print` can only write into stderr, whose lines the window shows in its log. A
line on stdout that is not a JSON object is shown there too.

**The password** crosses the pipe once, as the answer to the password question, and is in no
argument, environment variable, file or log line. The account name likewise.

**Stop.** The window sends `stop`; the program closes its questions, kills the running stage's
process tree with the console's own path (`_kill_tree`, `taskkill /T` on Windows) and stops at its
next line with `stopped`. If the program has not ended 10 s later, the window ends its whole tree
(`taskkill /T /F`; elsewhere its process group, `SIGTERM` then `SIGKILL`), which takes the .NET and
Java tools with it. Closing the window during a build asks first and then does the same. A program
whose window went away (its stdin ends) stops the same way and, if it has not ended 30 s later,
ends its own tree.

**No console windows.** The program's console is never shown, and the stages and the programs they
start inherit it (`creationflags` 0): a grandchild started this way shares the console of the
program the window started and has no console window (`GetConsoleProcessList` 2,
`GetConsoleWindow` 0, checked on Windows 11 from a windowless parent).

**The password.** It is read from the field when Sign in is pressed, the field is cleared, and it
is handed to the engine once (`Questions`, as the answer to the console program's question); a code
or the approval is asked from the window when Steam wants it. Neither is in the window's state or
log. `test_pcgui.FakeSteamSignIn` signs in through the window and the console program against the
made-up Steam (a wrong code, then the right one) and finds the password and the codes nowhere: not
in the log, the state, the fields or any file of the patcher's folder.

**Look.** Segoe UI, the phone app's colours, light or dark as Windows' `AppsUseLightTheme` says
(dark title bar through DWM), per-monitor DPI awareness. 920 by 660 pixels at 100 % scaling (scaled
with it), resizable, smaller if the screen is; at 100 % the window with its frame is 922 by 692 pixels, which fits a 1366 by 768
screen above the taskbar.

**Self-test.** `K2C_Patcher_gui.exe --self-test <folder> [--theme dark|light]` opens the window with
a stand-in engine (`pcengine.StandInEngine`: the real texts and events, nothing fetched or built),
which runs in the console program as the real one does (a file in a temporary folder carries its
attempts and finished stages from one job's process to the next), and walks every screen: the
sign-in with a wrong and a right code, the download, the files that differ used anyway, the copy
found here, the terms, a server with no answer, the build stopped, gone on, failed, retried and
finished; the stand-in's version check tells of a patcher one minor version newer (made up, nobody
is asked), so the start screen shows the notice. It saves 25 pictures and `self-test.json` (with
the console program it started and the ten jobs it ran) and exits 0; on a failure it writes `self-test-failed.txt` and exits 1.
`--drive <script.json>` runs a script of the same actions with the real engine, or with
`"engine": "stand-in"` the stand-in (used for the real build below). The window takes no other
arguments: the commands are the console program's.

**Tested** (2026-12-08, Windows 11, 100 % scaling): `tests/unit/test_pcgui.py` (the flow, the
questions, the console, the icon, the made-up Steam through the window, and the self-test's walk in
a hidden window); the packaged `K2C Patcher.exe --self-test` (the window's name then) in dark and light, every picture looked
at; and one real Android build started from the packaged window by `--drive`: route "Use the copy
on this PC" (the Mac depot in Steam's `content` folder), terms agreed, the default server (it
answered), the APK saved under `work/`. It fetched the tools (229 MB) into an empty
`%LOCALAPPDATA%\k2c-patcher`, ran the ten stages in 4 min 3 s (4 min 27 s on the window's clock,
with the file check and the fetch), and made a 2.87 GB APK that `apksigner verify` accepts (v2 and
v3); the audit counted 2,077 programs started, none outside the patcher. Whether a console window
flashed was not watched (the pictures are of the window only). Not tried from the window: the browser file and Both, a real Steam account, the zip
picker and the file dialogs, scaling above 100 %, a screen reader.

## Version check

`k2c/pcupdates.py`, in the console program (2026-12-09), with the phone patcher's rules
([patcher-versions.md](patcher-versions.md), "The version check", where the request is listed):
at start, at most once in 24 hours, one GET of `release.json` with the stored ETag, nothing about
the player or the computer sent, silent when it fails, the kept answer used within the day. It
asks the configured address (none by default), then `https://<host>/release.json` of the server
the last build was made for (the default server before the first build). It tells a newer PC patcher with its link, or a newer patch for game 2.5.3: one this patcher can
apply is offered for download (only on the player's request: the window's Update, the wizard's
question, `updates patch`; [patcher-versions.md](patcher-versions.md), "Patch bundles in the PC
patcher"), one that needs a newer patcher says "Patch 0.2.0 needs patcher 0.3.0 or newer. You have
0.2.0.".
The one thing it refuses: a new build by a patcher older than the release's least one
(`patcher.pc.min_version`, else `patcher.min_version`): "This patcher is too old. Get patcher 0.3.0
to build; you have 0.2.0." ([patcher-versions.md](patcher-versions.md), "Which patch works with
which patcher"). Without an answer, or with the check off, nothing is refused.

| Where | What |
|---|---|
| the window | the `updates` job at start, beside `find`; its `update` event fills the start screen's line (above); a click on "Open the release page" opens the link (https only); Update starts the `patch` job |
| `wizard`, `build` | one line before the first question or the build, when something is newer (the wizard asks the last build's server, `build` its own `--server`); at most 8 s of waiting, a later answer is kept for the next start. Too old to build: `error: This patcher is too old. …` and exit code 1 instead, before anything starts. A patch on offer: the wizard asks "Download patch 0.1.1 (4.1 MB) now and build with it? [Y/n]"; `build` names the command (`… To download it: K2C_Patcher_cli updates patch`) and builds with the patch it has |
| `updates` | on or off, the addresses asked, which patch builds use and whether patch downloads are possible, what the last answer says; `updates on` / `off` (off: no request at all, also from the window), `updates check` (ask now), `updates url <address\|none>`, `updates patch` (download and install the patch on offer; exit code 1 when the check is off, has no answer, or the newer patch cannot be taken) |
| `--no-update-check` | on `wizard` and `build`: no request in this run |

State in the patcher's folder (`pcpatcher.home()`): `settings.json` (`update_check`, `release_url`,
`server`: the last build's, written by the wizard, `build` and the window's build job) and
`updates.json` (`at`, `url`, `etag`, `body` of the last good answer); a downloaded patch in
`patch/current/`. A build for another server
is asked at the next start without waiting a day, and the old server's answer is not shown.
`tests/unit/test_pcupdates.py` holds the order of the addresses, once a day, the ETag and `304`,
the off switch (no request), the version rules, answers that are not a release file (not JSON, no
`games` object, over 256 KiB, an error status), the request against a local HTTP stand-in (its
headers: no version, no identifier), the console's line and the commands, and the notice reaching
the window through the console program; `test_pcgui.UpdateNotice` clicks the link in a hidden
window with the opener stubbed. The tests' real engine (`ChildEngine.real`) asks nobody unless a
test says so, and nothing in the tests asks an address outside this computer.

## Steam sign-in

Route (c) of step 2. The phone app's plain-Java Steam classes run on the Java runtime the patcher
fetches anyway; nothing of the sign-in is written twice.

| Part | Where | What |
|---|---|---|
| The shared Steam classes | `apps/android-patcher/app/src/main/java/org/k2c/patcher/`: `SteamSignIn`, `SteamBackend`, `SteamSource`, `DepotDownload`, `Redactor`, `JavaSteamBackend` | compiled from that folder, not copied. One change for the PC: `JavaSteamBackend` has two fields, `deviceName` and `persistentSession`, whose defaults are the phone's values ("K2C Port patcher (Android)", a long session) |
| The tool's front | `apps/pc-patcher/steam/src/.../PcSteamTool.java` (the line protocol and the sign-in's steps over `SteamSignIn`), `PcSteamMain.java` (the real Steam: `download`, `probe`) | sets "K2C Port patcher (PC)" and a short session (no token is kept) |
| The tests' front | `apps/pc-patcher/steam/test/.../PcSteamFake.java` | the same front over the phone's `FakeSteamBackend`; never compiled into what ships |
| The Python side | `k2c/pcsteam.py` | fetches and checks the jars, compiles or finds the tool, runs it, answers it, writes `owned.json` |
| Step 2 | `k2c/pcpatcher.py`: `resolve_source(steam=True)`, `prepare_source` | sign-in and download, the file check, then the DLC list |

**What the player sees** (`k2c-patcher build --steam ...`, or option 1 in the wizard's step 2, where
the sign-in comes when the build starts):

```
Sign in to Steam. The game is downloaded from Steam with the account that owns Kingdom Two Crowns.
Your password goes to Steam only and is not saved.
Steam account name: player
Password:                                         (no echo)
Steam Guard code from the Steam app:              (no echo; "from the e-mail Steam sent you" for e-mail codes)
Signed in. This account owns Kingdom Two Crowns and 2 of 6 DLC: Norse Lands, Pharaoh Lands. The build will have exactly these.
  downloading the game, 812 of 2,800 MB
Downloaded 2,795 MB (2,795 MB now, 0 MB kept from before).
checking the game files in ...\k2c-patcher\steam\depot
This is Kingdom Two Crowns 2.5.3. All files match.
```

A wrong code: "Steam did not accept that code. Codes change every 30 seconds; try the current one."
and the question again (five codes at most). When Steam offers the approval in the Steam app:
"Approve the sign-in in your Steam app, or type the code it shows." and `Code, or Enter after
approving:`; Enter waits up to a minute for the approval and asks again. An empty answer to any
other question, or the end of the input, stops the sign-in. Errors end the command with
`error: <text>`: Steam's refusal of the name or password, too many tries, an account without the
game ("This Steam account does not own Kingdom Two Crowns. Nothing was stored."), no connection,
"Not enough space: N GB more needed", or a broken download ("the download stopped: ... Run the
patcher again: it goes on from where it stopped.").

**First use** fetches, with no question (none of it is under Unity's or Google's terms, which
step 3 asks about): the Java runtime of step 3's table (43.9 MB, the same package and folder, so
step 3 does not fetch it again) and the Steam library, 33 jars, 40.9 MB, from Maven Central, into
`<tools>/steam/`. Each jar is checked against its pinned SHA-256, also when it is already there;
a jar with another sum is deleted and the sign-in does not start.

**The pins** are the phone's list, `apps/android-patcher/app/steam-libs.json`. Its `libraries` are
used by both patchers, except `zstd-jni-1.5.7-6.aar`, which is Android's build of zstd-jni; the
list's new `jvm_libraries` names its plain-Java counterpart (`zstd-jni-1.5.7-6.jar`, 7,404,108
bytes, SHA-256 `8d6feb1d...ca1d6f`, computed from the file downloaded from Maven Central on
2026-12-08; its SHA-1 equals the one Maven Central publishes) with `"platform": "jvm"` and
`"replaces"`. The phone's Gradle build and `k2c/patcherapp.py` read `libraries` only, so the phone
build is unchanged.

**Where things are**: `%LOCALAPPDATA%\k2c-patcher\steam\depot\` (the copy, 2.9 GB),
`steam\owned.json`, `steam\steam.log` (at most 256 KB).

### The line protocol

The tool runs as `java -Xmx768m -cp <tool jar;the 33 jars> org.k2c.patcher.PcSteamMain download
--dest <folder> --manifest 8192917642263231940`, in the clean environment of the stages. Its
arguments hold folders and the mode only. One line per message, UTF-8:

| Tool to patcher | Meaning |
|---|---|
| `@ask account`, `@ask password`, `@ask code app` / `code email` (+ ` wrong` after a refused code), `@ask approval` (+ ` waiting`) | one answer line is read from stdin |
| `@say TEXT` | for the player (the sign-in's summary) |
| `@log TEXT` | for `steam.log`; it has passed the tool's `Redactor` |
| `@owned {"app":701160,"game":true,"dlc":[...]}` | what the licences name, of the DLC the game knows |
| `@progress DONE TOTAL downloading` | MB, the stage protocol's form |
| `@done {"depots":..,"bytes":..,"fetched":..,"kept":..,"files":..,"already_complete":..,"retries":..}` | the download is complete; exit code 0 |
| `@error KIND TEXT` | `cancelled`, `offline`, `wrong-password`, `wrong-code`, `throttled`, `expired`, `not-owned`, `refused`, `no-space`, `failed`; exit code 1 |

The patcher answers each `@ask` with one line on the tool's stdin and nothing else. Anything a
library writes to the tool's stdout or stderr becomes a `@log` line through the `Redactor`.

### Secrets

- The password and every Steam Guard code are read with `getpass` (no echo) and go to the tool's
  stdin only: never into its arguments, its environment, a file or a log. The tool reads the
  password into a `char[]`, hands it to `SteamSignIn` and zeroes it; the library keeps its own
  string copy until the request is sent (as on the phone). Python's string cannot be zeroed; the
  patcher drops it after writing it.
- Every log line passes the phone's `Redactor` (account name, password, codes, tokens replaced
  with `[hidden]`), and the patcher replaces what was typed once more before writing `steam.log`.
- **No token is kept.** The sign-in asks Steam for a short session (`persistentSession` false); its
  token lives in the tool's memory and is gone when the tool ends. One sign-in per download: a
  second run of `build --steam` (after Ctrl+C, or for an update) asks again, then finds the files
  complete and fetches nothing.

### DLC, and what a later run trusts

- `owned.json` is deleted before a sign-in starts, and written (whole, by renaming a finished
  file) only after the downloaded copy passed the file check, or was used anyway on
  `--use-anyway`. Its form is the phone's: `{"app": 701160, "game": true, "dlc": [...]}`. The
  build takes its DLC list from it, the way route (a) takes the list from Steam's manifest; the
  report records it (`source.dlc`, `source.owned_file`). No other source, no switch.
- The download's own rules are the phone's `DepotDownload`: files are written as `.k2c-part`,
  every chunk is checked against its SHA-1 and every finished file against the manifest's before
  it gets its name, and an interrupted run is resumed from the part files. A file counts as
  already there only when the record beside the copy (`.k2c-depot-files`) holds the SHA-1 the
  current manifest wants, so a download of another version is fetched again where it differs.
  After a download pinned to a manifest, the files no downloaded manifest lists (those of an
  earlier version) are deleted from `steam/depot` (`PcSteamTool` sets `SteamSignIn.prune`; the
  folder is the patcher's own). Ctrl+C kills the tool; what it wrote is checked again by the next
  run, and the patcher's own check of the 211 files runs on every build.

### The game version

The tool asks for the manifest of the game version the patcher supports (`--manifest`,
`pcpatcher.DEPOT_MANIFEST`), as the Steam console's `download_depot 701160 701162 <manifest>` of
route (b) does, not the one Steam's public branch is at. Reason: on 2026-12-08 the anonymous probe
below found the public branch at manifest **6471002288107979868**, no longer 4978316722650737260
(2.5.0, the version the shipped mod and the list of expected files were for then). A download of
the public manifest would have failed the file check. Since the game update 2.5.3 (Steam's public
build 27314101 of 2026-12-11) the pin is manifest 8192917642263231940. The pin lives in the shared
sign-in code (`SteamSignIn.manifest`), so the phone app asks for the same manifest (from its `depot.json`).

### Packaging

`pcpatcher package` compiles the tool (our classes only: the PC front and the shared Steam
classes, 53 KB) with the developer's JDK, against the pinned jars, and puts it with a copy of the
pin list into the package (`_internal/k2c/steamtool/`). The **third-party jars are not in the
package**; the patcher fetches them on first sign-in and checks every sum. Reasons: the package
then carries no third-party binaries whose notices it would have to ship (it has no notices file
yet, see "Not done"), the fetch and the check are the ones the phone already uses, and only a
player who signs in pays the 41 MB. Run from source, the patcher compiles the tool on first use
into `<tools>/steam-tool/` (it needs a JDK there).

### Tested, and how

`tests/unit/test_pcsteam.py` (21 tests, about 12 s): the tool and its protocol against the made-up
Steam, through `pcpatcher.prepare_source`, each run a real JVM process:

| | Result |
|---|---|
| a Steam Guard code wrong then right; the download; the file check; `owned.json` and the build's list equal to the made-up licences; the owned DLC's depot fetched, the soundtrack's not; the pinned manifest asked for | pass |
| another licence list (none, one) gives exactly that list | pass |
| the approval in the Steam app; a code by e-mail | pass |
| wrong password, five wrong codes, an account without the game, offline, throttled, an empty answer, the end of the input: refused, no `owned.json` (an old one is deleted), nothing downloaded | pass |
| network lost after 25 chunks: stops, no `owned.json`, part files kept; the next run fetches only the rest and passes the check | pass |
| Ctrl+C in the middle of the download: no `owned.json`, the half copy fails the check; the next run completes | pass |
| a copy that fails the check: no `owned.json`; with `--use-anyway` it is written and the report says "bypassed" | pass |
| the password and both codes appear nowhere in a whole run: the console, `steam.log`, every file of the patcher's folder, the tool's own stdout and stderr, its command lines (four scenarios) | pass |
| the pins: the plain-Java set has no `.aar`; bad entries refused; jars fetched once, a wrong one deleted | pass |
| the shipped tool has no made-up Steam; it compiles with the 33 pinned jars | pass |
| the phone's own tests (`apps/android-patcher/javatest`, `test_patcherapp.SteamSideOnThePc`) with the changed `JavaSteamBackend` | pass |
| **the real Steam, as nobody** (`python -m k2c.pcsteam probe`, once, on 2026-12-08; the test `RealSteamAsNobody` runs it with `K2C_STEAM_PROBE=1`): the tool on the patcher's Java runtime and the 33 jars connects, signs in anonymously and reads app 701160 (depots 228990, 701161 to 701163, 988810, 1708680; depot 701162 macOS, 2,933,137,720 bytes, public manifest 6471002288107979868); the manifest is refused without an account | pass (2.7 s) |

### Not proven without a real account

- That a real sign-in works from the PC: name and password, each Steam Guard kind (code from the
  app, code by e-mail, approval in the app), with `persistentSession` false and the device name
  "K2C Port patcher (PC)".
- That the licence list of a real account gives the right DLC ids from the PC (the code is the
  phone's, which was tested with a real account).
- That Steam gives a manifest request code for a pinned manifest older than the public branch (as
  4978316722650737260 was from 2026-12-08 until the patchers moved to 2.5.3), once the branch
  moves on (DepotDownloader and the Steam console do this; not tried with this library).
- The real download: speed, the content servers' answers, a CDN token, resume over the real
  network, and that the copy passes the check.
- The packaged program's sign-in past its first question. A package made with `--without-parts`
  on 2026-12-08 (45 MB, `_internal/k2c/steamtool/` holding the tool and the pin list) ran
  `build --steam` with an empty input: it found the tool, started it on the fetched Java runtime
  with the 33 jars, asked for the account name and stopped with "No account name was given.
  Nothing was downloaded." Nothing further was run from the package.

**A small GUI.** The console wizard is enough to test the flow. A window would be the same five
screens over the same functions (`find_source`, `check_source`, `provision`, `check_server`,
`run_stages`, which reports through callbacks): tkinter ships with Python and adds about 8 MB to
the package; nothing else is needed.

## A build on a desktop PC

One command, with only the fetched tools:

```
k2c-patcher build --target android --out k2c-port.apk --accept-terms [--low-memory] [--depot <folder or zip>]
```

Measured on 2026-12-07 on a 12-core desktop PC with 32 GB, of which about 5 GB were free: an Android
emulator and other builds ran beside it), target `arm64-v8a`, `--low-memory` with 3 compilers at a
time (memory budget 1,800 MiB, the oversized file without optimisation, workstation collector),
default generics, Vulkan with OpenGL ES 3 as fallback, the game copy found by `k2c.steam`, every
stage in a process of its own with the clean environment.

| Stage | Time | Peak memory, everything at once | Largest single process | Written |
|---|---:|---:|---:|---:|
| `patch` | 7 s | 362 MiB | 336 MiB | 15 MiB |
| `link-managed` | 17 s | 927 MiB | 903 MiB | 101 MiB |
| `convert` | 57 s | 2,912 MiB | 2,887 MiB | 1,246 MiB |
| `compile` (1,363 files, 1,215 processor-seconds) | 451 s | 1,088 MiB | 763 MiB | 514 MiB |
| `link-native` | 12 s | 1,094 MiB | 1,044 MiB | 156 MiB |
| `shaders` | 25 s | 410 MiB | 310 MiB | 2 MiB |
| `data` | 6 s | 280 MiB | 280 MiB | 306 MiB, and 2.5 GiB by hard link (14 files, none copied) |
| `java` | 10 s | 273 MiB | 249 MiB | 0.3 MiB |
| `package` | 67 s | 26 MiB | 26 MiB | 2,940 MiB |
| `sign` | 75 s | 353 MiB | 312 MiB | 2,940 MiB |
| **whole build** | **727 s (12.1 min)** | **2.9 GiB** (`convert`) | | APK 3,083,325,629 bytes |

- `patch` to `package` are from the run started with Python (`python -m k2c.pcpatcher`, from source);
  `sign` and a second pass of `shaders`, `data`, `java`, `package` (22, 8, 4, 39 s) are from the
  **packaged program** (`k2c-patcher.exe run`, the console program's name then, started from a folder with spaces in its path, with
  seven environment variables), which found the first five stages done and went on from there.
- The first whole pass stopped at `sign`: the key maker's class in `phonebuild` had changed
  (`KeyGenEnv`, the password by environment); the patcher's `keygen.jar` was rebuilt with both
  classes and the same command went on from that stage.
- **Disk:** the tools 0.57 GB; the build's folder 8.2 GB at its peak (generated C++ 1.25, objects
  0.5, the unsigned and the signed APK 2.9 each) and 5.2 GB afterwards with intermediates kept
  (3.4 without). With the game copy (2.9 GB) and the unpacked patcher (0.15 GB):
  8.2 + 0.57 + 2.9 + 0.15 = 11.8, so **about 12 GB free**. That is the one figure the site
  (`apps/site/get.html`, `index.html`), the player's guide (`docs/user-guide-pc.md`) and the
  wizard's step 1 give (a unit test compares them). When Steam's own Mac copy is used, its 2.9 GB
  are on the disk already.
- **Programs started** (the audit): `clang++` 1,366 times, `glslc.exe` 700, `java.exe` 5 (the
  Eclipse compiler, d8, the key maker, apksigner twice), `UnityLinker` 1, `il2cpp` 1: all from
  `tools/pc-patcher/`. `outside_the_patcher` is empty. The patch tool's one start (from the
  patcher's `parts/`, see `logs/patch.log`) is missing from the record: a later run that found the
  stage done wrote an empty record over it; that is fixed (a stage that starts nothing leaves the
  earlier record).
- Running the whole `build` command again afterwards took 6 seconds: the files checked (211, all
  match), nothing downloaded, ten stages "already done", the APK given its name by hard link.
- The APK's own report: signed with schemes v2 and v3 (verified by apksigner on the patcher's Java
  runtime), `libil2cpp.so` 140.1 MB, `libk2c_rtc.so` included, relay `wss://k2c.911bob.dev` baked
  in (that server did not answer the health check on this day; the build says so and goes on).

A build from the
patcher enables only the DLC its game copy's Steam manifest lists; test builds are the base game.

### Does it run?

Yes. The APK the packaged program signed was installed on an emulator (
Android 16, x86_64 with arm64 translation, the low-end profile: 4 GB, 4 cores) with
`adb install -r --abi arm64-v8a` (`primaryCpuAbi=arm64-v8a`, `apkSigningVersion=3`) and put through
the play part of the repository's `device` suite, alone on the screen:

| Check | Result |
|---|---|
| touch alone: first-run screens, a new campaign, riding, paying, the pause menu, the back key | 27 of 27 steps |
| the game runs and its automation channel answers | Android, Unity 6000.3.8f1, mod 0.1.0 |
| 5 nights pass, the day counter moves one day at a time | day 1 to 6 |
| still playing, no exceptions | 0 exceptions |
| the game writes its save; after a restart the campaign continues with the same progress and place | day 6, x -58.6045 |
| crash log | 0 lines, 0 markers |
| **result** | **PASS, 10 of 10** |

The cold start was 7.2 s: arm64 code through the emulator's translation, while another 2.4 GB job
ran on the same 4 GB emulator. It says nothing about a phone. The build was
uninstalled afterwards. This is the short check: no soak, no co-op, no late-game scenes, and the
library's oversized file was compiled without optimisation (`--low-memory`).

## What the PC does differently from the phone

`k2c/phonebuild.py` is kept separate. The PC patcher gives the tools the names the configuration
expects and sets four things from outside:

| Where | On the phone | On the PC | To merge |
|---|---|---|---|
| `tools.clang/bin/clang++`, `tools.dotnet/UnityLinker`, `il2cpp`, `tools.phonepatch/k2c-phonepatch` | programs without an extension | `pctools.Tools.lay_out` gives each `.exe` a second name without it (a hard link; Windows starts it) | let the configuration name the programs, or try `<name>.exe` |
| `tools.dotnet` | two bionic .NET packs, merged with Unity's tools by `prepare_dotnet` | Unity's own tool folder with its Windows runtime: "a finished layout" as the configuration allows | none |
| `tools.rt` | `rt/<arch>/` inside the toolchain | a folder of hard links to the NDK's `lib/clang/18/lib/linux/...` | none |
| `phonebuild.TreeSampler` | reads `/proc` | `pctools.WinTreeSampler` (Toolhelp and working sets), set by `pcpatcher.apply_host_wrappers` | pick the sampler by host in `phonebuild` |
| `phonebuild._place_by_link` | symbolic link | hard link first (Windows refuses symbolic links to an ordinary user; a copy would cost 2.6 GB) | try `os.link` before `os.symlink` |
| the converter's memory | the bionic runtime is Mono's; nothing to set | `DOTNET_gcServer=0` and `DOTNET_GCConserveMemory=5` with `--low-memory` (the desktop runtime's server collector takes over 4 GiB) | `low_memory` sets them in `phonebuild` |
| `tools.java_vm` | `dalvikvm`, tools as dex bundles | `jre/bin/java.exe`, the same tools as ordinary jars | none (it is configuration) |

**One gap in `k2c/unityfetch.py`**: its file set is not enough to
run UnityLinker. It fetches `il2cpp/build/deploy`, `libil2cpp` and `external`, but UnityLinker walks
up from its folder to the one holding the empty marker file `il2cpp_root` and reads
`il2cpp/LinkerDescriptors/` beside it; without them it stops at once with a null reference in
`DescriptorDirectoryUtils.get_RootDirectory`. The phone's end-to-end run did not meet this because
its Unity parts were pushed whole from a PC install. The PC patcher fetches the 33 missing files
(`il2cpp_root`, `LinkerDescriptors/`, `BCLExtensions/`, `libmono/`, three more; 0.2 MB) itself;
`unityfetch.rules()` should gain them, and the shipped list of expected sums with them.

## Proof that nothing installed was used

- Each stage runs in its own process with an environment made by `pctools.clean_environment`:
  `PATH` is `System32` and the Windows folder, and `JAVA_HOME`, `ANDROID_HOME`, `DOTNET_ROOT`,
  `K2C_*` and Python's variables are gone. The phone build takes every path from its configuration
  and searches for nothing.
- Each stage records the program of every process it starts (`pctools.Audit`, a wrapper around
  `subprocess.Popen`); the build report lists them and names any that lies outside the patcher's
  folders (`outside_the_patcher`).
- The packaged program carries its own Python: it was run from `packaged test\K2C Patcher\`
  (a path with spaces) with an environment of five variables.

## Packaging

```
python -m k2c pcpatcher package --out work/pc-patcher/package [--parts work/pc-patcher/parts | --without-parts] [--patch-key public.pem]
```

(`k2c/pcpatcher.py`, `package`.) It makes the single-folder layout measured above:

```
<out>/K2C_Patcher_cli.exe  the console program, the patcher (PyInstaller's one-folder starter, console)
<out>/K2C_Patcher_gui.exe  the window (the starter, windowed, the patcher's icon); starts the first
<out>/_internal/           Python 3.14, the k2c package (all its modules, as .pyc files: the stages
                           import them by name), UnityPy with its data, lz4, texture2ddecoder,
                           tkinter, k2c/data, k2c/icons (drawn at packaging time)
<out>/parts/               the folder `python -m k2c.pcpatcher parts` writes (left out with --without-parts)
<out>/_internal/k2c/patch-key.pem   with --patch-key: the public key patch bundles must be signed with
                           (`python -m k2c release --patch-key` passes it; without it no patch download)
```

- **A private environment.** PyInstaller and the pipeline's packages are installed into
  `tools/pc-patcher/package-venv/` (ignored by git), never into the Python that runs the command.
  The packaging tools are pinned in `PACKAGING_PINS` (`pyinstaller==6.22.3`,
  `pyinstaller-hooks-contrib==2026.10` and their dependencies), the pipeline's packages in
  `requirements.txt`; a stamp of their SHA-256 makes the environment again when a pin changes.
  On Linux the environment is `tools/pc-patcher/package-env/`, made from conda-forge's Python
  instead of the one running the command, so that the window gets the system's fonts ("Linux x64",
  "The packaging Python").
- **What goes in** (`package_plan`, checked by `tests/unit/test_pcpatcher.py`, `PackageTests`):
  the programs are data (`PROGRAMS`, `LINUX_PROGRAMS`: name, windowed or not, entry, icon; the
  console program first). Two PyInstaller runs make `K2C_Patcher_cli` (console) and
  `K2C_Patcher_gui` (`--windowed`, `--icon`) with the same arguments otherwise; the package is the
  first program's folder plus the second program's file, after a check that both `_internal/`
  folders hold the same files with the same sizes. **`--debug noarchive`**: PyInstaller's default puts
  the Python code (the PYZ archive, 7.4 MB compressed) inside each program file, so each `.exe` was
  7.6 MB and the code shipped twice. With `--debug noarchive` (PyInstaller 6's spelling of the old
  `--noarchive`; it changes only where the modules are stored) the code is `.pyc` files in the shared
  `_internal/`, and each program file is only PyInstaller's starter with its entry script (sizes
  under "What the player downloads"). The other ways were worse: PyInstaller's `MERGE` gives every
  program onefile semantics (unpacking into a temporary folder at each start), and a spec file's
  `append_pkg=False` only moves each program's own archive beside it, still one per program. Both: one folder (`--onedir`), the repository root as the only
  extra import path, `--collect-submodules k2c`, `--collect-all UnityPy` and `astc_encoder` (the
  browser build's data stage), `--exclude-module fmod_toolkit` and `pyfmodex` (`FMOD_MODULES`:
  FMOD's proprietary library is not passed on; `fmod_files` checks the finished folder), the data
  of `archspec` and `texture2ddecoder`,
  `k2c/data` (Unity's expected sums for the APK and for the browser build, and the depot's);
  tkinter stays in on every host (the window); the test frameworks are left out. The entry scripts
  (`ENTRIES`) call `multiprocessing.freeze_support()` first: the browser build's sound export
  starts the program again as its workers, and such a start ends there (never in a window). The
  stages run in the console program (`stage_command`: `sys.executable`), which is the one the
  window starts.
- **The icon** is drawn from `design/icons/chosen/patcher.svg` when packaging (`pcgui.write_icon`:
  the SVG's pixel-art rectangles rasterised by our own code, an `.ico` of PNG images from 16 to
  256 pixels and a PNG for the window's title bar), with no new dependency; neither file is
  committed. Nothing from `tools/`, `work/` or the game is named; the scratch folder
  `tools/pc-patcher/package-work/` is removed afterwards.
- **Where it may write.** `--out` must be new, empty, or a package made by this command (a marker
  file says so); it may not lie in the tracked tree outside `work/`, `dist/`, `tools/` and `out/`.
- **The smoke test.** The command starts the packaged program with `--version` and refuses a
  package that does not answer `K2C Port Patcher <version> (patch …, co-op protocol …, relay protocol
  …)`, and then runs `K2C_Patcher_gui.exe --self-test` (Linux: `k2c-patcher-gui`, where there is a
  display) in a temporary folder and refuses a package whose window does not walk every screen
  through the console program beside it. `tests/unit/test_pcpatcher.py`,
  `PackagedSmokeTest`, does the same with only `System32` on `PATH` and no Python variables, plus
  `source steps`, against `work/pc-patcher/package` or `K2C_PC_PACKAGE`; it is skipped when no
  package is there.
- PyInstaller does not build for another host: the Windows package is made on Windows, the Linux
  one on Linux (`PACKAGE_HOSTS` in `k2c/pcpatcher.py` holds what differs: the programs' names,
  tkinter named to PyInstaller, `--strip`, the release format; "Linux x64" below).

**Notices.** Before it zips the folder, `python -m k2c release` writes `NOTICES.txt` into it
(`k2c/pcnotices.py`; by hand: `python -m k2c.pcnotices <out>`): the patcher's own licence and
source address, then every third-party part the folder holds (found by its files: PyInstaller's
starter, Python with its standard libraries, Tcl/Tk, UnityPy and the packages it uses, Pillow,
the ASTC encoder, cryptography, the patch tool's .NET runtime and Mono.Cecil, the parts'
`libk2c_rtc.so`) with version, licence and home page, followed by the licence texts the parts bring
(the packaging environment's `.dist-info` files, the packaging Python's `LICENSE.txt`, the .NET
runtime pack's `LICENSE.TXT` and `THIRD-PARTY-NOTICES.TXT`; for Mono.Cecil, whose NuGet package has
no licence file, the copyright line of the DLL's `AssemblyCopyright` in front of the MIT text the
tree keeps in `apps/site/design/patcher-licences.json`); a text that is not found is named by its
address, and the release log says which.
`tests/unit/test_pcnotices.py` checks it on a made-up package and in the zip.

The release zip is `<out>` zipped as `k2c-patcher-<version>-windows-x64.zip`, its files at the
zip's root (on Linux `k2c-patcher-<version>-linux-x64.tar.gz`, below); `python -m k2c release` makes the parts, the package and the zip in one run and checks
the zipped program (`docs/release-checklist.md`, F); `python -m k2c.patchbundle make --pc <zip>`
lists it in `release.json`.

## Linux x64

Built and measured on 2026-12-08 in a fresh WSL 2 Ubuntu 22.04.5 (glibc 2.35, 24 cores, 12 GB of
memory), with the game copy given as a folder. The APK target works; the browser target is not
built on Linux ("The browser build on Linux" below).

What differs from Windows is data keyed by host, not separate code paths: `pctools.HOST_SPECS`
(the NDK's prebuilt folder, the program suffix, how Unity's tools run, the patch tool's runtime
identifier and the first bytes its program must have), `pctools.HOSTS` (the pinned downloads),
`pctools.HOST_NOTES` (the extra sentences of the consent and download texts),
`pcpatcher.PACKAGE_HOSTS` (the programs, tkinter, `--strip`, the release format, the packaging
Python, the libraries left to the system, the window's font system) and
`release.PC_HOSTS`. `pctools.host_name()` gives `windows-x64`, `linux-x64`, and `macos-arm64` or
`macos-x64` on a Mac, which `pctools.OTHER_HOSTS` refuses with what it would need.

**Fetched on first run: 266 MB (265,852,536 bytes), 0.67 GB on disk**, into
`~/.local/share/k2c-patcher/tools` (or `$XDG_DATA_HOME/k2c-patcher`). Measured from an empty
folder by the packaged program: about 20 s of the run.

| Tool | From | Downloaded | Kept |
|---|---|---:|---:|
| clang, lld, the sysroot, the compiler runtime, `glslc` | `https://dl.google.com/android/repository/android-ndk-r27c-linux.zip` (663,987,688 bytes, SHA-1 `090e8083…` in Google's `repository2-3.xml`), by byte range; its symbolic links are made again as links (inside the package only) and program bits are kept | 91.2 MB in 26 requests | 244 MB |
| `d8.jar`, `apksigner.jar` | `build-tools_r36_linux.zip` (63,737,259 bytes), by byte range | as on Windows | 20 MB |
| `android.jar` | `platform-36_r02.zip`, the same file as on Windows | as on Windows | 27 MB |
| the .NET 8.0.34 runtime and its program starter (`apphost`) | `https://api.nuget.org/v3-flatcontainer/microsoft.netcore.app.runtime.linux-x64/8.0.34/…nupkg` and `…microsoft.netcore.app.host.linux-x64/8.0.34/…nupkg` (Microsoft's packages on nuget.org, MIT), by byte range, pinned by size, nuget.org's SHA-512 and a listing hash | 32.7 MB | 71 MB |
| a Java runtime | Temurin 17.0.21.1+2 `OpenJDK17U-jre_x64_linux_hotspot_17.0.21.1_2.tar.gz` from Adoptium's GitHub release (46,737,725 bytes, SHA-256 pinned) | 44.6 MB | 136 MB |
| the Eclipse Java compiler | Maven Central, as on Windows | 2.4 MB | 2.4 MB |
| Unity's parts and the small files around il2cpp and UnityLinker | Unity's installers, by byte range, as on Windows; no Windows runtime | the rest | 156 MB |

These are the network requests Linux adds; every other one is the Windows list above. The
version is the phone's (8.0.34), so `phonebuild.prepare_dotnet` and `phonetools.dotnet_layout` lay
out Unity's `il2cpp.dll` and `UnityLinker.dll` beside the runtime in the work folder
(`work/il2cpp-tools/build/deploy`) exactly as on the phone. Unity's tools run with invariant
globalization, so no ICU is needed.

**The packaged program: 64 MB as `.tar.gz` (67,247,559 bytes, 861 files), 156 MB unpacked**
(76 MB program, 80 MB parts; the patch tool, published for `linux-x64`, is 71 MB of the parts;
measured 2026-12-08 after the change of the packaging Python below; before it the file was
68,858,851 bytes with 733 files).
`python -m k2c pcpatcher package` on Linux makes the one-folder programs `k2c-patcher` (the console
program) and `k2c-patcher-gui` (the window, which starts `k2c-patcher` for its jobs as on Windows),
ELF programs sharing one `_internal/` with the code as files (PyInstaller 6.22, `--debug noarchive`,
`--strip`, which saves about 48 MB), with tkinter, Tcl/Tk 8.6.13 and libXft from conda-forge.
Besides the programs the folder holds `K2C Patcher.desktop` (it starts `k2c-patcher-gui` beside
itself, from any folder) and `README.txt`. The release file is `k2c-patcher-<version>-linux-x64.tar.gz` with one top folder,
`k2c-patcher/`, program bits kept and no owner names; `python -m k2c release --only pc` makes it
on Linux and unpacks it to start `--version` and `--help` with `PATH=/usr/bin:/bin`.

**What a Linux release build needs** (the developer's side; ran unmodified on 2026-12-08:
`release --only pc --test-signing --run-tests --depot <folder>`, 251 s with the unit suite, the
direct-connection library built in 28 s for both ABIs). Nothing was installed system-wide and no
root was used in the WSL distribution, which had none of these:

| Tool | Where it came from here | Used by |
|---|---|---|
| Python 3.14 with `requirements.txt` | `uv`'s Python build, a venv | everything but the package's own Python |
| the packaging Python | made by `package` itself, without root: micromamba and `apps/pc-patcher/linux-python.lock` ("The packaging Python" below): 19 MB and 57 MB downloaded the first time, then the PyPI packages as on Windows | the package |
| a JDK 17 (`JAVA_HOME`) | Temurin 17.0.21.1+2 `jdk_x64_linux` tar.gz, SHA-256 checked | the parts' Java side, the Steam tool |
| .NET SDK 8 (`dotnet` on `PATH`, `DOTNET_ROOT`) | `dotnet-install.sh --channel 8.0` | the mod and the patch tool (`linux-x64`) |
| an Android SDK (`ANDROID_SDK_ROOT`) with `aapt2`, platform 36 and NDK 27.2.12479018 | build-tools and platform zips; `android-ndk-r27c-linux.zip` unpacked with its links into `ndk/27.2.12479018` | the parts' manifest and resources; the direct-connection library |
| CMake and Ninja | `pip install cmake==3.31.6 ninja==1.11.1.4` into the venv | the direct-connection library |
| git | the distribution's | the library's pinned sources |
| `tools/pc-patcher` provisioned | `python -m k2c.pcpatcher provision --accept-terms --tools tools/pc-patcher --parts <a folder>` (as under "Reproduce") | the parts (Unity's managed parts) |
| a display (`DISPLAY`) | WSLg | the package step's window self-test (skipped without one; it must report Tk's `xft` font system) |

After the change of the packaging Python, `release --only pc --test-signing --skip-tests --depot
<folder>` ran again on 2026-12-08 (75 s, the packaging environment already made; its making was
not timed). Its release file, unpacked into a folder with a space in its name and started with
`env -i` and five variables, answered `--version`, walked the window's self-test with Tk's `xft`
font system while `tools/pc-patcher/package-env` and `micromamba` were moved away, and built an
arm64-v8a APK in the console from an empty patcher folder in 197 s including the downloads
(3,081,679,388 bytes; `apksigner verify`: v2 and v3).

**The packaging Python.** The package is made from conda-forge's Python 3.14.10 with the `xft`
build of Tk 8.6.13 and libXft 2.3.9, not from the Python that runs the command: the Python that
`uv` installs (python-build-standalone, Tk 9.0.4) has a Tk built without Xft, which can use only
the X server's core fonts (under XWayland the bitmap font `fixed`, one size and weight, without
✓ or •). `package` makes this environment itself, without root and without asking:

- micromamba 2.10.0-0 (`micromamba-linux-64`, 19,028,608 bytes, BSD-3-Clause) from
  `https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-0/`, pinned by
  SHA-256 in `pcpatcher.MICROMAMBA`, into `tools/pc-patcher/micromamba/`;
- the 40 conda-forge packages of `apps/pc-patcher/linux-python.lock` (an explicit list: each
  package's address on `conda.anaconda.org` with its SHA-256, which micromamba checks; 57 MB),
  installed with `--no-rc` (no `.condarc` of the user's) into `tools/pc-patcher/package-env/`
  (332 MB); micromamba's download cache is deleted afterwards;
- then, as on Windows, `PACKAGING_PINS` and `requirements.txt` from PyPI with pip.

A changed list, pin or micromamba makes the environment again. The list was made with
`micromamba create … "python=3.14.10" "tk=8.6.13=xft*" xorg-libxft` (its header says how).

What goes into the package from it: Python, Tcl/Tk 8.6.13, libXft and libXrender. PyInstaller
also collects X11 and font libraries (`libX11`, `libXau`, `libXdmcp`, `libfontconfig`,
`libfreetype`, `libpng16`); `package` takes them out again (`PACKAGE_HOSTS`, `system`), so the
player's own are used: fontconfig reads the system's `/etc/fonts`, cache and fonts, and no
`FONTCONFIG_FILE` is needed. Every symbol conda-forge's Tk and libXft take from fontconfig,
freetype, X11 and Xrender is in Ubuntu 22.04's versions (fontconfig 2.13.1, freetype 2.11.1,
libX11 1.7.5; checked with `objdump -T`). Started from the release file with `env -i`, the
window's process mapped `libtk8.6.so`, `libXft.so.2` and `libXrender.so.1` from `_internal/`,
`libfontconfig`, `libfreetype`, `libX11` and `libxcb` from `/usr/lib/x86_64-linux-gnu/`, and
the DejaVu fonts from `/usr/share/fonts`. The highest glibc symbol version in the package is
GLIBC_2.35, from `libgcc_s.so.1`, which PyInstaller takes from the build machine (Ubuntu 22.04),
as before; conda-forge's libraries ask for 2.17 at most. `package` refuses a Linux package whose
window's self-test does not report Tk's `xft` font system. Licences of what this adds: Tcl/Tk
(TCL), libXft and libXrender (MIT), GNU readline (GPL-3.0-only, for Python's `readline` module).

The packaged program starts without Python: from another folder with `env -i` and only `HOME` and
`PATH=/usr/bin:/bin` it answers `--version` and `source steps`, and with `PATH=/nonexistent` it
still answers `--version`. The Android build above ran the same way (`env -i`, five variables,
the program in a folder with a space in its name). Of the system it needs glibc 2.35 or newer
and, for the window, an X server (XWayland on a Wayland desktop) with the system's `libX11`,
`libxcb`, fontconfig and freetype and at least one font (all in a default desktop install); the
package brings zlib, `libstdc++` and `libgcc_s` (taken by PyInstaller from the build machine),
libXft and libXrender. PyInstaller sets
`LD_LIBRARY_PATH` to its own folder; both entry scripts put the caller's back before anything
starts another program, so the tools never load the package's libraries (and the console program
the window starts sets its own again). `k2c-patcher` without arguments prints its usage, as on
Windows; `k2c-patcher-gui` without a display (`DISPLAY` or `WAYLAND_DISPLAY`) says so and names
`k2c-patcher wizard`.

**The build (APK for x86_64, the packaged program, default mode with 8 compilers):** 3 min 30 s
wall time including the downloads, 197.5 s for the ten stages, peak resident memory 6.2 GiB (the
`convert` stage: il2cpp with the server collector; the other stages stay under 1.9 GiB), APK
3,080,659,472 bytes, work folder 8.1 GB. `apksigner verify`: verifies, v2 and v3. The audit:
2,077 programs started (`clang++` 1,369, `glslc` 700, `java` 5, `UnityLinker`, `il2cpp`,
`k2c-phonepatch`), none outside the patcher's folders. Stage seconds: patch 2.5, link-managed 6.8,
convert 20.3, compile 119.0, link-native 1.4, shaders 16.1, data 1.8 (by hard link), java 1.4,
package 7.0, sign 21.1. The same build from source took 203 s.

**The window on Linux** (2026-12-08, WSL 2 with WSLg's X server, XWayland; then still one program,
`k2c-patcher`, for the window and the console, before the window and the console program were
split). The one program `k2c-patcher` opened the window when started without arguments where there was a display; it was
started that way with `env -i` and only the display variables, and through `K2C Patcher.desktop`
the way GNOME's file manager starts a launcher (GLib's `g_desktop_app_info_new_from_filename` and
`g_app_info_launch`, which give the launcher's own path to `%k`). `gio launch` on the command line
does not give `%k` (GLib 2.72 reads the file as a key file there), so the launcher's line ends in
`./k2c-patcher: not found` when started that way; file managers were not tried.
`k2c-patcher --self-test` walks all 25 screens and saves their pictures: on Linux they are read
from the X server with `GetImage` on the window itself (`pcgui.capture_x11`, libxcb through ctypes,
the system's or the copy Pillow brings), the inside of the window only, since the title bar belongs
to the desktop and the screen as a whole cannot be read under XWayland. `package` runs the self-test
on Linux too when there is a display. Every picture was looked at: no clipped text after one fix
(the Linux download line was shortened: its licence address ran off the window), and again after
the change of fonts below. What differs from Windows:

- **Fonts.** Tk draws through Xft with the system's fontconfig ("The packaging Python"). The
  window takes the families of Tk's named fonts `TkDefaultFont` and `TkFixedFont` (fontconfig's
  `sans-serif` and `monospace`: here DejaVu Sans and DejaVu Sans Mono) at the sizes and weights
  Windows uses with Segoe UI and Consolas; the self-test's `self-test.json` records the font
  system and the two families. DejaVu Sans is wider than Segoe UI (13 % for the body text, about
  20 % in bold, measured with Tk), so a choice card's title may wrap on Linux ("Use the copy on
  this PC" does); nothing else was clipped at 920 x 660. The stage list's marks (✓ ● ○ ✕ ■) and
  the steps toggle's triangles (▸ ▾) are drawn as small pictures with smooth edges
  (`pcgui.mark_pixels`), since a system's sans may lack them; the bullet, the password dots and
  the ellipsis are characters the common sans fonts have. Before, with Tk 9 without Xft, every
  text was in X's bitmap font `fixed`, one size and weight, and those symbols were missing.
- The title bar is the desktop's (the dark title bar is Windows-only); the icon is set with
  `iconphoto` from the packaged PNG.
- The folder, zip and save pickers are Tk's own dialogs (they open; checked with pictures).
- "Show in folder" and "Show the key folder" use `xdg-open`, else `gio open`; a system with neither
  (a bare WSL) shows nothing and raises no error.
- The free-space line of step 5 names another file system by its mount point (`/media/you/USB`)
  where Windows names another drive letter.

One real build was driven through the packaged window with `--drive`: route "I have the files"
with the depot folder, terms agreed, the default server (it answered), from an empty patcher
folder. The window offers no ABI choice, so it built arm64-v8a: 3 min 36 s wall time including
264.6 MB of downloads, 196.8 s for the ten stages (3 min 38 s on the window's clock), peak resident
memory 6.0 GiB, APK 3,081,683,484 bytes, `apksigner verify` v2 and v3, the audit 2,077 programs and
none outside the patcher.

- **Steam sign-in** needs no Linux-specific code: the made-up-Steam tests
  (`tests/unit/test_pcsteam.py`, 20 run, the real-Steam one skipped) pass on Linux with a JDK 17,
  and `python -m k2c.pcsteam probe` (anonymous, run once) reached Steam in 2.7 s and read depot
  701162's public manifest and size (2,933,137,720 bytes). No account was used.
- `find_source()` looks where `k2c.steam` already looks on Linux (`~/.steam/steam`,
  `~/.local/share/Steam`) and also in `~/.steam/root`, the Flatpak folders
  (`~/.var/app/com.valvesoftware.Steam/.local/share/Steam` and `…/data/Steam`) and the Snap folder
  (`pctools.steam_roots`). Only the folder route was built here (no Steam in the test system).
- The memory check reads `MemAvailable` from `/proc/meminfo` where Windows asks for the commit
  headroom.
- **No AppImage.** It would need `appimagetool` and its runtime (another download to pin),
  FUSE 2 at run time (`libfuse2` is not installed by default on Ubuntu 22.04 and later), and gains
  little: the program writes nothing beside itself, and the `.desktop` file already gives a
  double-click start once the file manager allows launching it.

### The browser build on Linux

Not built. What it would take:

- **Unity's WebGL parts for Linux** come as one xz stream: `UnitySetup-WebGL-Support-for-Editor-
  6000.3.8f1.tar.xz` is 1,252,874,064 bytes and its index has a single block (5.8 GB unpacked), so
  no byte-range fetch is possible: the player would download all 1.25 GB and unpack the wanted
  files on the fly. The platform-neutral files (engine archives, `.jslib`, assemblies) could come
  by range from the Windows installer instead, as today; then only Emscripten's programs need the
  Linux package or another source.
- **Emscripten for Linux:** Unity's own build lives in that tar.xz; upstream's emsdk 3.1.39 Linux
  build is a different, unpatched toolchain and would need its own testing.
- **The registration writer** is a .NET program; the phone already runs it on .NET 8
  (`phoneweb.icall_layout`), so the Linux packs would do with an `apphost` beside it.
- **FFmpeg** for Linux from a publisher with stable, pinned addresses (not chosen).
- Then a manifest of the Linux files (`k2c/data/unity-manifest-webgl-…`), the `WEB_HOSTS` entry
  and a measured build. Estimate: two to four days, most of it the Unity download question and
  testing in browsers.

## macOS (not built)

No macOS code path exists; `pctools.OTHER_HOSTS` refuses it with this list:

- NDK `android-ndk-r27c-darwin.zip` (836,128,272 bytes, universal; `prebuilt/darwin-x86_64`, with
  symbolic links, which the range fetch now makes) and `build-tools_r36_macosx.zip`, each pinned
  by size and listing hash; `glslc` and clang run under Rosetta 2 on Apple silicon (to check).
- Temurin `jre_aarch64_mac` or `jre_x64_mac` tar.gz (its `Contents/Home` layout differs from
  Linux's: `java_vm` and `_unpack_tar` need it).
- .NET 8.0.34 runtime and host packs for `osx-arm64` and `osx-x64` from nuget.org (the native
  files are `.dylib`; the rule already matches them); the `apphost` must be signed ad hoc on
  Apple silicon or it is killed at start.
- The patch tool published for `osx-arm64` and `osx-x64`, also signed ad hoc.
- `HOST_SPECS` and `HOSTS` entries, `steam_roots` (`~/Library/Application Support/Steam`), a
  memory check (`vm_stat` or `sysctl`), `PACKAGE_HOSTS` (PyInstaller on that Mac, an `.app` or a
  folder) and `release.PC_HOSTS`.
- Signing and notarisation with an Apple developer account, or the player allows the program by
  hand in System Settings; quarantine attributes on the downloaded tools (`xattr`) to check.
- A Mac to build and measure on.

## The browser build

```
k2c-patcher build --target web --out game.k2cweb --accept-terms [--low-memory] [--server <host>]
k2c-patcher build --target both --out <folder> --accept-terms [--low-memory]
```

`--target browser` is the same as `web`. The wizard's step 1 offers it as "2 Browser build" and
"3 Both". The result is one file, `game.k2cweb` (`k2c/webbundle.py`): the player copies it to the
computer they play on and picks it on the site's Play page; nothing is uploaded.

The stages are `k2c/phoneweb.py`'s, the browser half of the phone patcher's pipeline, extended to the
whole build. The PC patcher runs them as it runs `k2c.phonebuild`'s: each in a process of its own
with the clean environment, measured, resumable, with the audit of every program started.

| Stage | What | Program |
|---|---|---|
| `patch` | the prebuilt browser mod (`parts/web/mod`) into the game's code, with the copy's DLC and version | our patch tool |
| `link-managed` | the game's assemblies and the WebGL player's engine assemblies staged (`il2cpp.stage`), then trimmed | Unity's `UnityLinker` |
| `convert` | C# to C++ | Unity's `il2cpp` |
| `compile` | 1,363 C++ files to WebAssembly objects, the phone's own driver (Unity's flags, no bee) | Unity's `clang++` |
| `registration` | the engine's start-up tables | Unity's `InternalCallRegistrationWriter` (on Windows' own .NET Framework 4.8) and `clang++` |
| `link` | one `emcc` link at `-O1` (binaryen not run inside the link) | Unity's Emscripten: node, `wasm-ld`, `llvm-objcopy` |
| `optimize` | `wasm-opt -O2` on its own, so its memory is its own | Unity's `wasm-opt` |
| `framework` | the framework script with our `.jspre` in Unity's placeholder | ours |
| `data` | the developer's data half (`webgame.build_data`): sounds as clip files, shaders, game data converted for the WebGL player and cut into the data pack, the ASTC texture pack | `ffmpeg`, the ASTC encoder, UnityPy |
| `site` | the code under names that carry its hash, gzip copies, the page, `k2c-build.json` with the relay | ours |
| `bundle` | `game.k2cweb`, then read back whole (every entry's CRC-32 and SHA-256) | ours |

**DLC** comes from the same place as for the APK (the copy's Steam manifest, the sign-in's licences,
or none for a folder or a zip): `web_build_config` takes `prepare_source`'s list and the `patch`
stage passes it to the patch tool. With `--target both` one list serves both targets (a unit test
holds that `build` calls `prepare_source` once).

**The relay** from step 4 goes into `k2c-build.json` as `config.K2C_RELAY_DEFAULT`, as the
developer's web build has it; the browser mod reads it there (`ModEnv.BuiltInRelayUrl`), and the
browser file's manifest names it as its `server` (the Play page shows it in the file's version line).
It is not compiled into the mod, so the code is the same for any relay. A key typed as `KEY@host`
stays out of the build, as for the APK.

### Measured

2026-12-08 on a 12-core desktop PC with 32 GB (about 5 GB free; other programs held the rest), `build --target web --low-memory` from an empty patcher folder
(`K2C_PATCHER_HOME` under `work/pc-web/`), run from source with the patcher's own parts, the copy
Steam has on this PC (`steamapps/content/app_701160/depot_701162`, game 2.5.0, all 211 files
match, no DLC listed by its manifest), the relay a local address that did not answer:

| Stage | Time | Peak memory, everything at once | Largest single process | Written |
|---|---:|---:|---:|---:|
| `patch` | 5 s | 383 MiB | 356 MiB | 15 MiB |
| `link-managed` | 15 s | 904 MiB | 876 MiB | 29 MiB |
| `convert` | 29 s | 2,921 MiB | 2,895 MiB | 1,250 MiB |
| `compile` (1,363 files, 2 at a time) | 769 s | 3,237 MiB | 3,197 MiB | 344 MiB |
| `registration` | 1 s | 60 MiB | 32 MiB | 1 MiB |
| `link` (`-O1`) | 8 s | 2,044 MiB | 1,992 MiB | 205 MiB |
| `optimize` (`wasm-opt -O2`) | 588 s | 4,459 MiB | 4,444 MiB | 93 MiB |
| `framework` | 0.2 s | 25 MiB | 25 MiB | 94 MiB |
| `data` | 351 s | 1,662 MiB | 1,662 MiB | 2.4 GB (the work folder grew from 3.9 to 6.3 GB) |
| `site` | 3 s | 141 MiB | 141 MiB | 94 MiB |
| `bundle` | 47 s | 39 MiB | 39 MiB | 1,582 MiB |
| **whole build** | **31 min** (07:14:58 to 07:46:03, downloads included; stages 1,823 s) | **4.4 GiB** (`optimize`) | | `game.k2cweb` 1,658,744,667 bytes |

- **Downloads:** 232,273,607 bytes (Unity's tools 36.6 MB, the WebGL parts and Emscripten
  155.2 MB, the tools' Windows runtime 4.9 MB, FFmpeg 35.5 MB).
- **The code:** WebAssembly 97.9 MB (23.0 MB as gzip), framework 0.7 MB. A first visit loads
  108 MB before Play (code 23 MB, data pack 84 MB, the sound list 0.4 MB).
- **Programs started** (the audit): `clang++.exe` 1,366, `ffmpeg.exe` 1,492, `wasm-opt.exe` 1,
  Unity's `python.exe` 1 (the Emscripten driver; node, `wasm-ld` and `llvm-objcopy` are its
  children), `InternalCallRegistrationWriter.exe` 1, `UnityLinker` 1, `il2cpp` 1, the patch tool 1;
  `outside_the_patcher` is empty.
- **Memory.** `optimize` is the ceiling: binaryen's `-O2` on the 98 MB module took 4.4 GiB and fit
  in the memory there was. With less, `--optimize roundtrip` (a read and write without passes, the
  phone's setting) costs a larger module; it was not needed here and not measured on the PC. The
  phone's figures for it are in phone-patcher-web.md.
- **Disk.** Measured by the size of the build's folder (the drive's free space also moved with other
  programs' work): 3.9 GB before `data`, **6.3 GB at its peak** in `data`, 4.2 GB at the end; the
  browser file 1.66 GB beside it; the tools 0.82 GB. With a downloaded game copy (2.9 GB) and the
  unpacked patcher (0.15 GB): 6.3 + 0.82 + 2.9 + 0.15 = 10.1, so **about 11 GB free** (the
  wizard's step 1 says so).
- **Time.** `compile` (2 compilers in low-memory mode) and `optimize` (one thread) are three
  quarters of it. The wizard says "about 30 to 90 minutes" with the low-memory settings or fewer
  than 8 cores, and "about 20 to 40 minutes" otherwise; the second figure is not measured (more
  compilers shorten `compile`; `optimize` and `data` stay).

**Does it run?** Against this run's output:

- `tests/integration/test_web_bundle.py` with `K2C_BUNDLE_BUILD` (the build's site folder) and
  `K2C_BUNDLE_FILE` (the patcher's `game.k2cweb`): 13 of 13, among them `RealBuild` (the game from
  plain files, from the picked file and after a worker restart, kept on the computer and removed,
  damaged and foreign files refused).
- `tests/integration/test_site_relay.py`, `RealGame`: the relay built from `services/relay` on
  loopback serves the Play page; the patcher's file is picked there, the game reaches "ready" and
  then "running" in Chrome with no page errors.
- `tests/integration/test_web_game.py`, `WebCampaign`, on the build's site folder: 8 of 9. A new
  campaign starts, the monarch rides, a night passes, frames keep coming, sound loads from the clip
  files, the save is written and survives a reload, nothing broke. The ninth,
  `test_boot_event_reports_the_browser`, expects `game_version` 2.5.0 in the boot event; the event
  carries Unity's `Application.version`, which this copy's own player settings
  (`globalgamemanagers`) give as 2.4.7. The test's expectation was changed to 2.5.0
  without a run; the build's own records (`k2c-build.json`, the patch report) say 2.5.0.

**The packaged program** (`work/pc-web/package`, made with this tree, browser parts included) then
ran the same browser build in one go from a third empty patcher folder, started with eight
environment variables (`SystemRoot`, `windir`, `PATH` of `System32` and the Windows folder, `TEMP`,
`TMP`, `USERPROFILE`, `LOCALAPPDATA`, `K2C_PATCHER_HOME`): 08:45:51 to 09:15:15 (29 min), the same
232,273,607 bytes downloaded, the same programs started (`outside_the_patcher` empty),
`game.k2cweb` 1,658,744,862 bytes. `test_site_relay.RealGame` passed on that file too. FMOD's
library (since removed from the package: the sounds' setup headers now come from the game copy's
own `UnityPlayer.dylib`, "Sounds without FMOD" below), the ASTC encoder and the sound export's
process pool worked inside the package.

### `--target both`

Measured right after, from a second empty patcher folder, the same copy and settings
(`build --target both --low-memory --out <folder>`), 07:58:04 to 08:43:31, **46 minutes**:

- The copy was checked once (211 files, all match) and its DLC list (none) read once; both
  targets were built from it.
- The APK first: its tools and Unity's parts for Android, 228.6 MB downloaded, the ten stages in
  14.5 min, `k2c-port.apk` 3,081,408,895 bytes.
- Then the browser file: **190.7 MB downloaded, all of it new parts**: Unity's WebGL parts and
  Emscripten 155.2 MB and FFmpeg 35.5 MB; Unity's tools and their Windows runtime **0 bytes**
  (already there from the APK). The eleven stages in 29.8 min, `game.k2cweb` 1,658,745,304 bytes.
- Downloads in all 419.4 MB. The patcher's folder peaked at 15.5 GB (the APK's build folder is kept
  for a later run, as with `--target android`), 13.6 GB at the end, with the browser file (1.66 GB)
  beside it: 15.5 + 1.66 + 2.9 + 0.15 = 20.2, so **about 21 GB free**.
- The wizard and `build` say before the start "about 30 to 60 minutes (in all)", or "about 45 to
  150 minutes (in all)" with the low-memory settings or fewer than 8 cores.
- Each result has its report beside it (`k2c-port.patcher.json`, `game.patcher.json`); a run now
  also writes `k2c-both.patcher.json` with the two and what they shared (added after this run).

### What the browser target needs from the PC

- **Unity's Emscripten for Windows**, by byte range from Unity's WebGL installer: the one the
  developer's build and the phone's tests use. Its `llvm/` folder has no `bin/` and lacks
  `VCRUNTIME140_1.dll`, which clang and `wasm-ld` import; the installer carries a copy beside its
  brotli (`BuildTools/Brotli/win_x86_64/`), and `pctools.Tools.lay_out_web` hard-links it in, and
  `clang.exe` beside `clang++.exe`. `phoneweb` takes the folder itself as `LLVM_ROOT` when there is
  no `bin/`, and tries `<name>.exe` where a program has no extension.
- **The registration writer** is a .NET Framework 4 program: Windows 10 and 11 have that framework,
  so it runs as it is (elsewhere it runs on .NET 8 as on the phone; "The browser build on Linux").
- **Sounds without FMOD.** Every sound clip is an FMOD container whose Vorbis stream lacks its
  setup header, named only by a checksum. The headers come from FMOD's own table of them inside the
  game copy's Unity player, `KingdomTwoCrowns.app/Contents/Frameworks/UnityPlayer.dylib`
  (`webaudio.player_library`, `fsbvorbis.library_headers`), the way the phone reads them from
  Unity's `libunity.so`; so the browser target needs no Unity download for them, and the copy check
  lists that file (`game_files`). All 6 headers of the 2.5.0 copy are there, and every one of its
  3,652 clips is rebuilt without re-encoding (measured on 2026-12-10: before, 3,604 rebuilt and 48 decoded with FMOD's library and encoded again; after,
  3,652 rebuilt with `fmod_toolkit` unimportable, the 3,604 byte-identical, the 48 decoding cleanly,
  every file identical to the phone's). A clip whose header is in neither the player nor what
  FFmpeg reproduces stops the build with its checksum; it does not happen with 2.5.0.
- **FFmpeg** from its publisher: asked only for a setup header the player lacks (it reproduces 3 of
  the 6 by encoding silence; `fsbvorbis.SetupHeaders`), so a normal build does not run it. It is the
  build `winget` installs as `Gyan.FFmpeg`; only the program and its licence are kept. Dropping it
  (35 MB of the download) is possible now and not done.
- **The packaged program** brings the data stage's library (`--collect-all astc_encoder`) and no
  FMOD (`--exclude-module fmod_toolkit`, `pyfmodex`), and its entry calls
  `multiprocessing.freeze_support()`: the sound export uses a process pool whose workers start the
  program again.

## Not done, not verified

- **The browser target:** measured with `--low-memory` only (the faster band of the estimate,
  20 to 40 minutes, is not measured); `--optimize roundtrip`, the fallback for less memory, was
  not run on the PC; `--target both` ran from source, not from the package; the wizard's
  "Browser build" and "Both" answers are covered by unit tests, not by a typed run; the result was
  played in Chrome on Windows only (Firefox, Safari, Edge, phones as in user-guide-browser.md).
- **`test_web_game.WebCampaign.test_boot_event_reports_the_browser`** fails on the patcher's
  build (and would on any build from this copy): it expects 2.5.0 where the boot event carries
  Unity's `Application.version`, 2.4.7 in the copy's player settings. Either the test reads the
  build's own version, or the mod reports `ModEnv.GameVersion` in the boot event; not changed here.

- **The version check** (2026-12-09) ran against a local stand-in server and in the self-test's
  window from source on Windows; it did not ask the public server (no release file is published
  there yet), did not run in the packaged programs or on Linux, and a click on its link opened a
  stub, not a browser.
- **No clean PC.** One whole Android build ran in one go from the packaged window (see "The
  window", "Tested"), on the PC that built it; a machine without Python, Git or any SDK was not
  available: the proof is the bare environment and the audit, not a second PC.
- **x86_64 was not built on Windows** by the patcher (the tools for it are fetched; `--abi x86_64`
  is wired). On Linux it was ("Linux x64"); arm64 was not built on Linux.
- **Linux:** the packaged program and its window ran in WSL 2 only (WSLg), not on a desktop
  distribution: no file manager, no Wayland-only session, no scaling above 100 % were tried; the
  `.desktop` file was started through GLib only; the window's fonts were seen with DejaVu Sans
  only (the test system's default sans; Noto Sans, Cantarell, Ubuntu as the default, a system with
  a color emoji font, and other distributions' fontconfig, freetype and libX11 were not tried); the
  Steam sign-in route and the zip route were not run as builds; the
  browser target is not built; the arm64 APK from Linux was not installed on a device (the x86_64
  one passed the emulator's play check).
- **The default mode** (more compilers, the server collector) was measured once on Windows, by the
  window's build (4 min 3 s of stages, the compile 2 min 41 s, on an idle PC with memory free); the
  Windows figures above are `--low-memory`'s.
- **Full generic sharing** (`--generics full`) was not run through the patcher; the phone build's
  figures for it are in phone-patcher-build.md.
- **The zip and `--use-anyway` routes** of step 2 are covered by unit tests on made-up folders, not
  by a build. The Steam sign-in route is tested against a made-up Steam only (see "Steam
  sign-in", "Not proven without a real account").
- **The server check** met an answering server once (`k2c.911bob.dev`, "Reachable, version 0.1.0",
  2026-12-08, from the window); a closed server with a key was not tried.
- **The signing key** is a new one in the patcher's folder (`%LOCALAPPDATA%\k2c-patcher\keys`), not
  the developer build's key: an APK from the patcher does not install over one from
  `python -m k2c build`, and the other way round.
- **The list of the game's expected hashes** (`parts/game-<version>.json`) and the list for Unity's
  files are shipped inside the patcher and have no tracked home for the game's list yet; whether
  names and hashes of game files may be tracked is open (Unity's list is at
  `k2c/data/` since stage 4). The parts are made only from a build PC's copy that matches the
  phone patcher's tracked list of the pinned version (`k2c/data/depot-<manifest>.json`, made with
  `--steam-manifest` and so checked against Steam's own manifest): `pcpatcher.pinned_list_problems`,
  at the start of `make_parts`. Patcher 0.2.1's lists came from a copy that Steam had updated in
  place from 2.5.0, with old bytes left at the end of `resources.assets.resS` and
  `sharedassets0.assets.resS`, and refused every correct copy of 2.5.3.
- **The patch tool's size** (71 MB) is its own .NET runtime. It could run on the runtime Unity's
  tools bring instead (about 0.6 MB shipped); not tried.
- **Licences:** the Android SDK licence's wording is from search summaries; the notices of the
  fetched tools are kept beside them (`NOTICE`, `NOTICE.toolchain`, the JRE's `legal/`). What the
  release file itself ships is listed in its `NOTICES.txt` ("Packaging"); it no longer ships
  FMOD's library. On Linux the conda-forge libraries (libXft, libXrender, GNU readline) are not in
  `k2c/pcnotices.py` yet.
- **Windows SmartScreen and antivirus** reactions to an unsigned PyInstaller program were not looked at.

## Reproduce

```
python -m unittest tests.unit.test_pcpatcher
python -m k2c.pcpatcher provision --accept-terms --tools tools/pc-patcher --parts work/pc-patcher/parts
python -m k2c.pcpatcher parts --out work/pc-patcher/parts --tools tools/pc-patcher        # ours: needs the dev tools
python -m k2c.pcpatcher parts --out work/pc-web/parts --tools tools/pc-patcher --web --webgl <WebGLSupport folder>
python -m k2c.pcpatcher build --target android --out out.apk --accept-terms --low-memory
python -m k2c.pcpatcher build --target web --out game.k2cweb --accept-terms --low-memory
python -m k2c.pcpatcher build --target both --out <folder> --accept-terms --low-memory
python -m k2c.pcpatcher wizard
python -m k2c pcpatcher package --out work/pc-patcher/package --parts work/pc-patcher/parts
python -m k2c release --only pc --depot <depot folder>    # on Windows the zip, on Linux the tar.gz
```
