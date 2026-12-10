# SPDX-License-Identifier: AGPL-3.0-or-later
"""One test run per device at a time.

Two test runs that pick the same phone or emulator undo each other: each sets the automation
gate to its own token, stops and starts the port, clears its data and puts saves back. Nothing
reports that as a collision; one run just loses its connection after half an hour and the other
finds saves it did not expect. (For example, a ``saves`` suite started from a second checkout can
pick up the emulator a 30-minute soak is running on.)

``one_run_at_a_time(serial)`` holds a lock file for the device in the per-user k2c folder, which
all checkouts share. A second run waits, says who has the device, and gives up after
``wait_seconds``. The lock ends with the process, however it ends. A process started by the one
that holds the device (a suite's own test process) passes straight through: the holder puts the
serial into ``K2C_DEVICE_HELD`` for its children.
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
import time
from pathlib import Path

from .androidsdk import ToolError
from .env import user_dir
from .mod import _lock_file, _unlock_file

HELD = "K2C_DEVICE_HELD"


def _held() -> list[str]:
    return [serial for serial in os.environ.get(HELD, "").split(",") if serial]


def lock_path(serial: str) -> Path:
    return user_dir() / "locks" / ("device-" + re.sub(r"[^A-Za-z0-9._-]", "_", serial) + ".lock")


def holder(serial: str) -> str:
    """What the run that holds the device wrote about itself ("" when unknown)."""
    try:
        return lock_path(serial).with_suffix(".txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@contextlib.contextmanager
def one_run_at_a_time(serial: str, what: str = "a test run", wait_seconds: float = 3600.0, say=None):
    """Hold the device ``serial`` for the length of the block."""
    if serial in _held():
        yield
        return
    path = lock_path(serial)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")         # a byte to lock
            handle.flush()
        deadline, announced = time.monotonic() + wait_seconds, False
        while True:
            try:
                _lock_file(handle)
                break
            except OSError:
                who = holder(serial)
                if time.monotonic() >= deadline:
                    raise ToolError(f"{serial} has been in use by another test run for {wait_seconds / 60:.0f} minutes"
                                    + (f" ({who})" if who else "") + "; wait for it to end, or stop it, and run this "
                                    "again (K2C_DEVICE picks another device)") from None
                if not announced:
                    (say or (lambda text: print(text, file=sys.stderr)))(
                        f"k2c: {serial} is in use by another test run" + (f" ({who})" if who else "") + "; waiting for it")
                    announced = True
                time.sleep(2.0)
        note = path.with_suffix(".txt")
        before = os.environ.get(HELD)
        try:
            note.write_text(f"{what}, from {Path.cwd()}, process {os.getpid()}, since {time.strftime('%H:%M:%S')}\n",
                            encoding="utf-8")
        except OSError:
            pass
        os.environ[HELD] = ",".join(_held() + [serial])
        try:
            yield
        finally:
            if before is None:
                os.environ.pop(HELD, None)
            else:
                os.environ[HELD] = before
            try:
                note.unlink()
            except OSError:
                pass
            try:
                _unlock_file(handle)
            except OSError:
                pass
    finally:
        handle.close()


@contextlib.contextmanager
def the_picked_device(what: str, wait_seconds: float = 3600.0, say=None):
    """Hold whichever device ``Device.pick()`` would give (``K2C_DEVICE``, or the only one
    connected). With no device to pick there is nothing to hold, and whoever needs one says so."""
    from .device import Device
    try:
        serial = Device.pick().serial
    except ToolError:
        yield None
        return
    with one_run_at_a_time(serial, what, wait_seconds, say):
        yield serial
