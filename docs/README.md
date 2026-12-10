# Documents

Every document in the repository, by who reads it. Start with the project's `README.md`.

## For players

| Document | What it is |
|---|---|
| [user-guide-android.md](user-guide-android.md) | Make the game on your phone with the patcher app, step by step, and what to do when something goes wrong |
| [user-guide-pc.md](user-guide-pc.md) | Make the Android game with the PC patcher on Windows and copy it to the phone |
| [user-guide-browser.md](user-guide-browser.md) | Play the browser file on the site's Play page; saves; error lines |
| [services/self-hosting.md](services/self-hosting.md) | Run your own relay with Docker behind a TLS proxy, open or closed with a key |

## For maintainers

| Document | What it is |
|---|---|
| [decisions.md](decisions.md) | Every decision with its reasons and when to revisit it (D1 to D39) |
| [release-checklist.md](release-checklist.md) | The maintainer's checklist for a release, in order |

## The patchers (`docs/patchers/`)

| Document | What it is |
|---|---|
| [phone-patcher-flow.md](patchers/phone-patcher-flow.md) | The five steps and the result screen as the player sees them, with every text; the wording rules |
| [phone-patcher-app.md](patchers/phone-patcher-app.md) | The patcher app as built: Gradle project, structure, pipeline, estimate, device classes, signing key, measurements |
| [phone-patcher-build.md](patchers/phone-patcher-build.md) | The build's stages on the phone, the contract with the app, the configuration, measured numbers, full generic sharing |
| [phone-patcher-tools.md](patchers/phone-patcher-tools.md) | Which build tools run on Android and what they cost |
| [phone-patcher-python.md](patchers/phone-patcher-python.md) | The build's Python on Android |
| [phone-patcher-bundle.md](patchers/phone-patcher-bundle.md) | The tool bundle inside the app: layout, what changed against the adb-shell runs |
| [phone-patcher-steam.md](patchers/phone-patcher-steam.md) | Steam sign-in and the game download on the phone; what is stored; what must be tested by hand |
| [phone-patcher-unity.md](patchers/phone-patcher-unity.md) | Fetching Unity's parts by byte range; Unity's terms |
| [phone-patcher-web.md](patchers/phone-patcher-web.md) | Building the browser build's code on a phone: what works and what it costs |
| [patcher-versions.md](patchers/patcher-versions.md) | Game, patch, patcher and protocol versions; signed patch bundles; the version check; the release file's members and readers |
| [pc-patcher.md](patchers/pc-patcher.md) | The PC patcher: what it fetches, the five steps on a console, a measured build, packaging, other hosts |

## The game (`docs/port/`)

| Document | What it is |
|---|---|
| [patches.md](port/patches.md) | Every patch to the game's code: what, why, and whether it was seen working |
| [android-input.md](port/android-input.md) | Touch, the back key and the app's life cycle on Android |
| [shaders.md](port/shaders.md) | The Metal shader programs translated to OpenGL ES 3 and Vulkan |
| [saves.md](port/saves.md) | Save export and import, the `.k2csave` archive, PC saves |
| [cloud-saves.md](port/cloud-saves.md) | Optional cloud saves in the Android app and the browser game: linking, the sync rule, the token |
| [multiplayer.md](port/multiplayer.md) | Online co-op: the network panel, join codes, watching, the direct path, panel texts |
| [relay-client-needs.md](port/relay-client-needs.md) | What the game relies on from the relay's wire protocol |
| [coop-saves-and-players.md](port/coop-saves-and-players.md) | Research: who owns which save and player in a co-op session |
| [player-names.md](port/player-names.md) | Player names in co-op: the Name setting, cleaning, HELLO and INFO, where names show |
| [network-overlay.md](port/network-overlay.md) | The network information overlay as built: the setting, what it shows, no addresses, the sampler, `mod_netinfo` |
| [network-overlay-plan.md](port/network-overlay-plan.md) | The study and design before the overlay was built (superseded by network-overlay.md) |
| [mod-settings.md](port/mod-settings.md) | The Mod page, HUD numbers, zoom |
| [debug-console.md](port/debug-console.md) | The host-gated debug console and its cheat marking |
| [patch-notice.md](port/patch-notice.md) | The game's notice of a new patch and what a build carries |
| [automation.md](port/automation.md) | The automation channel the tests use to drive the game |
| [web-port.md](port/web-port.md) | The browser build: state, decisions, proofs, history |
| [browser-bundle.md](port/browser-bundle.md) | The `.k2cweb` browser file and the Play page that runs it |

## The server and the site (`docs/services/`)

| Document | What it is |
|---|---|
| [relay.md](services/relay.md) | The public relay: endpoints, configuration, limits and why, the key, the web root and its headers by path, the Play host, logs |
| [relay-protocol-changes.md](services/relay-protocol-changes.md) | What changed on the wire for the public relay |
| [self-hosting.md](services/self-hosting.md) | Running your own relay |
| [accounts.md](services/accounts.md) | Optional accounts for cloud saves: roles, what is stored, settings, pages, the API, limits, commands |
| [design-system.md](services/design-system.md) | The site's design system and rules |

The relay's developer notes and wire protocol are beside its code:
`services/relay/README.md`, `services/relay/PROTOCOL.md`.

## Research (`docs/research/`)

Written before the code; the "as built" state is in the documents above.

| Document | What it is |
|---|---|
| [il2cpp-build.md](research/il2cpp-build.md) | IL2CPP build of the macOS assemblies for Android arm64 |
| [data-conversion.md](research/data-conversion.md) | Converting the desktop player data for the Android player |
| [direct-path.md](research/direct-path.md) | A direct path between players: options and the plan |
| [direct-path-experiments.md](research/direct-path-experiments.md) | Experiments E1, E2, E3 and E5 for the direct path |
| [direct-path-links.md](research/direct-path-links.md) | Experiment E4: the link layer between relay and direct path |

## For contributors

`CONTRIBUTING.md` (layout, tests, the guard, wording, how changes to the game are expressed) and
`CLAUDE.md` (the rules every change follows).
