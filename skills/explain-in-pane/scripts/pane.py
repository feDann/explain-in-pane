#!/usr/bin/env python3
"""The explain pane's process: runs a viewer, and the next renderer's when `r` asks for it.

Usage: pane.py GALLERY_DIR RENDERER      (show.py starts it inside a multiplexer pane)

pane.py starts the viewer with $EXPLAIN_PANE_NEXT set to the renderer `r` swaps to (empty when
no other one is installed). A viewer asks for the swap by writing `switch` and `resume` (the page
it was on) in the gallery and exiting. pane.py then starts the renderer named in `switch-to`,
which show.py writes when the agent asks for one, or else the next one, and remembers it
(renderer.py). Once a viewer exits without asking, pane.py exits with its status and the pane
closes. While it runs, `pane.pid` holds its pid and `renderer` the renderer on screen.
The protocol is in references/viewers.md.
"""
import os
import signal
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import renderer as rd  # noqa: E402

NEXT = "EXPLAIN_PANE_NEXT"     # tells a viewer what `r` swaps to; unset outside pane.py


def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _take(path):
    """The file's text, and the file removed; None when there is none."""
    try:
        with open(path) as f:
            text = f.read().strip()
        os.remove(path)
        return text
    except FileNotFoundError:
        return None


def run(gallery, name, argv=rd.viewer_argv):
    p = lambda n: os.path.join(gallery, n)  # noqa: E731
    _take(p("switch"))
    _take(p("switch-to"))
    while True:
        if not rd.available(name):
            name = rd.DEFAULT
        _write(p("renderer"), name + "\n")
        env = dict(os.environ, **{NEXT: rd.after(name) or ""})
        code = subprocess.call(argv(name, gallery), env=env)
        asked, to = _take(p("switch")), _take(p("switch-to"))
        wanted = to if rd.available(to) else rd.after(name)
        if asked is None or wanted is None:
            return code
        name = wanted
        rd.save(name)


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in rd.names() or not os.path.isdir(sys.argv[1]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    gallery = os.path.abspath(sys.argv[1])
    pidfile = os.path.join(gallery, "pane.pid")
    _write(pidfile, f"{os.getpid()}\n")

    def stop(*_):
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    # Ctrl-C is the viewer's to handle. A handler rather than SIG_IGN, which the viewer would
    # inherit: handlers are reset when the viewer starts.
    signal.signal(signal.SIGINT, lambda *_: None)
    try:
        name = sys.argv[2]
        if rd.after("cells") == "pixel" and rd.after("pixel") == "cells" and name in ("pixel", "cells"):
            import resident
            _take(os.path.join(gallery, "switch"))
            _take(os.path.join(gallery, "switch-to"))
            _write(os.path.join(gallery, "renderer"), name + "\n")
            result = resident.run(gallery, name)
            if result is not None:
                return result
            with open(os.path.join(gallery, "renderer")) as f:
                name = f.read().strip()
        return run(gallery, name)
    finally:
        try:
            with open(pidfile) as f:
                if f.read().strip() == str(os.getpid()):
                    os.remove(pidfile)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    sys.exit(main())
