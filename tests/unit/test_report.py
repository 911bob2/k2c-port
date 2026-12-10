# SPDX-License-Identifier: AGPL-3.0-or-later
"""The verification report must not call an item proven on weaker evidence than the item asks for."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import mobilesession, report

PHONE = {"serial": "PHONE01", "model": "Pixel 8", "android": "16", "emulator": False, "refresh_hz": 120.0}
EMULATOR = dict(PHONE, serial="emulator-5554", model="sdk_gphone64_x86_64", emulator=True)


def suite(name: str, status: str = "PASS", summary: str = "ok") -> dict:
    return {"name": name, "status": status, "summary": summary, "seconds": 1.0}


ALL_SUITES = ["guard", "unit", "backend", "backend-docker", "backend-proxy", "integration", "rig", "saves",
              "multiplayer", "multiplayer-soak", "multiplayer-soak3", "multiplayer-soak-direct", "multiplayer-soak3-direct", "multiplayer-nat",
              "extras", "device", "device-soak", "device-extras", "device-coop", "device-cloud", "device-rtc", "bench",
              "site", "rtc", "nat", "web", "web-input", "web-saves", "web-coop", "web-android"]


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.reports = self.root / "work" / "reports"
        for patch in (mock.patch.object(report, "ROOT", self.root), mock.patch.object(report, "REPORTS", self.reports)):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, relative: str, data: dict) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def status(self, number: int) -> str:
        return report.build()["items"][number]["status"]

    def everything(self, device: dict = PHONE) -> None:
        """Evidence for every item, all of it passing, on ``device``."""
        self.write("work/reports/clean-build/build.json", {
            "ok": True, "commit": "abc1234", "command": "python -m k2c build", "seconds": 420,
            "report": {"apk": "dist/k2c.apk", "bytes": 3 * 2**30, "signature_schemes": ["v2: true", "v3: true"]}})
        self.write("work/reports/test-run.json", {
            "finished": "2026-12-05T12:00:00", "commit": "abc1234", "strict": True, "all_suites": True, "passed": True,
            "suites": [suite(name, summary="format 18 ok; java 5 ok; rig 9 ok; device 5 ok" if name == "saves" else "ok")
                       for name in ALL_SUITES]})
        self.write(f"work/reports/device-{device['serial']}/report.json", {
            "device": device, "passed": True, "soak": {"seconds": 1801}, "steps": [{"name": "boots", "ok": True, "detail": ""}]})
        self.write(f"work/reports/bench-{device['serial']}/bench.json", {
            "device": device, "seconds": 60, "warmup": 45, "cold_starts": 3, "table": "metric  port  official",
            "comparison": {"passed": True}})
        self.write("work/multiplayer/soak-1.json", {
            "minutes": 15.0, "pairs_compared": 450, "mismatches": 0, "distinct_hashes": 69, "clients": 2,
            "days": {"start": 1, "host_end": 15}})
        self.write("work/reports/mobile-session/report.json", {
            "passed": True, "network": "cellular", "device": device, "minutes": 15, "relay": "wss://relay.example.org/v1/ws",
            "pairs_compared": 170, "mismatches": 0,
            "direct": {"host": {"direct_data_received": 600}, "device": {"direct_data_received": 9000}}})
        self.write("work/reports/relay-deployment/report.json", {
            "ok": True, "public": True, "url": "wss://relay.example.org/v1/ws", "health": {"status": "ok"},
            "frames_received": 80, "idle_seconds": 75})


class EmptyCheckout(ReportCase):
    def test_nothing_is_proven_without_evidence(self):
        built = report.build()
        self.assertFalse(built["complete"])
        self.assertEqual({built["items"][n]["status"] for n in (1, 2, 3, 4, 5, 6, 7, 9)}, {report.MISSING})
        self.assertIn("not complete", report.render(built))


class FullEvidence(ReportCase):
    def test_every_item_is_proven_with_full_evidence_from_a_phone(self):
        self.everything()
        built = report.build()
        self.assertEqual({n: built["items"][n]["status"] for n in range(1, 10)}, {n: report.PROVEN for n in range(1, 10)})
        self.assertTrue(built["complete"])
        self.assertIn("every item is proven", report.render(built))

    def test_another_device_suites_report_is_not_the_device_run(self):
        """`device-rtc` and `device-cloud` write report.json into device-<what>-<serial> too."""
        self.everything()
        self.write("work/reports/device-rtc-PHONE01/report.json", {"device": PHONE, "passed": False, "runs": []})
        self.write("work/reports/device-cloud-PHONE01/report.json", {"device": PHONE, "passed": False, "steps": []})
        self.assertEqual(self.status(2), report.PROVEN)
        self.assertNotIn("device-rtc", "\n".join(report.build()["items"][2]["lines"]))

    def test_a_translated_game_beside_a_native_one_is_not_the_comparison_asked_for(self):
        self.everything()
        self.write("work/reports/bench-PHONE01/bench.json", {"device": PHONE, "table": "", "comparison": {"passed": True},
                                                          "like_for_like": False})
        self.assertEqual(self.status(6), report.PARTIAL)


class Additions(ReportCase):
    """Item 9: the browser version, cross-platform play, the direct path."""

    def without(self, *names: str) -> None:
        run = json.loads((self.reports / "test-run.json").read_text())
        run["suites"] = [entry for entry in run["suites"] if entry["name"] not in names]
        self.write("work/reports/test-run.json", run)

    def lines(self) -> str:
        return "\n".join(report.build()["items"][9]["lines"])

    def test_the_browser_suites_have_to_be_in_the_recorded_run(self):
        self.everything()
        self.without("web", "web-input", "web-saves", "web-coop", "web-android")
        self.assertEqual(self.status(9), report.PARTIAL)
        self.assertIn("suite web: not in the recorded test run", self.lines())
        self.assertIn("suite web-android: not in the recorded test run", self.lines())

    def test_a_failed_suite_keeps_it_open(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        next(s for s in run["suites"] if s["name"] == "nat")["status"] = "FAIL"
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(9), report.PARTIAL)

    def test_a_direct_path_on_one_pc_is_not_two_networks(self):
        self.everything()
        session = json.loads((self.reports / "mobile-session" / "report.json").read_text())
        session["direct"]["device"]["direct_data_received"] = 0          # the session stayed on the relay
        self.write("work/reports/mobile-session/report.json", session)
        self.assertEqual(self.status(9), report.PARTIAL)
        self.assertIn("missing: a session between two real networks", self.lines())
        self.assertEqual(self.status(3), report.PROVEN, "a session over the relay is still the mobile-data session")

    def test_an_emulators_direct_path_is_not_two_networks(self):
        self.everything()
        (self.reports / "mobile-session" / "report.json").unlink()
        self.write("work/reports/direct-network/report.json", {
            "passed": True, "device": EMULATOR, "pairs_compared": 60, "mismatches": 0,
            "direct": {"device": {"direct_data_received": 11000}}})
        self.assertEqual(self.status(9), report.PARTIAL)

    def test_a_recorded_session_between_two_networks_counts(self):
        self.everything()
        (self.reports / "mobile-session" / "report.json").unlink()
        self.write("work/reports/direct-network/report.json", {
            "passed": True, "device": PHONE, "pairs_compared": 60, "mismatches": 0,
            "direct": {"device": {"direct_data_received": 11000}}})
        self.assertEqual(self.status(9), report.PROVEN)
        self.assertIn("11000 frames received on the direct path", self.lines())

    def test_an_emulator_does_not_stand_in_for_the_physical_device(self):
        self.everything(EMULATOR)
        self.assertEqual(self.status(2), report.PARTIAL)
        self.assertEqual(self.status(6), report.PARTIAL)
        self.assertEqual(self.status(3), report.PARTIAL)
        self.assertFalse(report.build()["complete"])

    def test_a_phone_report_wins_over_a_newer_emulator_report(self):
        self.everything()
        self.write("work/reports/device-emulator-5554/report.json", {"device": EMULATOR, "passed": True,
                                                                     "soak": {"seconds": 1801}, "steps": []})
        self.assertEqual(self.status(2), report.PROVEN)

    def test_a_short_soak_is_not_thirty_minutes(self):
        self.everything()
        self.write("work/reports/device-PHONE01/report.json", {"device": PHONE, "passed": True, "soak": {"seconds": 600}, "steps": []})
        self.assertEqual(self.status(2), report.PARTIAL)

    def test_a_failed_device_run_proves_nothing(self):
        self.everything()
        self.write("work/reports/device-PHONE01/report.json", {"device": PHONE, "passed": False, "soak": {"seconds": 1801},
                                                            "steps": [{"name": "soak", "ok": False, "detail": "crashed"}]})
        self.assertEqual(self.status(2), report.MISSING)

    def test_a_session_on_wifi_is_not_a_mobile_data_session(self):
        self.everything()
        self.write("work/reports/mobile-session/report.json", {"passed": True, "network": "wifi", "device": PHONE})
        self.assertEqual(self.status(3), report.PARTIAL)

    def test_one_remote_player_is_not_up_to_two_others(self):
        self.everything()
        self.write("work/multiplayer/soak-1.json", {"minutes": 15.0, "pairs_compared": 450, "mismatches": 0,
                                                    "days": {"start": 1, "host_end": 15}})
        self.assertEqual(self.status(3), report.PARTIAL)
        self.assertIn("up to two others", "\n".join(report.build()["items"][3]["lines"]))

    def test_a_relay_on_this_machine_is_not_a_deployment(self):
        self.everything()
        self.write("work/reports/relay-deployment/report.json", {"ok": True, "public": False, "url": "ws://127.0.0.1:8080/v1/ws"})
        self.assertEqual(self.status(4), report.PARTIAL)

    def test_a_skipped_suite_keeps_the_test_item_open(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        run["suites"][-1]["status"] = "SKIPPED"
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.PARTIAL)

    def test_saves_without_the_device_leg_are_partly_proven(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        next(s for s in run["suites"] if s["name"] == "saves")["summary"] = "format 18 ok; java 5 ok; rig 9 ok; device skipped (no device)"
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(5), report.PARTIAL)

    def test_a_benchmark_outside_the_limits_proves_nothing(self):
        self.everything()
        self.write("work/reports/bench-PHONE01/bench.json", {"device": PHONE, "table": "", "comparison": {"passed": False}})
        self.assertEqual(self.status(6), report.MISSING)


class SplitRuns(ReportCase):
    """The device run and the test run may be put together from parts that ran separately."""

    def part(self, folder: str, parts: list[str], passed: bool = True, soak_seconds: int = 1801, device: dict = PHONE) -> None:
        data = {"device": device, "passed": passed, "parts": parts, "finished": "2026-12-05T18:00:00",
                "steps": [{"name": f"{'+'.join(parts)} step", "ok": passed, "detail": ""}]}
        if "soak" in parts:
            data["soak"] = {"seconds": soak_seconds}
        self.write(f"work/reports/{folder}-{device['serial']}/report.json", data)

    def test_the_parts_of_the_device_run_add_up(self):
        self.everything()
        self.part("device", ["play"])
        self.assertEqual(self.status(2), report.PARTIAL, "the campaign part alone has no soak")
        self.assertIn("device-soak", "\n".join(report.build()["items"][2]["lines"]))
        self.part("device-soak", ["soak"])
        self.assertEqual(self.status(2), report.PROVEN)
        self.part("device-extras", ["extras"])
        self.assertEqual(self.status(2), report.PROVEN)
        lines = "\n".join(report.build()["items"][2]["lines"])
        for step in ("play step", "soak step", "extras step"):
            self.assertIn(step, lines)

    def test_a_failed_part_proves_nothing(self):
        self.everything()
        self.part("device", ["play"])
        self.part("device-soak", ["soak"], passed=False)
        self.assertEqual(self.status(2), report.MISSING)
        self.part("device-soak", ["soak"])
        self.part("device-extras", ["extras"], passed=False)
        self.assertEqual(self.status(2), report.MISSING, "the extras are part of what the device run checks")

    def test_a_short_soak_in_its_own_report(self):
        self.everything()
        self.part("device", ["play"])
        self.part("device-soak", ["soak"], soak_seconds=600)
        self.assertEqual(self.status(2), report.PARTIAL)

    def test_the_soak_suites_belong_to_the_multiplayer_item(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        next(s for s in run["suites"] if s["name"] == "multiplayer-soak3")["status"] = "FAIL"
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(3), report.PARTIAL)
        run["suites"] = [s for s in run["suites"] if s["name"] != "multiplayer-soak3"]
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(3), report.PARTIAL)

    def test_a_test_run_put_together_at_one_commit_is_proven_and_across_commits_is_not(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        run.update(commits=["abc1234"], started="2026-12-05T10:00:00")
        for index, entry in enumerate(run["suites"]):
            entry.update(started=f"2026-12-05T1{index % 2}:00:00", commit="abc1234", strict=True)
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.PROVEN)
        run.update(commit="mixed", commits=["abc1234", "def5678"])
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.PARTIAL)
        run.update(commit="abc1234", commits=["abc1234"], uncommitted_changes=True)
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.PARTIAL)
        run.update(uncommitted_changes=False, all_suites=False)
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.PARTIAL)

    def test_a_failed_suite_names_the_way_to_repeat_it(self):
        self.everything()
        run = json.loads((self.reports / "test-run.json").read_text())
        run["suites"][-1]["status"] = "FAIL"
        self.write("work/reports/test-run.json", run)
        self.assertEqual(self.status(7), report.MISSING)
        self.assertIn("--failed", "\n".join(report.build()["items"][7]["lines"]))


class NetworkOfDevice(unittest.TestCase):
    DUMP = """NetworkProviders for: ...
Active default network: 105
Current network preferences:
NetworkAgentInfo{network{100} handle{432902426637} ni{WIFI CONNECTED extra: } created=... nc{[ Transports: WIFI Capabilities: NOT_METERED&INTERNET] }
NetworkAgentInfo{network{105} handle{451119435789} ni{MOBILE[LTE] CONNECTED extra: internet} created=... nc{[ Transports: CELLULAR Capabilities: INTERNET&VALIDATED] }
"""

    class Device:
        def __init__(self, dump: str, wifi: str):
            self.dump, self.wifi = dump, wifi

        def shell(self, command: str, timeout: int = 0) -> str:
            return self.dump if "dumpsys connectivity" in command else self.wifi

    def test_the_default_network_decides_not_the_first_one_listed(self):
        found = mobilesession.network_of(self.Device(self.DUMP, "0\n"))
        self.assertEqual((found["network"], found["detail"], found["wifi_enabled"]), ("cellular", "LTE", False))

    def test_wifi_as_default_is_reported_as_wifi(self):
        found = mobilesession.network_of(self.Device(self.DUMP.replace("network: 105", "network: 100"), "1\n"))
        self.assertEqual((found["network"], found["wifi_enabled"]), ("wifi", True))

    def test_an_unreadable_dump_is_unknown(self):
        self.assertEqual(mobilesession.network_of(self.Device("nothing useful", "1"))["network"], "unknown")


if __name__ == "__main__":
    unittest.main()
