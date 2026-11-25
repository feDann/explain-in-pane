"""Which viewer draws the explain pane: `cells` (viewer.py, the default) or `pixel` (PixelGUI).

The choice is remembered in $XDG_CONFIG_HOME/explain-in-pane/renderer (~/.config/... when the
variable is unset): `r` in the pane and `show.py --renderer NAME` write it, and every pane opened
after reads it. A missing PixelGUI install means cells, whatever the file says.
"""
import os
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PIXEL_DIR = os.path.join(os.path.dirname(HERE), "pixel")
PIXEL_BIN = os.path.join(PIXEL_DIR, "node_modules", ".bin", "pixel")
RENDERERS = ("cells", "pixel")
OTHER = {"cells": "pixel", "pixel": "cells"}


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "explain-in-pane", "renderer")


def pixel_installed():
    return os.path.exists(PIXEL_BIN)


def available(name):
    return name == "cells" or (name == "pixel" and pixel_installed())


def saved():
    """The remembered renderer, or cells."""
    try:
        with open(config_path()) as f:
            name = f.read().strip()
    except OSError:
        return "cells"
    return name if name in RENDERERS and available(name) else "cells"


def save(name):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(name + "\n")
    os.replace(tmp, path)


def viewer_argv(name, gallery):
    if name == "pixel":
        return [PIXEL_BIN, os.path.join(PIXEL_DIR, "viewer.js"), "--", gallery]
    return [sys.executable, os.path.join(HERE, "viewer.py"), gallery]


def pane_command(name, gallery):
    """The shell line that runs the pane: pane.py, which starts the viewer and swaps it on `r`."""
    return (f"exec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, 'pane.py'))} "
            f"{shlex.quote(gallery)} {name}")
