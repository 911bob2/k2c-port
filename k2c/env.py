# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-user folder and the private Python environment for the commands that need extra packages."""
from __future__ import annotations

import hashlib
import importlib
import os
import subprocess
import sys
from pathlib import Path

from .androidsdk import ToolError

REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = REPO_ROOT / "requirements.txt"


def user_dir() -> Path:
    """Per-user folder for things shared by all checkouts: Python environment, signing key, tools.

    It is a data folder, not a cache: the signing key in it cannot be recreated, and an APK
    signed with a new key does not install over the old one (the user would have to uninstall,
    which deletes the saves on the phone).
    """
    explicit = os.environ.get("K2C_HOME")
    if explicit:
        return Path(explicit)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "k2c"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "k2c"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "k2c"


def legacy_user_dir() -> Path | None:
    """Where earlier versions kept the per-user folder on Linux and macOS (a cache folder)."""
    if os.environ.get("K2C_HOME") or os.name == "nt":
        return None
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "k2c"


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_python_packages(command: str, arguments: list[str], say=print) -> None:
    """Re-run the command inside a private virtual environment when the data libraries are missing."""
    try:
        importlib.import_module("UnityPy")
        importlib.import_module("lz4")
        return
    except ImportError:
        pass
    if os.environ.get("K2C_IN_VENV") == "1":
        raise ToolError(f"the Python packages in {REQUIREMENTS.name} are missing from the build environment")
    venv = user_dir() / "venv"
    python = _venv_python(venv)
    if not python.is_file():
        say(f"k2c: creating a Python environment in {venv}")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    stamp = venv / "requirements.sha256"
    wanted = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    if not stamp.is_file() or stamp.read_text(encoding="ascii").strip() != wanted:
        say(f"k2c: installing Python packages from {REQUIREMENTS.name}")
        subprocess.run([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                        "-r", str(REQUIREMENTS)], check=True)
        stamp.write_text(wanted, encoding="ascii")
    env = dict(os.environ, K2C_IN_VENV="1")
    raise SystemExit(subprocess.run([str(python), "-m", "k2c", command, *arguments], cwd=REPO_ROOT, env=env).returncode)
