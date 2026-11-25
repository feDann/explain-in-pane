"""Tests for choosing the renderer: python3 -m unittest discover tests

The remembered choice (renderer.py), pane.py swapping one viewer for the other on `r`, and the
cells viewer's side of the swap: what it writes on `r` and the page it opens on after one.
"""
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                                "explain-in-pane", "scripts"))
import pane  # noqa: E402
import renderer as rd  # noqa: E402
import viewer  # noqa: E402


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

    def installed(self, yes=True):
        patch = mock.patch.object(rd, "pixel_installed", return_value=yes)
        patch.start()
        self.addCleanup(patch.stop)


class Saved(Temp):
    def test_cells_until_something_is_saved(self):
        self.installed()
        self.assertEqual(rd.saved(), "cells")
        rd.save("pixel")
        self.assertEqual(rd.saved(), "pixel")
        self.assertTrue(rd.config_path().startswith(os.path.join(self.tmp.name, "cfg")))

    def test_pixel_without_the_install_is_cells(self):
        self.installed(False)
        rd.save("pixel")
        self.assertEqual(rd.saved(), "cells")

    def test_a_bad_file_is_cells(self):
        os.makedirs(os.path.dirname(rd.config_path()))
        with open(rd.config_path(), "w") as f:
            f.write("sixel\n")
        self.assertEqual(rd.saved(), "cells")


class Pane(Temp):
    def fake(self, script):
        """Viewers that write `switch` as `script` says, one entry per start, and log the start."""
        starts = []

        def argv(name, gallery):
            want = script[len(starts)]
            starts.append(name)
            write = f"open({os.path.join(gallery, 'switch')!r}, 'w').write({want!r})" if want else ""
            return [sys.executable, "-c", f"{write}\nimport sys; sys.exit(3)"]
        return starts, argv

    def test_r_swaps_the_viewer_and_remembers_it(self):
        self.installed()
        starts, argv = self.fake(["pixel", "cells", None])
        self.assertEqual(pane.run(self.gallery, "cells", argv), 3)
        self.assertEqual(starts, ["cells", "pixel", "cells"])
        self.assertEqual(rd.saved(), "cells")
        self.assertEqual(self.get("renderer"), "cells\n")
        self.assertIsNone(self.get("switch"))

    def test_no_swap_to_pixel_without_the_install(self):
        self.installed(False)
        starts, argv = self.fake(["pixel"])
        self.assertEqual(pane.run(self.gallery, "cells", argv), 3)
        self.assertEqual(starts, ["cells"])
        self.assertEqual(rd.saved(), "cells")

    def test_starts_cells_when_pixel_is_missing(self):
        self.installed(False)
        starts, argv = self.fake([None])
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
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": ""}):
            self.assertTrue(v.key("r"))
        self.assertIn("show.py", v.note)
        self.assertIsNone(self.get("switch"))

    def test_r_without_pixel_installed_stays(self):
        self.installed(False)
        v = self.viewer()
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": "1"}):
            self.assertTrue(v.key("r"))
        self.assertIn("npm install", v.note)
        v.key("j")
        self.assertIsNone(v.note)

    def test_r_writes_the_page_and_quits(self):
        self.installed()
        self.put("focus", "a.md t1\n")
        v = self.viewer()
        v.poll()
        v.key("l")
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": "1"}):
            self.assertFalse(v.key("r"))
        self.assertEqual(self.get("switch"), "pixel\n")
        self.assertEqual(self.get("resume"), "b.md\na.md t1\n")

    def test_footer_shows_r_only_when_it_can_swap(self):
        plain = lambda v: re.sub(r"\x1b\[[0-9;]*m", "", v.footer(100, "A", 0, 1, 1))  # noqa: E731
        self.installed()
        v = self.viewer()
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": "1"}):
            self.assertIn("r pixel · q quit", plain(v))
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": ""}):
            self.assertNotIn("r pixel", plain(v))
        self.installed(False)
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": "1"}):
            self.assertNotIn("r pixel", plain(v))

    def test_a_narrow_footer_keeps_r_longest(self):
        self.installed()
        v = self.viewer()
        title = "Why a 401 becomes a 500"
        foot = lambda cols: re.sub(r"\x1b\[[0-9;]*m", "", v.footer(cols, title, 0, 1, 1))  # noqa: E731
        with mock.patch.dict(os.environ, {"EXPLAIN_PANE_SUPERVISED": "1"}):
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
