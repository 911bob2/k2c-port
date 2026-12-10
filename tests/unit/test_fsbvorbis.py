# SPDX-License-Identifier: AGPL-3.0-or-later
"""FSB5 Vorbis to Ogg: a stream packed the way FMOD stores it comes back packet for packet.

The audio here is made by the test itself (a tone and noise from ffmpeg's generators), packed
into an FSB5 container by a small writer below, and rebuilt. Needs ffmpeg with libvorbis; the
tests that do are skipped without it.
"""
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from k2c import fsbvorbis
from k2c.fsbvorbis import FsbError, SetupHeaders

HEADERS = SetupHeaders()
HAVE_ENCODER = HEADERS.available()
FREQUENCY_INDEX = {rate: index for index, rate in fsbvorbis.FREQUENCIES.items()}


def pack_fsb5(channels: int, frequency: int, samples: int, setup_crc: int, packets: list[bytes],
              extra_chunk: bool = True) -> bytes:
    """An FSB5 container with one Vorbis sample, laid out like the ones in a Unity player."""
    data = b"".join(struct.pack("<H", len(packet)) + packet for packet in packets)
    data += b"\0" * (-len(data) % 32)
    chunks = []
    if extra_chunk:
        chunks.append((4, b"\0\0\0\0Tempo: 120.0".ljust(260, b"\0")))       # a comment chunk, as FMOD writes
    chunks.append((fsbvorbis.CHUNK_VORBIS, struct.pack("<I", setup_crc) + b"\0" * 12))
    head = struct.pack("<Q", 1 | FREQUENCY_INDEX[frequency] << 1 | (channels - 1) << 5 | samples << 34)
    for index, (kind, body) in enumerate(chunks):
        more = 1 if index < len(chunks) - 1 else 0
        head += struct.pack("<I", more | len(body) << 1 | kind << 25) + body
    return (b"FSB5" + struct.pack("<6I", 1, 1, len(head), 0, len(data), fsbvorbis.CODEC_VORBIS)
            + b"\0" * 32 + head + data)


def reference_crc(data: bytes) -> int:
    """Ogg's checksum, bit by bit."""
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = (crc << 1 ^ 0x04C11DB7) & 0xFFFFFFFF if crc & 0x80000000 else crc << 1 & 0xFFFFFFFF
    return crc


class OggTest(unittest.TestCase):
    def test_checksum_matches_the_bitwise_definition(self):
        for sample in (b"", b"\0", b"OggS", bytes(range(256)) * 3, b"\xff" * 77):
            self.assertEqual(fsbvorbis.ogg_crc(sample), reference_crc(sample))

    def test_pager_round_trips_packets_of_every_size(self):
        packets = [b"\x01" * size for size in (1, 254, 255, 256, 510, 4096, 65535, 70000, 3)]
        pager = fsbvorbis._Pager(7)
        for index, packet in enumerate(packets):
            pager.packet(packet, index * 10, last=index == len(packets) - 1)
        blob = pager.finish()
        self.assertEqual(fsbvorbis.ogg_packets(blob), packets)
        pages = list(fsbvorbis.ogg_pages(blob))
        self.assertEqual(pages[0][0] & 2, 2, "the first page begins the stream")
        self.assertEqual(pages[-1][0] & 4, 4, "the last page ends the stream")
        self.assertEqual(pages[-1][1], (len(packets) - 1) * 10)
        self.assertTrue(all(len(lacing) <= 255 for _, _, lacing, _ in pages))
        self.assertIn(-1, [granule for _, granule, _, _ in pages], "a page no packet ends on has no position")
        at = 0
        for _, _, lacing, body in pages:                        # every page's checksum holds
            size = 27 + len(lacing) + len(body)
            page = bytearray(blob[at:at + size])
            stored, = struct.unpack_from("<I", page, 22)
            page[22:26] = b"\0\0\0\0"
            self.assertEqual(stored, reference_crc(bytes(page)))
            at += size

    def test_mode_flags_are_read_from_the_end_of_a_setup_header(self):
        def setup(flags: list[int], mapping: int = 0) -> bytes:
            bits, at = 0, 0

            def put(value: int, count: int):
                nonlocal bits, at
                bits |= value << at
                at += count
            put(int.from_bytes(b"\x05vorbis" + b"\xa7" * 40, "little"), 47 * 8)      # stands in for the codebooks
            put(len(flags) - 1, 6)
            for flag in flags:
                put(flag, 1), put(0, 32), put(mapping, 8)
            put(1, 1)
            return bits.to_bytes((at + 7) // 8, "little")
        self.assertEqual(fsbvorbis.mode_blockflags(setup([0, 1])), [0, 1])
        self.assertEqual(fsbvorbis.mode_blockflags(setup([1, 0, 1], mapping=1)), [1, 0, 1])
        self.assertEqual(fsbvorbis.mode_blockflags(setup([0])), [0])
        with self.assertRaises(FsbError):
            fsbvorbis.mode_blockflags(b"\x05vorbis" + b"\xff" * 30)


class ContainerTest(unittest.TestCase):
    def test_parse_reads_the_sample_header(self):
        packets = [b"\x00abc", b"\x02" + b"x" * 300]
        sample = fsbvorbis.parse(pack_fsb5(2, 44100, 123456, 0xDEADBEEF, packets))
        self.assertEqual((sample.channels, sample.frequency, sample.samples, sample.setup_crc),
                         (2, 44100, 123456, 0xDEADBEEF))
        self.assertEqual(sample.packets(), packets)
        mono = fsbvorbis.parse(pack_fsb5(1, 22050, 5, 1, packets, extra_chunk=False))
        self.assertEqual((mono.channels, mono.frequency), (1, 22050))

    def test_parse_refuses_what_it_does_not_handle(self):
        good = pack_fsb5(2, 44100, 10, 1, [b"\x00a"])
        with self.assertRaises(FsbError):
            fsbvorbis.parse(b"RIFF" + good[4:])
        with self.assertRaises(FsbError):
            fsbvorbis.parse(good[:8] + struct.pack("<I", 2) + good[12:])           # two samples
        with self.assertRaises(FsbError):
            fsbvorbis.parse(good[:24] + struct.pack("<I", 2) + good[28:])          # PCM, not Vorbis
        cut = bytearray(good)
        cut[-34:-32] = struct.pack("<H", 5000)                                      # a length past the end
        with self.assertRaises(FsbError):
            fsbvorbis.parse(bytes(cut[:-32] + b"\x10\x27" + cut[-30:])).packets()


class EncodingCase(unittest.TestCase):
    """Audio made by ffmpeg's generators and encoder, for the tests below."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.headers = SetupHeaders(cache=cls.dir / "cache")

    def encode(self, channels: int, frequency: int, quality: float, seconds: float = 1.3) -> bytes:
        out = self.dir / f"source-{channels}-{frequency}-{quality}.ogg"
        layout = "stereo" if channels == 2 else "mono"
        source = (f"sine=frequency=440:sample_rate={frequency}:duration={seconds},"
                  f"tremolo=f=7:d=0.9,aformat=channel_layouts={layout}")
        subprocess.run([HEADERS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", source,
                        "-f", "lavfi", "-i", f"anoisesrc=r={frequency}:d={seconds}:a=0.2:seed=7",
                        "-filter_complex", f"[0:a][1:a]amix=inputs=2,aformat=channel_layouts={layout}",
                        "-c:a", "libvorbis", "-q:a", f"{quality * 10:.2f}", "-bitexact", str(out)], check=True)
        return out.read_bytes()

    def decode(self, ogg: bytes) -> bytes:
        source = self.dir / "decode.ogg"
        source.write_bytes(ogg)
        done = subprocess.run([HEADERS.ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-i", str(source),
                               "-f", "s16le", "-"], capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertEqual(done.stderr, b"", "the decoder had nothing to complain about")
        return done.stdout

    def round_trip(self, channels: int, frequency: int, quality: float):
        original = self.encode(channels, frequency, quality)
        packets = fsbvorbis.ogg_packets(original)
        samples = [granule for _, granule, _, _ in fsbvorbis.ogg_pages(original)][-1]
        container = pack_fsb5(channels, frequency, samples, zlib.crc32(packets[2]) & 0xFFFFFFFF, packets[3:])
        rebuilt = fsbvorbis.to_ogg(container, self.headers)
        self.assertIsNotNone(rebuilt, "the encoder reproduces its own setup header")
        again = fsbvorbis.ogg_packets(rebuilt)
        self.assertEqual(again[2], packets[2], "the setup header is the encoder's, bit for bit")
        self.assertEqual(again[3:], packets[3:], "the audio packets are untouched")
        self.assertEqual(again[0][28], packets[0][28], "same block sizes")
        self.assertEqual([granule for _, granule, _, _ in fsbvorbis.ogg_pages(rebuilt)][-1], samples)
        pcm = self.decode(rebuilt)
        self.assertEqual(len(pcm), samples * channels * 2, "decodes to exactly the sample's length")
        self.assertEqual(pcm, self.decode(original), "and to the same sound")


@unittest.skipUnless(HAVE_ENCODER, "needs ffmpeg with the libvorbis encoder")
class RebuildTest(EncodingCase):
    def test_stereo_44100_high_quality(self):
        self.round_trip(2, 44100, 0.95)

    def test_mono_44100_medium_quality(self):
        self.round_trip(1, 44100, 0.55)

    def test_stereo_48000(self):
        self.round_trip(2, 48000, 0.4)

    def test_unknown_setup_header_is_reported_not_guessed(self):
        container = pack_fsb5(2, 44100, 100, 0x12345678, [b"\x00a"])
        self.assertIsNone(fsbvorbis.to_ogg(container, self.headers))

    def test_candidates_are_cached_on_disk(self):
        first = self.headers.candidates(2, 44100)
        self.assertTrue((self.dir / "cache" / "vorbis-setup-2ch-44100.bin").is_file())
        fresh = SetupHeaders(cache=self.dir / "cache", ffmpeg="no-such-encoder")
        self.assertEqual(fresh.candidates(2, 44100), first)


@unittest.skipUnless(HAVE_ENCODER, "needs ffmpeg with the libvorbis encoder")
class LibraryTest(EncodingCase):
    """Setup headers read from a program's data (as FMOD keeps them in Unity's libunity.so), no encoder.
    The "library" here is made up: the encoder's own headers between bytes of noise."""

    def library_with(self, *packets: bytes) -> Path:
        path = self.dir / "libfake.so"
        filler = bytes((index * 37 + 11) & 0xFF for index in range(5000))
        path.write_bytes(filler + b"\x05vorbis-not-a-header" + b"".join(packet + filler for packet in packets))
        return path

    def test_the_header_reads_as_the_specification_lays_it_out(self):
        for channels, frequency, quality in ((2, 44100, 0.95), (1, 22050, 0.4)):
            packets = fsbvorbis.ogg_packets(self.encode(channels, frequency, quality))
            layout = fsbvorbis.setup_layout(packets[2], channels)
            self.assertEqual(layout.size, len(packets[2]), "the parse ends at the framing bit")
            self.assertEqual([flag for flag, _ in layout.modes], fsbvorbis.mode_blockflags(packets[2]))
            self.assertEqual(fsbvorbis.blocksizes_from_setup(packets[2], channels), packets[0][28],
                             "the block sizes follow from the floors")
        with self.assertRaises(FsbError):
            fsbvorbis.setup_layout(b"\x05vorbis\x00\x00", 2)

    def test_headers_are_found_in_a_library_by_their_checksum(self):
        stereo = fsbvorbis.ogg_packets(self.encode(2, 44100, 0.95))[2]
        mono = fsbvorbis.ogg_packets(self.encode(1, 44100, 0.55))[2]
        found = fsbvorbis.library_headers(self.library_with(stereo, mono).read_bytes())
        self.assertEqual(found, {zlib.crc32(stereo) & 0xFFFFFFFF: stereo, zlib.crc32(mono) & 0xFFFFFFFF: mono})

    def test_a_header_stored_with_another_residue_end_is_found_too(self):
        stereo = fsbvorbis.ogg_packets(self.encode(2, 44100, 0.95))[2]
        layout = fsbvorbis.setup_layout(stereo, 2)
        at, end = layout.residue_ends[0]
        value = int.from_bytes(stereo, "little")
        other = ((value & ~(((1 << 24) - 1) << at)) | (end - 32) << at).to_bytes(len(stereo), "little")
        crc = zlib.crc32(other) & 0xFFFFFFFF
        self.assertEqual(fsbvorbis.residue_end_variants(stereo, 2, {crc}), {crc: other})
        headers = SetupHeaders(cache=self.dir / "lib-cache", library=self.library_with(stereo))
        self.assertEqual(headers.from_library({crc: 2}, say=lambda text: None), set())

    def test_a_stream_is_rebuilt_from_the_librarys_header_alone(self):
        original = self.encode(2, 48000, 0.4)
        packets = fsbvorbis.ogg_packets(original)
        samples = [granule for _, granule, _, _ in fsbvorbis.ogg_pages(original)][-1]
        crc = zlib.crc32(packets[2]) & 0xFFFFFFFF
        library = self.library_with(packets[2])
        headers = SetupHeaders(cache=self.dir / "lib-only", library=library)
        self.assertIsNone(headers.ffmpeg, "no encoder is looked for")
        self.assertTrue(headers.available())
        self.assertEqual(headers.from_library({crc: 2, 0x12345678: 2}, say=lambda text: None), {0x12345678})
        # a worker made with the same cache and library reads the found headers from the cache
        worker = SetupHeaders(cache=self.dir / "lib-only", library=library)
        rebuilt = fsbvorbis.to_ogg(pack_fsb5(2, 48000, samples, crc, packets[3:]), worker)
        self.assertIsNotNone(rebuilt)
        self.assertEqual(fsbvorbis.ogg_packets(rebuilt)[2:], packets[2:])
        self.assertEqual(fsbvorbis.ogg_packets(rebuilt)[0][28], packets[0][28])
        self.assertEqual(self.decode(rebuilt), self.decode(original))


if __name__ == "__main__":
    unittest.main()
