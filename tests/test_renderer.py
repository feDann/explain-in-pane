"""Tests for choosing the renderer: python3 -m unittest discover tests

The registry and the remembered choice (renderer.py), pane.py swapping one viewer for the next
on `r`, and the cells viewer's side of the swap: what it writes on `r`, what its footer offers
and the page it opens on after one. tests/test_viewers.py runs the real viewers.
"""
import atexit
import contextlib
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                                "explain-in-pane", "scripts"))
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import config  # noqa: E402
import pane  # noqa: E402
import renderer as rd  # noqa: E402
import viewer  # noqa: E402


@contextlib.contextmanager
def next_is(name):
    """$EXPLAIN_PANE_NEXT as pane.py sets it; None is a viewer that pane.py does not run."""
    with mock.patch.dict(os.environ):
        os.environ.pop(pane.NEXT, None)
        if name is not None:
            os.environ[pane.NEXT] = name
        yield


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gallery = os.path.join(self.tmp.name, "gallery")
        os.makedirs(self.gallery)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp.name, "cfg")})
        env.start()
        self.addCleanup(env.stop)

    def put(self, name, text):
        with open(os.path.join(self.gallery, name), "w") as f:
            f.write(text)

    def get(self, name):
        try:
            with open(os.path.join(self.gallery, name)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def registry(self, **installed):
        """REGISTRY as these renderers, in this order, each installed or not."""
        there, missing = sys.executable, os.path.join(self.tmp.name, "missing")
        entries = tuple(rd.Renderer(name, lambda g, name=name: [name, g],
                                    needs=(there if yes else missing,))
                        for name, yes in installed.items())
        patch = mock.patch.object(rd, "REGISTRY", entries)
        patch.start()
        self.addCleanup(patch.stop)

    def installed(self, yes=True):
        self.registry(cells=True, pixel=yes)


class Registry(Temp):
    def test_r_goes_round_the_installed_renderers(self):
        self.registry(cells=True, ascii=False, sixel=True)
        self.assertEqual(rd.after("cells"), "sixel")
        self.assertEqual(rd.after("sixel"), "cells")
        self.assertEqual(rd.after("ascii"), "sixel")

    def test_alone_there_is_nothing_to_swap_to(self):
        self.registry(cells=True, sixel=False)
        self.assertIsNone(rd.after("cells"))

    def test_the_default_is_always_there(self):
        self.assertIn(rd.DEFAULT, rd.names())
        self.assertTrue(rd.get(rd.DEFAULT).installed())
        self.assertEqual(len(set(rd.names())), len(rd.names()))

    def test_show_waits_for_the_slowest_to_start(self):
        self.assertEqual(rd.start_time("cells"), 10)
        self.assertEqual(rd.start_time("cells", "pixel"), 20)
        self.assertEqual(rd.start_time(""), 10)


class Saved(Temp):
    def test_cells_until_something_is_saved(self):
        self.installed()
        self.assertEqual(rd.saved(), "cells")
        rd.save("pixel")
        self.assertEqual(rd.saved(), "pixel")
        self.assertTrue(config.path().startswith(os.path.join(self.tmp.name, "cfg")))

    def test_legacy_renderer_until_config_ini_sets_one(self):
        self.installed()
        directory = os.path.dirname(config.path())
        os.makedirs(directory)
        with open(os.path.join(directory, "renderer"), "w") as f:
            f.write("pixel\n")
        self.assertEqual(rd.saved(), "pixel")
        config.set_value("colors", "accent", "orange")
        self.assertEqual(rd.saved(), "pixel")
        rd.save("cells")
        self.assertEqual(rd.saved(), "cells")

    def test_pixel_without_the_install_is_cells(self):
        self.installed(False)
        rd.save("pixel")
        self.assertEqual(rd.saved(), "cells")

    def test_a_name_not_in_the_registry_is_cells(self):
        os.makedirs(os.path.dirname(config.path()))
        with open(config.path(), "w") as f:
            f.write("[pane]\nrenderer = sixel\n")
        self.assertEqual(rd.saved(), "cells")
        self.assertIn("one of cells, pixel", rd.saved_problem())

    def test_saving_keeps_the_rest_of_the_file(self):
        self.installed()
        os.makedirs(os.path.dirname(config.path()))
        with open(config.path(), "w") as f:
            f.write("# mine\n[colors]\naccent = orange\n")
        rd.save("pixel")
        with open(config.path()) as f:
            self.assertEqual(f.read(), "# mine\n[colors]\naccent = orange\n\n[pane]\nrenderer = pixel\n")


class Pane(Temp):
    def fake(self, script):
        """Viewers that write the gallery files `script` gives, one dict per start, and exit 3.
        Returns the renderers started and the $EXPLAIN_PANE_NEXT each one was given."""
        starts, nexts = [], os.path.join(self.tmp.name, "nexts")

        def argv(name, gallery):
            files = script[len(starts)]
            starts.append(name)
            code = [f"open({nexts!r}, 'a').write(os.environ[{pane.NEXT!r}] + '\\n')"]
            code += [f"open({os.path.join(gallery, f)!r}, 'w').write({t!r})" for f, t in files.items()]
            return [sys.executable, "-c", "import os, sys\n" + "\n".join(code) + "\nsys.exit(3)"]

        def told():
            with open(nexts) as f:
                return f.read().split("\n")[:-1]
        return starts, argv, told

    def test_r_swaps_to_the_next_renderer_and_remembers_it(self):
        self.installed()
        starts, argv, told = self.fake([{"switch": "next"}, {"switch": "next"}, {}])
        self.assertEqual(pane.run(self.gallery, "cells", argv), 3)
        self.assertEqual(starts, ["cells", "pixel", "cells"])
        self.assertEqual(told(), ["pixel", "cells", "pixel"])
        self.assertEqual(rd.saved(), "cells")
        self.assertEqual(self.get("renderer"), "cells\n")
        self.assertIsNone(self.get("switch"))

    def test_r_skips_a_renderer_that_is_not_installed(self):
        self.registry(cells=True, ascii=False, sixel=True)
        starts, argv, told = self.fake([{"switch": "next"}, {"switch": "next"}, {}])
        pane.run(self.gallery, "cells", argv)
        self.assertEqual(starts, ["cells", "sixel", "cells"])
        self.assertEqual(told(), ["sixel", "cells", "sixel"])

    def test_switch_to_wins_over_the_next(self):
        self.registry(cells=True, ascii=True, sixel=True)
        starts, argv, _ = self.fake([{"switch": "next", "switch-to": "sixel"}, {}])
        pane.run(self.gallery, "cells", argv)
        self.assertEqual(starts, ["cells", "sixel"])
        self.assertEqual(rd.saved(), "sixel")
        self.assertIsNone(self.get("switch-to"))

    def test_no_swap_without_another_renderer(self):
        self.installed(False)
        starts, argv, told = self.fake([{"switch": "next"}])
        self.assertEqual(pane.run(self.gallery, "cells", argv), 3)
        self.assertEqual(starts, ["cells"])
        self.assertEqual(told(), [""])
        self.assertEqual(rd.saved(), "cells")

    def test_starts_cells_when_pixel_is_missing(self):
        self.installed(False)
        starts, argv, _ = self.fake([{}])
        pane.run(self.gallery, "pixel", argv)
        self.assertEqual(starts, ["cells"])


class ViewerSide(Temp):
    def viewer(self):
        self.put("a.md", "# A\n")
        self.put("b.md", "# B\n")
        self.put("order", "a.md\nb.md\n")
        return viewer.Viewer(self.gallery)

    def test_r_outside_pane_py_only_says_so(self):
        v = self.viewer()
        with next_is(None):
            self.assertTrue(v.key("r"))
        self.assertIn("show.py", v.note)
        self.assertIsNone(self.get("switch"))

    def test_r_with_no_other_renderer_stays(self):
        v = self.viewer()
        with next_is(""):
            self.assertTrue(v.key("r"))
        self.assertIn("no other renderer", v.note)
        v.key("j")
        self.assertIsNone(v.note)

    def test_r_writes_the_page_and_quits(self):
        self.put("focus", "a.md t1\n")
        v = self.viewer()
        v.poll()
        v.key("l")
        with next_is("pixel"):
            self.assertFalse(v.key("r"))
        self.assertEqual(self.get("switch"), "next\n")
        self.assertEqual(self.get("resume"), "b.md\na.md t1\n")

    def test_footer_offers_r_with_the_next_name(self):
        v = self.viewer()
        plain = lambda: re.sub(r"\x1b\[[0-9;]*m", "", v.footer(100, "A", 0, 1, 1))  # noqa: E731
        for name, offer in (("pixel", "r pixel · q quit"), ("sixel", "r sixel · q quit"),
                            ("", None), (None, None)):
            with self.subTest(next=name), next_is(name):
                if offer:
                    self.assertIn(offer, plain())
                else:
                    self.assertNotRegex(plain(), r"\br \w+ ·")

    def test_a_narrow_footer_keeps_r_longest(self):
        v = self.viewer()
        title = "Why a 401 becomes a 500"
        foot = lambda cols: re.sub(r"\x1b\[[0-9;]*m", "", v.footer(cols, title, 0, 1, 1))  # noqa: E731
        with next_is("pixel"):
            self.assertIn("h/l page", foot(100))
            self.assertIn("r pixel · q quit", foot(60))
            self.assertNotIn("h/l page", foot(60))
            self.assertIn("Why a 401 becomes", foot(60))         # cut, but still readable
            self.assertNotIn("r pixel", foot(34))
            self.assertEqual(len(foot(34)), 34)

    def test_opens_on_the_resumed_page(self):
        self.put("focus", "a.md t1\n")
        self.put("resume", "b.md\na.md t1\n")
        v = self.viewer()
        v.load_resume()
        v.poll()
        v.apply_resume()
        self.assertEqual(v.current(), "b.md")
        self.assertIsNone(v.answer)                    # t1 was answered before the swap
        self.assertIsNone(self.get("resume"))

    def test_a_newer_request_wins_over_resume(self):
        self.put("focus", "a.md t2\n")
        self.put("resume", "b.md\na.md t1\n")
        v = self.viewer()
        v.load_resume()
        v.poll()
        v.apply_resume()
        self.assertEqual(v.current(), "a.md")
        self.assertEqual(v.answer, ("t2", "a.md"))


if __name__ == "__main__":
    unittest.main()
