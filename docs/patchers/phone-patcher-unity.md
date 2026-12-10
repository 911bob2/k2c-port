# Unity's files on the device: where they come from and what it costs

A build needs 177 MiB of Unity's files (147 MiB for a phone, which only needs arm64). They are
Unity's and the port does not ship them. `k2c/unityfetch.py` gets them from Unity's own servers
onto the machine or phone that builds, and keeps nothing else.

**Result: 50 MB of download for a phone (60 MB with the emulator's x86_64 player too), not the
5.7 GB of the two installers.** On the test emulator's low-end profile it took 8 seconds at full
speed and 35 seconds over a 20 Mbit/s link, with 57 MB of memory. Every file matched the
reference install.

## What Unity publishes for 6000.3.8f1

Unity lists the downloads of a version beside them, one list per desktop system
(`https://download.unity3d.com/download_unity/1c7db571dde0/unity-6000.3.8f1-{win,osx,linux}.ini`:
address, size and MD5 of each). The server answers byte-range requests and gives the MD5 as its
`ETag`.

| Download | Size | Format | Can single files be read without the rest? |
|---|---:|---|---|
| Editor, Windows (`Windows64EditorInstaller/UnitySetup64.exe`) | 4,182 MB | NSIS installer, every file compressed by itself | **yes** |
| Editor, Linux (`LinuxEditorInstaller/Unity.tar.xz`) | 4,461 MB | tar in one xz block (LZMA2, 8 MiB dictionary) | no: one solid stream, read from the start |
| Editor, macOS (`MacEditorInstaller/Unity.pkg`) | 5,119 MB | xar holding a gzip-compressed cpio payload | no: one solid stream |
| Android Build Support, Windows (`TargetSupportInstaller/UnitySetup-Android-Support-for-Editor-6000.3.8f1.exe`) | 1,537 MB | NSIS installer, every file compressed by itself | **yes** |
| Android Build Support, macOS and Linux (the same `.pkg` for both) | 2,092 MB | xar holding a gzip-compressed cpio payload | no |

The formats of the Linux and macOS files were read from their first and last 64 to 256 KiB
(xz stream footer and index: one block; xar table of contents; gzip magic at the payload's
start). They were not downloaded: with the Windows installers readable file by file there was
nothing to gain. For the same reason "can a stream stop early" was not measured for them.

**Chosen for both parts: the Windows installers.** They are the smallest, and they are the only
ones where a file can be fetched by itself. The files in them are the ones the reference install
on this PC was made from, and the phone already ran those managed tools (stage 1). Whether the
Linux and macOS packages carry byte-identical managed files was therefore not checked.

## How the installers are laid out

Worked out from the installers' own first megabyte; `k2c/unityfetch.py` holds it as code.

- A Windows program stub, then at a 512-byte boundary a 36-byte first header (flags, the
  signature `0xDEADBEEF "NullsoftInst"`, the length of the table of contents, a 64-bit length of
  everything that follows).
- Then **items**. An item is an 8-byte length whose top bit says "compressed", followed by the
  bytes. Compressed content is a run of pieces of at most 2 MiB: a 3-byte length, five LZMA
  property bytes, a raw LZMA stream; a zero length ends the run.
- The first item is the table of contents (675 KB for the editor, 18 KB for Android support). In
  it, a list of 36-byte entries (an operation number and eight values) and a table of UTF-16
  strings. Three operations matter: *set the output folder* (11), *extract a file* (20: name,
  64-bit offset of its item) and *set a variable* (27). Walking the entries in order gives each
  file's path and the offset of its item. Files with the same content share one item.
- A file's size in the installer is the distance to the next item.

So the fetch is: read the start (875 KB for the editor, 262 KB for Android support), work out
the offsets, then ask for the wanted items by byte range. Wanted items that lie close together
(gaps under 512 KiB) are read in one request; 16 or 17 requests in all, counting the two that
ask for each installer's size.

This is Unity's own build of NSIS (64-bit lengths, 36-byte entries, pieces). The reader refuses
anything that does not look exactly like it, with a message saying so.

## What is fetched

The list in `docs/patchers/phone-patcher-tools.md` ("What the patcher must fetch from Unity"), as rules in
`unityfetch.rules()`:

| Part | Files | Size |
|---|---:|---:|
| Editor: `il2cpp/build/deploy` (top level only, without the Windows programs, debug files and API notes), `il2cpp/libil2cpp`, `il2cpp/external`, `MonoBleedingEdge/lib/mono/unityaot-linux` | 2,225 | 103.7 MiB |
| Editor, added in stage 4: the small files around the tool folder: `il2cpp/il2cpp_root` (an empty marker), `il2cpp_default_extra_types.txt`, two attribute sources, `il2cpp/LinkerDescriptors`, `il2cpp/libmono`, `il2cpp/BCLExtensions`. The tools find them by walking up from their own folder; without the marker and the descriptors UnityLinker stops at once (found by the first real build inside the app: the earlier device builds had been given a pushed copy of the whole folder) | 33 | 0.2 MiB |
| Android Build Support: `Variations/il2cpp/Managed`, `Tools/AndroidNativeLink.xml`, `classes.jar`, `UnityPlayerActivity.java`, `unity default resources`, and per ABI `baselib.a`, `libunity.so`, `libmain.so` | 164 (both ABIs) | 73.2 MiB (43.1 MiB for arm64 alone) |

The result is laid out like a Unity install (`<out>/Editor/Data/...`), so the build's existing
code finds things where it expects them.

## The list of expected sums

`python -m k2c.unityfetch manifest --from <Unity install root> --out <file>` writes, for every
wanted file, its path, size and SHA-256, and for each installer its address, size and MD5. It
holds **no content** (0.45 MB of JSON for 2,422 files; the measurements below are from the
list before the 33 small files were added, 2,389 files). During a fetch each file is hashed as it
is decoded and thrown away if it does not match; a file the installer lacks, an installer of
another size or MD5 on Unity's server, and a list for another Unity version each stop the run
with a plain message.

The list for 6000.3.8f1 is tracked as `k2c/data/unity-manifest-6000.3.8f1.json` (440 KB, one
file per line) and is what the module uses when `--manifest` is not given; the bundle ships it
with the build's Python. A unit test (`TrackedManifest`) holds it to names, sizes and sums: the
keys of every entry, 64 hexadecimal digits per sum, no line over 600 characters, and every
listed path one the rules want.

## In the patcher: `ensure`, and consent first

```
python -m k2c.unityfetch ensure --out <folder> [--abi x86_64] [--base-url <mirror>]
```

checks `<folder>` against the list. When every wanted file is there and correct it prints one
progress line and exits 0 without touching the network. When files are missing it downloads
them **only if `K2C_UNITY_CONSENT=1`**; otherwise it names how many are missing and exits 6.
The patcher's `unity` stage runs this command and sets the variable only after the player has
agreed, once, in the dialog "Engine parts from Unity" (the stage fails with exit code 6 if a
run reaches it without that). After a download the folder is checked again, and a file that is
still wrong is an error.

## Measured

Both runs fetched the same 2,389 files; each was compared, by SHA-256, with the install on this PC
(`tools/unity/6000.3.8f1`): 0 differences, on the PC and on the emulator.

| Run | Download | Requests | Time | Peak memory |
|---|---:|---:|---:|---:|
| PC, from Unity's server, both ABIs | 59.8 MB | 17 | 8.3 s | 60 MB |
| PC, run again (everything present) | 1.1 MB | 5 | 3.8 s | |
| PC, copied from the Unity install on this machine (`--installed`) | none | none | 3.1 s | |
| Emulator, plan only, straight from Unity's server over TLS | 1.1 MB | 5 | 3.5 s | 60 MB |
| Emulator, both ABIs, local mirror capped at 20 Mbit/s | 59.8 MB | 17 | 34.7 s (12.6 s of processor time) | 57 MB |
| Emulator, arm64 only (what a phone needs), mirror uncapped | 49.9 MB | 16 | 8.4 s (6.6 s of processor time) | 56 MB |
| Emulator, killed with `kill -9` after 12 s, run again | 53.0 MB in the second run | | 25.3 s | |

- The emulator ran the low-end profile (4 GB, 4 cores) while another build step was using
  nearly all its memory; its cores are desktop cores, so a phone will need more processor time
  than 7 seconds, but the work is small either way.
- The emulator's own network is slow, so its full runs went through a mirror on the PC
  (`adb reverse`), which fetched each byte range from Unity once and then served it from disk.
  The plan step was also run from the emulator straight against Unity's server, which proves
  TLS and certificate checking work with the phone's Python.
- At 5 Mbit/s the 50 MB are about 80 seconds; at 50 Mbit/s, 8 seconds.

## Interruptions

- A file is written under a temporary name, checked, and only then moved into place.
- A run that is started again skips every file that is present and correct (it hashes them,
  which takes a second or two) and asks only for the rest. In the kill test 234 of 2,389 files
  were kept and the editor part's download fell from 36.6 to 29.9 MB.
- A request that fails is repeated from the first file not yet written, after 2, 4, 8, 16 and
  32 seconds; six failures in a row on the same file end the run with a message naming it.
- What is lost at worst is the file in flight. Nothing depends on a saved decoder position,
  because no stream is longer than one file.

For comparison, the solid formats (the Linux `tar.xz`, the macOS payloads) could only be resumed
with a byte-range request **and** a saved decoder state (for xz, up to 8 MiB of dictionary plus
the coder's state, which Python's `lzma` cannot save or load; for gzip, 32 KiB of window, which
`zlib` can copy but not write to disk). In practice a broken download there starts over.

## Other sources

- `--editor-installer` and `--android-installer` read the same two `.exe` files from disk, for a
  user who downloaded them by hand (any system; nothing is run).
- `--installed <folder>` copies from a Unity install on the machine (the root, its `Editor` or
  its `Data` folder) and checks every file against the list. Tested with the Windows layout
  only; a Linux install has the same layout, a macOS install does not and is refused.

## Unity's terms

Read on 2026-12-07; both pages say "Last updated: November 16, 2026". This is a reading of the
text, not legal advice, and **it is a legal question, not a technical detail.**

Unity Terms of Service (`https://unity.com/legal/terms-of-service`):

| Clause | What it says, in one line |
|---|---|
| 2. Acceptance; 5. Your Account | Using Unity's offerings means accepting the terms; an account is how one does. |
| 12.1 Rights to Offerings | A personal, non-transferable right to use the software "in the form made available by or for Unity". |
| 17.2 Use Restrictions, (g) | No access "by any means other than the interface Unity provides or authorizes". |
| 17.2 Use Restrictions, (h) | No unbundling of an offering's component parts for use apart from each other. |
| 17.2 Use Restrictions, (l) | No automated means to "download materials automatically or otherwise access any Offering". |
| 17.2 Use Restrictions, (ff), with 26. Definitions, "Authorized Agentic Access" | Automated callers only through an interface Unity designates; the Unity command line interface is named as one. |
| 17.2 Use Restrictions, (gg) | No third-party integration that interfaces with an offering without Unity's authorization. |

Unity Editor Software Terms (`https://unity.com/legal/editor-terms-of-service/software`):

| Clause | What it says, in one line |
|---|---|
| 1.1 Tier Eligibility; Financial Thresholds | Unity Personal is for those under 200,000 USD a year; everyone using the software must be eligible for their tier. |
| 2.1 Unity Editor | The right is to install and run the editor to develop "your Projects". |
| 2.2 Unity Runtime | The runtime may be distributed only as an integrated part of your own Projects. |

What follows:

- **Nothing in the terms speaks of licence activation for these files**; the tools run without
  it. But the terms grant use of the software as Unity delivers it, through Unity's interfaces,
  to develop one's own projects. Fetching parts of the installers by byte range (g, h, l), by a
  third party's tool (gg), to build a game that is not the user's own project (2.1) is not what
  they describe, and several clauses read against it.
- The route the terms do name for automated installs is Unity's own command line interface. On
  a PC the patcher can therefore offer "install Unity 6000.3.8f1 with Android Build Support
  through Unity Hub or Unity's CLI, under your own Unity account" and then use `--installed`.
  A phone has no such route.
- Asking Unity is the clean way to settle it.

Whatever is decided, before the first byte is fetched the patcher should show something like:

> The next step downloads parts of the Unity engine (about 50 MB) from Unity's servers to this
> device. They are Unity's, not ours, and using them means you accept Unity's Terms of Service
> and Editor Software Terms (links). Unity Personal is free for individuals and organisations
> under 200,000 USD a year. This port is not made or endorsed by Unity.

with *Continue* and *Cancel*, and the same text reachable later.

## Being a polite client

One connection, one request at a time, a plain client name (`k2c-unityfetch/1`), about 17
requests and 50 to 60 MB per build, and a repeated run asks only for what is missing. The device
tests used a local mirror so that reruns cost Unity nothing.

## Reproduce

```
python -m k2c.unityfetch manifest --from tools/unity/6000.3.8f1 --out k2c/data/unity-manifest-6000.3.8f1.json
python -m k2c.unityfetch plan  --abi arm64-v8a                 # the tracked list is the default
python -m k2c.unityfetch fetch --out <folder> --report <file>
python -m k2c.unityfetch ensure --out <folder>                 # check; fetch what is missing if K2C_UNITY_CONSENT=1
python -m k2c.unityfetch list android          # every file in an installer, with offset and size
python -m unittest tests.unit.test_unityfetch  # 28 tests on a made-up installer, no Unity files
```

On the device the module runs as a plain script under the bundled Python
(`sh /data/local/tmp/k2c/py/run unityfetch.py fetch ...`); it uses the standard library only
(`lzma`, `ssl`, `http.client`, `hashlib`). `--base-url` points it at a mirror.

## Not done or unverified

- A real phone, a real mobile network, and arm64 Python (the emulator is x86_64).
- Running inside the app's sandbox; nothing here needs more than network access and its own
  folder.
- Other Unity versions: the addresses, sizes and MD5s in the module are for 6000.3.8f1 only, and
  a game update that moves to another Unity needs a new list.
- Whether the Linux and macOS packages hold the same managed files.
- A server-side change: if Unity replaced an installer, the run stops at the size and MD5 check.
