# Writing a viewer

A renderer is a viewer program plus one entry in `REGISTRY` in `scripts/renderer.py`. The viewer
can be written in any language. `show.py` and `pane.py` talk to it only through files in the
gallery folder and one environment variable, and run it from its entry. Nothing else in the
skill names a renderer. The two that exist are `cells` (`scripts/viewer.py`) and `pixel`
(`pixel/viewer.js`).


When both built-in renderers are installed and the terminal answers Kitty graphics and cell-size
queries, `pane.py` keeps both page layouts ready. The cells viewer owns the gallery and keyboard.
Pixel runs as a native Node guest and supplies a complete graphics frame whenever its view changes.
Pressing `r` paints the cached destination frame. The first Pixel frame still needs initialization.
The standalone handoff below also supports other renderers, tmux and terminals without Kitty graphics.

## Contents

- Registering it
- What a viewer does
- The gallery files
- Settings
- Laying pages out
- Checking it

## Registering it

```python
Renderer("sixel", lambda g: [os.path.join(SKILL, "sixel", "viewer"), g],
         needs=(os.path.join(SKILL, "sixel", "viewer"),),
         install="make in sixel/", start=10.0),
```

| Field | Is |
|---|---|
| `name` | What `show.py --renderer`, `renderer` in `config.ini` and the footer's `r <name>` say. |
| `command(gallery)` | The argv that runs the viewer on a gallery folder, in the pane's terminal. |
| `needs` | Files that exist once it is installed. A renderer that is not installed is skipped by `r` and replaced by `DEFAULT` everywhere else. |
| `install` | How to install it, for the warning `show.py --renderer` prints without it. |
| `start` | Seconds `show.py` waits for the first page after starting it (exit 6 after that). |

The order of `REGISTRY` is the order `r` goes through. `DEFAULT` (`cells`) needs nothing, so a
pane always has a renderer. Settings of its own, such as fonts, go in a section named after it
in `SCHEMA` in `scripts/config.py`: see Settings.

## What a viewer does

`pane.py` runs it in the explain pane's terminal, with stdin and stdout on the pty, and starts
it again whenever it quits on `r`.

1. **Draw the current page** at the terminal's size, and again when the size changes, when the
   page's file changes, or when `order` changes. The built-in viewers watch the gallery for
   changes and also check about every 100 ms for in-place edits or missed events. A viewer
   can use polling alone.
2. **Answer each request.** A `focus` line other than the last one handled is a request: go to
   that page, at its top, draw it, then write `shown`. A page that is not in `order`, or that
   fails to draw, is answered with an error; a page that fails to draw also shows the error in
   the pane.
3. **Open where the last viewer was.** At start, if `resume` exists, remove it. If its second
   line equals `focus`, open on the page in its first line and count that `focus` as handled,
   so `shown` is not written again. Otherwise, follow `focus`.
4. **Swap on `r`.** `$EXPLAIN_PANE_NEXT` is the renderer `r` swaps to. When it is not empty,
   write `resume` (the current page, then the last `focus` line handled), write `switch`
   (`next`), and exit. When it is empty, no other renderer is installed; when it is unset, the
   viewer runs outside `pane.py`. In both cases `r` does nothing, or says why in the footer.
5. **Quit on `q`** with status 0 and without writing `switch`: the pane closes. Exit on SIGTERM
   and SIGHUP too, and leave the terminal as it was.
6. **Keys and footer.** The keys are the ones in `textkit.md`. The footer shows the page
   number, the title and `h/l page · j/k scroll · r <EXPLAIN_PANE_NEXT> · q quit`, with
   `r ...` only when `$EXPLAIN_PANE_NEXT` is not empty.
7. **Draw with the user's settings**, and with the new ones when `config.ini` changes: see
   Settings.

Write every file through a temporary file and a rename, so no reader sees half of it.
`show.py` publishes pages and any change to `order` before `focus`. Read `focus` first, then
check membership against `order`. An identical Markdown page can keep its file and modification
time. Always handle a new focus token, even when the page is already on screen.

## The gallery files

| File | Written by | Holds |
|---|---|---|
| `<name>.md` | `show.py` | one Markdown page (`SKILL.md` has the format) |
| `<name>.py` | `show.py` | a textkit drawing: `render(cols, rows)` returns a `Canvas` |
| `order` | `show.py` | the page file names, one per line, oldest first |
| `focus` | `show.py` | `<name> <token>`: show page `<name>`; a new token is a new request |
| `shown` | the viewer | `<token> ok` or `<token> error <message>` |
| `resume` | the viewer, on `r` | the page it was on, then the last `focus` line it handled |
| `switch` | the viewer, on `r` | `next` |
| `switch-to` | `show.py` | the renderer `--renderer` asked for; `pane.py` starts it instead of the next one |
| `renderer` | `pane.py` | the renderer on screen |
| `pane`, `pane.pid` | `show.py`, `pane.py` | the explain pane's id, and `pane.py`'s pid while it runs |

A viewer reads `order`, the pages, `focus` and `resume`, and writes `shown`, `resume` and
`switch`. The other files are not its concern.

## Settings

The user's settings are one file, `$XDG_CONFIG_HOME/explain-in-pane/config.ini`
(`~/.config/...`). `scripts/config.py` reads and checks it, and `SCHEMA` there lists every
setting with its default. A viewer gets them in one of two ways:

- In Python, import `textkit`: its colour constants (`BG`, `FG`, `ACCENT`, ...) are
  `[colors]`. `config.load()` gives the rest.
- In another language, run `python3 scripts/config.py --json`: `colors` (every colour as
  `#rrggbb`, `series` a list), one object per section, `warnings`, and `path`, the file to
  watch. A font comes as `{"family", "faces": [{"src", "weight"}]}`, already found among the
  installed fonts, or `null` for the bundled one.

Check the file's modification time with the gallery (`config.Watch` in Python) and draw with
the new settings when it changes. `viewer.py` imports `textkit` and `mdview` again;
`pixel/viewer.js` runs `config.py --json` again, registers the fonts under new names, and lays
the page out again (`pixelbridge.py` reloads itself on its next request).

## Laying pages out

A viewer in Python imports `mdview` and `textkit` from `scripts/`, as `viewer.py` does:
`mdview.render(page, cols)` returns a `Canvas` with `ansi_rows()`. A viewer in another language
can start `scripts/pixelbridge.py`, as `pixel/viewer.js` does: one JSON request per line with a
page's path and the columns it has, and one plan per line back, with the text blocks as styled
text and the drawings as geometry in cell units. Its docstring and `art()` describe the plan.

The built-in viewers keep up to 16 recent layouts. Markdown depends on the page, settings
and column count. The visible height only changes which rows fit. Python drawings receive
both dimensions, so resizing in either direction calls their `render(cols, rows)` again.

## Checking it

```bash
python3 -m unittest tests.test_viewers -v
```

It runs every installed renderer in `REGISTRY` in a pseudo terminal that answers the usual
terminal queries, with a `config.ini` of its own, and checks points 2 to 5 through the gallery
files, and that it keeps answering after `config.ini` changes. A renderer that is not installed
is skipped.

Run `python3 scripts/benchmark.py` from the checkout to measure the cells viewer. It alternates
between two warm pages in a pseudo-terminal, timing from the start of the `focus` write until
the full footer arrives and until the matching `shown` reply is read. It also measures validation
and replacement of a changed flow through `show.show` with a simulated multiplexer, then times
layout separately. Each result reports the median and 95th percentile of 30 samples after two
warmups. These measurements exclude interpreter startup, external multiplexer commands, terminal
display refresh and Pixel graphics transmission.
