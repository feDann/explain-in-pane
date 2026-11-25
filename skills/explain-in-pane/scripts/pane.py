#!/usr/bin/env python3
"""The explain pane's process: runs a viewer, and starts the other one when `r` asks for it.

Usage: pane.py GALLERY_DIR cells|pixel      (show.py starts it inside a herdr pane)

A viewer asks for the swap by writing `switch` (the renderer to start) and `resume` (the page it
was on) in the gallery and exiting. pane.py remembers the new renderer (renderer.py), starts it,
and exits with the viewer's status once a viewer exits without asking: the pane then closes.
While it runs, `pane.pid` holds its pid and `renderer` the renderer on screen.
"""
import os
import signal
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import renderer as rd  # noqa: E402

SUPERVISED = "EXPLAIN_PANE_SUPERVISED"     # tells a viewer that `r` can swap it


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
    env = dict(os.environ, **{SUPERVISED: "1"})
    while True:
        if not rd.available(name):
            name = "cells"
        _write(p("renderer"), name + "\n")
        code = subprocess.call(argv(name, gallery), env=env)
        wanted = _take(p("switch"))
        if wanted not in rd.RENDERERS or not rd.available(wanted):
            return code
        name = wanted
        rd.save(name)


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in rd.RENDERERS or not os.path.isdir(sys.argv[1]):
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
        return run(gallery, sys.argv[2])
    finally:
        try:
            with open(pidfile) as f:
                if f.read().strip() == str(os.getpid()):
                    os.remove(pidfile)
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    sys.exit(main())
