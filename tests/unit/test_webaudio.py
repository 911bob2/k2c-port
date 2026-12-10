# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parts of the audio export that need no game data (the whole export over the game is an
integration test), and the export itself over made-up clips in a made-up game copy."""
import inspect
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from k2c import fsbvorbis, webaudio
from k2c.androidsdk import ToolError
from tests.unit.test_fsbvorbis import HAVE_ENCODER, HEADERS, pack_fsb5


class MarkerTest(unittest.TestCase):
    def test_marker_layout(self):
        value = webaudio.marker(0x01020304)
        self.assertEqual(len(value), webaudio.MARKER_SIZE)
        self.assertEqual(value[:8], b"K2CAUDIO")
        index, check = struct.unpack_from("<II", value, 8)
        self.assertEqual((index, index ^ check), (0x01020304, 0xFFFFFFFF))
        self.assertEqual(webaudio.marker(0)[8:], b"\0\0\0\0\xff\xff\xff\xff")


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_files_are_named_by_content_and_pruned_by_manifest(self):
        first = webaudio._store(b"OggS one", self.dir)
        again = webaudio._store(b"OggS one", self.dir)
        second = webaudio._store(b"OggS two", self.dir)
        self.assertEqual(first, again)
        self.assertNotEqual(first, second)
        self.assertRegex(first, r"^[0-9a-f]{2}/[0-9a-f]{16}\.ogg$")
        self.assertEqual(first[:2], first[3:5])
        self.assertEqual((self.dir / first).read_bytes(), b"OggS one")
        manifest = self.dir / "audio.0123456789abcdef.json"
        manifest.write_text(json.dumps({"format": 1, "clips": [{"file": first}]}), encoding="utf-8")
        (self.dir / "audio.ffffffffffffffff.json").write_text("{}", encoding="utf-8")
        self.assertEqual(webaudio.prune(self.dir, manifest), 1)
        self.assertTrue((self.dir / first).is_file())
        self.assertFalse((self.dir / second).exists())
        self.assertEqual([path.name for path in self.dir.glob("audio.*.json")], [manifest.name])

    def test_cache_key_follows_the_source_file(self):
        source = self.dir / "a.resource"
        source.write_bytes(b"x" * 10)
        clip = webaudio.Clip("f.assets", 1, "a.resource", 0, 10, 2, 44100, 1.0, 0)
        key = webaudio._cache_key(clip, source.stat())
        self.assertEqual(key, webaudio._cache_key(clip, source.stat()))
        other = webaudio.Clip("f.assets", 1, "a.resource", 16, 10, 2, 44100, 1.0, 0)
        self.assertNotEqual(key, webaudio._cache_key(other, source.stat()))
        source.write_bytes(b"x" * 11)
        self.assertNotEqual(key, webaudio._cache_key(clip, source.stat()))


@unittest.skipUnless(HAVE_ENCODER, "needs ffmpeg with the libvorbis encoder")
class BatchTest(unittest.TestCase):
    def test_a_batch_rebuilds_what_it_can_and_reports_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            encoded = root / "tone.ogg"
            subprocess.run([HEADERS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=330:sample_rate=44100:duration=0.4,aformat=channel_layouts=mono",
                            "-c:a", "libvorbis", "-q:a", "5.5", "-bitexact", str(encoded)], check=True)
            packets = fsbvorbis.ogg_packets(encoded.read_bytes())
            samples = [granule for _, granule, _, _ in fsbvorbis.ogg_pages(encoded.read_bytes())][-1]
            good = pack_fsb5(1, 44100, samples, zlib.crc32(packets[2]) & 0xFFFFFFFF, packets[3:])
            unknown = pack_fsb5(1, 44100, samples, 0x0BADF00D, packets[3:])
            data, out, cache = root / "data", root / "out", root / "cache"
            data.mkdir()
            (data / "x.resource").write_bytes(b"\0" * 32 + good + unknown)
            items = [(0, "x.resource", 32, len(good)), (1, "x.resource", 32 + len(good), len(unknown))]
            results = webaudio._rebuild_batch((str(data), str(out), str(cache), items, None, None))
            self.assertEqual([index for index, _, _ in results], [0, 1])
            (_, stored, size), (_, missing, _) = results
            self.assertIsNone(missing, "a stream whose setup header is unknown is left to the fallback")
            rebuilt = (out / stored).read_bytes()
            self.assertEqual(len(rebuilt), size)
            self.assertEqual(fsbvorbis.ogg_packets(rebuilt)[3:], packets[3:])

    def test_with_a_library_no_encoder_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            encoded = root / "tone.ogg"
            subprocess.run([HEADERS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=220:sample_rate=22050:duration=0.4,aformat=channel_layouts=stereo",
                            "-c:a", "libvorbis", "-q:a", "4", "-bitexact", str(encoded)], check=True)
            packets = fsbvorbis.ogg_packets(encoded.read_bytes())
            samples = [granule for _, granule, _, _ in fsbvorbis.ogg_pages(encoded.read_bytes())][-1]
            crc = zlib.crc32(packets[2]) & 0xFFFFFFFF
            library = root / "libfmod.so"
            library.write_bytes(b"ELF" + bytes(300) + packets[2] + bytes(300))
            data, out, cache = root / "data", root / "out", root / "cache"
            data.mkdir()
            stream = pack_fsb5(2, 22050, samples, crc, packets[3:])
            (data / "x.resource").write_bytes(stream)
            (data / "y.resource").write_bytes(bytes(16) + stream)
            clips = [webaudio.Clip("a.assets", 1, "y.resource", 16, len(stream), 2, 22050, 0.4, 1)]
            self.assertEqual(webaudio._wanted_headers(data, clips, [0]), {crc: 2})
            headers = fsbvorbis.SetupHeaders(cache=cache, library=library)
            self.assertEqual(headers.from_library({crc: 2}, say=lambda text: None), set())
            results = webaudio._rebuild_batch((str(data), str(out), str(cache),
                                               [(0, "x.resource", 0, len(stream)), (1, "y.resource", 16, len(stream))],
                                               str(library), None))
            self.assertTrue(all(stored for _, stored, _ in results))
            self.assertEqual(fsbvorbis.ogg_packets((out / results[0][1]).read_bytes())[2:], packets[2:])


class PlayerLibraryTest(unittest.TestCase):
    def test_the_game_copys_own_player_is_found_beside_its_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mac = root / "KingdomTwoCrowns.app" / "Contents"
            (mac / "Resources" / "Data").mkdir(parents=True)
            self.assertIsNone(webaudio.player_library(mac / "Resources" / "Data"))
            (mac / "Frameworks").mkdir()
            (mac / "Frameworks" / "UnityPlayer.dylib").write_bytes(b"player")
            self.assertEqual(webaudio.player_library(mac / "Resources" / "Data"),
                             (mac / "Frameworks" / "UnityPlayer.dylib").resolve())
            windows = root / "windows"
            (windows / "Game_Data").mkdir(parents=True)
            (windows / "UnityPlayer.dll").write_bytes(b"player")
            self.assertEqual(webaudio.player_library(windows / "Game_Data"), (windows / "UnityPlayer.dll").resolve())
            self.assertTrue(webaudio.available(mac / "Resources" / "Data"))

    def test_no_clip_is_ever_decoded_with_fmod(self):
        self.assertFalse(hasattr(webaudio, "_reencode"))
        self.assertNotIn("reencoded", {name for name in webaudio.Exported.__dataclass_fields__})
        for module in (webaudio, fsbvorbis):
            self.assertNotIn("fmod_toolkit", inspect.getsource(module))
            self.assertNotIn("pyfmodex", inspect.getsource(module))


@unittest.skipUnless(HAVE_ENCODER, "needs ffmpeg with the libvorbis encoder (to make the test's audio)")
class ExportTest(unittest.TestCase):
    """export() over a made-up game copy: the setup headers come from the copy's own player, with
    FMOD's Python packages made unimportable and no encoder given."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        encoded = root / "tone.ogg"
        subprocess.run([HEADERS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=262:sample_rate=44100:duration=0.4,aformat=channel_layouts=stereo",
                        "-c:a", "libvorbis", "-q:a", "6", "-bitexact", str(encoded)], check=True)
        self.packets = fsbvorbis.ogg_packets(encoded.read_bytes())
        self.samples = [granule for _, granule, _, _ in fsbvorbis.ogg_pages(encoded.read_bytes())][-1]
        self.crc = zlib.crc32(self.packets[2]) & 0xFFFFFFFF
        contents = root / "KingdomTwoCrowns.app" / "Contents"
        self.data = contents / "Resources" / "Data"
        self.data.mkdir(parents=True)
        (contents / "Frameworks").mkdir()
        (contents / "Frameworks" / "UnityPlayer.dylib").write_bytes(b"\xcf\xfa\xed\xfe" + bytes(500) + self.packets[2]
                                                                   + bytes(500))
        self.out, self.cache = root / "out", root / "cache"

    def export(self, crcs: list[int]):
        streams = [pack_fsb5(2, 44100, self.samples, crc, self.packets[3:]) for crc in crcs]
        resource = self.data / "sharedassets0.resource"
        if not resource.is_file() or resource.read_bytes() != b"".join(streams):
            resource.write_bytes(b"".join(streams))              # unchanged: its record stays valid
        clips, objects, at = [], {}, 0
        for index, stream in enumerate(streams):
            clips.append(webaudio.Clip("sharedassets0.assets", index + 1, "sharedassets0.resource", at, len(stream),
                                       2, 44100, 0.4, 1))
            objects[("sharedassets0.assets", index + 1)] = (mock.Mock(unity_version="6000.3.8f1", little_endian=True),
                                                            b"clip")
            at += len(stream)
        blocked = {"fmod_toolkit": None, "pyfmodex": None}           # importing either raises ImportError
        with mock.patch.dict(sys.modules, blocked), \
                mock.patch.object(webaudio, "scan", return_value=(clips, objects)), \
                mock.patch.object(webaudio.unitytypes, "edit", return_value=b"edited"), \
                mock.patch.object(webaudio, "_pool", lambda workers: ThreadPoolExecutor(max_workers=workers)):
            return webaudio.export(self.data, self.out, self.cache, jobs=2, say=lambda text: None)

    def test_every_clip_is_rebuilt_from_the_players_headers(self):
        result = self.export([self.crc, self.crc])
        self.assertEqual((result.clips, result.rebuilt, result.reused), (2, 2, 0))
        self.assertEqual(result.notes, [])
        listing = json.loads(result.manifest.read_text(encoding="utf-8"))["clips"]
        rebuilt = (self.out / listing[0]["file"]).read_bytes()
        self.assertEqual(fsbvorbis.ogg_packets(rebuilt)[2:], self.packets[2:], "the stream, packet for packet")
        self.assertEqual(self.export([self.crc, self.crc]).reused, 2, "a second run finds them done")

    def test_a_clip_whose_header_the_player_lacks_stops_the_export(self):
        with self.assertRaises(ToolError) as caught:
            self.export([self.crc, 0x0BADF00D])
        self.assertIn("1 of the game's 2 audio clips", str(caught.exception))
        self.assertIn("0badf00d", str(caught.exception))
        self.assertIn("not in UnityPlayer.dylib", str(caught.exception))

    def test_a_copy_without_its_player_and_no_encoder_is_refused(self):
        (self.data.parent.parent / "Frameworks" / "UnityPlayer.dylib").unlink()
        with mock.patch.object(fsbvorbis.shutil, "which", return_value=None), self.assertRaises(ToolError) as caught:
            self.export([self.crc])
        self.assertIn("UnityPlayer.dylib", str(caught.exception))


class PoolTest(unittest.TestCase):
    def test_threads_where_the_platform_has_no_process_pool(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock
        with mock.patch.object(webaudio, "ProcessPoolExecutor", side_effect=NotImplementedError("no sem_open")):
            pool = webaudio._pool(2)
        with pool:
            self.assertIsInstance(pool, ThreadPoolExecutor)
            self.assertEqual(list(pool.map(abs, [-1, -2])), [1, 2])


if __name__ == "__main__":
    unittest.main()
