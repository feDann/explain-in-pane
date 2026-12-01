#!/usr/bin/env python3
"""The user's settings for the explain pane, in one file: $XDG_CONFIG_HOME/explain-in-pane/config.ini
(~/.config/... when the variable is unset).

    config.py           the file's path, every setting in effect, and what in the file is not used
    config.py --init    write the file with every setting commented out, when there is none
    config.py --json    the settings as JSON, fonts found as files: what a viewer reads

[pane] holds the renderer, which `r` and `show.py --renderer` write. [colors] is what textkit,
mdview and every viewer draw with. A renderer's own settings go in a section named after it:
[pixel] has the PixelGUI viewer's fonts and sizes. Every setting is optional, and a value that
cannot be used keeps the default, with a warning here and from show.py. The viewers read the
file again when it changes.
"""
from contextlib import contextmanager, suppress
import configparser
import difflib
import fcntl
import json
import os
import re
import sys
import tempfile

# (section, key, default, kind, comment written above it in a new file)
SCHEMA = (
    ("pane", "renderer", "cells", "name",
     "The renderer: cells, or pixel (PixelGUI, once installed). `r` in the pane and\n"
     "show.py --renderer change it."),
    ("pane", "theme", "dark", "name",
     "Colour theme for both renderers: dark, light, or a name from [theme.NAME]."),
    ("colors", "background", "#1e1f24", "color",
     "A colour is #rrggbb, #rgb, or the name of another colour in this section.\n"
     "The page, its text, secondary text and arrows, notes and tree lines:"),
    ("colors", "text", "#e6e6e6", "color", ""),
    ("colors", "muted", "#9aa0aa", "color", ""),
    ("colors", "grey", "#7a7f8a", "color", ""),
    ("colors", "panel", "#2a2c35", "color", "Boxes and the footer, table cells and code, rules and lifelines:"),
    ("colors", "cell", "#262830", "color", ""),
    ("colors", "rule", "#4a4e58", "color", ""),
    ("colors", "accent", "cyan", "color", "Box outlines, the footer's keys, and PixelGUI's heading numbers:"),
    ("colors", "red", "#ff5c5c", "color",
     "The colours {name: text} gives, which flows, sequences and trees take too:"),
    ("colors", "green", "#6fd08c", "color", ""),
    ("colors", "orange", "#f8961e", "color", ""),
    ("colors", "yellow", "#f9c74f", "color", ""),
    ("colors", "cyan", "#4cc9f0", "color", ""),
    ("colors", "blue", "#a0c4ff", "color", ""),
    ("colors", "purple", "#c77dff", "color", ""),
    ("colors", "lime", "#90be6d", "color", ""),
    ("colors", "teal", "#43aa8b", "color", ""),
    ("colors", "pink", "#f28482", "color", ""),
    ("colors", "series", "cyan, yellow, lime, purple, orange, teal, pink, blue", "series",
     "The colours bar segments take, in order:"),
    ("pixel", "font", "", "font",
     "The PixelGUI renderer only. A font is a family installed on this computer, or a .ttf,\n"
     ".otf or .ttc file; empty is the bundled one. Titles, headings and text (Inter):"),
    ("pixel", "mono-font", "", "font", "Code and the labels in drawings, monospaced (JetBrains Mono):"),
    ("pixel", "text-scale", "1", "scale",
     "Sizes, 0.5 to 3 times the default, which follows the terminal's font size.\n"
     "Titles, headings and text:"),
    ("pixel", "drawing-scale", "1", "scale", "Drawings and code (larger ones get fewer columns):"),
)
SECTIONS = list(dict.fromkeys(s for s, *_ in SCHEMA))
KEYS = {s: [k for s2, k, *_ in SCHEMA if s2 == s] for s in SECTIONS}
DEFAULTS = {(s, k): d for s, k, d, *_ in SCHEMA}
BUILTIN = {k: d for s, k, d, kind, _ in SCHEMA if kind == "color" and d.startswith("#")}
BUILTIN["accent"] = BUILTIN["cyan"]                 # what is left when names go round in a circle
THEMES = {
    "dark": {},
    "light": {
        "background": "#faf8f3", "text": "#252932", "muted": "#505969", "grey": "#626976",
        "panel": "#e9e6de", "cell": "#f2efe8", "rule": "#89919c",
        "red": "#a52d36", "green": "#27653f", "orange": "#974600", "yellow": "#735700",
        "cyan": "#00677c", "blue": "#245aa1", "purple": "#783e94", "lime": "#49651c",
        "teal": "#006958", "pink": "#993865",
    },
}
ALIASES = {"white": "text", "gray": "grey"}         # the other names {name: text} takes
HEX = re.compile(r"^#(?:[0-9a-f]{3}|[0-9a-f]{6})$")
SECTION = re.compile(r"^\s*\[\s*([^\]]+?)\s*\]\s*$")


def path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "explain-in-pane", "config.ini")


class Watch:
    """Tells a viewer when the file has changed since it last asked."""

    def __init__(self):
        self.stamp = self._stamp()

    @staticmethod
    def _stamp():
        try:
            st = os.stat(path())
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def changed(self):
        stamp = self._stamp()
        if stamp == self.stamp:
            return False
        self.stamp = stamp
        return True


# -- reading -------------------------------------------------------------------------------
def _read():
    """The file as {section: {key: raw value}}, and what could not be read."""
    cp = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=False,
                                   default_section="\0")
    problems = []
    try:
        cp.read(path(), encoding="utf-8")
    except configparser.MissingSectionHeaderError as e:
        problems.append(f"line {e.lineno}: a setting before any [section], so none are read")
        cp = configparser.ConfigParser(interpolation=None)
    except configparser.ParsingError as e:           # what parsed is kept
        problems += [f"line {n}: {line.strip()} is not `key = value`" for n, line in e.errors]
    except (configparser.Error, OSError, UnicodeDecodeError) as e:
        problems.append(f"cannot read it: {e}")
        cp = configparser.ConfigParser(interpolation=None)
    raw = {}
    for sec in cp.sections():
        for key, value in cp[sec].items():
            raw.setdefault(sec.lower(), {})[key] = (value or "").strip()
    if "renderer" not in raw.get("pane", {}):
        legacy = os.path.join(os.path.dirname(path()), "renderer")
        try:
            with open(legacy, encoding="utf-8") as f:
                raw.setdefault("pane", {})["renderer"] = f.read().strip()
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError) as e:
            problems.append(f"cannot read {legacy}: {e}")
    return raw, problems


def _colors(given, preset, warnings):
    """Every colour as #rrggbb, and series as a list of them."""
    out = {}

    def parse(v, stack):
        v = v.strip().lower()
        if HEX.match(v):
            return "#" + "".join(c * 2 for c in v[1:]) if len(v) == 4 else v
        name = ALIASES.get(v, v)
        if name in BUILTIN and name not in stack:
            return value(name, stack)
        return None

    def value(key, stack=()):
        if key not in out:
            stack += (key,)
            default = preset.get(key, DEFAULTS[("colors", key)])
            v = given.get(key, "")
            c = parse(v, stack) if v else None
            if v and c is None:
                why = ("names a colour that names it back" if ALIASES.get(v.lower(), v.lower())
                       in BUILTIN else "not #rrggbb, #rgb or the name of another colour")
                warnings.append(f"colors.{key} = {v}: {why}, so it is "
                                f"{default}")
            out[key] = c or parse(default, stack) or BUILTIN[key]
        return out[key]

    for key in BUILTIN:
        value(key)
    series = []
    for item in filter(None, (s.strip() for s in given.get("series", "").split(","))):
        c = parse(item, ("series",))
        if c:
            series.append(c)
        else:
            warnings.append(f"colors.series: {item} is not a colour, so it is left out")
    out["series"] = series or [parse(s, ("series",)) for s in DEFAULTS[("colors", "series")].split(", ")]
    return out


def _scale(name, v, default, warnings):
    try:
        f = float(v) if v else float(default)
    except ValueError:
        f = None
    if f is None or not 0.5 <= f <= 3:
        warnings.append(f"{name} = {v}: a number from 0.5 to 3, so it is {default}")
        return float(default)
    return f


def load():
    """({section: {key: value}}, warnings): every setting in SCHEMA, from the file where it can
    be used and the default elsewhere. Colours are #rrggbb, series a list of them, scales
    floats; fonts and the renderer are as written (renderer.py checks the renderer)."""
    raw, warnings = _read()
    for sec, keys in raw.items():
        valid_keys = KEYS.get(sec)
        if sec.startswith("theme.") and sec[6:]:
            valid_keys = KEYS["colors"]
        if valid_keys is None:
            warnings.append(f"[{sec}] is not a section; the sections are {', '.join(SECTIONS)}")
            continue
        for key in keys:
            if key not in valid_keys:
                near = difflib.get_close_matches(key, valid_keys, 1)
                warnings.append(f"{sec}.{key} is not a setting"
                                + (f": did you mean {near[0]}?" if near else ""))
    values = {sec: {} for sec in SECTIONS}
    for sec, key, default, kind, _ in SCHEMA:
        v = raw.get(sec, {}).get(key, "")
        if kind == "scale":
            values[sec][key] = _scale(f"{sec}.{key}", v, default, warnings)
        elif kind in ("name", "font"):
            values[sec][key] = v or default
    theme = values["pane"]["theme"].lower()
    section = "theme." + theme
    if theme not in THEMES and section not in raw:
        warnings.append(f"pane.theme = {theme}: unknown theme, using dark")
        theme, section = "dark", "theme.dark"
    values["pane"]["theme"] = theme
    palette = {**raw.get(section, {}), **raw.get("colors", {})}
    values["colors"] = _colors(palette, THEMES.get(theme, {}), warnings)
    return values, warnings


def value(section, key):
    return load()[0][section][key]


def colors():
    return load()[0]["colors"]


def for_viewers():
    """What `--json` prints: the settings, with [pixel]'s fonts found as files, the file's path
    to watch, and the warnings."""
    import fonts
    values, warnings = load()
    for key in ("font", "mono-font"):
        spec = values["pixel"][key]
        found, problem = fonts.find(spec, mono=key == "mono-font") if spec else (None, None)
        if problem:
            warnings.append(f"pixel.{key} = {spec}: {problem}"
                            + ("" if found else ", so it is the bundled font"))
        values["pixel"][key] = found
    return {"path": path(), **values, "warnings": warnings}


# -- writing -------------------------------------------------------------------------------
def template():
    """A new file: every setting commented out at its default, under what it does."""
    out = ["# Settings for the explain pane. Uncomment a line to change it: the pane picks the",
           "# change up as it runs. scripts/config.py prints what is in effect."]
    section = None
    for sec, key, default, kind, about in SCHEMA:
        if sec != section:
            out += ["", f"[{sec}]"]
            section = sec
        out += [f"# {line}" for line in about.splitlines()]
        out.append(f"# {key} = {default}".rstrip())
    return "\n".join(out) + "\n"


@contextmanager
def _write_lock():
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    # The config file is replaced on save. Lock a stable sibling across the whole edit.
    with open(path() + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write(text):
    tmp = tempfile.NamedTemporaryFile(dir=os.path.dirname(path()), mode="w", encoding="utf-8",
                                      delete=False)
    try:
        with tmp:
            tmp.write(text)
        os.replace(tmp.name, path())
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp.name)


def set_value(section, key, value):
    """Set one key, keeping every other line of the file as it is. A key commented out in the
    section is uncommented in place; a missing file starts from template()."""
    with _write_lock():
        _write(_edited_config(section, key, value))


def _edited_config(section, key, value):
    try:
        with open(path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = template().splitlines()
    active = re.compile(rf"^\s*{re.escape(key)}\s*=", re.I)
    commented = re.compile(rf"^\s*[#;]\s*{re.escape(key)}\s*=", re.I)
    cur, head, last, hit, ghost = None, None, None, None, None
    for i, line in enumerate(lines):
        m = SECTION.match(line)
        if m:
            cur = m.group(1).lower()
            if cur == section and head is None:
                head = last = i
            continue
        if cur != section or not line.strip():
            continue
        last = i
        if active.match(line):
            hit = i
        elif ghost is None and commented.match(line):
            ghost = i
    new = f"{key} = {value}"
    if hit is not None or ghost is not None:
        lines[hit if hit is not None else ghost] = new
    elif head is not None:
        lines.insert(last + 1, new)
    else:
        lines += ["", f"[{section}]", new] if lines else [f"[{section}]", new]
    return "\n".join(lines) + "\n"


# -- the command ---------------------------------------------------------------------------
def main(argv):
    if argv == ["--json"]:
        print(json.dumps(for_viewers()))
        return 0
    if argv == ["--init"]:
        with _write_lock():
            if os.path.exists(path()):
                print(f"{path()} exists; nothing written")
                return 0
            _write(template())
        print(f"wrote {path()}")
        return 0
    if argv:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    import renderer as rd
    settings = for_viewers()
    raw, _ = _read()
    warnings = settings["warnings"] + list(filter(None, [rd.saved_problem()]))
    print(path() + ("" if os.path.exists(path()) else "  (none yet: config.py --init writes one)"))
    for sec, key, default, kind, _ in SCHEMA:
        v = settings[sec][key]
        if kind == "series":
            v = ", ".join(v)
        elif kind == "font":
            v = v["family"] if v else "bundled"
        elif kind == "scale":
            v = f"{v:g}"
        mark = "" if raw.get(sec, {}).get(key) else "   (default)"
        print(f"  {sec}.{key} = {v}{mark}")
    if warnings:
        print("not used:\n" + "\n".join("  " + w for w in warnings))
    return 1 if warnings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
