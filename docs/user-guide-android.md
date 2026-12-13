# Make the game on your phone

This guide takes you from the K2C Port patcher app to Kingdom Two Crowns installed on your phone. The
words in **bold** are what the app shows.

<!-- Sources: docs/patchers/phone-patcher-flow.md (the steps and their texts), the app's screens
     in apps/android-patcher/app/src/main/kotlin/org/k2c/patcher/ui/, docs/patchers/phone-patcher-app.md
     (14 GB, build times, the signing key), docs/patchers/phone-patcher-build.md (storage),
     docs/patchers/phone-patcher-steam.md (sign-in), apps/site/get.html (allowing installs). -->

The app has built and installed the game on a real phone, and its Steam sign-in has been used with
a real Steam account. Build times depend on the phone; a fast phone took about 6 minutes, a 4 GB
phone can take several hours.

## What you need

- Kingdom Two Crowns on your Steam account.
- An Android phone with a 64-bit (arm64) processor and Android 9 or newer.
- About 14 GB of free storage for the build, and 2.9 GB more to install the game.
- A charger and Wi-Fi: the game download from Steam is 2.9 GB.

## 1. Install the patcher

1. Download the patcher APK from `https://k2c.911bob.dev/get` or from the release page
   (https://github.com/911bob2/k2c-port/releases).
2. Open the downloaded APK from your browser's downloads.
3. Android asks whether your browser may install apps. Tap **Settings**, turn on **Allow from
   this source**, then go back and tap **Install**.

The same switch is under Settings, Apps, Special app access, Install unknown apps. The names
differ a little between phone makers.

## 2. The five steps

Open **K2C Port Patcher** and tap **Start**. Every step shows "Step N of 5" and a Back button.

### Step 1: What do you want to build?

Pick **Android game**. Under the choices the app shows **Needs about N GB free. You have M GB.**
**Next** stays off while there is too little space and says how much to free.

**Browser build** makes one file, **game.k2cweb**, that you open on the K2C Port website from any
computer; **Both** makes the Android game and then that file. They need more space (the line under
the choices says how much) and, in step 3, two more downloads. The browser build has run only on
the test emulator so far, not on a phone.

### Step 2: Sign in to Steam

Type your Steam account name and password and tap **Sign in**. Your password goes to Steam only
and is not saved. Then **Approve the sign-in in your Steam app, or type the code it shows.** You
can switch to the Steam app (or your e-mail, for a code sent there) and come back: the sign-in
stays open meanwhile, and a notification, **Steam sign-in is open**, leads back to it. **Cancel
sign-in** gives it up.

When it worked, the app names what your account owns: the game and your DLC. The DLC listed there
is the DLC the built game will have. Each time you open this step, the app asks Steam again, so a
DLC you bought (or refunded) since shows here; **Check again** asks once more. If Steam cannot be
reached, the app keeps the last list and says **Steam could not be reached. This is what the
account owned at the last check.**

The home card names the DLC of your last build (**DLC in this build: ...** or **No DLC in this
build.**). When your account owns other DLC than that build was made with, the card says so in one
line, for example **Your account now owns Norse Lands. Build again to add it.** A build again
downloads only the new DLC's files and redoes the build steps; the game copy you have is kept.

If you would rather not type your Steam password into the app, tap **I want to download it
myself** (next section).

The patcher is not made or approved by Valve. It signs in as a Steam client would, with an
open-source library, and downloads only what your account owns. Steam may e-mail you about a new
sign-in, and lists the patcher as **K2C Port patcher (Android)** among your devices, where you can
remove it. **Sign out** in the app asks first, then deletes the kept sign-in.

### Step 2, the other way: Download it yourself

You download the Mac version of the game with Steam on a computer and bring it to the phone.

1. On a computer where Steam is signed in, open the Steam console:
   - Windows: press Win+R, type `steam://open/console`, press Enter.
   - Mac, in Terminal: `open steam://open/console`
   - Linux, in a terminal: `steam steam://open/console`
2. In the console, type this and wait for "Depot download complete" (about 2.9 GB):
   `download_depot 701160 701162 8192917642263231940`
   If you downloaded an earlier version this way before, delete the folder `app_701160` (step 3
   says where) first: when Steam updates an earlier download, it can leave old bytes at the end of
   files that got smaller, and the patcher then finds that 2 files differ.
3. Steam prints the folder it saved to, `depot_701162`. Usually:
   - Windows: `C:\Program Files (x86)\Steam\steamapps\content\app_701160\depot_701162`
   - Mac: `~/Library/Application Support/Steam/steamapps/content/app_701160/depot_701162`
   - Linux: `~/.steam/steam/steamapps/content/app_701160/depot_701162`
   (The Mac and Linux places are not checked on a real install yet.)
4. Zip that folder: right-click it and choose "Compress to ZIP file" (Windows) or "Compress" (Mac).
5. Copy the zip to the phone, by cable or a cloud drive, then tap **Choose zip** (or **Choose
   folder** if you copied the folder unzipped).

The app checks every file it needs: **Checking files, 812 of 1,240**. Then:

- **This is Kingdom Two Crowns 2.5.3. All files match.** Tap **Next**.
- **This is not the Mac version of Kingdom Two Crowns.** Tap **Choose again** and pick the right
  folder or zip.
- Some files differ or are missing: **N files differ from version 2.5.3 and M are missing. The
  build may fail, or the game may not work.** Use **Show files** to see which, then download again,
  tap **Choose again** and pick the new zip. **Use anyway**, then **Use anyway** again in the
  question that follows, builds with these files; the result says that they did not pass the check.

On this route the game has no DLC. The app says: **DLC ownership can't be verified this way. You
won't be able to access DLC content. To play with your DLC, go back and sign in with Steam.**

You can delete the zip from the phone after the check.

### Step 3: Download

**Two downloads. You can leave the app; they continue and resume if interrupted.**

- **Your game from Steam**: Mac version, 2.9 GB (not shown when you brought the files yourself).
- **Engine parts from Unity**: about 50 MB (about 150 MB for a browser build or Both). **These
  files come from Unity under Unity's terms.** Read **Unity's terms**, tick **I agree**, then tap
  **Download**.

Use Wi-Fi. On Android 13 and later the app asks at the first **Download** whether it may show
notifications; with them on, the progress shows while you are away.

A download that stops says why in a red box, with **Details** and **Share log** in it, and the
game's row says how much is already on the phone (**130 of 2,800 MB already here**). **Retry**
fetches only the rest.

### Step 4: Server

**Online play goes through a relay server. Leave this unless you host your own.** The field holds
`k2c.911bob.dev`. Tap **Check** to see whether the server answers. If a friend runs a closed
server, type `KEY@their.host` as they gave it to you; the key is not built into the game, and you
type it once more in the game's network panel.

### Step 5: Build

The app says **This turns the game's code into an app for this phone. It takes about T on this
device.** and **Keep the phone on its charger. You can lock the screen or use other apps. If the
phone stops the build, it carries on from where it was.**

- If the app shows **Some phones stop long tasks to save battery. Allow this app to run without
  that limit while it builds.**, tap **Allow** and allow it in the system's setting.
- On a phone with little memory the app shows **This phone has little memory** and **The build
  runs one piece at a time. It can take several hours.** Tap **Continue** to go on.

Tap **Start building**. The ring shows the percent and the time left; **Details** shows the stages
and the log. **Stop and start over** stops the build and deletes what was built so far; the
downloads are kept. The arrow at the top and the phone's Back both go to the home screen; the
build goes on, and **Show the build** leads back.

On the emulator used for testing a build took 7 to 15 minutes, a browser build 13 minutes and
both 24 minutes, on a PC's processor cores; on a phone expect much longer.

A browser build ends with **Your browser build is ready.** and where the file is
(**Download/K2C_Patcher/game.k2cweb**). Copy it to a computer, open the K2C Port website there and pick
the file. With **Both**, if one half stops, the other is kept: the app says which one is finished
and **Try the browser build again** (or **Try the Android build again**) runs only the half that
stopped.

## 3. Install the game

**Your game is ready.** Tap **Install**. The first time, Android asks whether the patcher may
install apps: the app shows **Allow this app to install apps**; tap **Open the setting**, switch
on **Allow from this source** and come back: the install goes on by itself. Confirm Android's own
question.

The game appears as **K2C Port**. A second entry, **K2C Port saves**, has **Save to a file**,
**Load from a file** and **Licences**.

## 4. Keep the signing key

The result screen shows **Signing key** with **Export key** and **Import key**.

**Updates must be signed with the same key, or Android makes you uninstall first and your saves
are lost. Keep a copy.**

Tap **Export key**, choose a password of at least 8 characters and keep the file and the password
somewhere other than the phone. On a new phone, or after reinstalling the patcher, tap **Import
key** before you build. Importing replaces the key on the phone.

If you have lost the key: open **K2C Port saves**, tap **Save to a file**, keep the file, uninstall
the game, install the new build, then **Load from a file**.

## Where the files are, and freeing space

The big files are in **Download/K2C_Patcher**, where any file manager shows them:

- **game/**: the game files (2.9 GB), downloaded from Steam or brought by you.
- **k2c-port-2.5.3-0.2.0.apk**: the built game (about 3 GB), named by its version.
- **game.k2cweb**: the browser file, when you built one.

Unity's parts, the build tools, the signing key and the Steam sign-in stay in the app's own
storage. The folder has a hidden **.nomedia** file so that the gallery and music apps leave the
game's pictures and sounds alone.

The patcher's menu, **Storage**, lists each part with its size and a **Delete** button. Each one
first says what deleting it frees and costs, for example **Delete to free 2.9 GB. To build again,
for a new patch or a new DLC, you will have to download them again.** or, for the APK, **The
installed game keeps working. To install it again or on another phone, you will have to build it
again.** The result screen says how much these files take (**These files take 5.9 GB.**) with
**Free space**, which opens the same list. The signing key is never in the list.

If you keep the game files, the next build (a new patch, a DLC you bought) skips their download.
If you keep the APK, you can install the game again without building.

**After reinstalling the patcher** (Android 11 and later): Android lets an app read only the files
it made itself. If you kept the app's data when you uninstalled it, nothing changes. If not, the new
install cannot read the game files the old one left there. The home
screen says **Game files from an earlier install** and offers **Allow all files access** (the app
can then use them) or **Download again** (the files go into a new folder, **game-2**; delete the old
**game** folder with a file manager to get its space back).

On Android 9 and 10 the app asks for access to files on the **Storage** screen; without it, the
files stay inside the app.

## 5. Updates

When a new patch exists, the patcher's home card says **Patch 0.2.1 available** and the game says
once at its title screen **Patch 0.2.1 is available. Update with the K2C Port patcher.** In the
patcher, tap **Update**, then **Update and build**: it downloads the patch, checks its signature
and builds again with the saved game copy, Unity's parts, your answers and your key. Then install as before; your kingdoms
stay.

An update does not download the game or Unity's parts again, but the build itself runs again in
full, so it takes about as long as the first build.

Both checks ask a small file once a day and send nothing about you or your phone. To switch them
off: the patcher's menu, **Advanced**, **Check for new patches once a day**; in the game, **Check
for patches** on the Mod page (in the options menu).

## Play together

Open the pause menu and its multiplayer button. To host, switch on **Allow online joining** and
give the other player the code that appears (6 letters and digits, like `K7M-P3Q`). To join, type
the host's code into the field and press **Connect**. Both need the same game version and patch;
if not, the game says who has to update.

## When something goes wrong

| What you see | What to do |
|---|---|
| **Not enough space: 3.1 GB more needed.** or **Free up N GB more.** | Delete apps, videos or downloads until the line says you have enough. After the game is installed, the menu's **Storage** screen deletes the game files, the APK and the rest one by one; the installed game stays. |
| **Steam did not accept the account name or the password.** | Check both and try again. |
| **Steam did not accept that code. Codes change every 30 seconds; try the current one.** | Type the code the Steam app shows now. |
| **Steam is refusing sign-ins from here for a while (too many tries).** | Wait, then try again. Or use **I want to download it myself**. |
| **This Steam account does not own Kingdom Two Crowns.** | Sign in with the account that owns the game. |
| **Steam could not be reached.** | Check the internet connection and try again. |
| **Android closed the patcher while you were away, so the sign-in was lost. Sign in again; Steam sends a new request.** | Sign in again. On phones that close apps quickly, approve in the Steam app soon after tapping **Sign in**. |
| **Steam no longer accepts the kept sign-in. Sign in again.** | Sign in again; Steam ended the kept sign-in (for example after a password change). |
| **The download stopped on an error inside the app. Share the log.** | Not your connection: tap **Share log** in the red box and send the log with your report. |
| The time left is several hours | Normal on phones with 4 GB of memory. Keep the phone on its charger; you can lock it. |
| The build stopped or the app was closed | Open the app: the home screen says **The build stopped** or **The build is paused**. Tap **Resume** to go on from where it stopped, or **Start over** to begin again at step 1 (your downloads stay). |
| **Handed over. Android asks you to confirm.** and nothing happens | Look for Android's install question in the notifications, or tap **Install** again. |
| Android says the app cannot be installed over the old one | The new build was signed with another key. Import the old key and build again, or save your kingdoms to a file and uninstall first (section 4). |
| **No answer from this address.** in step 4 | You can go on; the game cannot play online with that server until it answers. |
| Something else failed | **Details** (in the menu of the home screen: **Details and log**), then **Copy log**, **Export log** or **Share log**, and report it with the log at https://github.com/911bob2/k2c-port/issues. |
