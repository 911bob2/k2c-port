# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import tempfile
import unittest
from pathlib import Path

from k2c import hostload


def sample(time="2026-01-01T10:00:00", cpu=40.0, available=9000, faults=20.0, parked=0, emulator=180.0,
           others=(("SomeGame.exe", 600.0),), gpu_load=50.0, steal=None) -> dict:
    record = {
        "time": time, "cpu": cpu, "cores": 24, "cores_busy": 6, "cores_parked": parked,
        "memory": {"available_mb": available, "used_percent": 70.0, "pagefile_mb": 4000, "hard_faults_per_s": faults},
        "top": [{"name": name, "cpu": load, "mb": 100} for name, load in others]
               + [{"name": "qemu-system-x86_64-headless.exe", "cpu": emulator, "mb": 1400}],
        "emulator": [{"name": "qemu-system-x86_64-headless.exe", "pid": 1, "cpu": emulator, "threads": 80, "mb": 1400,
                      "priority": "32"}],
        "gpu": {"0x0_0x1": {"load": gpu_load, "mb": 6000, "users": [{"name": "SomeGame.exe", "load": gpu_load - 5}]}},
    }
    if steal is not None:
        record["guest"] = {"load1": 4.5, "runnable": "3/900", "busy_percent": 60.0, "steal_percent": steal}
    return record


class Summary(unittest.TestCase):
    def test_nothing_sampled(self):
        digest = hostload.summary([])
        self.assertEqual(digest, {"samples": 0})
        self.assertEqual(hostload.pressure(digest), [])
        self.assertEqual(hostload.describe(digest), "no samples of the PC's load")

    def test_the_numbers_of_a_stretch(self):
        digest = hostload.summary([sample(cpu=30.0, available=8000), sample(cpu=40.0, available=9000),
                                   sample(cpu=90.0, available=10000, steal=0.0)])
        self.assertEqual(digest["samples"], 3)
        self.assertEqual(digest["cpu_percent"], {"median": 40.0, "p95": 40.0, "max": 90.0})
        self.assertEqual(digest["memory_available_mb"]["median"], 9000)
        self.assertEqual(digest["emulator_cpu"]["median"], 180.0)
        self.assertEqual(digest["guest_steal_percent"]["max"], 0.0)

    def test_the_emulator_is_not_listed_among_the_others(self):
        digest = hostload.summary([sample(), sample()])
        self.assertEqual([entry["name"] for entry in digest["other_processes"]], ["SomeGame.exe"])
        self.assertEqual(digest["gpu"]["0x0_0x1"]["users"][0]["name"], "SomeGame.exe")

    def test_a_sample_without_counters_is_left_out_of_their_series(self):
        digest = hostload.summary([sample(faults=None, parked=None), sample(faults=300.0, parked=8)])
        self.assertEqual(digest["hard_faults_per_s"], {"median": 300.0, "p95": 300.0, "max": 300.0})
        self.assertEqual(digest["cores_parked"]["max"], 8)


class Pressure(unittest.TestCase):
    def test_a_quiet_pc_gives_no_reason(self):
        self.assertEqual(hostload.pressure(hostload.summary([sample()] * 5)), [])

    def test_little_memory_left_is_a_reason(self):
        reasons = hostload.pressure(hostload.summary([sample(available=1300, faults=4000.0)] * 5))
        self.assertEqual(len(reasons), 1)
        self.assertIn("short of memory", reasons[0])
        self.assertIn("1300 MB available", reasons[0])
        self.assertIn("4000 hard page faults a second", reasons[0])

    def test_many_hard_faults_alone_are_a_reason(self):
        reasons = hostload.pressure(hostload.summary([sample(available=6000, faults=2500.0)] * 5))
        self.assertTrue(reasons and "short of memory" in reasons[0])

    def test_one_bad_moment_is_not_the_typical_state(self):
        records = [sample()] * 9 + [sample(available=900, faults=60000.0)]
        self.assertEqual(hostload.pressure(hostload.summary(records)), [])

    def test_a_busy_processor_is_a_reason(self):
        reasons = hostload.pressure(hostload.summary([sample(cpu=93.0)] * 5))
        self.assertEqual(reasons, ["the PC's processor was busy (93 % of all cores)"])

    def test_half_of_the_threads_is_all_of_the_cores(self):
        """24 threads on 12 cores: at 45 % busy nearly every core is in use."""
        def records(cpu):
            return [dict(sample(cpu=cpu), cores_physical=12)] * 5
        reasons = hostload.pressure(hostload.summary(records(45.0)))
        self.assertEqual(reasons, ["the PC's processor was busy (45 % of its 24 threads, which keeps 90 % of its 12 cores in use)"])
        self.assertEqual(hostload.pressure(hostload.summary(records(30.0))), [], "60 % of the cores is not full")
        self.assertEqual(hostload.summary(records(45.0))["cores_physical"], 12)
        full = hostload.pressure(hostload.summary(records(93.0)))
        self.assertIn("which keeps 100 % of its 12 cores in use", full[0])

    def test_a_processor_without_shared_cores_is_judged_as_before(self):
        records = [dict(sample(cpu=45.0), cores=12, cores_physical=12)] * 5
        self.assertEqual(hostload.pressure(hostload.summary(records)), [])

    def test_memory_without_fault_counters_still_reads_well(self):
        reasons = hostload.pressure(hostload.summary([sample(available=1000, faults=None)] * 3))
        self.assertIn("(1000 MB available)", reasons[0])

    def test_a_graphics_card_taken_by_another_program_is_a_reason(self):
        reasons = hostload.pressure(hostload.summary([sample(gpu_load=93.0)] * 5))
        self.assertEqual(len(reasons), 1)
        self.assertIn("graphics card was 88 % busy with SomeGame.exe", reasons[0])

    def test_the_emulators_own_drawing_is_not_a_reason(self):
        records = [sample(gpu_load=93.0)] * 5
        for record in records:
            record["gpu"]["0x0_0x1"]["users"] = [{"name": "qemu-system-x86_64-headless.exe", "load": 90.0}]
        self.assertEqual(hostload.pressure(hostload.summary(records)), [])

    def test_a_card_busy_for_a_moment_is_not_the_typical_state(self):
        records = [sample(gpu_load=20.0)] * 8 + [sample(gpu_load=99.0)] * 2
        self.assertEqual(hostload.pressure(hostload.summary(records)), [])

    def test_a_user_of_the_card_seen_in_few_samples_counts_as_idle_otherwise(self):
        records = [sample(gpu_load=99.0)] * 2
        quiet = sample()
        quiet["gpu"]["0x0_0x1"] = {"load": 0.0, "mb": 6000, "users": []}
        digest = hostload.summary(records + [quiet] * 8)
        self.assertEqual(digest["gpu"]["0x0_0x1"]["users"][0]["load_median"], 0.0)
        self.assertEqual(hostload.pressure(digest), [])


class EmulatorMemory(unittest.TestCase):
    def test_how_much_it_holds_and_how_often_it_faults(self):
        records = [sample(), sample(), sample()]
        for record, faults in zip(records, (None, 4000, 12000)):
            if faults is not None:
                record["emulator"][0]["page_faults_per_s"] = faults
        digest = hostload.summary(records)
        self.assertEqual(digest["emulator_memory_mb"]["median"], 1400)
        self.assertEqual(digest["emulator_page_faults_per_s"], {"median": 8000.0, "p95": 4000, "max": 12000})
        self.assertIn("and had 1.4 GB in memory", hostload.describe(digest))


class Describe(unittest.TestCase):
    def test_one_line_with_who_was_busy(self):
        text = hostload.describe(hostload.summary([sample(parked=8, available=1332, faults=4000.0)] * 4))
        self.assertNotIn("\n", text)
        self.assertIn("processor 40 % busy", text)
        self.assertIn("8 of 24 cores parked by the system", text)
        self.assertIn("1.3 GB of memory available, 4000 hard page faults a second", text)
        self.assertIn("the emulator used 1.8 cores", text)
        self.assertIn("busiest besides it: SomeGame.exe 6.0 cores", text)
        self.assertIn("graphics card 50 % busy (SomeGame.exe 45 %)", text)

    def test_a_process_seen_once_is_not_named(self):
        records = [sample(others=())] * 7 + [sample(others=(("Updater.exe", 300.0),))]
        self.assertNotIn("Updater.exe", hostload.describe(hostload.summary(records)))

    def test_idle_time_is_not_a_process(self):
        text = hostload.describe(hostload.summary([sample(others=(("System Idle Process", 900.0),))] * 3))
        self.assertNotIn("System Idle Process", text)


class Load(unittest.TestCase):
    def test_a_window_of_time_and_a_torn_last_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "load.jsonl"
            lines = [json.dumps(sample(time=f"2026-01-01T10:00:{second:02d}")) for second in (0, 10, 20, 30)]
            path.write_text("\n".join(lines) + "\n{\"time\": \"2026-01-01T10:0", encoding="utf-8")
            self.assertEqual(len(hostload.load(path)), 4)
            window = hostload.load(path, since="2026-01-01T10:00:10", until="2026-01-01T10:00:20")
            self.assertEqual([record["time"][-2:] for record in window], ["10", "20"])
            self.assertEqual(hostload.load(Path(folder) / "missing.jsonl"), [])


class WindowsCounters(unittest.TestCase):
    HEADER = ["(PDH-CSV 4.0)", r"\Processor Information(0,0)\Parking Status",
              r"\Processor Information(0,1)\Parking Status", r"\Processor Information(0,_Total)\Parking Status",
              r"\Memory\Pages/sec",
              r"\GPU Engine(pid_100_luid_0x00000000_0x0000AAAA_phys_0_eng_0_engtype_3D)\Utilization Percentage",
              r"\GPU Engine(pid_100_luid_0x00000000_0x0000AAAA_phys_0_eng_1_engtype_3D)\Utilization Percentage",
              r"\GPU Engine(pid_200_luid_0x00000000_0x0000AAAA_phys_0_eng_0_engtype_3D)\Utilization Percentage",
              r"\GPU Adapter Memory(luid_0x00000000_0x0000AAAA_phys_0)\Dedicated Usage"]

    def test_one_row_of_counters(self):
        row = ["12/05/2026 19:00:00.000", "0", "1", "1", "4321.55", "30.5", "10", "0", str(6 * 2**30)]
        seen = hostload.Counters._read(self.HEADER, row)
        self.assertEqual(seen["parked"], 1, "the total line is not a core")
        self.assertEqual(seen["faults"], 4321.6)
        self.assertEqual(seen["engines"], {(100, "0x00000000_0x0000AAAA"): 40.5}, "an idle user is left out")
        self.assertEqual(seen["adapters"], {"0x00000000_0x0000AAAA": 6144})

    def test_a_blank_value_is_skipped(self):
        row = ["12/05/2026 19:00:00.000", " ", "1", "1", " ", "30.5", "10", "0", " "]
        seen = hostload.Counters._read(self.HEADER, row)
        self.assertEqual((seen["parked"], seen["faults"], seen["adapters"]), (1, None, {}))


if __name__ == "__main__":
    unittest.main()
