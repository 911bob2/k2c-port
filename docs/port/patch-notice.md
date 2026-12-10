# The patch notice

The game tells the player when a newer patch exists for its game version
(`docs/patchers/patcher-versions.md`, "The version check"). Code: `port/mod/K2C.Mod/Net/UpdateCheck.cs`
(the asking and telling), `Net/VersionRules.cs` (`UpdateRules`, `ReleaseEntry`, `VersionOrder`,
`VersionTexts`: pure, unit-tested in `tests/unit/net`).

## What the build carries

| Value | Set by | Assembly metadata | Read by |
|---|---|---|---|
| game version | the game copy (`copy.macos_version()`) | `K2C.GameVersion` | `ModEnv.GameVersion` |
| patch version | `k2c/version.py` `PATCH_VERSION` | `K2C.ModVersion` | `ModEnv.ModVersion` (= `PatchVersion`) |
| co-op protocol | `k2c/version.py` `PROTOCOL_VERSION` (= `Session.ModNetVersion`) | `K2C.ProtocolVersion` | `ModEnv.ProtocolVersionBaked` (logged at boot) |
| server address | `--relay` | `K2C.RelayUrl` | `ModEnv.BuiltInRelayUrl` |
| release-file address | `--release-url` (`k2c/build.py`, `k2c/mod.py` `net_properties`) | `K2C.ReleaseUrl` | `ModEnv.ReleaseUrl` |

`GAME-PATCH` (`2.5.0-0.1.0`) is the build's name: the Android version name
(`k2c/androidshell.py` `link_shell`), the Mod page's last line. The Android version code follows
the patch version (`k2c/version.py` `version_code`: `major*1000000 + minor*1000 + patch`), so a
newer patch installs over the older one and keeps the saves.

In a browser the compiled game is the same for every server, so an empty `K2C.ReleaseUrl` is
taken from the page's config `K2C_RELEASE_URL`, as the server address is from
`K2C_RELAY_DEFAULT`. The phone patcher writes all five values into its prebuilt mod with
`k2c-phonepatch patch … --game-version --relay --release-url --patch-version --protocol` (or
`stamp --set KEY=VALUE`); it refuses a protocol number other than the one the prebuilt mod was
built with. `tests/integration/test_rig_modstamp.py` compiles the mod with the values and
compares it with a blank mod stamped with the same values (the whole assembly listing).

## Asking

- Once per start, right after the mod starts, and only when the last good answer is 24 hours old
  or older (`UpdateRules.Due`; a stored time in the future counts as old). Within the day the
  kept answer is used.
- Addresses, in order (`UpdateRules.Addresses`): the release address of the build; then
  `/release.json` on the host of the server address in use (`ws` → `http`, `wss` → `https`, a key
  in the address left out). The second is tried when the first is empty, does not answer, answers
  with an error, or with something that is not a release file.
- The request: a plain `GET` with `UnityWebRequest`, 15 s timeout, at most 3 redirects, and
  `If-None-Match` with the kept ETag outside a browser (a browser revalidates from its own cache;
  setting the header there would need a CORS preflight). The engine adds its own `User-Agent`
  (`UnityPlayer/<engine version> …`) and `X-Unity-Version`; nothing of the player, the device or
  the build is sent (rig test: no query, no cookie, no other header, the build's name in no
  header).
- A good answer is `200` with a release file (an object with a `games` object, at most 256 KiB),
  or `304` with a kept answer. It is kept (`K2C.Update.Body` up to 32 KiB, `K2C.Update.ETag`,
  `K2C.Update.Checked`) in the game's preferences (on the rig, the instance's own file).
  Anything else is silent, nothing is kept, and the next start asks again.
- The file's form is in `docs/patchers/patcher-versions.md`, "The release file"; the game reads
  `games` → its game version → `patch` and `protocol` only; other members are ignored.

## Telling

- `UpdateRules.ToShow`: the patch listed for this game version, when it is newer than the
  build's (`VersionOrder.IsNewer`: numeric parts, `v` optional, a missing part is 0, a build with
  a suffix such as `0.1.1-dev` is older than `0.1.1`) and not the version told last
  (`K2C.Update.Told`).
- Wording (`VersionTexts.PatchAvailable`): "Patch 0.1.1 is available. Update with the K2C Port
  patcher." on Android and the desktop; "Patch 0.1.1 is available. Make a new browser file with
  the patcher." in a browser.
- Where: the game's message box (`NetPanel.ShowMessage`, one tap closes it), the first time the
  game's menu has been open for half a second in a running campaign with no online session, and
  not over another of the panel's messages. The version is kept as told when the box opens, so
  it is told once.
- Not at the loader screen (program state `ShowingSplash`, which `CheatPolicy` calls the title):
  there the box switches the menu object on by itself, and when the game goes on to load the
  kingdom while it is up, the box's closing (menu hidden, time scale set back) runs into the level
  being built. On the rig that gave ten `NullReferenceException`s in `Kingdom.GetGhost` (the
  ghost's hint trigger) after `new_game`; with the box in the open menu there are none. The plan
  asked for the title; this is the departure, and why.
- Never during an online session (hosting, joining, playing, watching), so a co-op game is
  never paused or covered by it. It changes nothing but the message box: no game state, no
  session, no hash.

## Switching it off

The Mod page's **Check for patches** (`net.update_check`, on by default): off, no request is
made at the next start, and a notice still waiting is dropped. Test instances (automation on)
ask only when `K2C_RELEASE_URL` is set, so the other rig suites make no request; that variable
also replaces the build's release address there.

## Verified, and how

`tests/integration/test_rig_update_notice.py` on the desktop rig (Unity's Windows Mono player,
headless) against a loopback stand-in for the release file: one request at start with no
identifier; nothing over play; the box in the menu with the Android wording, closed by one tap;
the Mod page's `K2C Port 2.5.0-0.1.0`; no request and no second notice within the day; the server's
host asked when the built-in address is dead; silence and nothing kept on an HTML answer; no
request with the switch off; no exceptions.

Not verified: Android (that `UnityWebRequest` reaches the network through the IL2CPP build's
engine modules and Android's network security config, which allows `https` and `127.0.0.1`
only; how the box looks on a phone) and the browser (the browser wording, `K2C_RELEASE_URL`
from the page config, CORS on the release file: the answer needs
`Access-Control-Allow-Origin`). Both need a device or browser run.
