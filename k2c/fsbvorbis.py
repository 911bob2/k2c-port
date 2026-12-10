# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rebuild Ogg Vorbis files from the FSB5 containers a Unity player keeps its audio clips in.

A desktop player stores each compressed clip as an FMOD sample bank (FSB5) holding one Vorbis
stream in a reduced form: the audio packets are there, each behind a 16-bit length, but the
three Vorbis header packets are not. The identification header is implied by the sample's
channel count and rate, and the setup header (the codebooks) is named only by its CRC-32.

A browser decodes Ogg Vorbis, not FSB5, so the stream is put back together here without
re-encoding: the packets are copied as they are into Ogg pages behind rebuilt headers.

The setup headers come from FMOD itself: FMOD keeps the setup headers of its encoder in a
table, by CRC-32, to decode exactly these containers, and Unity's players carry FMOD.
:func:`library_headers` reads that table out of such a library (the game copy's own player,
``UnityPlayer.dylib`` of the Mac version, on the PC; the Android player's ``libunity.so`` on the
phone) by reading every packet in it as a setup header; one header of the game is stored there
as another one with a different residue end and is found by :func:`residue_end_variants`. The
block sizes such a header leaves out are read from its floors (:func:`blocksizes_from_setup`).
With these every clip of the game is rebuilt, none re-encoded.

For a header a library does not have, an encoder can be asked instead: FMOD encodes with
libvorbis, whose setup header depends only on the channel count, the rate and the quality
bracket, so ffmpeg's libvorbis is asked for the setup headers it writes over a grid of
qualities and the one with the right checksum is taken (:class:`SetupHeaders`; it reproduces 3
of the game's 6 headers). A clip whose header neither gives cannot be rebuilt and is reported.
"""
from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from .androidsdk import ToolError

CODEC_VORBIS = 15
FREQUENCIES = {1: 8000, 2: 11000, 3: 11025, 4: 16000, 5: 22050, 6: 24000, 7: 32000, 8: 44100, 9: 48000}
CHUNK_CHANNELS, CHUNK_FREQUENCY, CHUNK_LOOP, CHUNK_VORBIS = 1, 2, 3, 11
PAGE_BODY_TARGET = 4096          # libogg starts a new page at about this many body bytes
MAX_SEGMENTS = 255
MODE_BITS = 41                   # one mode in the setup header: block flag, two 16-bit zero fields, mapping
#: Vorbis qualities tried when looking for a setup header, 1.00 down to -0.10 (the range of the encoder).
QUALITY_GRID = tuple(step / 100 for step in range(100, -11, -1))


class FsbError(ToolError):
    pass


@dataclass
class Sample:
    """The one Vorbis sample of an FSB5 container."""
    channels: int
    frequency: int
    samples: int                 # length in PCM frames
    setup_crc: int               # CRC-32 of the Vorbis setup header packet the stream was encoded with
    data: bytes                  # the packets, each behind a 16-bit little-endian length
    loop: tuple[int, int] | None = None

    def packets(self) -> list[bytes]:
        out, at, data = [], 0, self.data
        while at + 2 <= len(data):
            size = data[at] | data[at + 1] << 8
            at += 2
            if size == 0:
                break
            if at + size > len(data):
                raise FsbError("an audio packet runs past the end of the sample data")
            out.append(data[at:at + size])
            at += size
        return out


def parse(container: bytes) -> Sample:
    """Read an FSB5 container with one Vorbis sample (what Unity writes for one AudioClip)."""
    if container[:4] != b"FSB5" or len(container) < 64:
        raise FsbError("not an FSB5 container")
    version, count, sample_headers, names, data_size, codec = struct.unpack_from("<6I", container, 4)
    header = 60 if version == 1 else 64
    if count != 1:
        raise FsbError(f"expected one sample in the container, found {count}")
    if codec != CODEC_VORBIS:
        raise FsbError(f"the sample is not Vorbis (FMOD codec {codec})")
    at = header
    raw, = struct.unpack_from("<Q", container, at)
    at += 8
    more = raw & 1
    frequency = FREQUENCIES.get(raw >> 1 & 15)
    channels = (raw >> 5 & 1) + 1
    offset = (raw >> 6 & 0xFFFFFFF) * 16
    samples = raw >> 34 & 0x3FFFFFFF
    setup_crc = loop = None
    while more:
        if at + 4 > header + sample_headers:
            raise FsbError("the sample header's chunk list runs past its end")
        raw, = struct.unpack_from("<I", container, at)
        at += 4
        more, size, kind = raw & 1, raw >> 1 & 0xFFFFFF, raw >> 25
        chunk = container[at:at + size]
        at += size
        if kind == CHUNK_CHANNELS and size >= 1:
            channels = chunk[0]
        elif kind == CHUNK_FREQUENCY and size >= 4:
            frequency, = struct.unpack_from("<I", chunk)
        elif kind == CHUNK_LOOP and size >= 8:
            loop = struct.unpack_from("<2I", chunk)
        elif kind == CHUNK_VORBIS and size >= 4:
            setup_crc, = struct.unpack_from("<I", chunk)
    if setup_crc is None:
        raise FsbError("the sample header names no Vorbis setup header")
    if not frequency:
        raise FsbError("the sample header names no sample rate")
    start = header + sample_headers + names + offset
    data = container[start:header + sample_headers + names + data_size]
    return Sample(channels, frequency, samples, setup_crc, data, loop)


# -- Ogg ---------------------------------------------------------------------------------

_REVERSED = bytes(int(f"{value:08b}"[::-1], 2) for value in range(256))


def ogg_crc(data: bytes) -> int:
    """Ogg's page checksum: CRC-32 with the polynomial 0x04C11DB7, not reflected, start and end 0.

    zlib has the reflected form of the same polynomial, so the bits of every byte are reversed
    going in and the bits of the result coming out.
    """
    reflected = zlib.crc32(data.translate(_REVERSED), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return int(f"{reflected:032b}"[::-1], 2)


def ogg_pages(blob: bytes):
    """Yield (header type, granule position, [lacing values], body) for each page of an Ogg file."""
    at = 0
    while at < len(blob):
        if blob[at:at + 4] != b"OggS" or at + 27 > len(blob):
            raise FsbError(f"no Ogg page at offset {at}")
        kind = blob[at + 5]
        granule, = struct.unpack_from("<q", blob, at + 6)
        count = blob[at + 26]
        lacing = list(blob[at + 27:at + 27 + count])
        body = at + 27 + count
        yield kind, granule, lacing, blob[body:body + sum(lacing)]
        at = body + sum(lacing)


def ogg_packets(blob: bytes) -> list[bytes]:
    """The packets of an Ogg file that holds one logical stream."""
    packets, current = [], bytearray()
    for _, _, lacing, body in ogg_pages(blob):
        at = 0
        for lace in lacing:
            current += body[at:at + lace]
            at += lace
            if lace < 255:
                packets.append(bytes(current))
                current = bytearray()
    return packets


class _Pager:
    """Writes packets into Ogg pages the way libogg lays them out (pages of about 4 KiB)."""

    def __init__(self, serial: int):
        self.out = bytearray()
        self.serial, self.sequence = serial, 0
        self.lacing: list[int] = []
        self.body = bytearray()
        self.granule = -1            # of the last packet that ends on the page being filled
        self.continued = False

    def _emit(self, last: bool = False) -> None:
        kind = (1 if self.continued else 0) | (2 if self.sequence == 0 else 0) | (4 if last else 0)
        header = bytearray(b"OggS" + bytes((0, kind))
                           + struct.pack("<qIII", self.granule, self.serial, self.sequence, 0)
                           + bytes((len(self.lacing),)) + bytes(self.lacing))
        struct.pack_into("<I", header, 22, ogg_crc(bytes(header) + bytes(self.body)))
        self.out += header
        self.out += self.body
        self.sequence += 1
        self.lacing, self.body, self.granule, self.continued = [], bytearray(), -1, False

    def packet(self, data: bytes, granule: int, flush: bool = False, last: bool = False) -> None:
        lacing = [255] * (len(data) // 255) + [len(data) % 255]
        at = 0
        for index, lace in enumerate(lacing):
            if len(self.lacing) == MAX_SEGMENTS:
                self._emit()
                self.continued = index > 0
            self.lacing.append(lace)
            self.body += data[at:at + lace]
            at += lace
        self.granule = granule
        if flush or last or len(self.body) >= PAGE_BODY_TARGET:
            self._emit(last)

    def finish(self) -> bytes:
        if self.lacing or self.sequence == 0:
            self._emit(True)
        return bytes(self.out)


# -- Vorbis ------------------------------------------------------------------------------

def identification_header(channels: int, frequency: int, blocksizes: int) -> bytes:
    """``blocksizes`` is the header's block size byte: log2 of the short size low, of the long size high."""
    return b"\x01vorbis" + struct.pack("<IBIiiiBB", 0, channels, frequency, 0, 0, 0, blocksizes, 1)


def comment_header(vendor: bytes = b"k2c") -> bytes:
    return b"\x03vorbis" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<IB", 0, 1)


def mode_blockflags(setup: bytes) -> list[int]:
    """The block flag (0 short, 1 long) of each mode, read from the end of a setup header.

    The modes are the last thing in the header, before one framing bit: a 6-bit count, then per
    mode a block flag, two 16-bit fields that are always zero and an 8-bit mapping number.
    Reading them from the end avoids decoding the codebooks before them. Several counts can
    look valid; as in other parsers of this kind the longest consistent run is taken.
    """
    bits = int.from_bytes(setup, "little")
    at = bits.bit_length() - 1                      # the framing bit, the last one written
    found, flags = None, []
    for count in range(1, 65):
        at -= MODE_BITS
        if at < 6 or bits >> at + 1 & 0xFFFFFFFF:
            break
        flags.append(bits >> at & 1)
        if bits >> at - 6 & 63 == count - 1:
            found = flags[::-1]
    if not found:
        raise FsbError("could not read the modes from the Vorbis setup header")
    return found


class _Bits:
    """Vorbis's bit order: the low bit of each byte first."""

    def __init__(self, data: bytes):
        self.value, self.length, self.at = int.from_bytes(data, "little"), len(data) * 8, 0

    def read(self, count: int) -> int:
        if self.at + count > self.length:
            raise FsbError("the setup header ends early")
        out = self.value >> self.at & ((1 << count) - 1)
        self.at += count
        return out


def _ilog(value: int) -> int:
    return value.bit_length() if value > 0 else 0


def _lookup1_values(entries: int, dimensions: int) -> int:
    root = int(round(entries ** (1.0 / dimensions)))
    while root ** dimensions > entries:
        root -= 1
    while (root + 1) ** dimensions <= entries:
        root += 1
    return root


@dataclass
class SetupLayout:
    """What a decoder needs of a setup header besides its codebooks (Vorbis I, section 4.2.4)."""
    bits: int                                   # length up to and with the framing bit
    floor_rangebits: list                       # per floor: floor 1's range bits, None for floor 0
    residue_ends: list                          # per residue: (bit position of its 24-bit end field, value)
    mapping_floors: list                        # per mapping: the floor of every submap
    mapping_mux: list                           # per mapping: the submap of every channel
    modes: list                                 # (block flag, mapping)

    @property
    def size(self) -> int:
        return (self.bits + 7) // 8


def setup_layout(setup: bytes, channels: int) -> SetupLayout:
    """Read a setup header packet as the Vorbis I specification lays it out. Raises FsbError
    when it is not one (or not for ``channels``)."""
    if setup[:7] != b"\x05vorbis":
        raise FsbError("not a Vorbis setup header")
    bits = _Bits(setup[7:])
    for _ in range(bits.read(8) + 1):                                   # codebooks
        if bits.read(24) != 0x564342:
            raise FsbError("a codebook without its sync pattern")
        dimensions, entries = bits.read(16), bits.read(24)
        if bits.read(1):                                                # ordered lengths
            bits.read(5)
            done = 0
            while done < entries:
                done += bits.read(_ilog(entries - done))
            if done > entries:
                raise FsbError("a codebook's ordered lengths run past its entries")
        else:
            sparse = bits.read(1)
            for _ in range(entries):
                if not sparse or bits.read(1):
                    bits.read(5)
        lookup = bits.read(4)
        if lookup in (1, 2):
            bits.read(32)
            bits.read(32)
            value_bits = bits.read(4) + 1
            bits.read(1)
            values = _lookup1_values(entries, dimensions) if lookup == 1 else entries * dimensions
            bits.read(value_bits * values)
        elif lookup:
            raise FsbError(f"a codebook with lookup type {lookup}")
    for _ in range(bits.read(6) + 1):                                   # time domain transforms
        if bits.read(16):
            raise FsbError("a time domain transform that is not zero")
    floors = []
    for _ in range(bits.read(6) + 1):
        kind = bits.read(16)
        if kind == 0:
            bits.read(8 + 16 + 16 + 6 + 8)
            bits.read(8 * (bits.read(4) + 1))
            floors.append(None)
        elif kind == 1:
            classes = [bits.read(4) for _ in range(bits.read(5))]
            dims = {}
            for number in range(max(classes) + 1 if classes else 0):
                dims[number] = bits.read(3) + 1
                subclasses = bits.read(2)
                if subclasses:
                    bits.read(8)
                bits.read(8 * (1 << subclasses))
            bits.read(2)
            rangebits = bits.read(4)
            for number in classes:
                bits.read(rangebits * dims[number])
            floors.append(rangebits)
        else:
            raise FsbError(f"a floor of type {kind}")
    residues = []
    for _ in range(bits.read(6) + 1):
        kind = bits.read(16)
        if kind > 2:
            raise FsbError(f"a residue of type {kind}")
        bits.read(24)
        end_at = bits.at + 56                    # where the end field is in the packet, counted from its start
        end = bits.read(24)
        bits.read(24)
        classifications = bits.read(6) + 1
        bits.read(8)
        cascades = []
        for _ in range(classifications):
            low = bits.read(3)
            cascades.append(low | (bits.read(5) << 3 if bits.read(1) else 0))
        bits.read(8 * sum(bin(cascade).count("1") for cascade in cascades))
        residues.append((end_at, end))
    mapping_floors, mapping_mux = [], []
    for _ in range(bits.read(6) + 1):
        if bits.read(16):
            raise FsbError("a mapping that is not of type 0")
        submaps = bits.read(4) + 1 if bits.read(1) else 1
        if bits.read(1):
            width = _ilog(channels - 1)
            for _ in range(bits.read(8) + 1):
                magnitude, angle = bits.read(width), bits.read(width)
                if magnitude == angle or magnitude >= channels or angle >= channels:
                    raise FsbError("a coupling step that does not fit the channels")
        if bits.read(2):
            raise FsbError("a mapping's reserved field is not zero")
        mux = [bits.read(4) for _ in range(channels)] if submaps > 1 else [0] * channels
        if any(value >= submaps for value in mux):
            raise FsbError("a channel names a submap that is not there")
        chosen = []
        for _ in range(submaps):
            bits.read(8)
            chosen.append(bits.read(8))
            bits.read(8)
        if any(floor >= len(floors) for floor in chosen):
            raise FsbError("a mapping names a floor that is not there")
        mapping_floors.append(chosen)
        mapping_mux.append(mux)
    modes = []
    for _ in range(bits.read(6) + 1):
        flag = bits.read(1)
        if bits.read(16) or bits.read(16):
            raise FsbError("a mode with a window or transform type that is not zero")
        mapping = bits.read(8)
        if mapping >= len(mapping_floors):
            raise FsbError("a mode names a mapping that is not there")
        modes.append((flag, mapping))
    if not bits.read(1):
        raise FsbError("the setup header's framing bit is not set")
    return SetupLayout(bits.at + 56, floors, residues, mapping_floors, mapping_mux, modes)


def blocksizes_from_setup(setup: bytes, channels: int) -> int:
    """The identification header's block size byte for a setup header that came without one.

    The header does not name the block sizes, but floor 1 spans the half block it is used on: an
    encoder sets its range to 2 ** rangebits = blocksize / 2 (libvorbis always does, and FMOD's
    encoder is libvorbis). So every mode gives the size of its kind of block through its mapping's
    floors; the two kinds must agree."""
    layout = setup_layout(setup, channels)
    sizes: dict[int, int] = {}
    for flag, mapping in layout.modes:
        for floor in layout.mapping_floors[mapping]:
            rangebits = layout.floor_rangebits[floor]
            if rangebits is None:
                raise FsbError("block sizes cannot be read from a header with floor 0")
            if sizes.setdefault(flag, rangebits + 1) != rangebits + 1:
                raise FsbError("the floors of one kind of block span different sizes")
    if 0 not in sizes:
        raise FsbError("the setup header has no mode for short blocks")
    short, long = sizes[0], sizes.get(1, sizes[0])
    if not 6 <= short <= long <= 13:
        raise FsbError(f"block sizes 2**{short} and 2**{long} are not allowed")
    return short | long << 4


def library_headers(blob: bytes, channel_counts=(1, 2)) -> dict[int, bytes]:
    """Setup header packets that a program keeps in its data, by CRC-32.

    FMOD, which wrote the game's audio, decodes it with a table of the setup headers its encoder
    makes, and Unity's players carry FMOD (``libunity.so`` of the Android player has them). Every
    packet that starts with the setup header's signature and reads as one is taken."""
    found: dict[int, bytes] = {}
    at = blob.find(b"\x05vorbis")
    while at >= 0:
        for channels in channel_counts:
            try:
                layout = setup_layout(blob[at:at + 65536], channels)
            except FsbError:
                continue
            packet = bytes(blob[at:at + layout.size])
            found.setdefault(zlib.crc32(packet) & 0xFFFFFFFF, packet)
        at = blob.find(b"\x05vorbis", at + 1)
    return found


def residue_end_variants(packet: bytes, channels: int, wanted: set[int], largest: int = 4096) -> dict[int, bytes]:
    """Packets made from ``packet`` with one residue's end set to another value, kept when their
    CRC-32 is in ``wanted``. FMOD stores some of its headers as another one with a residue that
    ends elsewhere; this finds them without a table of their own."""
    layout = setup_layout(packet, channels)
    value = int.from_bytes(packet, "little")
    out: dict[int, bytes] = {}
    for at, end in layout.residue_ends:
        cleared = value & ~(((1 << 24) - 1) << at)
        for candidate in range(largest + 1):
            if candidate == end:
                continue
            changed = (cleared | candidate << at).to_bytes(len(packet), "little")
            crc = zlib.crc32(changed) & 0xFFFFFFFF
            if crc in wanted:
                out[crc] = changed
    return out


def rebuild(sample: Sample, identification: bytes, setup: bytes, serial: int = 0x6B3263) -> bytes:
    """An Ogg Vorbis file with the sample's packets, unchanged, behind the given header packets."""
    blocksizes = identification[28]
    sizes = (1 << (blocksizes & 15), 1 << (blocksizes >> 4))
    flags = mode_blockflags(setup)
    mode_bits = (len(flags) - 1).bit_length()
    pager = _Pager(serial)
    pager.packet(identification_header(sample.channels, sample.frequency, blocksizes), 0, flush=True)
    pager.packet(comment_header(), 0)
    pager.packet(setup, 0, flush=True)
    packets = sample.packets()
    granule = previous = 0
    for index, packet in enumerate(packets):
        if packet[0] & 1:
            raise FsbError("a header packet where an audio packet was expected")
        mode = (packet[0] | (packet[1] << 8 if len(packet) > 1 else 0)) >> 1 & (1 << mode_bits) - 1
        if mode >= len(flags):
            raise FsbError(f"an audio packet names mode {mode}, the setup header has {len(flags)}")
        size = sizes[flags[mode]]
        if previous:
            granule += (previous + size) // 4
        previous = size
        last = index == len(packets) - 1
        if last and 0 < sample.samples < granule:
            granule = sample.samples              # the encoder's padding after the last frame is cut here
        pager.packet(packet, granule, last=last)
    return pager.finish()


# -- the setup header, asked from an encoder -----------------------------------------------

class SetupHeaders:
    """Finds the setup header a sample names by checksum among those the encoder writes.

    For each pair of channel count and rate the encoder is run once per quality of
    :data:`QUALITY_GRID` on a moment of silence; the distinct headers are kept, in memory and
    in ``cache`` when one is given.
    """

    def __init__(self, cache: Path | None = None, ffmpeg: str | None = None, library: Path | None = None):
        self.cache = Path(cache) if cache else None
        self.library = Path(library) if library else None
        # With a library (see library_headers) an encoder is asked only when given: the headers are FMOD's own.
        self.ffmpeg = ffmpeg or (None if self.library else shutil.which("ffmpeg"))
        self._known: dict[tuple[int, int], dict[int, tuple[bytes, bytes]]] = {}
        self._fmod: dict[int, bytes] | None = None
        self._sizes: dict[tuple[int, int], int] = {}

    # -- FMOD's headers, read from a library that carries FMOD -----------------------------

    def _library_file(self) -> Path | None:
        if not (self.cache and self.library):
            return None
        stat = self.library.stat()
        return self.cache / f"vorbis-setup-library-{stat.st_size}-{stat.st_mtime_ns}.bin"

    def from_library(self, wanted: dict[int, int], say=print) -> set[int]:
        """Find the setup headers ``wanted`` (CRC-32 -> channel count) in :attr:`library` and keep
        them in the cache, where workers made with the same cache and library read them. Returns
        the CRCs that were not found."""
        stored = self._library_file()
        known: dict[int, bytes] = self._load_library(stored) if stored and stored.is_file() else {}
        missing = set(wanted) - set(known)
        if missing:
            table = library_headers(self.library.read_bytes())
            for crc in list(missing):
                if crc in table:
                    known[crc] = table[crc]
            missing -= set(known)
            for packet in list(table.values()):
                if not missing:
                    break
                for channels in sorted({wanted[crc] for crc in missing}):
                    try:
                        variants = residue_end_variants(packet, channels, missing)
                    except FsbError:
                        continue
                    known.update(variants)
                    missing -= set(variants)
            say(f"k2c: audio: {len(set(wanted) - missing)} of {len(wanted)} setup headers read from "
                f"{self.library.name}")
            if stored:
                stored.parent.mkdir(parents=True, exist_ok=True)
                stored.write_bytes(b"".join(struct.pack("<3I", crc, 0, len(packet)) + packet
                                            for crc, packet in sorted(known.items())))
        self._fmod = known
        return missing

    def _load_library(self, path: Path) -> dict[int, bytes]:
        return {crc: setup for crc, (_, setup) in self._load(path).items()}

    def _from_fmod(self, sample: Sample) -> tuple[bytes, bytes] | None:
        if self._fmod is None:
            stored = self._library_file()
            self._fmod = self._load_library(stored) if stored and stored.is_file() else {}
        setup = self._fmod.get(sample.setup_crc)
        if setup is None:
            return None
        key = (sample.setup_crc, sample.channels)
        if key not in self._sizes:
            self._sizes[key] = blocksizes_from_setup(setup, sample.channels)
        return identification_header(sample.channels, sample.frequency, self._sizes[key]), setup

    def available(self) -> bool:
        """Whether an ffmpeg with the libvorbis encoder is there (or the headers come from a library)."""
        if self.library:
            return self.library.is_file()
        if not self.ffmpeg:
            return False
        done = subprocess.run([self.ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True)
        return done.returncode == 0 and " libvorbis " in done.stdout

    def _encode(self, channels: int, frequency: int, quality: float, out: Path) -> list[bytes] | None:
        layout = {1: "mono", 2: "stereo"}.get(channels)
        if layout is None:
            return None
        done = subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                               f"anullsrc=r={frequency}:cl={layout}", "-t", "0.05", "-c:a", "libvorbis",
                               "-q:a", f"{quality * 10:.2f}", "-bitexact", str(out)], capture_output=True)
        if done.returncode != 0:
            return None                      # the encoder has no setup for this rate at this quality
        return ogg_packets(out.read_bytes())

    def _cache_file(self, channels: int, frequency: int) -> Path | None:
        return self.cache / f"vorbis-setup-{channels}ch-{frequency}.bin" if self.cache else None

    def _load(self, path: Path) -> dict[int, tuple[bytes, bytes]]:
        blob, at, out = path.read_bytes(), 0, {}
        while at < len(blob):
            crc, first, second = struct.unpack_from("<3I", blob, at)
            at += 12
            out[crc] = (blob[at:at + first], blob[at + first:at + first + second])
            at += first + second
        return out

    def candidates(self, channels: int, frequency: int) -> dict[int, tuple[bytes, bytes]]:
        """CRC-32 of each setup header the encoder writes for this format -> (identification, setup)."""
        key = (channels, frequency)
        if key in self._known:
            return self._known[key]
        stored = self._cache_file(channels, frequency)
        if stored and stored.is_file():
            self._known[key] = self._load(stored)
            return self._known[key]
        if not self.ffmpeg:
            raise FsbError("ffmpeg (with the libvorbis encoder) is needed to rebuild the game's audio")
        found: dict[int, tuple[bytes, bytes]] = {}
        with tempfile.TemporaryDirectory() as tmp:
            for quality in QUALITY_GRID:
                packets = self._encode(channels, frequency, quality, Path(tmp) / "probe.ogg")
                if packets and len(packets) >= 3:
                    found.setdefault(zlib.crc32(packets[2]) & 0xFFFFFFFF, (packets[0], packets[2]))
        if stored:
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(b"".join(struct.pack("<3I", crc, len(first), len(second)) + first + second
                                        for crc, (first, second) in sorted(found.items())))
        self._known[key] = found
        return found

    def find(self, sample: Sample) -> tuple[bytes, bytes] | None:
        """(identification packet, setup packet) for the sample, or None when no setting reproduces it."""
        if self.library:
            found = self._from_fmod(sample)
            if found is not None or not self.ffmpeg:
                return found
        return self.candidates(sample.channels, sample.frequency).get(sample.setup_crc)


def to_ogg(container: bytes, headers: SetupHeaders) -> bytes | None:
    """The clip as an Ogg Vorbis file, or None when its setup header cannot be reproduced."""
    sample = parse(container)
    found = headers.find(sample)
    if found is None:
        return None
    return rebuild(sample, *found)
