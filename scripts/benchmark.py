"""Measure the gallery protocol in a real pty, and layout separately. Run from a checkout."""
import os
from pathlib import Path
import select
import statistics
import sys
import tempfile
import threading
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_viewers import Term, vw  # also isolates config and adds the skill scripts to sys.path
import show
from test_mux import FakeMux


def report(label, samples):
    print(f"{label:38} median {statistics.median(samples):9.4f} ms  "
          f"p95 {sorted(samples)[int(.95 * len(samples))]:9.4f} ms", flush=True)


def measure(label, action, repeats=30):
    for i in range(2):  # warm both sizes/pages
        action(i)
    samples = []
    for i in range(repeats):
        start = time.perf_counter_ns()
        action(i)
        samples.append((time.perf_counter_ns() - start) / 1e6)
    report(label, samples)


def benchmark(gallery):
    pages = ("flow.md", "tree.md")
    for name in pages:
        (gallery / name).write_bytes((ROOT / "docs/examples" / name).read_bytes())
    (gallery / "order").write_text("\n".join(pages) + "\n")
    term = Term([sys.executable, vw.__file__, str(gallery)], dict(os.environ))
    try:
        # Measure a complete frame and the matching acknowledgment independently.
        # Alternate titles so we cannot mistake an old frame for a new one.
        frames, replies = [], []
        for i in range(32):
            name = pages[i % 2]
            title = (b"Retry flow", b"Dependencies")[i % 2]
            token = str(i)
            data = bytearray()
            start = time.perf_counter_ns()
            show.write(str(gallery / "focus"), f"{name} {token}\n")
            deadline = time.monotonic() + 5
            while title not in data or not data.endswith(b"\x1b[0m"):
                if not select.select([term.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                    raise RuntimeError(f"No frame for {name}: {data[-500:]!r}")
                chunk = os.read(term.fd, 65536)
                if not chunk:
                    raise RuntimeError("Cells viewer exited")
                data.extend(chunk)
            drawn = time.perf_counter_ns()
            while time.monotonic() < deadline:
                try:
                    if (gallery / "shown").read_text() == f"{token} ok\n":
                        break
                except FileNotFoundError:
                    pass
                time.sleep(.00005)
            else:
                raise RuntimeError(f"No reply for {name}")
            if i >= 2:
                frames.append((drawn - start) / 1e6)
                replies.append((time.perf_counter_ns() - start) / 1e6)
        report("Cells focus write to visible footer", frames)
        report("Cells focus write to shown reply", replies)

        # Exercise the actual sender, including validation, replacement and reply handling.
        # Only the external pane lookup is simulated. Drain each frame before the next.
        mux = FakeMux({})
        mux.window = {"agent": "tab", "viewer": "tab"}
        (gallery / "pane").write_text("viewer")
        source = (gallery / "flow.md").read_text()

        def replace(i):
            items = show.collect([], f"{source}\nUpdate {i}\n")
            errors, _ = show.check(items)
            if errors or show.show(items, "cells", mux, "agent"):
                raise RuntimeError(f"Page update failed: {errors}")

        stop = threading.Event()

        def drain():
            while not stop.is_set():
                if select.select([term.fd], [], [], .05)[0] and not os.read(term.fd, 65536):
                    return

        reader = threading.Thread(target=drain)
        reader.start()
        try:
            with mock.patch.object(show, "gallery", return_value=str(gallery)), \
                    mock.patch.object(show, "pane_alive", return_value=True):
                measure("Validate and replace flow, fake mux", replace)
        finally:
            stop.set()
            reader.join()
    finally:
        term.close()

    items = show.collect([str(Path(vw.HERE) / "example.md")], None)
    name, _, content, _, _ = items[0]
    (gallery / name).write_text(content)
    viewer = vw.Viewer(str(gallery))
    for width in (100, 101):
        _, _, error = viewer.render(name, width, 30)
        if error:
            raise RuntimeError(error)
    errors, _ = show.check(items)
    if errors:
        raise RuntimeError(errors)
    measure("Markdown render, alternating heights", lambda i: viewer.render(name, 100, 30 + i % 2))
    measure("Markdown render, alternating widths", lambda i: viewer.render(name, 100 + i % 2, 30))
    measure("Markdown render, cold", lambda i: vw.Viewer(str(gallery)).render(name, 100, 30))
    measure("Validate example.md, three widths", lambda i: show.check(items))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        benchmark(Path(directory))
