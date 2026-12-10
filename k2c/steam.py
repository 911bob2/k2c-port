# SPDX-License-Identifier: AGPL-3.0-or-later
"""Locate the user's own Steam copy of the game and describe what it contains.

Nothing here talks to Steam or needs a login: it only reads files Steam has already
written to disk (library list, app manifest, downloaded depots).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import gameversion, vdf

APP_ID = 701160
DEPOT_WINDOWS = 701161
DEPOT_MACOS = 701162
DEPOT_LINUX = 701163
# Depots that carry no game content of their own (shared redistributables).
SHARED_DEPOTS = {228990}
BASE_DEPOTS = {DEPOT_WINDOWS, DEPOT_MACOS, DEPOT_LINUX}


def steam_roots() -> list[Path]:
    """Candidate Steam install folders, most specific first."""
    roots: list[Path] = []
    if os.name == "nt":
        try:
            import winreg
            for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                roots.append(Path(winreg.QueryValueEx(handle, name)[0]))
                            except OSError:
                                pass
                except OSError:
                    pass
        except ImportError:
            pass
        roots.append(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam")
    else:
        home = Path.home()
        roots += [home / ".steam" / "steam", home / ".local" / "share" / "Steam",
                  home / "Library" / "Application Support" / "Steam"]
    seen, unique = set(), []
    for root in roots:
        key = str(root).lower()
        if key not in seen and root.is_dir():
            seen.add(key)
            unique.append(root)
    return unique


def library_folders(root: Path) -> list[Path]:
    """All Steam library folders known to one Steam install, including the install itself."""
    folders = [root]
    listing = root / "steamapps" / "libraryfolders.vdf"
    if listing.is_file():
        data = vdf.load(listing).get("libraryfolders", {})
        for entry in data.values():
            if isinstance(entry, dict) and entry.get("path"):
                folders.append(Path(entry["path"]))
    seen, unique = set(), []
    for folder in folders:
        key = str(folder).lower()
        if key not in seen and folder.is_dir():
            seen.add(key)
            unique.append(folder)
    return unique


@dataclass
class SteamCopy:
    """What the user's Steam install contains for the game."""
    library: Path
    manifest_path: Path | None = None
    build_id: str | None = None
    installed_depots: dict[int, dict] = field(default_factory=dict)
    windows_dir: Path | None = None
    macos_app: Path | None = None
    linux_dir: Path | None = None

    @property
    def owned_dlc_app_ids(self) -> list[int]:
        """DLC app IDs recorded next to the installed non-base depots.

        This is manifest detection only: the DLC the player's own Steam install lists. The phone
        and PC patchers' sign-in route takes the account's licences instead (``owned.json``).
        """
        owned = set()
        for depot_id, info in self.installed_depots.items():
            if depot_id in BASE_DEPOTS or depot_id in SHARED_DEPOTS:
                continue
            dlc = info.get("dlcappid")
            if dlc and str(dlc).isdigit():
                owned.add(int(dlc))
        return sorted(owned)

    @property
    def macos_managed(self) -> Path | None:
        if self.macos_app is None:
            return None
        path = self.macos_app / "Contents" / "Resources" / "Data" / "Managed"
        return path if path.is_dir() else None

    @property
    def macos_data(self) -> Path | None:
        if self.macos_app is None:
            return None
        path = self.macos_app / "Contents" / "Resources" / "Data"
        return path if path.is_dir() else None

    @property
    def windows_data(self) -> Path | None:
        if self.windows_dir is None:
            return None
        for candidate in self.windows_dir.glob("*_Data"):
            if candidate.is_dir():
                return candidate
        return None

    def macos_version(self) -> str | None:
        """Game version of the macOS build: the constant in the game's assembly, else what the
        app's Info.plist says (:mod:`k2c.gameversion` says why in that order)."""
        if self.macos_app is None:
            return None
        return gameversion.of_data(self.macos_app / "Contents" / "Resources" / "Data")


def read_manifest(path: Path) -> tuple[str | None, dict[int, dict]]:
    state = vdf.load(path).get("AppState", {})
    depots = {}
    for depot_id, info in (state.get("InstalledDepots") or {}).items():
        if depot_id.isdigit() and isinstance(info, dict):
            depots[int(depot_id)] = info
    return state.get("buildid"), depots


def find_copy(extra_roots: list[Path] | None = None, include_default: bool = True) -> SteamCopy | None:
    """Find the game in the user's Steam libraries. Returns None when it is not installed.

    `extra_roots` are searched first; `include_default=False` restricts the search to them.
    """
    roots = list(extra_roots or []) + (steam_roots() if include_default else [])
    best: SteamCopy | None = None
    for root in roots:
        for library in library_folders(root):
            apps = library / "steamapps"
            copy = SteamCopy(library=library)
            manifest = apps / f"appmanifest_{APP_ID}.acf"
            if manifest.is_file():
                copy.manifest_path = manifest
                copy.build_id, copy.installed_depots = read_manifest(manifest)
            game_dir = apps / "common" / "Kingdom Two Crowns"
            if game_dir.is_dir():
                if (game_dir / "KingdomTwoCrowns.exe").is_file():
                    copy.windows_dir = game_dir
                if (game_dir / "KingdomTwoCrowns.app").is_dir():
                    copy.macos_app = game_dir / "KingdomTwoCrowns.app"
            # Depots fetched with Steam's `download_depot` console command land here.
            content = apps / "content" / f"app_{APP_ID}"
            mac_app = content / f"depot_{DEPOT_MACOS}" / "KingdomTwoCrowns.app"
            if copy.macos_app is None and mac_app.is_dir():
                copy.macos_app = mac_app
            linux_dir = content / f"depot_{DEPOT_LINUX}"
            if linux_dir.is_dir():
                copy.linux_dir = linux_dir
            win_dir = content / f"depot_{DEPOT_WINDOWS}"
            if copy.windows_dir is None and (win_dir / "KingdomTwoCrowns.exe").is_file():
                copy.windows_dir = win_dir
            found = sum(x is not None for x in (copy.windows_dir, copy.macos_app, copy.linux_dir))
            if found and (best is None or found > sum(
                    x is not None for x in (best.windows_dir, best.macos_app, best.linux_dir))):
                best = copy
    return best
