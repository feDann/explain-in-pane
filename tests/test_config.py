"""Tests for the user's settings: python3 -m unittest discover tests

config.py reading config.ini (defaults, colours by name, values it cannot use), writing one key
without touching the rest, textkit drawing with the colours, and fonts.py finding a family's
files, on fonts made here so the tests do not depend on what is installed.
"""
import atexit
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                       "explain-in-pane", "scripts")
sys.path.insert(0, SCRIPTS)
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import config  # noqa: E402
import fonts  # noqa: E402

DEFAULTS = {"background": "#1e1f24", "text": "#e6e6e6", "accent": "#4cc9f0", "cyan": "#4cc9f0",
            "red": "#ff5c5c", "pink": "#f28482"}


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp.name, "cfg")})
        env.start()
        self.addCleanup(env.stop)

    def write(self, text):
        os.makedirs(os.path.dirname(config.path()), exist_ok=True)
        with open(config.path(), "w") as f:
            f.write(text)

    def read(self):
        with open(config.path()) as f:
            return f.read()


class Read(Temp):
    def test_the_defaults_without_a_file(self):
        values, warnings = config.load()
        self.assertEqual(warnings, [])
        self.assertEqual(values["pane"]["renderer"], "cells")
        for key, hexc in DEFAULTS.items():
            self.assertEqual(values["colors"][key], hexc, key)
        self.assertEqual(values["colors"]["series"][:2], ["#4cc9f0", "#f9c74f"])
        self.assertEqual(values["pixel"], {"font": "", "mono-font": "", "text-scale": 1.0,
                                           "drawing-scale": 1.0})

    def test_a_new_file_is_the_defaults(self):
        self.write(config.template())
        values, warnings = config.load()
        self.assertEqual(warnings, [])
        os.remove(config.path())
        self.assertEqual(values, config.load()[0])

    def test_colours_by_value_and_by_name(self):
        self.write("[colors]\nbackground = #FFF\ntext = #101010\naccent = orange\n"
                   "red = white\nseries = blue, #123456, gray\n")
        c = config.colors()
        self.assertEqual(c["background"], "#ffffff")
        self.assertEqual(c["accent"], c["orange"])
        self.assertEqual(c["red"], "#101010")                       # white is text
        self.assertEqual(c["series"], [c["blue"], "#123456", c["grey"]])

    def test_accent_follows_cyan_unless_set(self):
        self.write("[colors]\ncyan = #00ffff\n")
        self.assertEqual(config.colors()["accent"], "#00ffff")

    def test_values_it_cannot_use_keep_the_default_and_say_why(self):
        self.write("[colors]\nbackground = nope\nbackgrond = #000\nseries = cyan, ???\n"
                   "[pixel]\ntext-scale = 9\ndrawing-scale = big\n[sizes]\nx = 1\n")
        values, warnings = config.load()
        self.assertEqual(values["colors"]["background"], "#1e1f24")
        self.assertEqual(values["colors"]["series"], ["#4cc9f0"])
        self.assertEqual(values["pixel"]["text-scale"], 1.0)
        self.assertEqual(values["pixel"]["drawing-scale"], 1.0)
        said = "\n".join(warnings)
        for part in ("colors.background = nope", "did you mean background?", "??? is not a colour",
                     "pixel.text-scale = 9", "pixel.drawing-scale = big", "[sizes] is not a section"):
            self.assertIn(part, said)

    def test_custom_theme_with_shared_overrides(self):
        self.write("[theme.paper]\nbackground = #ffe\naccent = teal\nseries = accent, red\n"
                   "[pane]\ntheme = Paper\n[colors]\nteal = #123\n")
        settings = config.for_viewers()
        self.assertEqual(settings["warnings"], [])
        colors = settings["colors"]
        self.assertEqual(colors["background"], "#ffffee")
        self.assertEqual(colors["accent"], "#112233")
        self.assertEqual(colors["series"], ["#112233", colors["red"]])

    def test_unknown_theme_uses_dark(self):
        self.write("[pane]\ntheme = missing\n")
        settings, warnings = config.load()
        self.assertEqual(settings["pane"]["theme"], "dark")
        self.assertEqual(settings["colors"]["background"], DEFAULTS["background"])
        self.assertIn("unknown theme", warnings[0])

    def test_colours_that_name_each_other(self):
        self.write("[colors]\ncyan = accent\naccent = cyan\n")
        values, warnings = config.load()
        self.assertEqual(values["colors"]["cyan"], "#4cc9f0")
        self.assertIn("names a colour that names it back", "\n".join(warnings))

    def test_a_bad_line_keeps_the_rest(self):
        self.write("[colors]\nthis is not a setting\ntext = #000000\n")
        values, warnings = config.load()
        self.assertEqual(values["colors"]["text"], "#000000")
        self.assertIn("line 2", warnings[0])

    def test_a_setting_before_any_section(self):
        self.write("text = #000000\n[colors]\n")
        values, warnings = config.load()
        self.assertEqual(values["colors"]["text"], "#e6e6e6")
        self.assertIn("before any [section]", warnings[0])


class Write(Temp):
    def test_a_missing_file_starts_from_the_template(self):
        config.set_value("pane", "renderer", "pixel")
        self.assertEqual(self.read(), config.template().replace("# renderer = cells",
                                                                "renderer = pixel"))
        self.assertEqual(config.value("pane", "renderer"), "pixel")

    def test_last_duplicate_is_the_effective_key(self):
        self.write("[pane]\nrenderer = cells\n# override\n[pane]\nRenderer = cells\n")
        config.set_value("pane", "renderer", "pixel")
        self.assertEqual(config.value("pane", "renderer"), "pixel")
        self.assertEqual(self.read(), "[pane]\nrenderer = cells\n# override\n[pane]\nrenderer = pixel\n")

    def test_concurrent_edits_keep_every_setting(self):
        keys = ["background", "text", "muted", "grey", "cell", "rule", "accent"]
        start = threading.Barrier(len(keys))

        def save(key):
            start.wait()
            config.set_value("colors", key, "#123456")

        with ThreadPoolExecutor(max_workers=len(keys)) as writers:
            list(writers.map(save, keys))
        colors = config.colors()
        self.assertEqual([colors[key] for key in keys], ["#123456"] * len(keys))

    def test_one_key_changes_and_nothing_else(self):
        self.write("# mine\n[colors]\n# about the text\ntext = #000000\n\n[pane]\nrenderer = cells\n")
        config.set_value("pane", "renderer", "pixel")
        config.set_value("colors", "accent", "red")
        config.set_value("pixel", "font", "Georgia")
        self.assertEqual(self.read(), "# mine\n[colors]\n# about the text\ntext = #000000\n"
                                      "accent = red\n\n[pane]\nrenderer = pixel\n\n[pixel]\n"
                                      "font = Georgia\n")


class Drawing(Temp):
    def run_py(self, code):
        return subprocess.run([sys.executable, "-c", code], cwd=SCRIPTS, capture_output=True,
                              text=True, check=True, env=dict(os.environ)).stdout

    def test_textkit_and_mdview_draw_with_config_ini(self):
        self.write("[colors]\nbackground = #ffffff\naccent = #010203\nseries = pink\n")
        out = self.run_py("import textkit, mdview; print(textkit.BG, textkit.ACCENT, "
                          "mdview.SERIES[0], mdview.COLORS['pink'])")
        self.assertEqual(out.split(), ["#ffffff", "#010203", "#f28482", "#f28482"])

    def test_json_for_viewers(self):
        self.write("[colors]\nbackground = #ffffff\n[pixel]\nfont = Nope Sans\n")
        out = json.loads(subprocess.run([os.path.join(SCRIPTS, "config.py"),
                                         "--json"], capture_output=True, text=True, check=True,
                                        env=dict(os.environ)).stdout)
        self.assertEqual(out["path"], config.path())
        self.assertEqual(out["colors"]["background"], "#ffffff")
        self.assertIsNone(out["pixel"]["font"])
        self.assertIsNone(out["pixel"]["mono-font"])
        self.assertIn("pixel.font = Nope Sans: no installed family is called 'Nope Sans'",
                      "\n".join(out["warnings"]))


def sfnt(family, style="Regular", weight=400, italic=False, mono=False, typo=None, base=0):
    """A font file with only the tables fonts.py reads: name, OS/2 and post."""
    names = [(1, family), (2, style)] + ([(16, typo)] if typo else [])
    recs, strings = b"", b""
    for nid, text in names:
        raw = text.encode("utf-16-be")
        recs += struct.pack(">6H", 3, 1, 0x409, nid, len(raw), len(strings))
        strings += raw
    name = struct.pack(">HHH", 0, len(names), 6 + 12 * len(names)) + recs + strings
    os2 = bytearray(78)
    os2[4:6] = struct.pack(">H", weight)
    os2[62:64] = struct.pack(">H", 1 if italic else 0)
    post = bytearray(32)
    post[12:16] = struct.pack(">I", 1 if mono else 0)
    tables = [(b"OS/2", bytes(os2)), (b"name", name), (b"post", bytes(post))]
    off = base + 12 + 16 * len(tables)
    head = struct.pack(">IHHHH", 0x00010000, len(tables), 0, 0, 0)
    body = b""
    for tag, data in tables:
        head += tag + struct.pack(">III", 0, off + len(body), len(data))
        body += data
    return head + body


class Fonts(Temp):
    def setUp(self):
        super().setUp()
        self.dir = os.path.join(self.tmp.name, "fonts")
        os.makedirs(os.path.join(self.dir, "sub"))
        patch = mock.patch.object(fonts, "dirs", return_value=[self.dir])
        patch.start()
        self.addCleanup(patch.stop)

    def font(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_a_family_is_its_upright_weights(self):
        reg = self.font("Fam-Regular.ttf", sfnt("Fam"))
        bold = self.font("sub/Fam-Bold.otf", sfnt("Fam", "Bold", 700))
        self.font("Fam-Italic.ttf", sfnt("Fam", "Italic", 400, italic=True))
        self.font("Fam-Bold-Display.ttf", sfnt("Fam", "Bold Display", 700))
        self.font("Other.ttf", sfnt("Other"))
        found, problem = fonts.find("fam")
        self.assertIsNone(problem)
        self.assertEqual(found, {"family": "Fam", "faces": [{"src": reg, "weight": 400},
                                                            {"src": bold, "weight": 700}]})

    def test_the_typographic_family_and_the_legacy_one(self):
        light = self.font("Fam-Light.ttf", sfnt("Fam Light", "Regular", 300, typo="Fam"))
        self.assertEqual(fonts.find("Fam")[0]["faces"], [{"src": light, "weight": 300}])
        self.assertEqual(fonts.find("Fam Light")[0]["family"], "Fam Light")

    def test_a_collection_is_its_first_font(self):
        ttc = b"ttcf" + struct.pack(">II", 0x00010000, 1) + struct.pack(">I", 16)
        path = self.font("Coll.ttc", ttc + sfnt("Coll Mono", mono=True, base=16))
        self.assertEqual(fonts.find("Coll Mono", mono=True), ({"family": "Coll Mono", "faces": [
            {"src": path, "weight": 400}]}, None))

    def test_a_mono_font_that_is_not(self):
        self.font("Prop.ttf", sfnt("Prop"))
        self.assertEqual(fonts.find("Prop", mono=True)[1],
                         "not monospaced: drawings will not line up")

    def test_a_name_that_is_not_installed(self):
        self.font("Georgia.ttf", sfnt("Georgia"))
        self.assertEqual(fonts.find("Gerogia"),
                         (None, "no installed family is called 'Gerogia' (closest: Georgia)"))

    def test_a_file(self):
        path = self.font("x.ttf", sfnt("Exact", weight=500))
        self.assertEqual(fonts.find(path), ({"family": "Exact", "faces": [
            {"src": path, "weight": 500}]}, None))
        self.assertEqual(fonts.find(os.path.join(self.dir, "none.ttf")), (None, "no such file"))
        self.assertEqual(fonts.find(self.font("bad.ttf", b"not a font")), (None, "not a font file"))

    def test_for_viewers_finds_the_fonts(self):
        path = self.font("Mono.ttf", sfnt("Mo", mono=True))
        self.write(f"[pixel]\nfont = Nope\nmono-font = {path}\n")
        out = config.for_viewers()
        self.assertIsNone(out["pixel"]["font"])
        self.assertEqual(out["pixel"]["mono-font"]["faces"], [{"src": path, "weight": 400}])
        self.assertEqual(out["warnings"], ["pixel.font = Nope: no installed family is called "
                                           "'Nope', so it is the bundled font"])


if __name__ == "__main__":
    unittest.main()
