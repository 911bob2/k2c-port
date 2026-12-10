# SPDX-License-Identifier: AGPL-3.0-or-later
"""The app's check of the automation token (port/android-shell/java/org/k2c/port/AutomationGate.java), run
on a desktop JVM. It guards the saves screen's test-only actions: the system property holds the
token's SHA-256, a caller must present the token. The value the Python tools write must be the
one the app accepts."""
import subprocess
import unittest

from k2c.automation import gate_value
from tests.integration.test_saves_java import NO_JDK, compiled_classes

TOKEN = "s3cret"
TOKEN_SHA256 = "1ec1c26b50d5d3c58d9583181af8076655fe00756bf7285940ba3670f99fcba0"


def judge(cases: list[tuple[str | None, str | None]]) -> list[bool]:
    text = "".join(f"{'(null)' if value is None else value}\t{'(null)' if token is None else token}\n"
                   for value, token in cases)
    done = subprocess.run(["java", "-cp", str(compiled_classes()), "org.k2c.port.AutomationGateCheck"],
                          input=text, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if done.returncode != 0:
        raise AssertionError(done.stderr[-2000:])
    lines = done.stdout.split()
    if len(lines) != len(cases):
        raise AssertionError(f"{len(cases)} cases, {len(lines)} verdicts:\n{done.stdout[-1000:]}")
    return [line == "ACCEPTED" for line in lines]


@unittest.skipIf(NO_JDK, "no JDK on PATH")
class TheAppChecksTheToken(unittest.TestCase):
    def test_the_value_the_tools_write_opens_for_the_token_only(self):
        value = gate_value(47001, TOKEN)
        self.assertEqual(value, f"47001:sha256={TOKEN_SHA256}")
        cases = [(value, TOKEN), (gate_value(0, TOKEN), TOKEN), (value.upper().replace("SHA256", "sha256"), TOKEN),
                 (value, "s3cres"), (value, TOKEN + " "), (value, ""), (value, None),
                 (value, TOKEN_SHA256), (value, value), (value, value.split(":", 1)[1])]
        self.assertEqual(judge(cases), [True, True, True] + [False] * 7)

    def test_a_property_that_is_not_a_hash_opens_for_nobody(self):
        values = [None, "", "47001", "47001:", f"47001:{TOKEN}", f":sha256={TOKEN_SHA256}", f"sha256={TOKEN_SHA256}",
                  f"x:sha256={TOKEN_SHA256}", f"47001:sha256={TOKEN_SHA256[:-2]}", f"47001:sha256={TOKEN_SHA256}00",
                  f"47001:sha256={TOKEN_SHA256[:-2]}zz", f"47001:sha256={TOKEN_SHA256[:-1]}０",
                  f"47001:SHA256={TOKEN_SHA256}", f"47001:md5={TOKEN_SHA256}", "1"]
        self.assertEqual(judge([(value, TOKEN) for value in values]), [False] * len(values))

    def test_an_overlong_token_is_refused(self):
        self.assertEqual(judge([(gate_value(1, "a" * 300), "a" * 300), (gate_value(1, "a" * 256), "a" * 256)]),
                         [False, True])


if __name__ == "__main__":
    unittest.main()
