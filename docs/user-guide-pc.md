# Make the Android game or the browser file on a PC

The PC patcher builds the same Android game as the phone patcher, on a Windows PC, from your own
copy of Kingdom Two Crowns. You then copy the APK to your phone and install it there. It also makes
the browser file (`game.k2cweb`) that you open on the K2C Port site's Play page
([user-guide-browser.md](user-guide-browser.md)). It is a window with the same five steps as the
phone app, one screen each.

<!-- Sources: docs/patchers/pc-patcher.md (sizes, downloads, measured build, what is untested),
     the window's own words in k2c/pcgui.py, the wizard's in k2c/pcpatcher.py, apps/site/get.html
     (checking the download). -->

**Not tested yet:** the PC patcher on a clean PC (a whole build from its window was tested on
one PC only), the Linux patcher on a desktop Linux (it was built and tested in WSL 2
only, and does not make the browser file yet), macOS (not built), Windows SmartScreen
and antivirus programs.

## What you need

- Kingdom Two Crowns on your Steam account. Steam does not have to be installed on this PC: the
  patcher can sign in and download the game by itself (step 2).
- Windows, 64-bit, and about 12 GB of free disk space: up to 8.2 GB while the build runs, 2.9 GB
  for the game copy, 0.6 GB for the build tools and 0.1 GB for the patcher. When Steam already
  has the Mac copy on this drive, its 2.9 GB are there already.
- An internet connection for the first run: the patcher downloads 229 MB of build tools from
  Google, Adoptium, Maven Central and Unity (about 30 seconds on a fast line).
- For the browser file instead: about 11 GB of free disk space (up to 6.3 GB while the build runs,
  1.7 GB for the file, 0.8 GB for the build tools, and the game copy and the patcher as above),
  and 232 MB of downloads from Unity (its WebGL parts and its compiler for the browser) and
  FFmpeg's publisher (an audio encoder). For both: about 21 GB.
- An Android phone with a 64-bit (arm64) processor to play on, and a way to copy a 2.9 GB file to
  it (USB cable or a cloud drive).

Nothing is installed on the PC. Everything the patcher fetches goes into
`%LOCALAPPDATA%\k2c-patcher\`.

## 1. Download and check the patcher

1. Download the zip from `https://k2c.911bob.dev/get` or from the release page
   (https://github.com/911bob2/k2c-port/releases). It is
   about 67 MB.
2. Check it. Open a command prompt where the file is and run
   `certutil -hashfile FILE SHA256` (FILE is the zip's name). Compare the result with the SHA-256
   on the download page. If they differ, delete the file and download it again.
3. Unzip it (right-click, "Extract All"). It is about 159 MB unpacked. Keep the files together:
   the programs need the `_internal` and `parts` folders beside them.

## 2. The game files

The build needs the Mac version of the game, which Steam does not install on Windows by itself.
The patcher can download it for you when you sign in with Steam (step 2 below); then skip this
section. To download it yourself, use the Steam console (the window shows these steps too, under
**How to download it yourself**, with a Copy button for the line):

1. Press Win+R, type `steam://open/console`, press Enter.
2. In the console, type this and wait for "Depot download complete" (about 2.9 GB):
   `download_depot 701160 701162 8192917642263231940`
3. Steam saves it to
   `C:\Program Files (x86)\Steam\steamapps\content\app_701160\depot_701162`.

If you downloaded an earlier version this way before, delete the folder `app_701160` before step 2:
when Steam updates an earlier download, it can leave old bytes at the end of files that got
smaller, and the patcher then finds that 2 files differ.

The patcher finds that folder by itself. You may also give it the folder, or a zip of it, by hand.

## 3. Run the five steps

Double-click **K2C_Patcher_gui.exe** in the unzipped folder. The window shows one step at a time, with
**Back** and a button for the next step at the bottom (Enter presses it).

- **Step 1 of 5: What do you want to build?** Click **Android game**, **Browser file** or **Both**
  (one after the other; the game copy and the tools are fetched once). The free space it needs is
  shown under the choice.
- **Step 2 of 5: Your copy of the game.** Choose how the patcher gets the game:
  - **Sign in with Steam.** The patcher downloads the Mac version (2.9 GB) with your Steam account
    and builds in the DLC your account owns. Type your account name and password and click
    **Sign in**; when Steam asks, type the Steam Guard code and click **Send code**, or approve the
    sign-in in the Steam app and click **Continue**. The password goes to Steam only and is not
    saved; the field is emptied as soon as you click. The window then says which DLC the account
    owns and shows the download. The patcher keeps no sign-in, so the next time it asks again. The
    first sign-in also downloads a Java runtime and the Steam library (about 85 MB, once).
  - **Use the copy on this PC** appears when the patcher found the folder from section 2. Click
    **Check this copy**.
  - **I have the files.** Pick the folder with **Folder…** or a zip with **Zip…**, then click
    **Check the files**. The window says: "DLC ownership can't be verified this way. You won't be
    able to access DLC content. To play with your DLC, go back and sign in with Steam."

  Every copy is checked, with a bar while it runs:
  - **This is Kingdom Two Crowns 2.5.3. All files match.** Click **Next**.
  - **This is not the Mac version of Kingdom Two Crowns.** Give it the `depot_701162` folder.
  - **N files differ from version 2.5.3 and M are missing. The build may fail, or the game may not
    work.** Delete the folder `app_701160`, run the `download_depot` line again and click
    **Choose another copy**; **Use these files anyway** builds with them all the same.
- **Step 3 of 5: Downloads.** About 230 MB, once: Google's files under the Android SDK licence and
  Unity's files under Unity's terms (the links open in your browser). For the browser file: Unity's
  build tools, its WebGL parts and its compiler for the browser, and FFmpeg under the GPL. Tick
  **I agree to these terms**; **Next** stays off until you do. Nothing is downloaded before the
  build starts.
- **Step 4 of 5: Server.** Leave `k2c.911bob.dev` as it is. If a friend runs a closed server, type
  `KEY@their.host`; the key is not built into the game, you type it once more in the game's network
  panel. The window asks the server and shows its answer; if it does not answer, you can build
  anyway.
- **Step 5 of 5: Build.** Where to save the APK (`k2c-port.apk` in your Downloads folder unless you
  pick another place with **Browse…**), the browser file (`game.k2cweb`) or, for both, the folder
  for the two; how long it should take; the free space. **Use less memory (slower)** is for PCs with
  little memory free; the window ticks it by itself when memory is short. Click **Start the build**.

While it builds, the window shows the percent, about how many minutes are left, and each stage
with a tick when it is done. **Details** shows the log. **Stop** asks first; what is done is kept,
and **Go on** carries on from where it stopped. Closing the window during a build also asks first.

On a 12-core test PC with about 5 GB of memory free, a build took 12 minutes,
the browser file 31 minutes. The patcher estimates 10 to 20 minutes for the APK with 8 or more
cores and enough memory free, else 30 to 60 minutes; for the browser file 20 to 40, else 30 to 90.

At the end: **Your game is ready**, with the file and its size (k2c-port.apk, 2.87 GB; the browser
file is about 1.54 GB), **Show in folder**, and what to do next. Copy the browser file to the
computer you want to play on and pick it on the Play page; nothing is uploaded.

If the build stops with an error, the window shows the reason in a red box. **Save log…** or
**Copy log** keep the log for a bug report; **Retry** goes on from the stage that failed.

## 4. Keep the signing key

**Updates must be signed with the same key, or Android makes you uninstall first and your saves
are lost.** The key is in `%LOCALAPPDATA%\k2c-patcher\keys`. Copy that folder somewhere safe
(another drive, a USB stick) and put it back before you build an update on another PC.

This key is not the phone patcher's key: a game built on the PC does not update over one built on
the phone, and the other way round.

## 5. Install on the phone

1. Copy the APK to the phone: connect it by USB, choose "File transfer" on the phone, and copy the
   file into Download; or put it in a cloud drive and download it on the phone.
2. On the phone, open the APK from the Files app.
3. Android asks whether that app may install apps. Tap **Settings**, turn on **Allow from this
   source**, go back and tap **Install**.

The phone needs 2.9 GB free to install it. The game appears as **K2C Port**; **K2C Port saves**
has **Save to a file** and **Load from a file**.

## Updates

When a new patch exists, the game says once at its title screen **Patch 0.2.1 is available.
Update with the K2C Port patcher.** Open the patcher, get the new patch (below), build again with the
same key in place, and install the new APK over the old one (or use the new browser file). Your
kingdoms stay.

The patcher looks too: once a day when it starts, it asks the server you build for (step 4;
`k2c.911bob.dev` unless you chose your own) for its small `release.json`. It sends nothing about
you or your PC, and stays silent when it gets no answer. What it shows at the bottom of the start
screen:

- **Patch 0.2.1 is available. You have 0.2.0.** with **Update**: press Update to download the
  patch (a few megabytes) from the address in `release.json`. The patcher checks that it is the
  file the release names and that it is signed with the project's key, then puts it in place; the
  line then says **Patch 0.2.1 is installed. Builds use it from now on.** Nothing is downloaded
  until you press Update. If the patch is refused, the line says why and the patcher keeps building
  the patch it had. On the command line `wizard` asks whether to download it before its first
  step, and `K2C_Patcher_cli updates patch` downloads it.
- **Patch 0.2.0 needs patcher 0.3.0 or newer. You have 0.2.0.**: this patch needs a newer patcher;
  download it from **Open the release page** (opened only when you click it).
- **Patcher 0.2.1 is available. You have 0.2.0.** with **Open the release page**: a newer patcher
  to download when you like.

On the command line `wizard` and `build` print the same line first.

Rarely, a release makes older patchers stop building (for example when a new game version needs
new tools). The start screen then says **This patcher is too old. Get patcher 0.3.0 to build; you
have 0.2.0.** and Start is off; `wizard` and `build` stop with the same line. Download the new
patcher from the release page. The game you built before keeps working.

To turn it off, run `K2C_Patcher_cli updates off` in the patcher's folder (see "Without the
window"); `updates on` turns it back on, `updates` shows what it asks and which patch your builds
use. With the check off no patch is offered or downloaded. If you run your own server
and keep `release.json` elsewhere, `K2C_Patcher_cli updates url https://your.host/release.json`
makes the patcher ask that address first.

## Without the window

The folder also holds `K2C_Patcher_cli.exe`, the patcher on the command line; the window does its
work through it, so keep the two together. Open a command prompt in the folder (click the address
bar in File Explorer, type `cmd`, press Enter), then:

```
K2C_Patcher_cli wizard
K2C_Patcher_cli build --target android --out k2c-port.apk --accept-terms [--depot <folder or zip>] [--low-memory]
K2C_Patcher_cli build --target web --out game.k2cweb --accept-terms [--low-memory]
K2C_Patcher_cli build --target both --out <folder> --accept-terms [--low-memory]
K2C_Patcher_cli updates [on | off | check | patch]
```

`wizard` asks the five steps one after the other; `build` asks nothing; `--no-update-check` on
either skips the daily check for that run. Ctrl+C stops a build; the
same command goes on from the stage it stopped in.

## When something goes wrong

| What you see | What to do |
|---|---|
| Not enough disk space | Free about 12 GB on the drive that holds `%LOCALAPPDATA%` (usually C:). |
| Windows shows "Windows protected your PC" | The program is not signed by a known publisher (not tested yet). Check the SHA-256 first (section 1); then **More info**, **Run anyway**. |
| An antivirus program deletes or blocks a file | Not tested yet. Restore the file or allow the folder, after checking the SHA-256. |
| The downloads in step 3 fail | The PC needs to reach Google, Adoptium (GitHub), Maven Central and Unity's download servers, and for the browser file GitHub (FFmpeg). Try another network. |
| A school or work PC blocks the program, the downloads or `%LOCALAPPDATA%` | Such PCs often allow only approved programs. Use a PC at home, or the phone patcher. |
| The build is slow, or the PC runs out of memory | Close other programs, tick **Use less memory (slower)** in step 5 and start again. |
| The build stopped (power cut, Stop, a closed window) | Start the same build again; it carries on from the stage it stopped in. |
| **No answer from this address** in step 4 | The game will not be able to play online with that server until it answers. You can build anyway. |
| Android will not install the APK over the old game | It was signed with another key. Put the old key folder back and build again, or save your kingdoms to a file in **K2C Port saves**, uninstall the game and install the new one. |
| On a Mac | The PC patcher is not built for it yet. Use the phone patcher. On Linux see below. |

## On Linux

A Linux build of the patcher exists for 64-bit PCs (x64) and makes the Android game. It was
tested on Ubuntu 22.04 under WSL 2 only, not on a desktop Linux PC; the browser file cannot be made
on Linux yet, and nothing is built for a Mac.

- Download `k2c-patcher-VERSION-linux-x64.tar.gz` (about 66 MB) and check it with
  `sha256sum FILE` against the SHA-256 on the download page.
- Unpack it: `tar -xzf FILE`. It makes one folder, `k2c-patcher` (about 151 MB).
- Start the window: double-click `K2C Patcher.desktop` in that folder, or run `./k2c-patcher-gui`
  in a terminal there. It shows the same five steps as on Windows. Some file managers first need the
  `.desktop` file allowed to launch (right-click it: "Allow Launching", or Properties). The window
  uses a plain fixed-width font on Linux: the text is all one size.
- Without the window: `./k2c-patcher wizard` asks the steps in the terminal, and the commands
  under "Without the window" work with `./k2c-patcher` in place of `K2C_Patcher_cli`.
- "Show in folder" opens your file manager where the desktop has one (`xdg-open`); the folder and
  file pickers are Tk's own.
- It needs a Linux with glibc 2.35 or newer (Ubuntu 22.04 has it) and nothing else installed. The first run downloads about 266 MB of build tools from Google, Microsoft (nuget.org),
  Adoptium, Maven Central and Unity, into `~/.local/share/k2c-patcher/` (0.7 GB). The build
  needs about 8 GB more while it runs, and the signing key is kept in
  `~/.local/share/k2c-patcher/keys`.
- The patcher finds a Steam copy in `~/.steam/steam`, `~/.local/share/Steam` and the Flatpak and
  Snap Steam folders. The Steam console command is the same:
  `steam steam://open/console`.
