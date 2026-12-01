"""Every installed renderer in renderer.py's REGISTRY follows references/viewers.md.

Each viewer runs in a pseudo terminal that answers the queries a terminal answers (its size in
pixels, colours, kitty graphics), on a gallery of two pages and a config.ini of its own, and is
checked only through the gallery files. A renderer that is not installed is skipped.

    python3 -m unittest tests.test_viewers -v
"""
import atexit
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

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                                "explain-in-pane", "scripts"))
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import pane  # noqa: E402
import renderer as rd  # noqa: E402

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
               if not k.startswith(("HERDR", "TMUX", "TERM", pane.NEXT))}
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


for _r in rd.REGISTRY:
    _name = f"Test{_r.name.capitalize()}Viewer"
    globals()[_name] = type(_name, (Protocol, unittest.TestCase), {"renderer": _r.name})


if __name__ == "__main__":
    unittest.main()
