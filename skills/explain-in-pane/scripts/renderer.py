"""The renderers that can draw the explain pane, and the one the user chose.

A renderer is a viewer program that follows references/viewers.md, plus its entry in REGISTRY.
show.py, pane.py and the tests know renderers only through REGISTRY, and the viewers know none
of them: pane.py tells a viewer the name `r` swaps to. `r` goes through REGISTRY in order,
skipping the renderers that are not installed.

The choice is remembered as `renderer` in [pane] of the user's config.ini (config.py): `r` in
the pane and `show.py --renderer NAME` write it, and every pane opened after reads it. A renderer
that is not installed counts as DEFAULT, whatever the file says. A renderer's own settings go in
a section named after it, in config.py's SCHEMA.
"""
import os
import shlex
import sys
from dataclasses import dataclass
from typing import Callable, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402


@dataclass(frozen=True)
class Renderer:
    name: str                             # for --renderer, config.ini and the footer
    command: Callable[[str], List[str]]   # the argv that runs the viewer on a gallery folder
    needs: Tuple[str, ...] = ()           # files that exist once it is installed
    install: str = ""                     # how to install it, for messages
    start: float = 10.0                   # seconds show.py waits for its first page

    def installed(self):
        return all(os.path.exists(f) for f in self.needs)


PIXEL_DIR = os.path.join(SKILL, "pixel")
PIXEL_BIN = os.path.join(PIXEL_DIR, "node_modules", ".bin", "pixel")

REGISTRY = (
    Renderer("cells", lambda g: [sys.executable, os.path.join(HERE, "viewer.py"), g]),
    Renderer("pixel", lambda g: [PIXEL_BIN, os.path.join(PIXEL_DIR, "viewer.js"), "--", g],
             needs=(PIXEL_BIN,), install=f"npm install in {PIXEL_DIR}",
             start=20.0),                 # Electron starts slower
)
DEFAULT = "cells"                         # needs nothing, so it is always installed


def names():
    return [r.name for r in REGISTRY]


def get(name):
    """The entry called `name`, or None."""
    return next((r for r in REGISTRY if r.name == name), None)


def available(name):
    r = get(name)
    return r is not None and r.installed()


def after(name):
    """The installed renderer `r` swaps `name` for: the next one in REGISTRY, wrapping round.
    None when no other renderer is installed."""
    order = names()
    i = order.index(name) if name in order else -1
    return next((n for n in order[i + 1:] + order[:i + 1] if n != name and available(n)), None)


def start_time(*renderers):
    """Seconds to wait for a first page while any of `renderers` may be starting."""
    return max([r.start for r in map(get, renderers) if r] or [get(DEFAULT).start])


def saved():
    """The remembered renderer, or DEFAULT."""
    name = config.value("pane", "renderer")
    return name if available(name) else DEFAULT


def save(name):
    config.set_value("pane", "renderer", name)


def saved_problem():
    """Why the renderer config.ini names is not the one used, or None."""
    name = config.value("pane", "renderer")
    if name not in names():
        return f"pane.renderer = {name}: one of {', '.join(names())}, so it is {DEFAULT}"
    if not available(name):
        return f"pane.renderer = {name}: not installed ({get(name).install}), so it is {DEFAULT}"
    return None


def viewer_argv(name, gallery):
    return get(name).command(gallery)


def pane_command(name, gallery):
    """The shell line that runs the pane: pane.py, which starts the viewer and swaps it on `r`."""
    return (f"exec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, 'pane.py'))} "
            f"{shlex.quote(gallery)} {shlex.quote(name)}")
