# SPDX-License-Identifier: AGPL-3.0-or-later
"""The licences screen's reflow of the notices (port/android-shell/java/org/k2c/port/NoticeText.java), run on
a desktop JVM: the line breaks k2c/notices.py's wrapping made are joined, so the phone wraps the
paragraphs to its own width; blank lines, headings, list items and deliberate short lines stay."""
import subprocess
import textwrap
import unittest

from k2c import notices
from tests.integration.test_saves_java import NO_JDK, compiled_classes


def reflow(text: str) -> str:
    done = subprocess.run(["java", "-cp", str(compiled_classes()), "org.k2c.port.NoticeTextCheck"],
                          input=text.encode("utf-8"), capture_output=True, timeout=120)
    if done.returncode != 0:
        raise AssertionError(done.stderr.decode("utf-8", "replace")[-2000:])
    return done.stdout.decode("utf-8")


def words(text: str) -> list[str]:
    """The words, without separators made of '=', '-', '*' or '_' (cut to the phone's width)."""
    return [word for word in text.split() if not (len(word) >= 3 and set(word) <= set("=-*_"))]


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class LicencesScreenReflow(unittest.TestCase):
    def test_wrapped_paragraphs_become_one_line_each(self):
        paragraph = ("The port's own code in this app is free software: you can redistribute it and/or modify it under "
                     "the terms of the GNU Affero General Public License as published by the Free Software Foundation.")
        wrapped = "\n".join(textwrap.wrap(paragraph, notices.WIDTH))
        self.assertGreater(wrapped.count("\n"), 0)
        self.assertEqual(reflow(wrapped), paragraph)

    def test_structure_stays(self):
        text = ("Heading\n=======\n\nFirst paragraph, short.\nA line ended on purpose.\n\n"
                "- an item " + "word " * 16 + "and\n  more of the item.\n- a second item\n\n    indented block\n    kept")
        out = reflow(text)
        self.assertIn("Heading\n=======\n\nFirst paragraph, short.\nA line ended on purpose.\n\n", out)
        self.assertIn("and more of the item.\n- a second item\n\n    indented block\n    kept", out)

    def test_the_real_notices_keep_every_word_and_lose_most_breaks(self):
        text = notices.apk_notices(rtc=True).decode("utf-8")
        out = reflow(text)
        self.assertEqual(words(out), words(text))
        self.assertLess(out.count("\n"), text.count("\n") * 0.7, "few breaks were joined")
        self.assertEqual(out.count("\n\n"), text.count("\n\n"), "paragraph breaks changed")
        for line in out.splitlines():
            self.assertFalse(line.endswith(" "), repr(line))
            # no separator or centring wider than a phone's line
            self.assertLessEqual(len(line) - len(line.lstrip(" ")), 4, repr(line))
            if len(line.strip()) >= 3 and set(line.strip()) <= set("=-*_"):
                self.assertLessEqual(len(line.strip()), 32, repr(line))


if __name__ == "__main__":
    unittest.main()
