"""Every installed renderer in renderer.py's REGISTRY follows references/viewers.md.

Each viewer runs in a pseudo terminal that answers the queries a terminal answers (its size in
pixels, colours, kitty graphics), on a gallery of two pages and a config.ini of its own, and is
checked only through the gallery files. A renderer that is not installed is skipped.

    python3 -m unittest tests.test_viewers -v
"""
import atexit
import base64
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import sys
import tempfile
import termios
import time
import unittest
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                                "explain-in-pane", "scripts"))
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import pane  # noqa: E402
import renderer as rd  # noqa: E402
import viewer as vw  # noqa: E402

COLS, ROWS, CELL_W, CELL_H = 100, 30, 16, 36
QUERY = re.compile(rb"\x1b(?:_G([^;\x1b]*)[^\x1b]*\x1b\\|\[\?u|\[c|\[>q|\[1([46])t"
                   rb"|\](1[01]);\?(?:\x07|\x1b\\)|\[\?(\d+)\$p)")


class Term:
    """A viewer in a pseudo terminal, which answers the viewer's terminal queries."""

    def __init__(self, argv, env):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", ROWS, COLS, COLS * CELL_W, ROWS * CELL_H))
        self.buf, self.status, self.seen = b"", None, bytearray()   # seen: all it wrote

    @staticmethod
    def reply(m):
        s = m.group(0)
        if m.group(1) is not None:                       # kitty graphics: answer queries only
            ctrl = dict(kv.split(b"=", 1) for kv in m.group(1).split(b",") if b"=" in kv)
            return b"\x1b_Gi=" + ctrl.get(b"i", b"0") + b";OK\x1b\\" if ctrl.get(b"a") == b"q" else b""
        if m.group(2) == b"4":
            return f"\x1b[4;{ROWS * CELL_H};{COLS * CELL_W}t".encode()
        if m.group(2) == b"6":
            return f"\x1b[6;{CELL_H};{CELL_W}t".encode()
        if m.group(3) is not None:
            rgb = "e6e6/e6e6/e6e6" if m.group(3) == b"10" else "1e1e/1f1f/2424"
            return f"\x1b]{m.group(3).decode()};rgb:{rgb}\x1b\\".encode()
        if m.group(4) is not None:
            return b"\x1b[?" + m.group(4) + b";2$y"
        return {b"\x1b[?u": b"\x1b[?1u", b"\x1b[c": b"\x1b[?62;22c",
                b"\x1b[>q": b"\x1bP>|fake-terminal\x1b\\"}[s]

    def pump(self, secs=0.05):
        if not select.select([self.fd], [], [], secs)[0]:
            return
        try:
            data = os.read(self.fd, 1 << 20)
        except OSError:                                  # the viewer has gone
            time.sleep(secs)
            return
        self.buf += data
        self.seen += data
        while True:
            m = QUERY.search(self.buf)
            if not m:                                    # keep a query cut between two reads
                k = self.buf.rfind(b"\x1b")
                self.buf = self.buf[k:] if k >= 0 else b""
                return
            answer = self.reply(m)
            if answer:
                os.write(self.fd, answer)
            self.buf = self.buf[m.end():]

    def exited(self):
        if self.status is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)
        return self.status is not None

    def until(self, cond, secs):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            self.pump()
        return cond()

    def send(self, keys):
        os.write(self.fd, keys.encode())
        self.pump(0.1)

    def resize(self, cols, rows, extra=(0, 0)):
        """The pane changes size: `extra` pixels are left over after the last cell."""
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack(
            "HHHH", rows, cols, cols * CELL_W + extra[0], rows * CELL_H + extra[1]))

    def close(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.exited():
                break
            try:
                os.killpg(self.pid, sig)
            except ProcessLookupError:
                break
            self.until(self.exited, 5)
        try:                                             # helpers that outlive the viewer
            os.killpg(self.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        os.close(self.fd)


class Protocol:
    """The checks, run once for each renderer by the TestCase classes made below."""
    renderer = None

    def setUp(self):
        self.r = rd.get(self.renderer)
        if not self.r.installed():
            self.skipTest(f"{self.r.name} is not installed ({self.r.install})")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gallery, self.cfg = os.path.join(tmp.name, "gallery"), os.path.join(tmp.name, "cfg")
        os.makedirs(self.gallery)
        self.put("alpha.md", "# Alpha\n\nThe first page.\n")
        self.put("beta.md", "# Beta\n\nThe second page.\n")
        self.put("order", "alpha.md\nbeta.md\n")

    def put(self, name, text):
        with open(os.path.join(self.gallery, name), "w") as f:
            f.write(text)

    def get(self, name):
        try:
            with open(os.path.join(self.gallery, name)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def start(self, next_name="other"):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HERDR", "REX", "TMUX", "TERM", pane.NEXT))}
        env.update(TERM="xterm-256color", COLORTERM="truecolor", XDG_CONFIG_HOME=self.cfg)
        if next_name is not None:
            env[pane.NEXT] = next_name
        term = Term(self.r.command(self.gallery), env)
        self.addCleanup(term.close)
        return term

    def configure(self, text):
        os.makedirs(os.path.join(self.cfg, "explain-in-pane"), exist_ok=True)
        with open(os.path.join(self.cfg, "explain-in-pane", "config.ini"), "w") as f:
            f.write(text)

    def answer(self, term, token):
        term.until(lambda: (self.get("shown") or "").startswith(token + " "), self.r.start)
        return self.get("shown")

    def test_answers_requests_and_hands_over_on_r(self):
        self.put("focus", "beta.md t1\n")
        term = self.start()
        self.assertEqual(self.answer(term, "t1"), "t1 ok\n")
        self.put("focus", "gamma.md t2\n")
        self.assertRegex(self.answer(term, "t2") or "", r"^t2 error ", "a missing page")
        self.put("focus", "alpha.md t3\n")
        self.assertEqual(self.answer(term, "t3"), "t3 ok\n")
        term.send("l")
        term.send("r")
        self.assertTrue(term.until(term.exited, 10), "r did not quit")
        self.assertEqual(self.get("switch"), "next\n")
        self.assertEqual(self.get("resume"), "beta.md\nalpha.md t3\n")

    def test_opens_on_the_page_in_resume(self):
        self.put("focus", "alpha.md t1\n")
        self.put("resume", "beta.md\nalpha.md t1\n")
        term = self.start()
        self.assertTrue(term.until(lambda: self.get("resume") is None, self.r.start),
                        "resume was not taken")
        # r as soon as the viewer takes keys: its resume names the page it opened on
        end = time.time() + self.r.start
        while not term.exited() and time.time() < end:
            term.send("r")
            term.until(term.exited, 0.3)
        self.assertTrue(term.exited(), "r did not quit")
        self.assertEqual(self.get("resume"), "beta.md\nalpha.md t1\n")
        self.assertIsNone(self.get("shown"), "t1 was answered before the swap")

    def test_settings_change_while_it_runs(self):
        self.put("focus", "alpha.md t1\n")
        term = self.start()
        self.assertEqual(self.answer(term, "t1"), "t1 ok\n")
        self.configure("[colors]\nbackground = #ffffff\ntext = #101010\n"
                       "[pixel]\ntext-scale = 1.5\ndrawing-scale = 1.25\n")
        term.until(lambda: False, 1)                     # it reads the file again
        self.put("focus", "beta.md t2\n")
        self.assertEqual(self.answer(term, "t2"), "t2 ok\n")
        self.assertFalse(term.exited())

    def test_outside_pane_py_r_stays_and_q_quits(self):
        self.put("focus", "alpha.md t1\n")
        term = self.start(next_name=None)
        self.assertEqual(self.answer(term, "t1"), "t1 ok\n")
        term.send("r")
        self.assertFalse(term.until(term.exited, 1), "r quit a viewer pane.py does not run")
        term.send("q")
        self.assertTrue(term.until(term.exited, 10), "q did not quit")
        self.assertEqual(term.status, 0)
        self.assertIsNone(self.get("switch"))


class TestCellsColours(Protocol, unittest.TestCase):
    """The cells viewer draws with [colors] from the start, and again once they change."""
    renderer = "cells"

    def test_colours_from_config_ini(self):
        self.configure("[colors]\nbackground = #fdfdfd\n")
        self.put("focus", "alpha.md t1\n")
        term = self.start()
        self.assertEqual(self.answer(term, "t1"), "t1 ok\n")
        self.assertIn(b"48;2;253;253;253", term.seen)
        start = len(term.seen)
        self.configure("[pane]\ntheme = light\n[colors]\naccent = #010203\n")
        self.assertTrue(term.until(lambda: b"48;2;250;248;243" in term.seen[start:], 3),
                        "no redraw in the new background")
        self.assertTrue(term.until(lambda: b"38;2;1;2;3" in term.seen[start:], 1),
                        "the footer's keys are not the accent")

    test_answers_requests_and_hands_over_on_r = None     # TestCellsViewer runs those
    test_opens_on_the_page_in_resume = None
    test_settings_change_while_it_runs = None
    test_outside_pane_py_r_stays_and_q_quits = None


@unittest.skipUnless(rd.available("pixel"), "Pixel is not installed")
class TestResidentViewer(unittest.TestCase):
    def test_graphics_frame_and_page_survive_repeated_switches(self):
        with tempfile.TemporaryDirectory() as gallery:
            def write(name, text):
                with open(os.path.join(gallery, name), "w") as f:
                    f.write(text)
            write("alpha.md", "# Alpha\nAlpha content.")
            write("beta.md", "# Beta\nBeta content.")
            write("order", "alpha.md\nbeta.md\n")
            write("focus", "alpha.md start\n")
            env = dict(os.environ, XDG_CONFIG_HOME=gallery)
            env.pop("TMUX", None)
            term = Term([sys.executable, pane.__file__, gallery, "cells"], env)
            try:
                self.assertTrue(term.until(lambda: b"Alpha content." in term.seen, 5))
                term.seen.clear()
                term.send("lr")             # immediately switch on Beta
                chunks = re.compile(rb"\x1b_G(?:a=T,[^;]+,)?m=([01]);([A-Za-z0-9+/=]+)\x1b\\")
                def pixels():
                    data = bytearray()
                    for match in chunks.finditer(term.seen):
                        if match[0].startswith(b"\x1b_Ga=T"):
                            data.clear()
                        data.extend(match[2])
                        if match[1] == b"0":
                            raw = zlib.decompress(base64.b64decode(data))
                            self.assertEqual(len(raw), COLS * CELL_W * ROWS * CELL_H * 4)
                            if len(set(raw[::4])) > 8:    # includes antialiased glyphs
                                return True
                            data.clear()
                    return False
                self.assertTrue(term.until(pixels, 10), "no complete Pixel page")
                term.seen.clear()
                term.send("r")
                self.assertTrue(term.until(lambda: b"Beta content." in term.seen, 3))
                term.send("r")
                term.seen.clear()
                term.send("hr")             # Pixel page motion and swap in one input packet
                self.assertTrue(term.until(lambda: b"Alpha content." in term.seen, 3))
                write("focus", "beta.md updated\n")
                self.assertTrue(term.until(lambda: b"Beta content." in term.seen, 3))
                term.send("q")
                self.assertTrue(term.until(term.exited, 3))
                self.assertEqual(term.status, 0)
            finally:
                term.close()

    def test_resize_paints_only_the_layout_for_the_new_size(self):
        # Pixel learns the new size a moment after the page that follows it, and used to draw
        # that page first: the old layout in the new frame, then the right one.
        flow = ("# Retry flow\n\n```flow\nclient -->|POST /pay| api -->|enqueue| queue -->|deliver| worker\n"
                "worker -->|{red: 503, retry}| queue\n```\n")
        frame = re.compile(rb"\x1b_G(?:a=T,i=\d+,f=32,o=z,s=(\d+),v=(\d+),[^;]*?)?m=([01]);([A-Za-z0-9+/=]*)\x1b\\")

        def frames(seen):
            out, data, size = [], bytearray(), None
            for m in frame.finditer(seen):
                if m[1]:
                    data.clear()
                    size = (int(m[1]), int(m[2]))
                data.extend(m[4])
                if m[3] == b"0":
                    out.append((size, zlib.decompress(base64.b64decode(data))))
                    data.clear()
            return out

        with tempfile.TemporaryDirectory() as gallery:
            for name, text in (("flow.md", flow), ("order", "flow.md\n"), ("focus", "flow.md start\n")):
                with open(os.path.join(gallery, name), "w") as f:
                    f.write(text)
            env = dict(os.environ, XDG_CONFIG_HOME=gallery)
            env.pop("TMUX", None)
            term = Term([sys.executable, pane.__file__, gallery, "pixel"], env)
            try:
                self.assertTrue(term.until(lambda: frames(term.seen), 10), "no Pixel page")
                term.until(lambda: False, .5)
                term.seen.clear()
                # 11 and 13 spare pixels: Pixel draws whole cells, so the frame is 960x720
                term.resize(60, 20, extra=(11, 13))
                self.assertTrue(term.until(lambda: frames(term.seen), 10), "no Pixel page after resize")
                term.until(lambda: False, 1)            # whatever else it paints
                painted = frames(term.seen)
                self.assertEqual({size for size, _ in painted}, {(960, 720)})
                self.assertEqual(len({raw for _, raw in painted}), 1, "painted two different pages")
                self.assertEqual(len(painted), 1, "painted the same page again")
                term.send("q")
                self.assertTrue(term.until(term.exited, 3))
            finally:
                term.close()

    def test_the_cells_under_the_image_are_blank_and_each_image_replaces_the_other(self):
        # Whenever the terminal has no image to show, the cells under it show: not the page the
        # cells viewer drew, at the size it drew it, with strips it never painted.
        with tempfile.TemporaryDirectory() as gallery:
            for name, text in (("alpha.md", "# Alpha\nAlpha content."), ("order", "alpha.md\n"),
                               ("focus", "alpha.md start\n")):
                with open(os.path.join(gallery, name), "w") as f:
                    f.write(text)
            env = dict(os.environ, XDG_CONFIG_HOME=gallery)
            env.pop("TMUX", None)
            term = Term([sys.executable, pane.__file__, gallery, "cells"], env)
            image = re.compile(rb"\x1b_Ga=T,i=(\d+),")
            deleted = re.compile(rb"\x1b_Ga=d,d=I,i=(\d+),q=2\x1b\\")
            try:
                self.assertTrue(term.until(lambda: b"Alpha content." in term.seen, 5))
                term.seen.clear()
                term.send("r")                                  # to Pixel: the cells page stays under it
                self.assertTrue(term.until(lambda: image.search(term.seen), 10), "no Pixel page")
                term.seen.clear()
                term.resize(60, 20)
                self.assertTrue(term.until(lambda: image.search(term.seen), 10), "no Pixel page after resize")
                term.until(lambda: False, .5)
                seen = bytes(term.seen)
                fill = vw.sgr(vw.tk.FG, vw.tk.BG).encode() + b" " * 60
                start = image.search(seen).start()
                for row in range(1, 21):                        # every row of the new grid, before the image
                    at = seen.find(b"\x1b[%d;1H" % row + fill)
                    self.assertTrue(0 <= at < start, f"row {row} is not blanked before the image")
                events = sorted([(m.start(), "image", int(m[1])) for m in image.finditer(seen)]
                                + [(m.start(), "delete", int(m[1])) for m in deleted.finditer(seen)])
                if events[0][1] == "delete":                    # the end of the paint before the resize
                    events.pop(0)
                self.assertGreaterEqual(len(events), 2)
                for (_, kind, new), (_, then, old) in zip(events[::2], events[1::2]):
                    self.assertEqual((kind, then, {new, old}), ("image", "delete", {71, 72}))
                shown = [i for _, kind, i in events if kind == "image"]
                self.assertTrue(all(a != b for a, b in zip(shown, shown[1:])), shown)
                term.send("q")
                self.assertTrue(term.until(term.exited, 3))
            finally:
                term.close()


for _r in rd.REGISTRY:
    _name = f"Test{_r.name.capitalize()}Viewer"
    globals()[_name] = type(_name, (Protocol, unittest.TestCase), {"renderer": _r.name})


if __name__ == "__main__":
    unittest.main()
