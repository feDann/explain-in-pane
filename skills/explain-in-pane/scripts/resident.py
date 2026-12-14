"""Keep a cells canvas and a Pixel frame ready for the same page in a Kitty graphics terminal."""
import fcntl
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time

import config
import renderer
import viewer

IMAGES = (71, 72)     # each frame goes out under the id that is not on screen; the other is then deleted
DELETE = "".join(f"\x1b_Ga=d,d=I,i={i},q=2\x1b\\" for i in IMAGES)
PROBE = "\x1b_Gi=4271,a=q,t=d,f=24,s=1,v=1;AAAA\x1b\\"
CELL_REPLY = re.compile(rb"\x1b\[6;(\d+);(\d+)t")
KITTY_REPLY = re.compile(rb"\x1b_Gi=4271;([^\x1b]+)\x1b\\")


def emit(data):
    sys.stdout.write(data)
    sys.stdout.flush()


def geometry(cell):
    """The pane's size in whole cells: Pixel draws a grid of whole-pixel cells and reports that
    size back, so the pixels left over after the last cell are not part of it."""
    rows, cols, width, height = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))
    cols, rows = max(1, cols), max(1, rows)
    return dict(cols=cols, rows=rows,
                width=cols * max(1, (width or cols * cell[0]) // cols),
                height=rows * max(1, (height or rows * cell[1]) // rows))


class Resident(viewer.Viewer):
    def __init__(self, gallery, mode, directory, cell):
        super().__init__(gallery)
        self.mode, self.cell = mode, cell
        self.frame_path = os.path.join(directory, "frame")
        self.dimensions = geometry(cell)
        self.proc = subprocess.Popen(
            ["node", os.path.join(renderer.PIXEL_DIR, "viewer.js"), gallery, "--hosted",
             directory, json.dumps(self.dimensions)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            env=dict(os.environ, EXPLAIN_PANE_NEXT="cells", TMPDIR=directory))
        self.buffer = b""
        self.page = None
        self.generation = 0
        self.drawn = None
        self.started = time.monotonic()
        self.pixel_frame = None
        self.pixel_error = None
        self.save_mode = False
        self.painted = 0
        self.blank_cells = True       # the cells under the image are not yet the page's background

    def send(self, **event):
        self.proc.stdin.write(json.dumps(event).encode() + b"\n")
        self.proc.stdin.flush()

    def swap(self):
        from pane import _take, _write
        wanted = _take(self.p("switch-to"))
        next_mode = "cells" if self.mode == "pixel" else "pixel"
        self.mode = wanted if wanted in ("cells", "pixel") else next_mode
        self.pending, self.count = "", ""
        self.save_mode = True
        _write(self.p("renderer"), self.mode + "\n")
        if self.mode == "cells":
            self.screen = None  # Pixel blanked the underlying cells
            emit("\x1b[?1003l" + DELETE)
        else:
            emit("\x1b[?1003h")
            self.blank_cells = True   # the page the cells viewer drew is still there
        return True

    def key(self, ch):
        # Gallery navigation is synchronous, so an l followed immediately by r
        # always switches on the newly selected page. Pixel handles its own scroll distances.
        if (self.mode == "cells" or ch.isdigit() or ch in ("q", "r", "h", "l", "LEFT", "RIGHT")
                or (ch == "g" and not self.pending) or (self.pending == "g" and ch in ("t", "T"))):
            return super().key(ch)
        keys = {"PGUP": "pageup", "PGDN": "pagedown", "\x1b": "escape"}
        ctrl = len(ch) == 1 and 0 < ord(ch) < 27
        key = keys.get(ch, ch.lower() if len(ch) > 1 else ch)
        self.send(type="key", key=chr(ord(ch) + 96) if ctrl else key, ctrl=ctrl,
                  count=self.count, pending=self.pending)
        self.count, self.pending = "", ""
        return True

    def mouse(self, b, x, y, press):
        if self.mode == "cells":
            return super().mouse(b, x, y, press)
        size = self.dimensions
        button = ("left", "middle", "right", "none")[b & 3]
        kind = "move" if b & 32 else ("down" if press else "up")
        if b & 64:
            kind = ("scrollup", "scrolldown", "scrollleft", "scrollright")[b & 3]
            button = "none"
        mods = dict(ctrl=bool(b & 16), alt=bool(b & 8), shift=bool(b & 4), super=False)
        self.send(type="mouse", kind=kind, button=button, mods=mods,
                  x=int((x - .5) * size["width"] / size["cols"]),
                  y=int((y - .5) * size["height"] / size["rows"]))

    def receive(self):
        data = os.read(self.proc.stdout.fileno(), 65536)
        if not data:
            raise BrokenPipeError("Pixel frame host exited")
        lines = (self.buffer + data).split(b"\n")
        self.buffer = lines.pop()
        repaint = False
        for line in lines:
            msg = json.loads(line)
            if "select" in msg and self.mode == "pixel":
                self.go(msg["select"])
                repaint = True
            if msg.get("drawn") == self.generation and msg.get("name") == self.current():
                self.drawn = self.generation
                self.pixel_error = msg.get("error")
                repaint = True
            if msg.get("frame"):
                with open(self.frame_path, "rb") as frame:
                    self.pixel_frame = frame.read()
                repaint |= self.mode == "pixel"
        return repaint

    def blank(self):
        """The cells under the image, as the page's background. Whenever the terminal has no
        image to show, such as while the pane is resized, they would show the page the cells
        viewer drew last, at the size it drew it, and strips that were never painted."""
        fill = viewer.sgr(viewer.tk.FG, viewer.tk.BG) + " " * self.dimensions["cols"]
        return "".join(f"\x1b[{row};1H{fill}" for row in range(1, self.dimensions["rows"] + 1)) + "\x1b[0m"

    def paint(self):
        """The frame under the id that is not on screen, then the old image deleted: the terminal
        never has to drop the image it shows to make room for the new one. The cells are redone
        in the same write, so no moment has them changed and no image."""
        new, old = IMAGES[self.painted % 2], IMAGES[(self.painted + 1) % 2]
        self.painted += 1
        cells = self.blank().encode() if self.blank_cells else b""
        self.blank_cells = False
        frame = self.pixel_frame.replace(b"a=T,", b"a=T,i=%d," % new, 1)
        sys.stdout.buffer.write(cells + b"\x1b[H" + frame + b"\x1b_Ga=d,d=I,i=%d,q=2\x1b\\" % old)
        sys.stdout.buffer.flush()

    def update(self, redraw, settings=False):
        self.poll()
        size = geometry(self.cell)
        if size != self.dimensions:
            self.dimensions = size
            self.blank_cells = True
            self.send(type="size", **size)
        name = self.current()
        stamp = viewer.version(self.p(name)) if name else None
        key = (self.names, self.idx, self.request, stamp, size)
        if settings:
            self.blank_cells = True       # the page's background may have changed
        if self.page != key or settings:
            self.generation += 1
            self.send(type="page", names=self.names, idx=self.idx, generation=self.generation,
                      reset=self.page is None or self.page[2] != self.request, settings=settings)
            if self.mode == "pixel" and name and stamp is not None:
                self.render(name, size["cols"], max(1, size["rows"] - 1))
            self.page = key
            redraw = True
        if not redraw:
            return
        if self.mode == "cells":
            self.frame()
        elif self.drawn == self.generation and self.pixel_frame:
            self.paint()
            if self.answer:
                token, asked = self.answer
                error = self.pixel_error if asked == name else f"{asked} is not in the gallery"
                self.reply(token, "error " + error if error else "ok")
                self.answer = None


def run(gallery, mode):
    """Return None to use the standalone viewers when graphics or the guest backend is unavailable."""
    if not sys.stdin.isatty() or not sys.stdout.isatty() or os.environ.get("TMUX"):
        return None
    old = termios.tcgetattr(0)
    raw = termios.tcgetattr(0)
    raw[3] &= ~(termios.ECHO | termios.ICANON)
    raw[0] &= ~termios.IXON
    termios.tcsetattr(0, termios.TCSANOW, raw)
    live = events = None
    directory = tempfile.TemporaryDirectory(prefix="explain-")
    previous_interrupt = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        emit(PROBE + "\x1b[16t")
        pending = b""
        end = time.monotonic() + .25
        while time.monotonic() < end and not (KITTY_REPLY.search(pending) and CELL_REPLY.search(pending)):
            if select.select([0], [], [], max(0, end - time.monotonic()))[0]:
                data = os.read(0, 4096)
                if not data:
                    return 0
                pending += data
        kitty, cells = KITTY_REPLY.search(pending), CELL_REPLY.search(pending)
        if not kitty or kitty[1] != b"OK" or not cells:
            return None
        cell = int(cells[2]), int(cells[1])
        pending = CELL_REPLY.sub(b"", KITTY_REPLY.sub(b"", pending))
        live = Resident(gallery, mode, directory.name, cell)
        os.environ["EXPLAIN_PANE_NEXT"] = "pixel"
        emit("\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[?1000h\x1b[?1006h\x1b[2J")
        if mode == "pixel":
            emit("\x1b[?1003h")
        events = viewer.ViewerWatch(gallery)
        watch = config.Watch()
        appearance = config.load()[0]
        live.load_resume()
        live.poll()
        live.apply_resume()
        live.update(True)
        if pending and not live.feed(pending):
            return 0
        while True:
            ready, resized = events.events(0, live.proc.stdout)
            if resized:
                live.screen = None
            redraw = resized and live.mode == "cells"
            if live.pixel_frame is None and time.monotonic() - live.started > renderer.get("pixel").start:
                raise BrokenPipeError("Pixel frame host did not start")
            if live.proc.stdout in ready:
                redraw |= live.receive()
            if 0 in ready:
                was_cells = live.mode == "cells"
                data = os.read(0, 4096)
                if not data or not live.feed(data):
                    return 0
                redraw |= was_cells or live.mode == "cells"
            changed = watch.changed()
            if changed:
                updated = config.load()[0]
                changed = any(updated[k] != appearance[k] for k in ("colors", "pixel"))
                appearance = updated
                if changed:
                    live.reload()
            live.update(redraw, changed)
            if live.save_mode:
                renderer.save(live.mode)
                live.save_mode = False
    except KeyboardInterrupt:
        return 0
    except (BrokenPipeError, FileNotFoundError):
        if live:
            from pane import _write
            if not live.answer:
                _write(live.p("resume"), f"{live.current() or ''}\n{live.request or ''}\n")
        return None
    finally:
        if events:
            events.close()
        if live:
            try:
                live.proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                live.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                live.proc.terminate()
                live.proc.wait()
            emit(DELETE + "\x1b[?1003l\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?7h\x1b[0m\x1b[?1049l")
        directory.cleanup()
        signal.signal(signal.SIGINT, previous_interrupt)
        termios.tcsetattr(0, termios.TCSANOW, old)
