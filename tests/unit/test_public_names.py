# SPDX-License-Identifier: AGPL-3.0-or-later
"""The repository names only the project's two public hosts under its domain.

Every tracked text file is read; every match of NAME must be one of PUBLIC_HOSTS. The pattern is
written with an escaped dot, so this file's own text holds no bare name under the domain.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

NAME = re.compile(r"[a-z0-9.-]*911bob\.dev")
PUBLIC_HOSTS = {"k2c.911bob.dev", "play.k2c.911bob.dev"}

def tracked_text_files():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    for name in listed.decode("utf-8").split("\0"):
        path = ROOT / name
        if not name or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        try:
            yield name, data.decode("utf-8")
        except UnicodeDecodeError:
            continue


def stray_names():
    """(file, line, name) for every name under the domain that is not a public host."""
    found = []
    for name, text in tracked_text_files():
        for number, line in enumerate(text.splitlines(), 1):
            for host in NAME.findall(line.lower()):
                if host not in PUBLIC_HOSTS:
                    found.append((name, number, host))
    return found


class PublicNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.found = stray_names()
        except (OSError, subprocess.CalledProcessError) as error:
            raise unittest.SkipTest(f"git ls-files is not available here: {error}")

    def test_the_pattern_matches_what_it_should(self):
        self.assertEqual(NAME.findall("wss://k2c.911bob.dev/v1/ws and play.k2c.911bob.dev"),
                         ["k2c.911bob.dev", "play.k2c.911bob.dev"])
        other = "other.911bob" + ".dev"
        self.assertEqual(NAME.findall(f"see {other} too"), [other])

    def test_every_tracked_file_names_only_the_public_hosts(self):
        found = [f"{name}:{line} {host}" for name, line, host in self.found]
        self.assertEqual(found, [], "names under the domain that are not public hosts")


if __name__ == "__main__":
    unittest.main()
