# Play in a browser

The browser game is one file made from your own copy of Kingdom Two Crowns. It ends in `.k2cweb`
and is about 1.7 GB. You open the K2C Port site's Play page, pick the file, and the game runs from it.
Nothing is uploaded: the file stays on your computer, and the site holds no game files.

<!-- Sources: docs/port/browser-bundle.md (the file, the page's lines, measurements, what is not
     verified), apps/site/play/index.html (the page's words), port/web-shell/page/index.html (the
     game's menu), docs/patchers/phone-patcher-web.md (the browser target in the phone app) and
     pc-patcher.md, "The browser build" (the PC patcher's browser target, measured 2026-12-08). -->

**Where things stand:**

- **The PC patcher makes the browser file** (Windows, 64-bit): pick **2 Browser build** (or **3
  Both**) in its first step, or run `k2c-patcher build --target web --out game.k2cweb
  --accept-terms`. It needs about 11 GB of free disk space and took 31 minutes on the test PC; see
  `docs/user-guide-pc.md`.
- **The phone patcher makes it too**: **Browser build** (or **Both**) in step 1; the file ends up in
  **Download/K2C_Patcher/game.k2cweb** on the phone; copy it to the computer you play on. It took
  13 minutes on the test emulator and has not run on a real phone yet; see
  `docs/user-guide-android.md`.
- **Tested:** Chrome on Windows, in automated tests. **Not tested yet:** Firefox, Safari, Edge,
  phones and tablets, school and work computers, and files on USB sticks.

## What you need

- A browser file you made from your own copy with the PC patcher or the phone patcher.
- A current desktop browser in a normal window (not a private one).
- About 3 GB of free memory: Chrome used about 2.9 GB for the game's tab in the tests.

## Play

1. Open `https://k2c.911bob.dev/play/`.
2. Tap **Pick the file** and choose your `.k2cweb` file, or drop the file on the page.
3. The page reads the file (under a second) and shows **File**, **Game** (for example "Kingdom Two
   Crowns 2.5.0, patch 0.1.0") and **Size**.
4. Tap **Play**. The game starts in the page, in about 3 seconds in the tests.

**Check the file** reads the whole file and compares every part with what the patcher wrote (about
7 seconds for 1.7 GB in the tests). Use it when the file came over a cable, a USB stick or a
download.

The page says once: **Only open browser files you made with the K2C Port patcher.** A browser file
contains program code that runs on the page.

### Next time

- **Keep on this computer** copies the file into the browser's own storage (20 to 28 seconds in the
  tests). Next time the page shows **Kept on this computer** with **Play** and **Remove**. Only one
  file is kept at a time. The option shows only when the browser has room for it.
- In Chrome the page can remember the file where it is: **Last file**, **Open again**. The
  browser asks once whether the page may read it. (Not tested yet: the tests could not click the
  browser's own questions.)
- Otherwise pick the file again on each visit.

## Your kingdoms

**Your kingdoms are saved in this browser.** They stay when you open a newer browser file. A
browser can delete a site's data when the disk runs low, so save them to a file now and then:

- In the game, open the menu (the wooden button at the bottom left; it pauses the game).
- **Save to a file** writes a `.k2csave` file. **Load from a file** loads one; the game then starts
  again.
- The same `.k2csave` file works in the Android game (**K2C Port saves**, **Load from a file**),
  so you can go on with the same kingdom on your phone, and back.

## Play together

As on Android: in the game's pause menu open the multiplayer button. The host switches on **Allow
online joining** and gives the code; the other player types it and presses **Connect**. A browser
player and an Android player can play together when both have the same game version and patch.

## Updates

When a new patch exists, the game says once at its title screen **Patch 0.1.1 is available. Make
a new browser file with the patcher.** Make the new file, pick it on the Play page; your kingdoms
stay.

## When something goes wrong

The page says what is wrong in one line:

| The page says | What to do |
|---|---|
| **This is not a K2C Port browser file. Pick the file that ends in .k2cweb.** | Pick the `.k2cweb` file the patcher wrote, not a zip of it or another file. |
| **The file is incomplete: it has 995.0 MB of 1.66 GB. Copy it again.** | The copy was cut short. Copy it again from where the patcher saved it. |
| **The file is damaged. Copy it again from where the patcher saved it, or make it again.** | As it says. **Check the file** tells you after the copy whether it is whole. |
| **This browser file was made by a newer patcher than this page knows. Reload the page; if this stays, the site has not been updated yet.** | Reload the page later. |
| **This browser file is older than this page reads. Make a new one with the patcher.** | Make a new browser file. |
| **The browser file can no longer be read. Pick it again.** | The file was moved, renamed or changed while the game ran (for example a USB stick was pulled out). Put it back and pick it again. |
| **There is not enough room to keep the file on this computer.** | Play from the file instead, or free disk space. |
| **The page could not start its file reader. On a school or work computer, site data may be blocked for this site; ask whoever runs it, or play at home.** | School and work computers can block what the page needs. Ask the people who run the computer, or play at home. |
| **This browser does not let the page play from a file here. Use a normal window (not a private one) of a current Chrome, Edge, Firefox or Safari.** | Open the page in a normal window. |
| Windows wants to "Extract all" the file | Do not unzip it. The page needs the one `.k2cweb` file. |
| The game is slow or the tab closes | Close other tabs and programs; the game's tab needs about 3 GB of memory. |
