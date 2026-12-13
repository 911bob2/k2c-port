# The phone patcher: Steam sign-in and the download of the game copy

The patcher app gets the player's own copy of the game from Steam on the phone itself: an
ordinary sign-in (account name, password, Steam Guard), a look at what the account owns, and a
download of the game's macOS depot into the app's private storage. This page says how that
works, what is kept and what is not, what was tested and how, and what only someone with a Steam
account can test.

The sign-in was tested with a real Steam account on a real phone (2026-12-10), following "What must
be tested by hand". The automated tests use a made-up Steam.

## The library

[JavaSteam](https://github.com/Longi94/JavaSteam) 1.8.0 (MIT), the Java port of SteamKit that the
Android Steam clients Pluvia and GameNative use. No other library was evaluated; the alternative,
writing the wire protocol, the manifest format and the chunk decryption anew, was not weighed
further.

It comes with 32 more jars at run time, all pinned in `apps/android-patcher/app/steam-libs.json`
with their SHA-256 sums. The app's Gradle build takes exactly that list from Maven Central, with
no transitive resolution, and checks every file against
`apps/android-patcher/gradle/verification-metadata.xml` (34 MiB; nothing of it is in the
repository; a file with another sum stops the build). `k2c/patcherapp.py` can still fetch the same
list into `tools/phone/steam/` for the tests that run the library on the PC:

| Library | Licence (as declared) |
|---|---|
| JavaSteam 1.8.0 | MIT |
| Kotlin standard library 2.2.21, kotlinx-coroutines 1.10.2, kotlinx-io 0.8.0, kotlinx-serialization-core 1.9.0, JetBrains annotations | Apache-2.0 |
| Ktor client 3.3.3 (core, CIO, WebSockets and their parts) | Apache-2.0 |
| OkHttp 5.3.2, Okio 3.16.4 | Apache-2.0 |
| Apache Commons Lang 3.20.0 | Apache-2.0 |
| protobuf-java 4.31.1 | BSD-3-Clause |
| Bouncy Castle provider 1.83 (JavaSteam asks for it by name) | MIT |
| XZ for Java 1.11 (LZMA chunks) | 0BSD |
| zstd-jni 1.5.7-6 (Zstandard chunks; brings `libzstd-jni` for each ABI) | BSD-2-Clause |
| SLF4J API 2.0.17 | MIT |

All of these can be combined with this AGPL project; the app's notices have to list them when
the patcher is released (not done yet).

Cost: the libraries are 29 MB of dex in five files, unshrunk; the test APK grew from 0.13 MB to
12.6 MB. Shrinking with R8 was not tried. JavaSteam is built for Java 17; on the emulator's
Android 16 it runs as it is. **Below Android 14 it is untested**: older Androids lack some Java
library classes, and the build would then need Android's "core library desugaring", which the
no-Gradle build does not do yet. The app's minSdk is still 28.

## The flow

| Step | What happens | Code |
|---|---|---|
| Connect | to one of Steam's connection servers (WebSocket over TLS), up to three tries | `JavaSteamBackend.connect` |
| Sign in | Steam's authentication session: the library asks Steam for the account's RSA key, encrypts the password with it and sends it. | `JavaSteamBackend.begin` |
| Steam Guard | Steam says what it accepts. If it offers the approval in the Steam app, the patcher waits for it ("open the Steam app on this phone and approve, then come back") and a code typed in meanwhile is sent to the same session. If it wants a code only (from the app, or by e-mail), the patcher asks for it. A wrong code can be tried again. There is no QR path: the Steam app is on the same phone. | `begin`, `code`, `await` |
| Token | Steam hands back a refresh token. The patcher signs in with it, and keeps it (see below). | `SteamSignIn.after` |
| Ownership | The account's licence list names packages; their public descriptions name app ids. The game is app 701160. Of the DLC the game knows (the ids in `SteamSignIn.DLC`, the game's DLC app ids as its `DlcData` maps them), the owned ones are written to `files/steam/owned.json` for the build stages, which must enable exactly those. An account without the game is refused and nothing is kept. | `JavaSteamBackend.ownership`, `RealSteamSource.remember` |
| Depot | The app's public description gives depot 701162 (macOS) and its manifest on the `public` branch. The download then asks for the manifest of the game version the patch is made for (`manifest` in the app's `depot.json`, set as `SteamSignIn.manifest`), as `download_depot 701160 701162 <manifest>` does in the Steam console: Steam updated the game on 2026-12-07, and the public manifest (6471002288107979868 since then) no longer fits the patch. DLC depots of the same app are taken only if the DLC is one the game knows and the account owns it; the soundtrack's depot (988810, 2.2 GB) is never fetched. Today Steam's description yields no such depot (Norse Lands' depot 1708680 did not qualify; why was not looked into), so in practice one depot is downloaded. | `JavaSteamBackend.depot`, `SteamSignIn.download` |
| Download | Depot key and manifest request code from Steam (both need an owning account), the manifest from a content server, then the chunks. | `JavaSteamBackend.manifest`, `chunks` |

The download's bookkeeping is the patcher's own (`DepotDownload`), not the library's:

- The free space is checked against what is still to be written (plus 64 MB) before the first byte.
- A file is written as `name.k2c-part`; every chunk is checked against its SHA-1 (its name in the
  manifest); the finished file is checked against the manifest's SHA-1 of the whole file and only
  then gets its name.
- After an interruption (network loss, cancel, a killed app) the next run reads the part files
  and fetches only the chunks whose SHA-1 is wrong or missing; complete files are recognised by a
  record of size, time and the SHA-1 they were checked against (`.k2c-depot-files`, first line
  `k2c-depot-files 2`) and not read again. The record counts only when that SHA-1 is the one the
  manifest of this run gives the file: a file recorded for another manifest (an earlier game
  version) is hashed again and kept only if its content is what the new manifest wants. A record
  without the SHA-1 (patcher 0.2.0 and earlier) is not read, so every file is hashed once more.
- After the download of every depot, files and folders in the game folder that none of the
  downloaded manifests lists are deleted (`DepotDownload.prune`, switched on by the phone app with
  `SteamSignIn.prune`, which the phone app and the PC patcher's `PcSteamTool` switch on): what an
  earlier game version had and the new one does not. The app's own files at the top of the folder
  (names starting with `.k2c-`) stay. Names are compared without regard to case (the manifests come
  from a Mac depot, whose file system ignores case), so `StreamingAssets/y` on disk is the file a
  manifest lists as `streamingassets/Y`. Anything that is not a plain file or folder (a symbolic
  link, a Windows junction or another reparse point, read with `NOFOLLOW_LINKS`) is deleted as a
  link and never entered, even when its name is listed, and no folder is entered whose real path
  leaves the game folder, so nothing outside it is touched. The stage's log says how many files
  went.
- A chunk that fails or arrives damaged is tried four times, each time from the next content
  server, with a growing pause.
- File names come from the network: a name that would leave the folder is refused.
- Symbolic links of the macOS app bundle are not created; they are listed in `.k2c-depot-links`.
  The build reads `Contents/Resources/Data` and `Info.plist`, which are plain files.
- Chunks are fetched one at a time. That costs minutes over 2.9 GB compared with several at once;
  it was left simple.

The copy goes to the game folder (`Download/K2C_Patcher/game`, or `files/depot/` in the app's
private storage where the public folder cannot be used), where the pipeline's stages find it like a
copy the player put there (`LocalDepot`). The pipeline's first stage (`@builtin:source` in
`pipeline.json`) never takes a copy as it is (patcher 0.2.1; phone-patcher-flow.md, "The copy must
be the supported version"): a copy whose record of an earlier full check against `depot.json` still
holds is used; on this route a copy in the game folder that does not pass the full check is updated
in place by downloading the supported manifest over it (only what differs is fetched); with no copy
the download runs with the kept sign-in. Its progress is the stage's bar
(`@progress <MB done> <MB in all> downloading, MB`), and after it the full check runs ("checking the
game files", N / M files) and writes the record. A download that still does not match stops with
"The download finished, but its files do not match version X: ... Retry downloads them again."
On this route the player's "use anyway" for a copy does not count: the download fixes the copy.

## What is stored, and what is not

| | Where | |
|---|---|---|
| The password | nowhere | Read from the field into a `char[]`, given to the library's sign-in call, the field emptied and the array zeroed when the call returns. The library holds it as a string until its request is sent; that copy cannot be zeroed and goes with the garbage collector. It is not written to storage, a log, an intent or the run's record. |
| The refresh token and the account name | `files/steam/session.bin` | Sealed with an AES-256-GCM key made inside the Android Keystore (`TokenVault`), which cannot leave the device. Kept until "Sign out of Steam", which deletes the file and the key. A token Steam no longer accepts is deleted too. |
| What the account owns | `files/steam/owned.json` | App ids only: `{"app": 701160, "game": true, "dlc": [...]}`. |
| The Steam log | `files/steam/steam.log` (at most 256 KB) | Every line passes the `Redactor`, which replaces the account name, the password, any code and the tokens with `[hidden]`, whatever produced the line. The library's own logging is never switched on for a sign-in. |
| The game copy | `files/depot/` | Removed with the app's data. |

Sign-out does not tell Steam to revoke the token (the library has no call for it that was found).
The player can do that in Steam: Settings, Security, "Deauthorize all devices". The patcher shows
up there as "K2C Port patcher (Android)".

## What was tested, and how

| | How | Result |
|---|---|---|
| The download's rules (fresh run, second run fetches nothing, resume after network loss fetches only the rest, damaged chunk fetched again, flaky network retried, a damaged finished file repaired by one chunk, no free space stops before writing, cancel keeps what was written, names that leave the folder refused) | `android/patcher/javatest/.../SteamTests.java` on the PC against `FakeSteamBackend`, run by `python -m unittest tests.unit.test_patcherapp` | 18 of 18 pass |
| The sign-in's steps (wrong password, code wrong then right, code by e-mail, approval in the app, a code during the wait for the approval, offline, throttled, account without the game, kept token, expired token deleted, sign-out) | the same, against the fake | pass |
| No account name, password, code or token in the log, also when an error text of a lower layer contains them | the same | pass |
| Only owned DLC depots, never the soundtrack | the same | pass |
| The pinned list: every jar a release with a checksum; a download with other content is deleted and stops the build; no jar in the repository | `tests/unit/test_patcherapp.py` | pass |
| The real library against the real Steam, **as nobody**: connect, anonymous sign-in, the public description of app 701160 (depots 701161 to 701163, branches `public` and `legacy`, depot 701162 is macOS at manifest 4978316722650737260, 2.93 GB), and that depot key and manifest are refused without an account | on the PC (JDK 17) and on the emulator (Android 16) through the app's `steam_probe` switch; `test_7` | pass on both (5 to 16 s) |
| The screens on the emulator against the made-up Steam of the test build: refused sign-in, Steam Guard code wrong then right, the sealed file, the DLC summary, the first stage downloading the made-up depot and the owned DLC's depot, sign-out | `tests/integration/test_patcher_app.py`, `test_1` and `test_6` | pass (7 of 7 device tests, emulator `test_patcher`, Android 16, 4 GB) |

The made-up Steam (`FakeSteamBackend`) is in the app's sources and can be switched on only in the
debuggable test build (intent extra `steam_fake=1`); the switch is kept in `files/steam/fake` so a
made-up sign-in is never offered to the real Steam after a restart.

## What must be tested by hand

These need an account that owns the game, so no test of this repository does them. On the test
device, with the app's data cleared (`adb shell pm clear org.k2c.patcher`) and at least 4 GB free:

1. Open the app, go to "Your copy of the game", enter the account name and the password, press
   "Sign in".
2. If the screen says to approve in the Steam app: open Steam on the phone, approve, come back.
   Then repeat the sign-in once and type the code from the Steam app instead of approving.
3. Check the summary: "owns Kingdom Two Crowns and N of 6 DLC: ..." must name exactly the DLC the
   account owns.
4. Close and reopen the app: the screen must show the summary again without asking for the
   password.
5. Continue, choose the Android game, start. The first stage must download about 2,800 MB.
   Switch the network off for a minute in the middle: the stage fails, "Try again from where it
   stopped" goes on without starting over. Kill the app once in the middle: the same.
6. Afterwards `adb shell run-as org.k2c.patcher ls files/depot/KingdomTwoCrowns.app/Contents/Resources/Data/Managed`
   lists `Assembly-CSharp.dll`, and the folder's size is that of the Steam copy on the PC.
7. `adb shell run-as org.k2c.patcher cat files/steam/steam.log` must contain neither the account
   name nor the password.
8. "Sign out of Steam", then reopen: the form is back.
9. In Steam's settings, look at the authorised devices: "K2C Port patcher (Android)" is listed.

Not known until then: whether Steam accepts the session's device name and platform as sent,
whether an account with e-mail Steam Guard behaves as coded, whether the content servers ask for
a CDN token for this depot (not requested by the code), whether Steam hands out the older
manifest that the patch needs now that the public branch has moved on (the Steam console does),
and the download's speed.

## What users should be told

What the README says, and why:

- The patchers are not made or approved by Valve, and neither is JavaSteam: it is a community Java
  port of SteamKit2 (SteamRE, "Steam Reverse Engineering"). Valve's own tools are the Steam client,
  its console (`download_depot`, the "download it yourself" route) and SteamCMD.
- The same way of downloading is common in community projects, checked on 2026-12-10:
  DepotDownloader (SteamKit2, since 2013, about 3,600 GitHub stars), which the downloaders of
  Operation Throwback (old Rainbow Six Siege builds, owners only) and BS Manager (Beat Saber
  versions) are built on; ArchiSteamFarm (SteamKit2, since 2015, about 13,900 stars); the Android
  clients GameNative (JavaSteam, about 12,300 stars) and Pluvia (JavaSteam). No statement of Valve
  allowing or forbidding such clients was found. Steam Support lists use of an "unauthorized
  (hacked) Steam client" among reasons for account restrictions; the community reports found
  (forum threads, not Valve statements) name no action against accounts for downloading owned
  games. The README says Valve "does not usually act" on that basis;
  that is the project's wording, and using the patcher stays the player's decision.
- The Steam Subscriber Agreement makes the account holder responsible for the account and its
  password. The patcher sends the password to Steam only; the source is there to check that.
- Steam treats it as a new device: an e-mail about a new sign-in may follow, and the device
  appears in the account's list, where it can be removed.
- A copy on the device ("use a game copy already on this device") needs no sign-in at all.
