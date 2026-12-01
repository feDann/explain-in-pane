"""Tests for pixelbridge, the layout the PixelGUI viewer draws: python3 -m unittest discover tests

The viewer itself needs a terminal with kitty graphics, so these check what it is given: block
kinds, spans in UTF-8 bytes, captions, panels and tables that follow the pane's columns.
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills",
                       "explain-in-pane", "scripts")
sys.path.insert(0, SCRIPTS)
# Never the user's config.ini: every module starts from the defaults.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="explain-in-pane-tests-")
atexit.register(shutil.rmtree, os.environ["XDG_CONFIG_HOME"], True)
import pixelbridge  # noqa: E402

PAGE = """\
# Retry flow

## 1. A failed delivery → the queue

```flow
client -->|POST /pay| api -->|enqueue| queue
```

{red: The worker answers 503 while the gateway is down.}

Plain text with **bold** and `code`.

> A caveat.

## 2. Options

::: panels
### {red: before}
- retries 10 times
### {green: after}
- stops at once
:::

| Change | Effect |
|---|---|
| max.poll.records 500 -> 200 | both batches shrink to 104 MiB |
"""


def plan(cols, text=PAGE):
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
        f.write(text)
    try:
        return pixelbridge.plan(f.name, cols, 40)
    finally:
        os.remove(f.name)


def spans_cover(rich):
    """The spans start at 0, follow each other and end at the text's length in bytes."""
    at = 0
    for s in rich["spans"]:
        if s["start"] != at or s["end"] <= s["start"]:
            return False
        at = s["end"]
    return at == len(rich["text"].encode())


class Plan(unittest.TestCase):
    def test_block_kinds(self):
        p = plan(100)
        self.assertEqual(p["plain"], "Retry flow")
        self.assertEqual([b["k"] for b in p["blocks"]],
                         ["h2", "art", "caption", "p", "note", "h2", "panels", "table"])

    def test_heading_number_is_split_off(self):
        h2 = plan(100)["blocks"][0]
        self.assertEqual(h2["num"], "1.")
        self.assertEqual(h2["text"]["text"], "A failed delivery → the queue")

    def test_spans_count_utf8_bytes(self):
        p = plan(100)
        for rich in [p["title"], p["blocks"][0]["text"], p["blocks"][3]["text"]]:
            self.assertTrue(spans_cover(rich), rich)
        arrow = p["blocks"][0]["text"]
        self.assertGreater(len(arrow["text"].encode()), len(arrow["text"]))

    def test_caption_is_a_paragraph_in_one_colour(self):
        p = plan(100)
        self.assertEqual(p["blocks"][2]["k"], "caption")
        self.assertEqual(p["blocks"][2]["color"], pixelbridge.tk.RED)
        self.assertEqual(p["blocks"][3]["k"], "p")              # bold and code are not a caption

    def test_art_follows_the_columns(self):
        for cols in (30, 60, 120):
            art = plan(cols)["blocks"][1]
            self.assertEqual(art["cols"], cols)
            self.assertTrue(all(len(r["text"]) <= cols for r in art["rows"]))
            self.assertTrue(all(spans_cover(r) for r in art["rows"] if r["text"]))
        self.assertGreater(len(plan(30)["blocks"][1]["rows"]), len(plan(120)["blocks"][1]["rows"]))

    def test_lines_are_geometry_not_glyphs(self):
        seq = "# t\n\n```seq\nclient -> api: POST /pay\napi --> client: {red: 500}\n```\n"
        art = plan(80, seq)["blocks"][0]
        drawn = "".join(r["text"] for r in art["rows"])
        self.assertFalse(set(drawn) & (set(pixelbridge.LINES) | set(pixelbridge.HEADS)))
        self.assertIn("POST /pay", drawn)
        lifelines = [v for v in art["vs"] if v[2] == "solid" and v[4] - v[3] >= 3]
        self.assertEqual(len({v[0] for v in lifelines}), 2)   # one unbroken line per participant
        self.assertTrue(any(h[2] == "dash" and h[1] == pixelbridge.tk.RED for h in art["hs"]))
        self.assertEqual(sorted(d for *_, d, _ in art["heads"]), ["l", "r"])

    def test_bars_are_rectangles(self):
        bars = "# t\n\n```bars cap=100\na: x 40, y 30\n```\n"
        art = plan(80, bars)["blocks"][0]
        self.assertFalse(set("".join(r["text"] for r in art["rows"])) & set(pixelbridge.BLOCKS))
        widths = sorted(round(r[2], 3) for r in art["rects"] if r[3] == 1)
        self.assertGreaterEqual(len(widths), 2)

    def test_panels_stack_when_narrow(self):
        wide, narrow = plan(120)["blocks"][6], plan(50)["blocks"][6]
        self.assertTrue(wide["side"])
        self.assertFalse(narrow["side"])
        self.assertEqual([q["color"] for q in wide["panels"]],
                         [pixelbridge.tk.RED, pixelbridge.tk.GREEN])

    def test_table_stacks_when_narrow(self):
        self.assertIsNotNone(plan(100)["blocks"][7]["widths"])
        self.assertIsNone(plan(20)["blocks"][7]["widths"])

    def test_textkit_page(self):
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
            f.write("TITLE = 'Bands'\nfrom textkit import Canvas\n"
                    "def render(cols, rows):\n    cv = Canvas(cols)\n    cv.text(0, 0, 'x' * cols)\n"
                    "    return cv\n")
        try:
            p = pixelbridge.plan(f.name, 40, 20)
        finally:
            os.remove(f.name)
        self.assertEqual(p["plain"], "Bands")
        self.assertEqual(p["blocks"][0]["rows"][0]["text"], "x" * 40)


class Process(unittest.TestCase):
    def test_json_lines(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(PAGE)
        try:
            reqs = (json.dumps({"id": 1, "path": f.name, "cols": 80}) + "\n"
                    + json.dumps({"id": 2, "path": f.name + ".missing", "cols": 80}) + "\n")
            out = subprocess.run([sys.executable, os.path.join(SCRIPTS, "pixelbridge.py")],
                                 input=reqs, capture_output=True, text=True, check=True).stdout
        finally:
            os.remove(f.name)
        a, b = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(a["id"], 1)
        self.assertIn("plan", a)
        self.assertEqual(b["id"], 2)
        self.assertIn("FileNotFoundError", b["error"])


if __name__ == "__main__":
    unittest.main()
