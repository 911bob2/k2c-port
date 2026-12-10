# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ASTC data pack (k2c.webtextures) in a real browser with the real build.

* ``AstcInSoftwareGL``: Chrome on SwiftShader, whose WebGL 2 has ``WEBGL_compressed_texture_astc``
  (this PC's GPU through ANGLE on Direct3D 11 has not; phones have it). The game is booted once
  with each pack (``K2C_TEXTURES``, the plain pack twice) and seen at two moments:

  - the title screen once it has stopped moving (screenshots two seconds apart are the same),
    then frozen with the time scale at 0: the same picture in every run (two plain runs differ
    in a handful of pixels), so ASTC against plain must differ by very little. It is a dim
    picture (dark silhouettes, ground), so this is the exact check but not the telling one;
  - a campaign, a few seconds after it is continued, then frozen. A new campaign's land is
    random, so the campaign is made once beforehand (desktop Chrome, saved, exported as
    ``.k2csave``) and every run imports that archive and continues it. It cannot be frozen at a
    reproducible lit moment: it opens behind a curtain that fades by ``Time.deltaTime`` (time
    scale 0 freezes the fade too), and its clouds, grass, water and creatures move by how much
    game time passed, which depends on the frame rate. So two plain runs differ as well, and
    ASTC against plain may differ by little more than that.

  The automation command ``memory`` must show ASTC textures loaded and far fewer pixel bytes
  than with the plain pack.
* ``WithoutTheExtension``: desktop Chrome on the GPU (no ASTC): the page takes the plain pack by
  itself; with ``K2C_TEXTURES=astc`` forced, the engine decodes the ASTC textures in software
  ("format is not supported, decompressing texture"): the game runs and shows the lit campaign,
  but the graphics memory is not saved and loading takes longer.

Screenshots and numbers go to ``work/reports/web-textures/``. Runs through
``python -m k2c test web-textures`` (K2C_RUN_WEB=1); skips, saying why, without a build in
``dist/web`` (or ``K2C_WEB_ROOT``), without an ASTC pack in it, or without ASTC in SwiftShader.
"""
import io
import json
import time
import unittest

from tests.integration import web_support as web

REPORT = web.ROOT / "work" / "reports" / "web-textures"
STILL_TIMEOUT = 120.0               # how long the title may take to stop moving
CONTINUED = 5.0                     # seconds of play after a campaign is continued (its fade from black)
FROZEN = 2.0                        # seconds at time scale 0 before the screenshot
LIMIT = 24                          # levels: a screenshot pixel off by more counts as changed


def astc_pack_missing() -> str | None:
    missing = web.prerequisites()
    if missing:
        return missing
    build = json.loads((web.build_root() / "k2c-build.json").read_text(encoding="utf-8"))
    pack = (build.get("packs") or {}).get("astc")
    if not pack:
        return (f"the build in {web.build_root()} has no ASTC data pack (built with --no-astc, or before "
                "k2c.webtextures existed)")
    if not (web.build_root() / pack).is_file():
        return f"{web.build_root() / pack} is missing"
    return None


def software_gl_astc() -> str | None:
    """None when SwiftShader's WebGL 2 in this Chrome samples ASTC, else why not."""
    import secrets
    import shutil
    from k2c import cdp, webrun
    profile = webrun.PROFILES / f"astc-probe-{secrets.token_hex(4)}"
    browser = cdp.Browser.launch(profile_dir=profile, headless=True, software_gl=True)
    try:
        page = browser.page()
        page.navigate("data:text/html,<p>probe</p>", wait="load")
        found = page.evaluate("(() => { const gl = document.createElement('canvas').getContext('webgl2');"
                              " return !!gl && gl.getSupportedExtensions().includes('WEBGL_compressed_texture_astc'); })()")
    finally:
        browser.close()
        shutil.rmtree(profile, ignore_errors=True)
    return None if found else "SwiftShader's WebGL 2 in this Chrome has no WEBGL_compressed_texture_astc"


def difference(first: bytes, second: bytes) -> dict:
    """How two screenshots differ: share of pixels off by more than LIMIT in any channel, mean
    absolute difference (levels), the largest."""
    from PIL import Image, ImageChops
    a = Image.open(io.BytesIO(first)).convert("RGB")
    b = Image.open(io.BytesIO(second)).convert("RGB")
    if a.size != b.size:
        return {"size": [a.size, b.size], "share": 1.0, "mean": 255.0, "worst": 255}
    r, g, bl = ImageChops.difference(a, b).split()
    worst = ImageChops.lighter(ImageChops.lighter(r, g), bl)
    histogram = worst.histogram()
    total = sum(histogram)
    return {"share": round(sum(histogram[LIMIT + 1:]) / total, 5),
            "mean": round(sum(level * count for level, count in enumerate(histogram)) / total, 3),
            "worst": max((level for level, count in enumerate(histogram) if count), default=0),
            "brightness": [brightness(first), brightness(second)]}


def brightness(png: bytes) -> float:
    """Mean grey level of a screenshot (0 black, 255 white)."""
    from PIL import Image, ImageStat
    return round(ImageStat.Stat(Image.open(io.BytesIO(png)).convert("L")).mean[0], 2)


_ARCHIVE: list[bytes] = []


def campaign_archive() -> bytes:
    """A campaign saved once (desktop Chrome, plain pack) as a ``.k2csave`` archive, so that every
    run shows the same land."""
    if not _ARCHIVE:
        instance, game = web.start("textures-campaign")
        try:
            game.new_game(timeout=900)
            time.sleep(CONTINUED)
            archive, _ = instance.saves_export()          # the page has the game save first
            _ARCHIVE.append(archive)
        finally:
            instance.kill()
    return _ARCHIVE[0]


def wait_still(instance, timeout: float = STILL_TIMEOUT) -> float:
    """Waits until two screenshots two seconds apart are the same; returns the seconds it took."""
    started = time.monotonic()
    last = instance.page.screenshot()
    while time.monotonic() - started < timeout:
        time.sleep(2.0)
        shot = instance.page.screenshot()
        if shot == last or difference(shot, last)["worst"] == 0:
            return round(time.monotonic() - started, 1)
        last = shot
    raise AssertionError(f"the title screen was still moving after {timeout:.0f}s")


def freeze_and_record(instance, game, record: dict, name: str, moment: str) -> None:
    game.timescale(0)
    time.sleep(FROZEN)
    shot = instance.page.screenshot()
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / f"{name}-{moment}.png").write_bytes(shot)
    record[moment] = {"memory": game.request("memory", timeout=120), "state": game.state(), "shot": shot}


def run_pack(name: str, pack: str | None, *, software_gl: bool, campaign: bool = True) -> dict:
    """Boots the game with ``pack`` (None: the page's own choice) and records the title screen and,
    with ``campaign``, the campaign of :func:`campaign_archive`: page numbers, ``memory``,
    screenshots, errors."""
    archive = campaign_archive() if campaign else None
    settings = {"K2C_TEXTURES": pack} if pack else {}
    instance = web.launch(name, settings=settings, software_gl=software_gl)
    record = {"name": name, "pack": pack, "software_gl": software_gl}
    try:
        record["loaded"] = instance.wait_state("running", timeout=web.LOAD_TIMEOUT)
        game = instance.client(timeout=web.DIAL_TIMEOUT)
        record["title_still_after"] = wait_still(instance)
        freeze_and_record(instance, game, record, name, "title")
        if campaign:
            record["imported"] = instance.saves_import(archive)      # the page reloads with the campaign's save
            game = instance.client(timeout=web.DIAL_TIMEOUT)
            record["continued"] = game.request("continue_game", timeout=900)
            time.sleep(CONTINUED)
            freeze_and_record(instance, game, record, name, "campaign")
        record["numbers"] = instance.numbers()
        record["fatal"] = instance.fatal_lines()
        record["warnings"] = [line[:300] for line in instance.read_log().splitlines()
                              if "decompressing texture" in line or "internalformat" in line][:40]
    finally:
        instance.kill()
    return record


def summary(record: dict) -> dict:
    """What goes into the report (no screenshot bytes)."""
    out = {key: value for key, value in record.items() if key not in ("title", "campaign")}
    for moment in ("title", "campaign"):
        if moment in record:
            textures = record[moment]["memory"]["textures"]
            out[moment] = {"pixel_bytes": textures["pixel_bytes"], "bytes": textures["bytes"],
                           "count": textures["count"], "by_format": textures["by_format"],
                           "largest": [(t["name"], t["format"], t["pixel_bytes"]) for t in textures["largest"]],
                           "engine": record[moment]["memory"]["engine"],
                           "exceptions": record[moment]["state"].get("exceptions_logged")}
    return out


def astc_bytes(by_format: dict) -> int:
    return sum(size for name, size in by_format.items() if "ASTC" in name.upper())


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class AstcInSoftwareGL(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = astc_pack_missing() or software_gl_astc()
        if missing:
            raise unittest.SkipTest(missing)
        cls.astc = run_pack("swgl-astc", "astc", software_gl=True)
        cls.plain = run_pack("swgl-plain", "plain", software_gl=True)
        cls.plain_again = run_pack("swgl-plain-again", "plain", software_gl=True)
        cls.differences = {
            moment: {"astc_vs_plain": difference(cls.astc[moment]["shot"], cls.plain[moment]["shot"]),
                     "astc_vs_plain_again": difference(cls.astc[moment]["shot"], cls.plain_again[moment]["shot"]),
                     "plain_vs_plain": difference(cls.plain_again[moment]["shot"], cls.plain[moment]["shot"])}
            for moment in ("title", "campaign")}
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / "software-gl.json").write_text(json.dumps(
            {"runs": [summary(r) for r in (cls.astc, cls.plain, cls.plain_again)], "differences": cls.differences},
            indent=2, default=str), encoding="utf-8")

    def test_each_page_took_the_pack_asked_for(self):
        self.assertTrue(self.astc["numbers"]["astc"])
        self.assertEqual(self.astc["numbers"]["textures"], "astc")
        self.assertEqual(self.plain["numbers"]["textures"], "plain")
        self.assertIn("swiftshader", self.astc["loaded"]["gpu"].lower())

    def test_astc_textures_are_loaded(self):
        for moment in ("title", "campaign"):
            textures = self.astc[moment]["memory"]["textures"]
            self.assertGreater(astc_bytes(textures["by_format"]), 0, textures["by_format"])
            self.assertTrue(any("ASTC" in t["format"].upper() for t in textures["largest"]), textures["largest"])
            self.assertEqual(astc_bytes(self.plain[moment]["memory"]["textures"]["by_format"]), 0)

    def test_the_textures_take_far_less_memory(self):
        for moment in ("title", "campaign"):
            astc = self.astc[moment]["memory"]["textures"]["pixel_bytes"]
            plain = self.plain[moment]["memory"]["textures"]["pixel_bytes"]
            # About half: the ruler, character and mount atlases stay RGBA32 (the rule keeps them).
            self.assertLess(astc, 0.6 * plain, f"{moment}: {astc / 2**20:.0f} MiB with ASTC, {plain / 2**20:.0f} MiB plain")
            self.assertGreater(plain - astc, 200 * 2**20, moment)

    def test_the_still_title_is_the_same_picture(self):
        found = self.differences["title"]
        # The title is still, but a shot may catch it a moment early (it fades in), under load
        # above all: the ASTC run is compared with the plain run it is closest to, and has to be
        # as close to it as two plain runs can be, or within a few pixels when they agree.
        noise = found["plain_vs_plain"]
        astc = min(found["astc_vs_plain"], found["astc_vs_plain_again"], key=lambda one: one["share"])
        self.assertLess(astc["share"], max(0.001, 1.5 * noise["share"]), found)
        self.assertLess(astc["mean"], max(0.5, 1.5 * noise["mean"]), found)

    def test_the_campaign_differs_no_more_than_two_plain_runs(self):
        found = self.differences["campaign"]
        astc, noise = found["astc_vs_plain"], found["plain_vs_plain"]
        self.assertGreater(min(astc["brightness"]), 20, f"the campaign is lit in both runs: {found}")
        self.assertLess(abs(astc["brightness"][0] - astc["brightness"][1]), 0.15 * astc["brightness"][1], found)
        self.assertLess(astc["share"], max(0.01, 1.5 * noise["share"]), found)
        self.assertLess(astc["mean"], max(2.0, 1.5 * noise["mean"]), found)

    def test_nothing_broke(self):
        for record in (self.astc, self.plain):
            self.assertEqual(record["fatal"], [], record["name"])
            self.assertEqual(record["campaign"]["state"].get("exceptions_logged"), 0, record["name"])


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class WithoutTheExtension(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = astc_pack_missing()
        if missing:
            raise unittest.SkipTest(missing)
        cls.automatic = run_pack("gpu-automatic", None, software_gl=False)
        if cls.automatic["numbers"]["astc"]:
            raise unittest.SkipTest(f"this GPU's WebGL has ASTC ({cls.automatic['loaded']['gpu']})")
        cls.forced = run_pack("gpu-forced-astc", "astc", software_gl=False)
        cls.differences = {moment: difference(cls.forced[moment]["shot"], cls.automatic[moment]["shot"])
                           for moment in ("title", "campaign")}
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / "gpu.json").write_text(json.dumps(
            {"runs": [summary(cls.automatic), summary(cls.forced)], "forced_vs_plain": cls.differences},
            indent=2, default=str), encoding="utf-8")

    def test_the_page_takes_the_plain_pack_by_itself(self):
        self.assertFalse(self.automatic["numbers"]["astc"])
        self.assertEqual(self.automatic["numbers"]["textures"], "plain")
        self.assertEqual(astc_bytes(self.automatic["title"]["memory"]["textures"]["by_format"]), 0)

    def test_forced_astc_without_the_extension_is_decoded_by_the_engine(self):
        """The engine decodes ASTC in software where WebGL cannot sample it: it runs and shows the
        lit campaign; nothing is saved on the GPU (the memory report counts by format, so it shows
        ASTC sizes all the same) and loading takes longer. (On the GPU the title screenshot is
        black in both runs; the campaign is compared by its brightness, as its moment moves.)"""
        self.assertEqual(self.forced["numbers"]["textures"], "astc")
        self.assertEqual(self.forced["fatal"], [])
        self.assertTrue(any("not supported, decompressing texture" in line for line in self.forced["warnings"]),
                        self.forced["warnings"][-5:])
        self.assertEqual(self.forced["campaign"]["state"].get("exceptions_logged"), 0)
        found = self.differences["campaign"]
        forced, plain = found["brightness"]
        self.assertGreater(min(forced, plain), 20, f"the campaign is lit in both runs: {found}")
        self.assertLess(abs(forced - plain), 0.15 * plain, found)


if __name__ == "__main__":
    unittest.main()
