#!/usr/bin/env python3
"""pixelbridge: lays a page out for the PixelGUI viewer (pixel/viewer.js), which starts it.

The viewer sets the type: titles, headings, paragraphs, lists, notes, tables and panels are
PixelGUI text that wraps to the pane. Flows, sequences, trees, bars and textkit drawings come
from mdview at the columns the viewer has room for: their lines, arrowheads, bars and fills
as geometry in cell units (see art()), and their labels as rows of styled monospace text.

One JSON request per line on stdin, one answer per line on stdout:

    {"id": 1, "path": "/gallery/page.md", "cols": 96, "rows": 40}
    {"id": 1, "plan": {"title": {...}, "blocks": [...]}}  or  {"id": 1, "error": "..."}

Styled text is {"text": str, "spans": [{"start", "end", "color", "background"?, "bold"}]}, with
start and end in UTF-8 bytes, as PixelGUI counts them. The colours are the user's, from
config.ini: when the file changes, the next request imports textkit and mdview again. The viewer
reads the rest of the settings itself (config.py --json).
"""
import importlib
import json
import os
import re
import sys
import traceback

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402
import mdview as md  # noqa: E402
import textkit as tk  # noqa: E402

NUMBERED = re.compile(r"^(\d+[.)])\s+(.*)$")


def rich(chars):
    """Styled characters (ch, fg, bg, bold) as text and byte spans; plain spaces join a run."""
    text, spans, pos = [], [], 0
    for ch, fg, bg, bold in chars:
        n = len(ch.encode())
        bg = None if bg in (None, tk.BG) else bg
        key = (fg, bg, bold)
        last = spans[-1] if spans else None
        if last and (last[2] == key or (ch == " " and bg is None and last[2][1] is None)):
            last[1] += n
        else:
            spans.append([pos, pos + n, key])
        text.append(ch)
        pos += n
    out = []
    for start, end, (fg, bg, bold) in spans:
        s = {"start": start, "end": end, "color": fg, "bold": bool(bold)}
        if bg:
            s["background"] = bg
        out.append(s)
    return {"text": "".join(text), "spans": out}


# Characters the viewer draws as geometry instead of glyphs, so lines join across rows.
LINES = dict(tk.DIRS)                                   # ─ │ ╭ ╮ ╰ ╯ ┼ ├ ┤ ┬ ┴: the sides they reach
LINES.update({"┃": "ud", "━": "lr", "┄": "lr", "╌": "lr", "┌": "rd", "┐": "ld", "└": "ur",
              "┘": "ul"})
STROKE = {"┃": "heavy", "━": "heavy", "┄": "dot", "╌": "dash"}
ROUND = set("╭╮╰╯")
HEADS = {"▶": "r", "◀": "l", "▼": "d", "▲": "u"}
STEM = {"r": "l", "l": "r", "d": "u", "u": "d"}         # the side the arrow's line comes from
BLOCKS = {ch: k / 8 for k, ch in enumerate(tk.EIGHTHS) if k}   # left part of the cell, filled


def _merge(spans):
    """Join touching intervals: {key: [[a, b], ...]} -> [[*key, a, b], ...]."""
    out = []
    for key, iv in spans.items():
        iv.sort()
        cur = list(iv[0])
        for a, b in iv[1:]:
            if a <= cur[1] + 1e-9:
                cur[1] = max(cur[1], b)
            else:
                out.append([*key, *cur])
                cur = [a, b]
        out.append([*key, *cur])
    return out


def _merge_rects(rects):
    """Join rectangles that touch along a row, then identical ones in consecutive rows."""
    rows = {}
    for x, y, w, h, c in sorted(rects, key=lambda r: (r[1], r[0])):
        run = rows.setdefault((y, h), [])
        if run and run[-1][4] == c and abs(run[-1][0] + run[-1][2] - x) < 1e-9:
            run[-1][2] += w
        else:
            run.append([x, y, w, h, c])
    flat, out = sorted((r for run in rows.values() for r in run), key=lambda r: (r[1], r[0])), []
    below = {}
    for r in flat:
        key = (r[0], r[2], r[4], r[1])               # the same columns and colour, ending at y
        prev = below.pop(key, None)
        if prev is not None:
            prev[3] += r[3]
        else:
            prev = r
            out.append(prev)
        below[(prev[0], prev[2], prev[4], prev[1] + prev[3])] = prev
    return out


def art(cv, height=None):
    """A canvas as geometry in cell units, under rows of styled text for what is left.

    hs [y, colour, stroke, x0, x1] and vs [x, colour, stroke, y0, y1] are lines through the
    middle of cells; corners [x, y, ch, colour] are rounded; heads [x, y, dir, colour]; diags
    [x, y, colour] for ╱; rects [x, y, w, h, colour] are backgrounds and block characters.
    """
    hs, vs, corners, heads, diags, rects, rows = {}, {}, [], [], [], [], []
    last = -1
    grid = cv.read_rows(height) if hasattr(cv, "read_rows") else cv.cells[:height]
    for y, r in enumerate(grid):
        out = []
        for x, (ch, fg, bg, bold) in enumerate(r):
            drawn = True
            if bg not in (None, tk.BG):
                rects.append([x, y, 1, 1, bg])
            if ch in LINES and ch in ROUND:
                corners.append([x, y, ch, fg])
            elif ch in LINES:
                st, sides = STROKE.get(ch, "solid"), LINES[ch]
                for side, (a, b) in (("l", (x, x + .5)), ("r", (x + .5, x + 1))):
                    if side in sides:
                        hs.setdefault((y, fg, st), []).append([a, b])
                for side, (a, b) in (("u", (y, y + .5)), ("d", (y + .5, y + 1))):
                    if side in sides:
                        vs.setdefault((x, fg, st), []).append([a, b])
            elif ch in HEADS:
                d = HEADS[ch]
                heads.append([x, y, d, fg])
                stem = STEM[d]
                if stem in "lr":
                    hs.setdefault((y, fg, "solid"), []).append([x, x + .5] if stem == "l" else [x + .5, x + 1])
                else:
                    vs.setdefault((x, fg, "solid"), []).append([y, y + .5] if stem == "u" else [y + .5, y + 1])
            elif ch in BLOCKS:
                rects.append([x, y, BLOCKS[ch], 1, fg])
            elif ch == "▀":
                rects.append([x, y, 1, .5, fg])
            elif ch == "▄":
                rects.append([x, y + .5, 1, .5, fg])
            elif ch == "╱":
                diags.append([x, y, fg])
            else:
                drawn = ch != " " or bg not in (None, tk.BG)
                out.append((ch, fg, None, bold))
                if drawn:
                    last = y
                continue
            out.append((" ", tk.FG, None, False))
            last = y
        while out and out[-1][0] == " ":
            out.pop()
        rows.append(rich(out))
    return {"k": "art", "cols": cv.w, "rows": rows[:last + 1], "hs": _merge(hs), "vs": _merge(vs),
            "corners": corners, "heads": heads, "diags": diags, "rects": _merge_rects(rects)}


def caption_color(b, chars):
    """The colour of a paragraph written as one {colour: ...} span, or None."""
    s = b.text.strip()
    if not (s.startswith("{") and s.endswith("}")):
        return None
    colors = {c[1] for c in chars if c[0] != " "}
    return colors.pop() if len(colors) == 1 and tk.FG not in colors else None


def plan_blocks(blocks, cols, notes):
    out = []
    for b in blocks:
        warn = md._warner(notes, b.line)
        k = b.kind
        if k == "h2":
            m = NUMBERED.match(b.text)
            num, text = (m.group(1), m.group(2)) if m else ("", b.text)
            out.append({"k": "h2", "num": num, "text": rich(md.inline(text, tk.FG, True, warn))})
        elif k == "h3":
            out.append({"k": "h3", "text": rich(md.inline(b.text, tk.MUTED, True, warn))})
        elif k == "p":
            chars = md.inline(b.text, tk.FG, False, warn)
            color = caption_color(b, chars)
            out.append({"k": "caption" if color else "p", "color": color, "text": rich(chars)})
        elif k == "li":
            mark = b.bullet if b.bullet[0].isdigit() else ("•" if b.level == 0 else "◦")
            out.append({"k": "li", "level": b.level, "mark": mark,
                        "text": rich(md.inline(b.text, tk.FG, False, warn))})
        elif k == "note":
            out.append({"k": "note", "text": rich(md.inline(b.text, tk.GREY, False, warn))})
        elif k == "hr":
            out.append({"k": "hr"})
        elif k == "code":
            out.append({"k": "code", "lines": b.body or [""]})
        elif k == "table":
            hs, cs, right = md.table_parts(b, warn)
            out.append({"k": "table", "head": [rich(c) for c in hs] if hs else None,
                        "rows": [[rich(c) for c in r] for r in cs], "right": right,
                        "widths": md.table_widths(hs, cs, cols)})
        elif k == "panels":
            side, pw, _, local = md.panels_layout(b, cols)
            notes.extend(local)
            panels = []
            for title, _, inner in b.panels:
                color = md.span_color(title) or tk.MUTED
                panels.append({"title": rich(md.inline(title, color, True)), "color": color,
                               "blocks": plan_blocks(inner, pw - 4, notes)})
            out.append({"k": "panels", "side": side, "pw": pw, "panels": panels})
        else:                                   # flow, seq, bars, tree: mdview draws them
            cv = tk.Canvas(cols)
            h = md.DRAW[k](cv, b, 0, 0, cols, notes)
            out.append(art(cv, h))
    return out


def plan(path, cols, rows):
    cols = max(20, int(cols))
    if path.endswith(".py"):
        mod = tk.load(path)
        title = tk.title_of(mod, path)
        blocks = [art(mod.render(cols, rows))]
        notes = []
    else:
        with open(path) as f:
            page = md.pages(f.read())[0]
        title, notes = page[0], []
        blocks = plan_blocks(md.parse(page[1]), cols, notes)
    return {"title": rich(md.inline(title, tk.FG, True)), "plain": md.plain(md.inline(title)),
            "blocks": blocks, "notes": sorted(set(notes))}


def main():
    settings = config.Watch()
    for line in sys.stdin:
        if not line.strip():
            continue
        if settings.changed():
            importlib.reload(tk)
            importlib.reload(md)
        req = json.loads(line)
        try:
            res = {"id": req["id"], "plan": plan(req["path"], req["cols"], req.get("rows", 40))}
        except Exception as e:                  # the viewer shows it in the pane
            res = {"id": req["id"], "error": f"{type(e).__name__}: {e}",
                   "trace": traceback.format_exc()}
        sys.stdout.write(json.dumps(res) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
