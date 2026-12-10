# SPDX-License-Identifier: AGPL-3.0-or-later
"""ASTC 4x4 textures for browsers whose WebGL can sample them (``WEBGL_compressed_texture_astc``).

The game's textures are nearly all uncompressed RGBA32 sprite atlases: about 1 GiB of pixels that
a phone's graphics driver has to hold. ASTC 4x4 stores the same texels in a quarter of that. It is
lossy, so every texture is encoded, decoded back and compared with the original, and it is
stored as ASTC only when the difference is one a player would not notice (:class:`Rule`);
otherwise it stays as it is. Desktop GPUs have no ASTC, so this is a second data pack beside the
plain one, chosen by the page (``port/web-shell/page/k2c-loader.js``).

What is compared is what the screen shows, not the stored numbers:

* ``seen``: colour times alpha per texel, plus alpha, over the texels drawn in either image (a
  clear texel shows nothing whatever its colour). This is what a point-filtered sprite shows.
* ``filtered``: for textures sampled with bilinear filtering, the same after a 2x2 box filter, the
  value a sample between four texels gets (colour and alpha are interpolated separately, so the
  colour of clear texels next to drawn ones bleeds in).
* ``straight``: the stored channels themselves over every texel, for textures that draw nothing
  (alpha 0 everywhere) yet hold colour: data a shader reads without alpha (:func:`colour_only`).

Per measure, the share of texels off by more than :attr:`Rule.limit` levels (of 255) must stay
under :attr:`Rule.max_share` and the root mean square error under :attr:`Rule.max_rms`; and no
32x32 tile with enough drawn texels may have more than :attr:`Rule.max_tile_share` of them off,
so a small sprite on a big atlas cannot hide heavy damage in the average.

Where the defaults come from (the game's 386 textures that are tried, astcenc quality 100, the
``seen`` measure): the environment, building, interface, effects and cave atlases have 0.01 to
0.60% of their drawn texels off by more than 16 levels, rms 0.5 to 3.0, and their worst tiles,
looked at enlarged beside the original, differ in a few single texels; the ruler and character
atlases have 2.0 to 7.0%, rms 5.0 to 9.2, with highlights and outlines of the monarchs visibly
changed; mounts, wildlife and loose character sprites lie between, 0.9 to 31%. The limits (0.75%,
rms 3.4) sit just above the worst atlas of the first group, so the second group fails with three
times the margin. ASTC 4x4 alters single texels of fine pixel art everywhere: worst tiles of 10 to
30% are normal in atlases that look the same; the tile limit (50%) is only a net for a damaged
sprite on an otherwise clean atlas.

Never converted: readable textures (scripts read their pixels), anything but a plain 2D texture,
formats whose texels are not stored exactly as bytes this module reads (block formats are decoded
to RGBA32 before this step by :mod:`k2c.textures`), Alpha8 (one byte a texel, as much as ASTC
4x4), and textures under :attr:`Rule.min_bytes`.

Colour space: Unity has one ASTC 4x4 format number (48) for sRGB and linear textures; the player
takes the texture's ``m_ColorSpace`` (1: sRGB) and the project's colour space to pick the GPU
format, so those fields stay as they are. They decide only the encoder's profile: ``LDR_SRGB``
when the GPU will decode the texture as sRGB (linear rendering and an sRGB texture), ``LDR``
otherwise; this game renders in gamma space, so every texture is decoded as LDR.

The encoder is ARM's astc-encoder through ``astc-encoder-py``; its output does not depend on the
number of threads, and each texture is encoded on one thread, several textures at once.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import unitytypes
from .androidsdk import ToolError
from .sfile import SerializedFile, is_serialized_file
from .textures import mip_sizes

FORMAT_ASTC_4X4 = 48
BLOCK = 4
BLOCK_BYTES = 16
#: Unity TextureFormat -> (name, bytes per texel, positions of R, G, B, A in a texel; None: opaque)
RAW_FORMATS = {
    4: ("RGBA32", 4, (0, 1, 2, 3)),
    3: ("RGB24", 3, (0, 1, 2, None)),
    5: ("ARGB32", 4, (1, 2, 3, 0)),
    14: ("BGRA32", 4, (2, 1, 0, 3)),
}
FORMAT_NAMES = {1: "Alpha8", 10: "DXT1", 12: "DXT5", 25: "BC7", FORMAT_ASTC_4X4: "ASTC_4x4",
                **{number: spec[0] for number, spec in RAW_FORMATS.items()}}
FILTER_POINT = 0
TILE = 32
#: Bytes of decoded texture data in flight at once, roughly (each texture holds about ten copies).
MEMORY_BUDGET = 3 * 2**30
WORKING_COPIES = 10
SKIPPED_FILES = ("Resources/unity default resources",)     # Unity's built-in resources, not the game's


@dataclass(frozen=True)
class Rule:
    """When an ASTC texture counts as the same picture (see the module's description)."""
    limit: int = 16                  # levels of 255 an error may reach unseen on pixel art
    max_share: float = 0.0075        # of the texels a measure counts, beyond ``limit``
    max_tile_share: float = 0.5      # the same within any 32x32 tile with enough drawn texels
    tile_min_texels: int = 128       # what "enough" is (an eighth of the tile)
    max_rms: float = 3.4
    min_bytes: int = 32 * 1024       # smaller textures are left alone (nothing worth gaining)
    quality: float = 100.0           # astcenc's quality (100: its "exhaustive" preset)

    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


RULE = Rule()


@dataclass
class Measure:
    """Errors of one measure over the texels it counts."""
    counted: int = 0
    over: int = 0                    # texels off by more than the rule's limit
    squares: int = 0                 # sum of squared errors (levels)
    worst: int = 0
    worst_tile: float = 0.0          # largest share ``over`` in one tile with enough texels

    @property
    def share(self) -> float:
        return self.over / self.counted if self.counted else 0.0

    @property
    def rms(self) -> float:
        return (self.squares / self.counted) ** 0.5 if self.counted else 0.0

    def add(self, other: "Measure") -> None:
        self.counted += other.counted
        self.over += other.over
        self.squares += other.squares
        self.worst = max(self.worst, other.worst)
        self.worst_tile = max(self.worst_tile, other.worst_tile)

    def summary(self) -> dict:
        return {"share": round(self.share, 6), "rms": round(self.rms, 3), "worst": self.worst,
                "worst_tile": round(self.worst_tile, 4), "counted": self.counted}


@dataclass
class Verdict:
    name: str
    file: str
    path_id: int
    width: int
    height: int
    mips: int
    source_format: str
    filtered: bool
    bytes_before: int
    bytes_after: int = 0             # equal to before unless converted
    converted: bool = False
    reason: str = ""                 # why not converted (empty when converted)
    measures: dict[str, Measure] = field(default_factory=dict)
    seconds: float = 0.0

    def failing(self, rule: Rule) -> list[str]:
        """The parts of ``rule`` this texture's measures break (empty: it passes)."""
        broken = []
        for label, measure in self.measures.items():
            if measure.share > rule.max_share:
                broken.append(f"{label}: {measure.share:.2%} of texels off by more than {rule.limit}")
            if measure.worst_tile > rule.max_tile_share:
                broken.append(f"{label}: {measure.worst_tile:.1%} in one {TILE}x{TILE} tile")
            if measure.rms > rule.max_rms:
                broken.append(f"{label}: rms {measure.rms:.2f}")
        return broken

    def summary(self) -> dict:
        return {"name": self.name, "file": self.file, "size": f"{self.width}x{self.height}", "mips": self.mips,
                "format": self.source_format, "bilinear": self.filtered, "bytes_before": self.bytes_before,
                "bytes_after": self.bytes_after, "converted": self.converted, "reason": self.reason,
                "seconds": round(self.seconds, 2), **{label: m.summary() for label, m in self.measures.items()}}


# -- encoder and images ------------------------------------------------------------------------
def _astc():
    try:
        import astc_encoder
    except ImportError as error:  # pragma: no cover - environment problem
        raise ToolError("the astc-encoder-py package is required (pip install -r requirements.txt)") from error
    return astc_encoder


def _pil():
    try:
        from PIL import Image, ImageChops, ImageFilter
    except ImportError as error:  # pragma: no cover - environment problem
        raise ToolError("the pillow package is required (pip install -r requirements.txt)") from error
    return Image, ImageChops, ImageFilter


def encoder_id() -> str:
    return "astc-encoder-py " + getattr(_astc(), "__version__", "?")


def astc_bytes(width: int, height: int, mips: int = 1) -> int:
    return sum(-(-w // BLOCK) * -(-h // BLOCK) * BLOCK_BYTES for w, h in mip_sizes(width, height, mips))


def raw_levels(texture_format: int, data: bytes, width: int, height: int, mips: int) -> list[bytes]:
    """The mip levels of an uncompressed texture as RGBA32 (same row order); ToolError when the
    format is not one of :data:`RAW_FORMATS` or the data does not have the chain's length."""
    if texture_format not in RAW_FORMATS:
        raise ToolError(f"format {FORMAT_NAMES.get(texture_format, texture_format)} is not read here")
    _, size, (r, g, b, a) = RAW_FORMATS[texture_format]
    levels, at = [], 0
    for w, h in mip_sizes(width, height, mips):
        length = w * h * size
        if at + length > len(data):
            raise ToolError(f"texture data too short for {width}x{height} with {mips} mip levels")
        level = data[at:at + length]
        at += length
        if texture_format == 4:
            levels.append(bytes(level))
            continue
        out = bytearray(w * h * 4)
        out[0::4], out[1::4], out[2::4] = level[r::size], level[g::size], level[b::size]
        out[3::4] = level[a::size] if a is not None else b"\xff" * (w * h)
        levels.append(bytes(out))
    if at != len(data):
        raise ToolError(f"texture has {len(data) - at} bytes after its last mip level")
    return levels


def colour_only(rgba: bytes, width: int, height: int) -> bool:
    """Whether the texture draws nothing (alpha 0 everywhere) yet holds colour: then its colour
    can only be data a shader reads without alpha, and it is measured ``straight``.

    The clear texels of the game's sprite atlases do carry colour, often in large areas (whatever
    the artwork had under its transparency). It never shows: the game blends sprites with straight
    alpha (premultiplied blending would show those areas as solid shapes), point filtering never
    mixes it in, and bilinear textures are measured ``filtered`` as well."""
    Image, ImageChops, _ = _pil()
    image = Image.frombytes("RGBA", (width, height), rgba)
    r, g, b, a = image.split()
    if a.getextrema()[1] > 0:
        return False
    return ImageChops.lighter(ImageChops.lighter(r, g), b).getextrema()[1] > 0


_contexts = threading.local()


def _context(profile_name: str, quality: float, flags: int, radius: int):
    """One encoder context per thread and configuration (a context is not shared between threads)."""
    astc = _astc()
    cache = getattr(_contexts, "cache", None)
    if cache is None:
        cache = _contexts.cache = {}
    key = (profile_name, quality, flags, radius)
    if key not in cache:
        config = astc.ASTCConfig(getattr(astc.ASTCProfile, profile_name), BLOCK, BLOCK, 1, quality, flags)
        if radius:
            config.a_scale_radius = radius
        cache[key] = astc.ASTCContext(config, threads=1)
    return cache[key]


def encode(levels: list[bytes], width: int, height: int, *, srgb: bool = False, quality: float = RULE.quality,
           alpha_weight: bool = True, filtered: bool = False) -> tuple[bytes, list[bytes]]:
    """ASTC 4x4 of a mip chain of RGBA32 levels, and the chain decoded back (RGBA32).

    ``alpha_weight``: errors in clear texels count less (their colour is not seen); with
    ``filtered`` the weight looks one texel around, as bilinear sampling does."""
    astc = _astc()
    flags = int(astc.ASTCConfigFlags.USE_APLHA_WEIGHT) if alpha_weight else 0
    context = _context("LDR_SRGB" if srgb else "LDR", float(quality), flags, 1 if alpha_weight and filtered else 0)
    swizzle = astc.ASTCSwizzle.from_str("RGBA")
    packed, decoded = bytearray(), []
    for (w, h), level in zip(mip_sizes(width, height, len(levels)), levels):
        if len(level) != w * h * 4:
            raise ToolError(f"a {w}x{h} level has {len(level)} bytes")
        blocks = context.compress(astc.ASTCImage(astc.ASTCType.U8, w, h, 1, level), swizzle)
        if len(blocks) != astc_bytes(w, h):
            raise ToolError(f"the encoder wrote {len(blocks)} bytes for a {w}x{h} level")
        back = astc.ASTCImage(astc.ASTCType.U8, w, h, 1)
        context.decompress(blocks, back, swizzle)
        packed += blocks
        decoded.append(bytes(back.data))
    return bytes(packed), decoded


def decode(blocks: bytes, width: int, height: int, mips: int = 1, *, srgb: bool = False) -> list[bytes]:
    """RGBA32 levels of an ASTC 4x4 mip chain (the reference decoder, as a GPU decodes LDR)."""
    astc = _astc()
    context = _context("LDR_SRGB" if srgb else "LDR", RULE.quality, 0, 0)
    swizzle = astc.ASTCSwizzle.from_str("RGBA")
    out, at = [], 0
    for w, h in mip_sizes(width, height, mips):
        size = astc_bytes(w, h)
        back = astc.ASTCImage(astc.ASTCType.U8, w, h, 1)
        context.decompress(blocks[at:at + size], back, swizzle)
        at += size
        out.append(bytes(back.data))
    if at != len(blocks):
        raise ToolError(f"{len(blocks) - at} bytes after the last ASTC level")
    return out


# -- measures ----------------------------------------------------------------------------------
def _values(image):
    flat = getattr(image, "get_flattened_data", None)       # Pillow 13 deprecates getdata
    return flat() if flat is not None else image.getdata()


def _count(worst, mask, limit: int, tile_min: int) -> Measure:
    """``worst`` (L image of per-texel errors) over ``mask`` (L, nonzero where counted)."""
    Image, ImageChops, _ = _pil()
    histogram = worst.histogram(mask) if mask is not None else worst.histogram()
    measure = Measure(counted=sum(histogram), over=sum(histogram[limit + 1:]),
                      squares=sum(level * level * count for level, count in enumerate(histogram)),
                      worst=max((level for level, count in enumerate(histogram) if count), default=0))
    if not measure.over or min(worst.size) < TILE:
        return measure                       # a level narrower than a tile (a small mip level) has no tiles
    over = worst.point(lambda v: 255 if v > limit else 0)
    if mask is not None:
        over = ImageChops.multiply(over, mask.point(lambda v: 255 if v else 0))
        counted = mask.point(lambda v: 255 if v else 0)
    else:
        counted = Image.new("L", worst.size, 255)
    # Shares per tile: box averages of 0/1 images (as floats, so nothing is rounded away).
    threshold = 255.0 * tile_min / (TILE * TILE)
    for o, c in zip(_values(over.convert("F").reduce(TILE)), _values(counted.convert("F").reduce(TILE))):
        if c >= threshold and o:
            measure.worst_tile = max(measure.worst_tile, o / c)
    return measure


def _difference(bands_a, bands_b):
    _, ImageChops, _ = _pil()
    worst = None
    for x, y in zip(bands_a, bands_b):
        d = ImageChops.difference(x, y)
        worst = d if worst is None else ImageChops.lighter(worst, d)
    return worst


def _seen(bands):
    _, ImageChops, _ = _pil()
    r, g, b, a = bands
    return [ImageChops.multiply(r, a), ImageChops.multiply(g, a), ImageChops.multiply(b, a), a]


def _drawn(alpha_a, alpha_b):
    _, ImageChops, _ = _pil()
    return ImageChops.lighter(alpha_a.point(lambda v: 255 if v else 0), alpha_b.point(lambda v: 255 if v else 0))


def measure_level(original: bytes, decoded: bytes, width: int, height: int, *, filtered: bool, straight: bool,
                  rule: Rule = RULE) -> dict[str, Measure]:
    """The measures (module description) of one level: ``seen`` always, ``filtered`` for bilinear
    textures, ``straight`` for textures with colour under clear texels."""
    Image, _, ImageFilter = _pil()
    a = Image.frombytes("RGBA", (width, height), original).split()
    b = Image.frombytes("RGBA", (width, height), decoded).split()
    out = {"seen": _count(_difference(_seen(a), _seen(b)), _drawn(a[3], b[3]), rule.limit, rule.tile_min_texels)}
    if filtered and width > 1 and height > 1:
        box = ImageFilter.Kernel((3, 3), (0, 0, 0, 0, 1, 1, 0, 1, 1), scale=4)
        fa, fb = [band.filter(box) for band in a], [band.filter(box) for band in b]
        out["filtered"] = _count(_difference(_seen(fa), _seen(fb)), _drawn(fa[3], fb[3]), rule.limit,
                                 rule.tile_min_texels)
    if straight:
        out["straight"] = _count(_difference(a, b), None, rule.limit, rule.tile_min_texels)
    return out


# -- one texture -------------------------------------------------------------------------------
def _cache_key(levels: list[bytes], width: int, height: int, options: str) -> str:
    digest = hashlib.sha256(f"{encoder_id()}|{options}|{width}x{height}x{len(levels)}\n".encode())
    for level in levels:
        digest.update(level)
    return digest.hexdigest()[:32]


def judge(value: dict, file_name: str, path_id: int, rule: Rule = RULE, *, linear: bool = False,
          cache: Path | None = None, used: set[str] | None = None) -> tuple[Verdict, bytes | None]:
    """Whether one decoded Texture2D (``unitytypes.decode``) becomes ASTC: the verdict, and the
    ASTC mip chain when it does. ``linear``: the project renders in linear colour space.
    ``cache``: a folder for encoded textures, keyed by their pixels and the settings."""
    started = time.monotonic()
    texture_format, width, height = value["m_TextureFormat"], value["m_Width"], value["m_Height"]
    mips = max(1, value["m_MipCount"])
    data = bytes(value["image data"])
    filtered = value["m_TextureSettings"]["m_FilterMode"] != FILTER_POINT
    verdict = Verdict(value["m_Name"], file_name, path_id, width, height, mips,
                      FORMAT_NAMES.get(texture_format, str(texture_format)), filtered, len(data), len(data))

    def refuse(reason: str):
        verdict.reason = reason
        verdict.seconds = time.monotonic() - started
        return verdict, None

    if value["m_IsReadable"]:
        return refuse("readable from scripts")
    if value.get("m_TextureDimension", 2) != 2 or value.get("m_ImageCount", 1) != 1:
        return refuse("not a plain 2D texture")
    if value["m_StreamData"]["size"]:
        return refuse("pixels in a stream file")
    if texture_format == FORMAT_ASTC_4X4:
        return refuse("already ASTC")
    if texture_format not in RAW_FORMATS:
        return refuse(f"format {verdict.source_format} not read exactly here")
    if len(data) < rule.min_bytes:
        return refuse(f"under {rule.min_bytes // 1024} KiB")
    if astc_bytes(width, height, mips) >= len(data):
        return refuse("ASTC would not be smaller")
    try:
        levels = raw_levels(texture_format, data, width, height, mips)
    except ToolError as error:
        return refuse(str(error))
    hidden = colour_only(levels[0], width, height)
    srgb = linear and value.get("m_ColorSpace", 1) == 1
    options = f"q={rule.quality}|srgb={srgb}|alpha_weight={not hidden}|filtered={filtered}"
    key = _cache_key(levels, width, height, options) if cache is not None else None
    blocks = measures = None
    if key is not None:
        stored_blocks, stored_measures = Path(cache) / f"{key}.astc", Path(cache) / f"{key}.json"
        if stored_blocks.is_file() and stored_measures.is_file():
            try:
                saved = json.loads(stored_measures.read_text(encoding="utf-8"))
                measures = {label: Measure(**values) for label, values in saved["measures"].items()}
                blocks = stored_blocks.read_bytes()
                if len(blocks) != astc_bytes(width, height, mips):
                    blocks = measures = None
            except (ValueError, TypeError, KeyError, OSError):
                blocks = measures = None
    if blocks is None:
        blocks, decoded = encode(levels, width, height, srgb=srgb, quality=rule.quality, alpha_weight=not hidden,
                                 filtered=filtered)
        measures = {}
        for (w, h), original, back in zip(mip_sizes(width, height, mips), levels, decoded):
            for label, measure in measure_level(original, back, w, h, filtered=filtered, straight=hidden,
                                                rule=rule).items():
                measures.setdefault(label, Measure()).add(measure)
        if key is not None:
            Path(cache).mkdir(parents=True, exist_ok=True)
            for suffix, content in ((".astc", blocks), (".json", json.dumps(
                    {"measures": {label: asdict(m) for label, m in measures.items()}}).encode())):
                target = Path(cache) / f"{key}{suffix}"
                temporary = target.with_name(f"{target.name}.{threading.get_ident()}.writing")
                temporary.write_bytes(content)
                os.replace(temporary, target)
    if used is not None and key is not None:
        used.add(key)
    verdict.measures = measures
    verdict.seconds = time.monotonic() - started
    broken = verdict.failing(rule)
    if broken:
        verdict.reason = "; ".join(broken)
        return verdict, None
    verdict.converted = True
    verdict.bytes_after = len(blocks)
    return verdict, blocks


def as_astc(value: dict, blocks: bytes) -> None:
    """Make a decoded Texture2D value hold ``blocks`` as ASTC 4x4. Size, mip count, colour space,
    filtering, the platform blob and the stream info stay; the format and the image size change."""
    value["m_TextureFormat"] = FORMAT_ASTC_4X4
    value["m_CompleteImageSize"] = len(blocks)
    value["image data"] = blocks


# -- files and trees ---------------------------------------------------------------------------
class _Budget:
    """A counting gate on bytes in flight (a texture larger than the budget runs alone)."""

    def __init__(self, total: int):
        self.total, self.used = total, 0
        self.condition = threading.Condition()

    def take(self, amount: int) -> int:
        amount = min(amount, self.total)
        with self.condition:
            while self.used + amount > self.total:
                self.condition.wait()
            self.used += amount
        return amount

    def give(self, amount: int) -> None:
        with self.condition:
            self.used -= amount
            self.condition.notify_all()


@dataclass
class Converted:
    files: dict[str, Path] = field(default_factory=dict)      # data-relative path -> rewritten file
    verdicts: list[Verdict] = field(default_factory=list)
    used_cache: set[str] = field(default_factory=set)
    seconds: float = 0.0

    @property
    def bytes_before(self) -> int:
        return sum(v.bytes_before for v in self.verdicts)

    @property
    def bytes_after(self) -> int:
        return sum(v.bytes_after for v in self.verdicts)

    def report(self, rule: Rule = RULE, worst: int = 5) -> dict:
        """What the build records: counts, bytes, the rule, every rejected texture that was
        measured and the ``worst`` accepted ones (by share, then rms)."""
        converted = [v for v in self.verdicts if v.converted]
        measured = [v for v in self.verdicts if not v.converted and v.measures]
        skipped: dict[str, list[int]] = {}
        for v in self.verdicts:
            if not v.converted and not v.measures:
                reason = v.reason.split(" (")[0]
                entry = skipped.setdefault(reason, [0, 0])
                entry[0] += 1
                entry[1] += v.bytes_before

        def badness(v: Verdict):
            return max((m.share for m in v.measures.values()), default=0), max((m.rms for m in v.measures.values()), default=0)

        return {
            "rule": asdict(rule), "encoder": encoder_id(), "seconds": round(self.seconds, 1),
            "textures": len(self.verdicts), "converted": len(converted), "rejected": len(measured),
            "pixel_bytes_before": self.bytes_before, "pixel_bytes_after": self.bytes_after,
            "skipped": {reason: {"textures": n, "bytes": size} for reason, (n, size) in sorted(skipped.items())},
            "rejected_textures": [v.summary() for v in sorted(measured, key=badness, reverse=True)],
            "worst_accepted": [v.summary() for v in sorted(converted, key=badness, reverse=True)[:worst]],
        }


def convert_file(file: SerializedFile, rule: Rule = RULE, *, linear: bool = False, jobs: int | None = None,
                 cache: Path | None = None, result: Converted | None = None,
                 memory_budget: int = MEMORY_BUDGET) -> dict[int, bytes]:
    """New object bytes (by path id) for the textures of ``file`` that become ASTC; the verdicts
    of all its textures go to ``result``. Textures are judged on ``jobs`` threads at once, the
    largest first; the result does not depend on the order or the number of threads."""
    result = result if result is not None else Converted()
    entries = file.by_class(unitytypes.CLASS_TEXTURE2D)
    entries = sorted(entries, key=lambda entry: entry.size, reverse=True)
    budget = _Budget(memory_budget)
    lock = threading.Lock()

    def one(entry):
        taken = budget.take(entry.size * WORKING_COPIES)
        try:
            raw = file.object_bytes(entry)
            value = unitytypes.decode(unitytypes.CLASS_TEXTURE2D, file.unity_version, raw, file.little_endian)
            used: set[str] = set()
            verdict, blocks = judge(value, file.name, entry.path_id, rule, linear=linear, cache=cache, used=used)
            new = None
            if blocks is not None:
                if unitytypes.encode(unitytypes.CLASS_TEXTURE2D, file.unity_version, value, file.little_endian) != raw:
                    raise ToolError(f"{file.name}:{verdict.name}: the Texture2D layout does not reproduce the object")
                as_astc(value, blocks)
                new = unitytypes.encode(unitytypes.CLASS_TEXTURE2D, file.unity_version, value, file.little_endian)
            with lock:
                result.used_cache |= used
            return entry.path_id, verdict, new
        finally:
            budget.give(taken)

    workers = max(1, jobs or os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        done = list(pool.map(one, entries))
    replacements = {}
    for path_id, verdict, new in sorted(done, key=lambda item: item[0]):
        result.verdicts.append(verdict)
        if new is not None:
            replacements[path_id] = new
    return replacements


def convert_tree(tree: Path, out: Path, rule: Rule = RULE, *, linear: bool = False, jobs: int | None = None,
                 cache: Path | None = None, say=print) -> Converted:
    """Convert the textures of every serialized file of a WebGL data tree (:func:`k2c.webdata.convert`'s
    output); a file with converted textures is written under ``out`` at the same relative path
    (``Converted.files``), the others are not copied."""
    tree, out = Path(tree), Path(out)
    started = time.monotonic()
    result = Converted()
    shutil.rmtree(out, ignore_errors=True)
    for path in sorted(p for p in tree.rglob("*") if p.is_file()):
        relative = path.relative_to(tree).as_posix()
        if relative in SKIPPED_FILES or relative.split("/", 1)[0] == "Il2CppData" or not is_serialized_file(path):
            continue
        file = SerializedFile.load(path)
        if not file.by_class(unitytypes.CLASS_TEXTURE2D):
            continue
        before = len(result.verdicts)
        replacements = convert_file(file, rule, linear=linear, jobs=jobs, cache=cache, result=result)
        if replacements:
            target = out / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.rewrite(replacements))
            result.files[relative] = target
        verdicts = result.verdicts[before:]
        say(f"  {relative}: {sum(v.converted for v in verdicts)} of {len(verdicts)} textures to ASTC 4x4, "
            f"{sum(v.bytes_before for v in verdicts) / 2**20:.0f} -> {sum(v.bytes_after for v in verdicts) / 2**20:.0f} MiB")
        del file
    result.seconds = time.monotonic() - started
    return result


def prune_cache(cache: Path, keep: set[str]) -> int:
    """Remove cached textures not in ``keep``; returns how many were removed."""
    removed = 0
    if not Path(cache).is_dir():
        return 0
    for path in Path(cache).iterdir():
        if path.is_file() and path.name.split(".", 1)[0] not in keep:
            path.unlink()
            removed += 1
    return removed


def linear_rendering(globalgamemanagers: Path) -> bool:
    """Whether the game renders in linear colour space (``PlayerSettings.m_ActiveColorSpace`` 1).

    The PlayerSettings layout of UnityPy's database is four bytes short for this game's object at
    its end, so the object is read without the length check; the field sits early, among the
    screen settings, and its neighbours are checked for plausible values."""
    file = SerializedFile.load(Path(globalgamemanagers))
    _, helper, _, reader_type, _ = unitytypes._unitypy()
    for entry in file.by_class(unitytypes.CLASS_PLAYER_SETTINGS):
        raw = file.object_bytes(entry)
        value = helper.read_typetree(unitytypes._node(unitytypes.CLASS_PLAYER_SETTINGS, file.unity_version),
                                     reader_type(raw, endian="<" if file.little_endian else ">"), as_dict=True,
                                     byte_size=len(raw), check_read=False)
        space = value.get("m_ActiveColorSpace")
        if space not in (0, 1) or not 0 < value.get("defaultScreenWidthWeb", 0) < 100000:
            raise ToolError(f"PlayerSettings does not read plausibly (colour space {space!r})")
        return space == 1
    raise ToolError(f"{globalgamemanagers} has no PlayerSettings")
