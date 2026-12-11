# Phone patcher: the flow the user sees

The specification (2026-12-07). The app walks through five numbered steps and a result
screen. Every step has one short explanation in plain words: what happens and what the user has to
do. No filler, no enthusiasm, no restating the heading.

A step counter ("Step 2 of 5") and a Back button are on every step. A step that is already done
shows its result and can be passed with Next.

## Step 1: What to build

Heading: **What do you want to build?**

Text: "Pick what to make from your copy of the game."

| Choice | Line under it |
|---|---|
| Android game | An APK for this phone. |
| Browser build | One file you open on the K2C Port website from any computer. |
| Both | |

Under the choices: "Needs about N GB free. You have M GB." N depends on the choice. Next is
disabled while there is too little space, with the missing amount shown.

## Step 2: Sign in to Steam

Heading: **Sign in to Steam**

Text: "The game is downloaded from Steam with the account that owns Kingdom Two Crowns."

Fields: account name, password. Under them: "Your password goes to Steam only and is not saved."

After Sign in: "Approve the sign-in in your Steam app, or type the code it shows." (one code field)

When signed in: "Signed in as NAME. Owned: Kingdom Two Crowns, DLC A, DLC B." If the account does
not own the game: "This account does not own Kingdom Two Crowns." and no Next.

A button under the form: **I want to download it myself**. It opens the alternative step 2 below,
for people who would rather not type their Steam password into this app.

## Step 2, alternative: Download it yourself

Heading: **Download it yourself**

Text: "Download the Mac version of the game with Steam on a computer, then bring it to this phone."

Numbered instructions, one screen, each command with a Copy button:

1. "Open the Steam console on a computer where Steam is signed in."
   - Windows: "Press Win+R, type `steam://open/console`, press Enter."
   - Mac: "In Terminal: `open steam://open/console`"
   - Linux: "In a terminal: `steam steam://open/console`"
2. "In the console, type this and wait for 'Depot download complete':"
   `download_depot 701160 701162 MANIFEST`
   MANIFEST is the manifest id of the game version this patcher supports, so Steam fetches that
   exact version even after the game has been updated. Under it: "It is about SIZE."
3. "Steam prints the folder it saved to. It is called `depot_701162`." With the usual places:
   - Windows: `C:\Program Files (x86)\Steam\steamapps\content\app_701160\depot_701162`
   - Mac: `~/Library/Application Support/Steam/steamapps/content/app_701160/depot_701162`
   - Linux: `~/.steam/steam/steamapps/content/app_701160/depot_701162`
   (The Mac and Linux paths are to be verified on a real install before release.)
4. "Zip that folder: right-click it and choose 'Compress to ZIP file' (Windows) or 'Compress'
   (Mac)."
5. "Copy the zip to this phone, by cable or a cloud drive, then pick it here."
   Buttons: **Choose zip**, **Choose folder** (a folder copied over unzipped also works).

The depot is a folder holding the Mac app bundle. The patcher uses only the game's data inside it
(`Contents/Resources/Data`: the code assemblies, the data files, `StreamingAssets`) and the version
in `Info.plist`; the Mac program itself is not used. The user zips the whole folder anyway: one
instruction, no picking of subfolders. The zip is read straight from where the user put it and
unpacked into the app's storage; it can be deleted afterwards.

### The check

After picking, the patcher hashes every file it needs and compares with the list of expected hashes
it ships for the supported game version (hashes only; generated from Steam's manifest for that
version). Progress: "Checking files, 812 of 1,240".

- All match: "This is Kingdom Two Crowns VERSION. All files match." Next.
- Not the game at all (the marker files are missing): "This is not the Mac version of Kingdom Two
  Crowns." No bypass; Choose again.
- Some differ or are missing: "N files differ from version VERSION and M are missing. The build may
  fail, or the game may not work." with a "Show files" list, **Choose again** and **Use anyway**.
  Use anyway asks once more: "Build with files that did not pass the check?" and then goes on. The
  result screen and the log say that the check was bypassed.

The same check runs on files downloaded through the sign-in route (there it should always pass).

### DLC on this route

Checked on 2026-12-07: nothing in the files says which DLC an account owns. All DLC content is in
the base depot (Steam's public description lists only the three base depots), the game asks the
running Steam client at run time, and `appmanifest_701160.acf` lists only the base depot. So this
route builds the base game.

Decision (2026-12-07): this route says only what is true and useful to the player, and
does not explain where DLC content lives. The line on the screen, under the check's result:

"DLC ownership can't be verified this way. You won't be able to access DLC content. To play with
your DLC, go back and sign in with Steam."

There is no shortcut that reads the licence list and reuses the brought files. A player who wants
DLC uses the sign-in route from the start: it signs in, downloads the game itself into its own
folder, and enables the DLC the account owns. There is no list where the user declares DLC by hand,
and "Use anyway" on a failed file check never changes which DLC is enabled.

## Step 3: Download

Heading: **Download**

Text: "Two downloads. You can leave the app; they continue and resume if interrupted."

| Row | Detail |
|---|---|
| Your game from Steam | Mac version, SIZE. |
| Engine parts from Unity | 50 MB. "These files come from Unity under Unity's terms." with a link "Unity's terms" and a checkbox "I agree" that must be ticked before this row starts. |

Build tools are inside the app; there is no row for them unless a later version has to download a
toolchain (then it is a third row here).

Each row has its own bar, done/total in MB, and a state: waiting, downloading, checking, done,
failed with Retry. "Wi-Fi recommended" when the connection is metered.

## Step 4: Server

Heading: **Server**

Text: "Online play goes through a relay server. Leave this unless you host your own."

One field, filled with `k2c.911bob.dev`. It accepts a host name, a host with port, or a full
`wss://` address, each with a closed server's key in front (`KEY@host`). The key is taken out:
the game is built with the address alone, and the player types `KEY@host` once in the game's
network panel. A Check button reads the server's `/healthz` (`service`, `version`, `protocol`,
`open`; docs/services/relay.md), never sending the key:

- an open K2C Port relay: "Reachable, version X."
- a closed one and no key typed: "Reachable, version X. This server needs a key: type it in front
  of the address, KEY@host." (shown as a warning); with a key typed, a line saying the key is not
  built into the game and goes into the game's network panel;
- another relay protocol: "This server speaks relay protocol N; this patcher builds games for
  protocol 1."; an answer that is not a K2C Port relay: "This address answers, but it is not a K2C Port
  server."; an older relay version: "This address answers as an older K2C Port server;
  its owner needs to update it.";
- nothing: "No answer from this address."

An unusable address does not block Next; it shows "The game will not be able to play online with
this address until it answers." The PC patcher's step 4 gives the same lines.

## Step 5: Build

Heading: **Build**

Before starting, the text depends on the device:

- normal: "This turns the game's code into an app for this phone. It takes about T on this device."
- low memory: "This phone has little memory, so the build runs one piece at a time. It can take
  several hours." with Continue and Cancel, as a dialog.

Under it: "Keep the phone on its charger. You can lock the screen or use other apps. If the phone
stops the build, it carries on from where it was."

T comes from a short calibration (compile a few sample files, scale by the known amount of work)
and from the device class until the calibration has run.

While building: an overall bar with percent, "About T left", elapsed time, the list of stages with
their own bars, the current item count ("compiling 312 of 937"), and the sign of life ("last
report N s ago").

**Stop and start over** is always available. It asks: "Stop the build? What was built so far is
deleted. Downloads are kept." Confirming stops the tools, deletes the work folder and returns to
step 1 with the earlier answers filled in. A separate "Delete downloads too" is in the menu.

Protection that is not text: a foreground service owns the build, a wake lock keeps the CPU on,
progress is saved after every stage and every few items, and a killed process resumes.

## Result

Android game: "Your game is ready." Install button. First time: "Android will ask you to allow
installs from this app."

Browser build: "Your browser build is ready." Save file button. "Open SERVER on a computer and pick
this file."

Signing key: "Updates must be signed with the same key, or Android makes you uninstall first and
your saves are lost. Keep a copy." Export key, Import key.

Also here: View log, Export log, Build again.

## Look and behaviour taken from Morphe's manager

The patcher app of the Morphe project is the model, taken from where its licence allows. Researched 2026-12-07: its app is GPL version 3 with added terms (no misrepresenting the
origin, modified versions marked as such, no rights to the name), and its name and logo are
reserved. Its code is Kotlin with Jetpack Compose and built around patching APKs with its own
library, so none of it is copied here. What is taken is the way it behaves, rebuilt in this app's
own code, under this app's own name and icon:

- **Nothing to configure by default.** The five steps ask only what cannot be guessed. Everything
  else (generics mode, job count, the log) is behind **Details** on the build screen and an
  **Advanced** page in the menu.
- **A home card once a game has been built.** Opening the app then shows one card: the game's name,
  `GAME-PATCH` installed, the date, and its state ("Up to date", "Patch 0.1.1 available", "Not
  built yet"). Tapping it offers Update, Build again, Install again, Browser file. The five
  steps start from "Not built yet" or "Build again".
- **One progress ring on the build screen**, with the percent and the time left inside it and the
  current stage named under it. The list of stages and the log are under Details, closed at first.
- **Re-patching reuses what is saved**: the game copy, Unity's parts, the answers to the steps and
  the signing key. Update asks nothing unless something is missing; then it opens step 3, where
  every download happens (a build never downloads).
- **The app opens on the home card.** A run that stopped or was closed waits there with **Resume**
  and **Start over** (which asks first); nothing is taken up by itself.
- **Battery prompt.** Before the build starts on a device where battery optimisation applies to the
  app, one line and a button: "Some phones stop long tasks to save battery. Allow this app to run
  without that limit while it builds." It opens the system's own setting; the build works without
  it, on phones that do not stop it.
- **Themes**: follow the system, light or dark, with the device's accent colour where Android
  offers one (Material You), and a pure black option for dark.
- **Result actions in a row**: Install, Save, Share log, Home.

Not taken: the name, the logo, the colours as a brand, any text, any code.

### Feel

The aim is the feel of that app: smooth, Material 3. It is an inspiration, not a port; not
every screen or setting of theirs is wanted. What we used is credited: an "Inspired by" line with a
link on the About page and in the notices file, naming the Morphe manager and saying that no code of
theirs is included (and, should a file ever be adapted from theirs, that file keeps their licence
and notice and is marked as modified).

Consequence for the toolkit: the screens are written in Kotlin with Jetpack Compose and Material 3
(dynamic colour, the standard motion and components), and the app is built with Gradle. The
no-Gradle build was a constraint of the game's own Java shell, not of this app. The engine under
the screens (pipeline, service, tools, Steam source, signing key) stays as it is, in Java.

### The build screen's technical panel

Under the progress ring, a compact live panel, always visible:

| Reading | Source |
|---|---|
| Memory: tools now and peak, device free | the children's `VmRSS` and `VmHWM`, `MemAvailable` |
| Swap in use | `/proc/meminfo` |
| CPU: percent across cores, per-tool share | `/proc/<pid>/stat` deltas of the children |
| Jobs running, of the number allowed | the engine |
| Temperature and throttling state | `PowerManager.getCurrentThermalStatus`, where the device reports it |
| Storage: written by this build, free | the work folder's size, `StatFs` |
| Current item and rate | "compiling 312 of 937 · 1.8 files/s" |

Readings update once a second and are drawn as small moving bars or sparklines, not as a wall of
numbers. **Details** opens the stage list with per-stage time and peak memory, and the live log in
a monospaced view with copy and export.

## Wording rules

- Say what happens and what to do. One or two sentences a step.
- Numbers with units. Real sizes and times, not "a while".
- No exclamation marks, no "Great!", no "Let's", no "simply", no "seamless", no apologies.
- Errors say what failed and what to try: "Steam did not accept the password." "Not enough space:
  3.1 GB more needed."
