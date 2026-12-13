# Release checklist

The maintainers' checklist for a release, in order. One line per item: what, then the command or
the place. Items marked **(maintainer)** need the project's maintainer (keys, accounts, the server); the
rest any contributor can do once the maintainer agrees. Struck items are done.

## A. Decide first

1. **(maintainer)** Unity's terms for fetching engine parts on phones: keep the fetch, ask Unity, or
   drop it (facts in `docs/patchers/phone-patcher-unity.md`, "Unity's terms"; D31).
2. ~~**(maintainer)** Play on its own host name (D35).~~ Decided 2026-12-09: Play stays at `/play/` on the same
   host, also with accounts; the game runs in a sandboxed frame with an opaque origin and the
   session is an ordinary persistent cookie for `/api/v1/` (D39, `docs/services/accounts.md`, "The
   Play page on the same host"). A Play host stays an optional
   extra for other servers; browser saves live per host name, so moving later loses them.
3. **(maintainer)** "Connect directly" on by default or not (players then see each other's address;
   `docs/research/direct-path.md`, "Default").
4. **(maintainer)** The game icon's closeness to the official one (`design/icons/chosen/`).

## B. Fix what blocks a release (found while writing this list)

5. ~~One format for `release.json`.~~ Done 2026-12-08: the "games" form everywhere;
   `k2c/patchbundle.py` writes and checks it (`check`), the members and their readers are in
   `docs/patchers/patcher-versions.md`, "The release file"; `tests/unit/test_patchbundle.py`
   (`ReleaseFile`) holds the writer, the sample, the game's form and `get.js` together.
6. ~~The Play page in the server image.~~ Done 2026-12-08: `python -m k2c sitebuild` assembles
   the web root (the site, `play/`, `play/game/`) and the image is built with it; the relay sends a
   policy per path and can move Play to its own host (`K2C_RELAY_PLAY_HOST`);
   `docs/services/relay.md`, "Headers by path"; Go tests, `tests/integration/test_site_relay.py`.
7. ~~With Play on its own host name, the Play page's menu links break.~~ Done 2026-12-08: the
   relay redirects a request for a site page on the Play host to the site's host
   (`K2C_RELAY_SITE_HOST`, else the Play host's name without `play.`); `docs/services/relay.md`,
   "A separate Play host"; Go test `TestPlayHostSitePages`.
8. ~~A release key option for the patcher APK.~~ Done 2026-12-08:
   `python -m k2c patcherapp --release --keystore RELEASE.p12 --key-alias ALIAS` (password from
   `K2C_PATCHER_KEY_PASS`, else asked for); a release without a keystore is refused
   (`docs/patchers/phone-patcher-app.md`, "Build and test").
9. ~~A packaging command for the PC patcher.~~ Done 2026-12-08:
   `python -m k2c pcpatcher package --out <folder>` (pinned PyInstaller in a private environment
   under `tools/pc-patcher/`; `docs/patchers/pc-patcher.md`, "Packaging").
10. Measure one real join's bytes on the relay (`K2C_RELAY_METRICS=1`,
    `k2c_relay_bytes_forwarded_total`) and set the byte-rate bursts to twice that if a join waits
    (`docs/services/relay.md`, "Why these limits").

## C. Tests, at the release commit

11. `python -m k2c guard` and `python -m k2c test unit`.
12. `python -m k2c test --strict` on a quiet PC with the emulator started headless
    (`python -m k2c device emulator <avd>`), the device suites with an arm64 build installed by
    `adb install --abi arm64-v8a`.
13. `python -m k2c test backend backend-docker backend-proxy` (the relay, its image, behind the
    proxy stand-in).
14. `K2C_PATCHER_APP=1 K2C_DEVICE=<emulator> python -m unittest tests.integration.test_patcher_app -v`,
    and the real build in the app (`RealBuildInTheApp`, `docs/patchers/phone-patcher-app.md`).
15. `K2C_RUN_WEB=1 python -m unittest tests.integration.test_web_bundle -v` (the Play page and its
    worker in Chrome).

## D. The repository

16. ~~**(maintainer)** Create the public repository and note its address.~~ Done:
    https://github.com/911bob2/k2c-port.
17. ~~Put that address into the docs and the site.~~ Done: `README.md`, `CONTRIBUTING.md`,
    `docs/user-guide-android.md`, `docs/user-guide-pc.md` and the site's pages name it.
18. ~~Set `project.source` in `apps/site/design/licences.json` to that address (it goes into every
    APK's `NOTICES.txt`) and into `apps/site/licences.html`.~~ Done.
19. **(maintainer)** Review the release branch, merge it into `main`, and push.

## E. Keys

20. **(maintainer)** Make the patch-bundle signing key outside the tree:
    `python -m k2c.patchbundle keygen --out <a folder outside the repository>`. It writes
    `private.pem` (not encrypted) and `public.pem`.
21. **(maintainer)** Back up `private.pem` in two places offline. Without it no patch can ever reach the
    patchers already out; whoever has it can sign code that players build into their games.
22. Never use the test keys: `work/patcher-app/test-patch-key/` (made by the integration tests)
    and `work/patcher-app/debug-key/` (signs every patcher APK built today). Both are throwaway.
23. **(maintainer)** Make the patcher APK's release keystore and back it up the same way: an update of
    the patcher signed with another key does not install over the old one.

## F. Build the release files

24. At the release commit, with nothing uncommitted and `python -m k2c test unit` passed there (item
    11): one command makes both release files on this PC (Windows; Unity, the game's Mac copy, the
    Android SDK and NDK, the .NET SDK and a JDK 17, as for a developer build; no device):

    ```
    build_release.bat --keystore <release.p12> --key-alias <alias> --patch-key <public.pem>
    ```

    (`python -m k2c release` with the same arguments elsewhere.) No `--release-url`: the project's
    builds ask only `https://<the server>/release.json` (item 30), so a self-hoster's players ask
    the self-hoster's server (`docs/patchers/patcher-versions.md`, "The version check"). The keystore's password comes from
    `K2C_PATCHER_KEY_PASS` or a prompt at the start. Into `dist/release/` it writes
    `k2c-patcher-<version>-arm64-v8a.apk`, `k2c-patcher-<version>-windows-x64.zip`, beside each a
    `.sha256` (`sha256sum` format) and a `.json` (`{"version": "<one line>"}`), and
    `release-files.json` (every file with its size, SHA-256, versions, the signing certificate's
    SHA-256 and the commit). It refuses to start without a signing choice, from a tree with
    uncommitted changes (`--allow-dirty` overrides, and the files then say so) and without a passed
    unit run recorded for this commit (`--run-tests` runs it first, `--skip-tests` does without).
25. What the command does, in this order, into `work/release/` (`--work`): the direct-connection
    library for both ABIs; for each ABI asked (`--abi`, default `arm64-v8a`) the phone's patch tool
    and the device Python; the phone parts (needs Unity and the game copy); for each ABI the tool
    bundle and the patcher APK (release variant, the app's JVM unit tests in the same Gradle run);
    then the PC patcher's parts (Android and browser), its package and the zip. Downloads of
    third-party tools come from the caches under `tools/`. A step that finished before with the same
    inputs (the tracked files it reads, its options, the game copy, the steps before it) is skipped;
    `--clean` starts over; `--only apk` or `--only pc` makes one of the two files. Each step writes
    `work/release/logs/<step>.log`, and a failed step names its log.
26. The command checks what it made and stops when a check fails: `aapt2 dump badging` (package
    `org.k2c.patcher`, version, native code only the ABI asked, not debuggable), `apksigner verify`
    (and the certificate is the one the build used), every `lib/<abi>/*.so` an ELF file of that ABI,
    the tool archive in the APK the bundle just made, the bundle complete; the zip unpacked into an
    empty folder, both programs there, and its `K2C_Patcher_cli.exe --version` and `--help` run with
    only `System32` on `PATH`; last, every file in the APK and the zip, archives inside them
    opened (the tool bundle's xz and k2cb, jars, zips, tar.gz), searched for this PC's home folder,
    the repository's folder and the work folder in either slash style, ASCII and UTF-16: release
    files carry no build paths (`k2c/buildpaths.py`; the native builds map their folders with
    `-ffile-prefix-map`, the patch tool is published without debug information). By hand:
    `python -m k2c.buildpaths dist/release/<apk> dist/release/<zip>`.
    Then read `dist/release/release-files.json`: the commit, `"trial": false`, the certificate
    equal to that of your keystore (`keytool -list -v -keystore <release.p12>`), `"patch_key": true`
    on the APK and on the zip (the same public key is built into both: the phone patcher's
    `BuildConfig.PATCH_KEY`, the PC patcher's `_internal/k2c/patch-key.pem`).
    A trial build (`--test-signing`: the throwaway key, the side files say "test-signed trial
    build") is never uploaded as a release.
27. **(maintainer)** Keep the keystore, its password and `private.pem` out of the tree and out of any
    folder the command writes; nothing in it makes or reads a release key.
28. **(maintainer)** Run that zip once on a clean Windows PC from start to end (never done: the packaged
    program ran only the second half of a build).
29. The patch bundle:
    `python -m k2c.patchbundle make --key <private.pem> --out work/patch-release --base-url <where the bundle is served> --notes "<one or two sentences>" --patcher-version <patcher version> --patcher-page <release page> --android dist/release/<apk> --pc dist/release/<zip> --download-url <where the APK and zip are served>`,
    then `python -m k2c.patchbundle verify <bundle> --signature <sig> --key <public.pem>` (it also
    says whether the PC patcher's build files are there: one bundle serves both patchers,
    [patcher-versions.md](patchers/patcher-versions.md), "Patch bundles in the PC patcher") and
    `python -m k2c.patchbundle check work/patch-release/release.json`. `make` and `verify` refuse a
    bundle whose files name this PC's home folder or the repository's folder (`k2c/buildpaths.py`).
    `--min-patcher <version>`
    is the oldest patcher that can apply the patch (default: this tree's patcher version; the
    bundle and `games.<V>.min_patcher` get the same value). Only when older patchers must stop
    building, add `--min-version <version>` (and `--min-version-android` / `--min-version-pc` for
    one of them): a patcher older than that refuses to start a build until the player gets the
    new one ([patcher-versions.md](patchers/patcher-versions.md), "Which patch works with which
    patcher"). Leave it out for an ordinary release. Release 0.2.0 sets `--min-version 0.2.0`: every
    patcher before it is no longer supported.
30. `release.json` (written by item 29, the "games" form): patcher version, its page, the APK's and the
    zip's name, size and SHA-256; the patch for game 2.5.3. Replace the sample
    `apps/site/release.json` with it (remove `"sample"`); the site serves it as
    `https://k2c.911bob.dev/release.json`, the one address the checks of the project's builds ask
    (the game, the phone patcher and the PC patcher, each for the server it was built for).
31. **(maintainer)** Upload the APK, the zip (each with its `.sha256`) and the patch bundle to the
    repository's release page (https://github.com/911bob2/k2c-port/releases).

## G. Deploy the relay and the site

32. On the server: `python -m k2c.sitefonts`, then in `services/relay/` a `.env` with
    `K2C_RELAY_VERSION=1.0.0`, `K2C_RELAY_TRUSTED_PROXIES` and `K2C_RELAY_STUN` (Play stays at
    `/play/` on the site's host, item 2), then `docker compose up -d --build` (`docs/services/self-hosting.md`).
33. **(maintainer)** Put `k2c.911bob.dev` behind a TLS proxy as in `docs/services/self-hosting.md`.
34. From outside: `python -m k2c relaycheck wss://k2c.911bob.dev`; then open `/`, `/get`,
    `/release.json` and `/play/` in a browser.

## H. Tests that need a real account and devices

35. **(maintainer)** A real Steam sign-in in the patcher on a phone: the nine steps of
    `docs/patchers/phone-patcher-steam.md`, "What must be tested by hand".
36. **(maintainer)** A real arm64 phone: install the release patcher; build with sign-in; note the
    estimate at the start and the real time; install; touch-only start, five nights, save, kill,
    continue; export and import the signing key; a second build with "download it yourself" and
    **Choose zip** (base game only, no DLC).
37. **(maintainer)** Co-op between that phone and another player over mobile data through
    `k2c.911bob.dev`, and the direct connection between two homes.
38. **(maintainer)** The Play page with a browser file in Firefox, Safari and Edge, and on a USB stick.
39. **(maintainer)** Then publish the release page and the repository.
