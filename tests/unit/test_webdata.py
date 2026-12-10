# SPDX-License-Identifier: AGPL-3.0-or-later
import struct
import tempfile
import unittest
from pathlib import Path

from k2c.androidsdk import ToolError
from k2c.webdata import MAGIC, boot_config, folder_entries, header_size, pack, read_index


class ContainerTest(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            big = tmp / "big.bin"
            big.write_bytes(bytes(range(256)) * 1000)
            entries = [("boot.config", b"a=1\n"), ("Il2CppData/Metadata/global-metadata.dat", big),
                       ("Resources/unity default resources", b""), ("ü.txt", b"x")]
            out = tmp / "k2c.data"
            info = pack(entries, out, chunk=1000)
            data = out.read_bytes()
            self.assertEqual(info["bytes"], len(data))
            self.assertEqual(data[:16], MAGIC)
            names = [name for name, _ in entries]
            self.assertEqual(struct.unpack_from("<I", data, 16)[0], header_size(names))
            index = read_index(out)
            self.assertEqual([name for name, _, _ in index], names)
            for (name, offset, size), (_, src) in zip(index, entries):
                expected = src if isinstance(src, bytes) else src.read_bytes()
                self.assertEqual(data[offset:offset + size], expected, name)
            self.assertEqual(index[0][1], header_size(names))

    def test_loader_parse(self):
        """Parse exactly as UnityLoader.js does (pos < headerSize loop)."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "d"
            pack([("a", b"12"), ("dir/b", b"345")], out)
            data = out.read_bytes()
        prefix = data[:16].decode("ascii")
        self.assertEqual(prefix, "UnityWebData1.0\0")
        pos = 16
        head = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        files = {}
        while pos < head:
            offset, size, length = struct.unpack_from("<III", data, pos)
            pos += 12
            files[data[pos:pos + length].decode()] = data[offset:offset + size]
            pos += length
        self.assertEqual(files, {"a": b"12", "dir/b": b"345"})

    def test_rejects(self):
        with tempfile.TemporaryDirectory() as tmp:
            for entries in ([("a", b""), ("a", b"")], [("/abs", b"")], [("win\\path", b"")]):
                with self.assertRaises(ToolError):
                    pack(entries, Path(tmp) / "x")
            (Path(tmp) / "x").write_bytes(b"not a container at all")
            with self.assertRaises(ToolError):
                read_index(Path(tmp) / "x")

    def test_folder_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name in ("level0", "boot.config", "Il2CppData/Metadata/global-metadata.dat", "a.json"):
                (tmp / name).parent.mkdir(parents=True, exist_ok=True)
                (tmp / name).write_bytes(b"x")
            self.assertEqual([name for name, _ in folder_entries(tmp)],
                             ["boot.config", "Il2CppData/Metadata/global-metadata.dat", "a.json", "level0"])

    def test_unityfs(self):
        from k2c.webdata import write_unityfs
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "a.resS").write_bytes(b"x" * 300)
            (tmp / "b").write_bytes(b"hello")
            info = write_unityfs([("a.resS", tmp / "a.resS", False), ("b", tmp / "b", True)], tmp / "d", "6000.3.8f1",
                                 block=128)
            data = (tmp / "d").read_bytes()
        self.assertEqual(info["bytes"], len(data))
        self.assertTrue(data.startswith(b"UnityFS\0\0\0\0\x085.x.x\x006000.3.8f1\0"))
        at = len(b"UnityFS\0") + 4 + len(b"5.x.x\0") + len(b"6000.3.8f1\0")
        size, compressed, uncompressed, flags = struct.unpack_from(">qIII", data, at)
        self.assertEqual((size, compressed, flags), (len(data), uncompressed, 0x240))
        info_at = (at + 20 + 15) & ~15
        (blocks,) = struct.unpack_from(">i", data, info_at + 16)
        self.assertEqual(blocks, 3)                       # 305 bytes in 128-byte blocks
        nodes_at = info_at + 20 + blocks * 10
        self.assertEqual(struct.unpack_from(">i", data, nodes_at)[0], 2)
        offset, length, node_flags = struct.unpack_from(">qqI", data, nodes_at + 4)
        self.assertEqual((offset, length, node_flags), (0, 300, 0))
        self.assertTrue(data.endswith(b"x" * 300 + b"hello"))

    def test_drop_members(self):
        try:
            import UnityPy  # noqa: F401
        except ImportError:
            self.skipTest("UnityPy not installed")
        from k2c import unitytypes
        from k2c.webdata import CLASS_UNITY_CONNECT_SETTINGS, WEBGL_ABSENT_MEMBERS, drop_members
        version = "6000.3.8f1"
        value = {"m_Enabled": True, "m_TestMode": False, "m_EventOldUrl": "a", "m_EventUrl": "bb", "m_ConfigUrl": "",
                 "m_DashboardUrl": "ccc", "m_TestInitMode": 0,
                 "InsightsSettings": {"m_EventUrl": "abcd", "m_StackTraceUrl": "efghijkl",
                                      "m_EngineDiagnosticsEnabled": True, "m_Enabled": True},
                 "CrashReportingSettings": {"m_EventUrl": "x", "m_EnableCloudDiagnosticsReporting": True,
                                            "m_LogBufferSize": 10},
                 "UnityPurchasingSettings": {"m_Enabled": True, "m_TestMode": False},
                 "UnityAnalyticsSettings": {"m_Enabled": True, "m_TestMode": False, "m_InitializeOnStartup": True,
                                            "m_PackageRequiringCoreStatsPresent": False},
                 "UnityAdsSettings": {"m_Enabled": False, "m_InitializeOnStartup": True, "m_TestMode": False,
                                      "m_GameId": ""},
                 "PerformanceReportingSettings": {"m_Enabled": False}}
        raw = unitytypes.encode(CLASS_UNITY_CONNECT_SETTINGS, version, value)
        insights = (struct.pack("<I", 4) + b"abcd" + struct.pack("<I", 8) + b"efghijkl" + b"\1\1\0\0")
        self.assertEqual(raw.count(insights), 1)
        dropped = drop_members(CLASS_UNITY_CONNECT_SETTINGS, version, raw,
                               WEBGL_ABSENT_MEMBERS[CLASS_UNITY_CONNECT_SETTINGS])
        self.assertEqual(dropped, raw.replace(insights, b""))
        with self.assertRaises(ToolError):
            drop_members(CLASS_UNITY_CONNECT_SETTINGS, version, raw, ("NoSuchMember",))

    def test_boot_config(self):
        text = "gfx-threading-mode=4\nwait-for-native-debugger=0\n\nbuild-guid=abc\n"
        self.assertEqual(boot_config(text), "wait-for-native-debugger=0\nbuild-guid=abc\n")


if __name__ == "__main__":
    unittest.main()
