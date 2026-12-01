"""Find the files of a font family installed on this computer, for the PixelGUI renderer. It loads
fonts only from files, and draws any family it was given no file for in its bundled font.

    find("Georgia")                    -> ({"family": "Georgia", "faces": [{"src", "weight"}]}, None)
    find("~/fonts/Mono.ttf", mono=True) -> that one file, and a problem when it is not monospaced
    find("Gerogia")                    -> (None, "no installed family is called ... (closest: ...)")

The faces are the family's upright styles, one per weight: nothing in the pane is drawn in
italic. A .ttc collection counts as its first font, the one PixelGUI loads from it.
"""
import difflib
import os
import struct
import sys

EXT = (".ttf", ".otf", ".ttc")


def dirs():
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return [os.path.join(home, "Library", "Fonts"), "/Library/Fonts", "/System/Library/Fonts",
                "/Network/Library/Fonts"]
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return [os.path.join(data, "fonts"), os.path.join(home, ".fonts"), "/usr/local/share/fonts",
            "/usr/share/fonts"]


def _files():
    seen = set()
    for top in dirs():
        for root, _, names in os.walk(top):
            for n in sorted(names):
                p = os.path.join(root, n)
                if n.lower().endswith(EXT) and os.path.realpath(p) not in seen:
                    seen.add(os.path.realpath(p))
                    yield p


def _names(data):
    """The family (1, 16) and style (2, 17) names in a `name` table, English where it has them."""
    best = {}
    if len(data) < 6:
        return best
    count, start = struct.unpack(">HH", data[2:6])
    for i in range(count):
        o = 6 + 12 * i
        if o + 12 > len(data):
            break
        pid, eid, lang, nid, ln, off = struct.unpack(">6H", data[o:o + 12])
        if nid not in (1, 2, 16, 17):
            continue
        raw = data[start + off:start + off + ln]
        if pid in (0, 3):
            text, rank = raw.decode("utf-16-be", "replace"), 0 if pid == 0 or lang == 0x409 else 2
        elif pid == 1 and eid == 0:
            text, rank = raw.decode("mac_roman", "replace"), 1 if lang == 0 else 3
        else:
            continue
        if text.strip() and (nid not in best or rank < best[nid][0]):
            best[nid] = (rank, text.strip())
    return {k: v for k, (_, v) in best.items()}


def info(path):
    """{"family", "families", "style", "weight", "italic", "mono"} of a font file, or None when it
    is not one. `families` holds every family name it answers to (typographic and legacy)."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] == b"ttcf":                  # a collection: its first font
                f.seek(struct.unpack(">I", f.read(4))[0])
                head = f.read(12)
            if len(head) < 12 or head[:4] not in (b"\0\1\0\0", b"OTTO", b"true"):
                return None
            n = struct.unpack(">H", head[4:6])[0]
            rec = f.read(16 * n)
            tables = {rec[i:i + 4]: struct.unpack(">II", rec[i + 8:i + 16])
                      for i in range(0, len(rec) - 15, 16)}

            def table(tag):
                if tag not in tables:
                    return b""
                f.seek(tables[tag][0])
                return f.read(tables[tag][1])

            names, os2, post = _names(table(b"name")), table(b"OS/2"), table(b"post")
    except (OSError, struct.error):
        return None
    family = names.get(16) or names.get(1)
    if not family:
        return None
    style = names.get(17) or names.get(2) or ""
    weight = struct.unpack(">H", os2[4:6])[0] if len(os2) >= 6 else 400
    if 1 <= weight <= 9:                             # an old font on the 1 to 9 scale
        weight *= 100
    selection = struct.unpack(">H", os2[62:64])[0] if len(os2) >= 64 else 0
    return {"family": family, "families": {names[k] for k in (1, 16) if k in names},
            "style": style, "weight": weight or 400,
            "italic": bool(selection & 1) or any(w in style.lower() for w in ("italic", "oblique")),
            "mono": len(post) >= 16 and struct.unpack(">I", post[12:16])[0] != 0}


def _norm(s):
    return " ".join(s.casefold().split())


def _faces(found):
    """One face per weight, the plainest style name first ("Bold" over "Bold Display")."""
    out = {}
    for path, i in sorted(found, key=lambda f: (f[1]["weight"], len(f[1]["style"]), f[0])):
        out.setdefault(i["weight"], {"src": path, "weight": i["weight"]})
    return list(out.values())


def find(spec, mono=False):
    """(font, problem) for a family name or a font file. font is {"family", "faces"} or None."""
    spec = spec.strip()
    if os.sep in spec or spec.lower().endswith(EXT):
        path = os.path.abspath(os.path.expanduser(spec))
        i = info(path) if os.path.isfile(path) else None
        if i is None:
            return None, ("not a font file" if os.path.exists(path) else "no such file")
        return ({"family": i["family"], "faces": [{"src": path, "weight": i["weight"]}]},
                "not monospaced: drawings will not line up" if mono and not i["mono"] else None)
    want, families, found = _norm(spec), set(), []
    for path in _files():
        i = info(path)
        if i is None:
            continue
        families |= i["families"]
        if not i["italic"] and want in {_norm(f) for f in i["families"]}:
            found.append((path, i))
    if not found:
        near = difflib.get_close_matches(spec, sorted(f for f in families if f[0] != "."), 3, 0.6)
        return None, (f"no installed family is called {spec!r}"
                      + (f" (closest: {', '.join(near)})" if near else ""))
    name = next(f for f in found[0][1]["families"] if _norm(f) == want)
    problem = None
    if mono and not all(i["mono"] for _, i in found):
        problem = "not monospaced: drawings will not line up"
    return {"family": name, "faces": _faces(found)}, problem
