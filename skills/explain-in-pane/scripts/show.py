#!/usr/bin/env python3
"""Show pages in this agent session's explain pane, a pane beside the agent's pane in Rex or herdr.

Usage:
  show.py <<'EOF'              Markdown pages from stdin, each starting with '# Title' (SKILL.md)
  show.py FILE.md|FILE.py ...  pages from files; a .py file is a textkit diagram (render(cols, rows))
  show.py --plain [--cols N,M] [FILE ...]   print the pages as plain text; no multiplexer needed
  show.py --keys TEXT          type TEXT in the open explain pane, as the user would: `l` is the
                               next page, `h` the previous, `j` and `k` scroll
  show.py --read               print what the open explain pane shows (cells renderer only)
  show.py --renderer NAME ...  draw with this renderer from now on: one of renderer.py's
                               REGISTRY (cells, and pixel, the experimental PixelGUI viewer in
                               ../pixel). It is remembered, and an open pane switches to it.

A page whose title is already in the pane replaces it where it is; the first page given is
shown. Once the pane is closed its pages are forgotten: the next call opens a new pane with
only the pages it gives. Prints nothing on success, except layout warnings worth fixing.

The session is the pane this runs from, in the multiplexer mux.py finds it in (Rex or herdr,
whichever holds this process: neither is the default). Its gallery is $TMPDIR/explain-in-pane/<multiplexer>-<pane id>/ and remembers the
explain pane by id, so a pane of the same name elsewhere is never touched. With no explain pane in
the agent pane's tab, it splits the agent pane to the right (half, focus stays) and starts pane.py
there, which runs the remembered renderer's viewer and swaps it when `r` is pressed in the pane.

Exit: 0 shown | 2 usage | 3 cannot identify the agent pane | 4 no explain pane is open (--keys, --read)
      5 a page cannot be drawn (nothing shown) | 7 a multiplexer command failed
      6 the viewer did not draw within the renderer's start time (10 s, 20 s for pixel)
"""
from collections import Counter
from contextlib import closing
import os
import re
import subprocess
import sys
import time
import traceback

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
from gallerywatch import GalleryWatch, write  # noqa: E402
import mdview  # noqa: E402
import mux as mx  # noqa: E402
import renderer as rd  # noqa: E402
import textkit as tk  # noqa: E402

WIDTHS = (80, 120, 200)          # every page is laid out at these widths before it is shown


def slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "page"


def collect(args, text):
    """[(name, title, content, page or None, path or None)] in the order given."""
    items = []
    sources = [("<stdin>", text)] if text is not None else []
    for f in args:
        if not os.path.isfile(f):
            raise SystemExit(f"no such file: {f}") from None
        if f.endswith(".py"):
            items.append((os.path.basename(f), None, None, None, f))
        else:
            with open(f) as fh:
                sources.append((f, fh.read()))
    for src, body in sources:
        for page in mdview.pages(body):
            title, lines, n = page
            content = "\n".join([f"# {title}"] + [raw for _, raw in lines]) + "\n"
            items.append((slug(title) + ".md", title, content, page, src))
    return items


def check(items):
    """Lay out every page at WIDTHS. Returns (errors, warnings) as printable lines."""
    errors, warnings = [], []
    for name, title, content, page, path in items:
        try:
            if page is None:
                mod = tk.load(path)
                for w in WIDTHS:
                    cv = mod.render(w, 40)
                    warnings += [f"{name} at {w} columns: {m}" for m in cv.warnings[:5]]
            else:
                seen = {}
                for w in WIDTHS:
                    for ln, msg in mdview.render(page, w).notes:
                        seen.setdefault((ln, msg.replace(f"at {w} columns", "at N columns")),
                                        []).append(w)
                for (ln, msg), ws in sorted(seen.items()):
                    where = "" if len(ws) == len(WIDTHS) else f" (at {', '.join(map(str, ws))} columns)"
                    warnings.append(f"{title!r} line {ln}: {msg}{where}")
        except mdview.MdError as e:
            errors.append(f"{title!r} {e}")
        except Exception:
            errors.append(f"{name} does not render:\n{traceback.format_exc()}")
    return errors, warnings


def pane_alive(g):
    """Whether pane.py still runs for gallery `g`: the pane is open and its pages are on show."""
    try:
        with open(os.path.join(g, "pane.pid")) as f:
            pid = f.read().strip()
        r = subprocess.run(["ps", "-ww", "-p", pid, "-o", "command="], capture_output=True,
                           text=True)
        return f"pane.py {g}" in r.stdout
    except (FileNotFoundError, ValueError):
        return False


def on_screen(g):
    """The renderer pane.py runs now."""
    try:
        with open(os.path.join(g, "renderer")) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def clear(g):
    """Forget the pages of earlier explanations, so a new viewer shows only the new ones."""
    for name in os.listdir(g):
        if name in ("order", "resume", "switch", "switch-to") or name.endswith((".md", ".py")):
            os.remove(os.path.join(g, name))


def gallery(mux, me):
    """The folder of the session whose agent runs in pane `me` of `mux`."""
    key = re.sub(r"[^A-Za-z0-9_-]", "_", f"{mux.name}-{me}")
    return os.path.join(os.environ.get("TMPDIR", "/tmp").rstrip("/") or "/tmp", "explain-in-pane",
                        key)


def remembered(g):
    """The explain pane's id as the gallery `g` has it, or ''."""
    try:
        with open(os.path.join(g, "pane")) as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def show(items, renderer, mux, me, switch=False):
    """Hand the pages to the pane's viewer, opening the pane with `renderer` when it is closed.
    `me` is the agent's pane in `mux`. With `switch`, an open pane that runs another renderer is
    told to swap to it (`r`)."""
    g = gallery(mux, me)
    my_window = mux.window_of(me)
    if my_window is None:
        raise mx.MuxError("the agent pane is no longer in a window")
    os.makedirs(g, exist_ok=True)
    pane = remembered(g)
    if pane and mux.window_of(pane) != my_window:
        pane = ""
    alive = bool(pane) and pane_alive(g)
    if pane and not alive:                # a pane that is open but not running the viewer
        mux.close(pane)
        pane = ""
    if not alive:                         # the pane was closed: start from these pages only
        clear(g)

    try:
        with open(os.path.join(g, "order")) as f:
            order = f.read().split()
    except FileNotFoundError:
        order = []
    known = set(order)
    previous = len(order)
    for name, title, content, page, path in items:
        if page is None:
            with open(path) as f:
                content = f.read()
        elif name in known:
            # Keep the viewer's layouts when re-showing identical Markdown. A Python
            # drawing may depend on other inputs, so always publish it again.
            try:
                with open(os.path.join(g, name), "rb") as f:
                    if f.read() == content.encode():
                        continue
            except FileNotFoundError:
                pass
        write(os.path.join(g, name), content)
        if name not in known:
            order.append(name)
            known.add(name)
    if len(order) != previous:
        write(os.path.join(g, "order"), "\n".join(order) + "\n")

    if alive and switch and on_screen(g) not in ("", renderer):
        # The viewer quits on `r`, and pane.py starts the renderer in `switch-to` instead of
        # the next one. Ask for the page only once it runs, so the old viewer never starts on
        # a request it would quit in the middle of.
        write(os.path.join(g, "switch-to"), renderer + "\n")
        mux.send_keys(pane, "r")
        with closing(GalleryWatch(g)) as watch:
            watch.until(lambda: on_screen(g) == renderer, 5)
        try:
            os.remove(os.path.join(g, "switch-to"))   # still there: the viewer did not swap
        except FileNotFoundError:
            pass
    token = f"{os.getpid()}-{time.time_ns()}"
    write(os.path.join(g, "focus"), f"{items[0][0]} {token}\n")
    if not alive:
        pane = mux.open(me, rd.pane_argv(renderer, g), "explain")
        write(os.path.join(g, "pane"), pane + "\n")
    wait = rd.start_time(renderer, on_screen(g))

    def reply():
        try:
            with open(os.path.join(g, "shown")) as f:
                status = f.read().strip()
        except FileNotFoundError:
            return None
        if status.startswith(token + " "):
            return status[len(token) + 1:]

    with closing(GalleryWatch(g)) as watch:
        status = watch.until(reply, wait)
    if status:
        if status == "ok":
            return 0
        print(f"viewer: {status}", file=sys.stderr)
        return 5
    print(f"the viewer in pane {pane} did not draw {items[0][0]} within {wait:g} s",
          file=sys.stderr)
    return 6


def where():
    """(the multiplexer, the agent's pane), or None after saying why there is no pane to draw in."""
    try:
        found = mx.detect(os.environ)
        if found:
            mux, pane = found
            return mux, mux.resolve_anchor(pane)
    except mx.MuxError as e:
        print(f"{e}: answer in text, or print the drawing with show.py --plain", file=sys.stderr)
        return None
    print(f"not inside a terminal multiplexer ({', '.join(mx.names())}): answer in text, or "
          "print the drawing with show.py --plain", file=sys.stderr)
    return None


def drive(keys):
    """`--keys`: type `keys` in the open explain pane. `--read` (keys is None): print its screen."""
    found = where()
    if found is None:
        return 3
    mux, me = found
    try:
        pane = remembered(gallery(mux, me))
        window = mux.window_of(me)
        if not pane or window is None or mux.window_of(pane) != window:
            print("no explain pane is open: show a page first", file=sys.stderr)
            return 4
        if keys is None:
            sys.stdout.write(mux.read(pane))
        else:
            mux.send_keys(pane, keys)
    except mx.MuxError as e:
        print(e, file=sys.stderr)
        return 7
    return 0


def main(argv):
    plain, widths, files, renderer, keys, read = False, [100], [], None, None, False
    it = iter(argv)
    for a in it:
        if a == "--plain":
            plain = True
        elif a == "--keys":
            keys = next(it, "")
        elif a == "--read":
            read = True
        elif a == "--cols":
            widths = [int(c) for c in next(it, "100").split(",")]
        elif a == "--renderer":
            renderer = next(it, "")
        elif a in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        elif a.startswith("-") and a != "-":
            print(f"unknown option {a}\n\n{__doc__.strip()}", file=sys.stderr)
            return 2
        else:
            files.append(a)
    if keys is not None or read:
        if keys == "" or (keys is not None and read) or plain or renderer is not None or files:
            print("--keys TEXT and --read each stand alone", file=sys.stderr)
            return 2
        return drive(keys)
    if renderer is not None and renderer not in rd.names():
        print(f"--renderer is one of {', '.join(rd.names())}, not {renderer!r}",
              file=sys.stderr)
        return 2
    text = None
    if not files or "-" in files:
        if sys.stdin.isatty():
            print(__doc__.strip(), file=sys.stderr)
            return 2
        text = sys.stdin.read()
        files = [f for f in files if f != "-"]
    try:
        items = collect(files, text)
    except mdview.MdError as e:
        print(e, file=sys.stderr)
        return 5
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 2
    if plain:
        for name, title, content, page, path in items:
            if page is None:
                mod = tk.load(path)
                for w in widths:
                    cv = mod.render(w, 40)
                    print(f"== {tk.title_of(mod, path)} · {w} cols\n{cv.plain()}")
            else:
                print(mdview.preview(content, widths))
        return 0
    errors, warnings = check(items)
    if errors:
        print("nothing shown:\n" + "\n".join(errors), file=sys.stderr)
        return 5
    found = where()
    if found is None:
        return 3
    switch = renderer is not None
    if renderer is None:
        renderer = rd.saved()
    elif not rd.available(renderer):
        how = rd.get(renderer).install
        warnings.append(f"the {renderer} renderer is not installed{f' ({how})' if how else ''}: "
                        f"drawn with {rd.DEFAULT}")
        renderer = rd.DEFAULT
    else:
        rd.save(renderer)
    titles = Counter(t for _, t, *_ in items if t)
    dup = sorted(t for t, count in titles.items() if count > 1)
    warnings += [f"two pages are titled {t!r}: the last one is kept" for t in dup]
    try:
        code = show(items, renderer, *found, switch)
    except mx.MuxError as e:
        print(e, file=sys.stderr)
        return 7
    if warnings and code == 0:
        print("shown, with layout warnings:\n" + "\n".join("  " + w for w in warnings),
              file=sys.stderr)
    unused = config.load()[1] + list(filter(None, [rd.saved_problem()]))
    if unused and code == 0:
        print(f"settings in {config.path()} that are not used (scripts/config.py lists them "
              "all):\n" + "\n".join("  " + w for w in unused), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
