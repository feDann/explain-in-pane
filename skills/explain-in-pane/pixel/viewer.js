"use strict";
/*
 * The explain pane drawn with PixelGUI (experimental): the viewer protocol of
 * references/viewers.md, with real type sizes for titles, headings, captions and notes.
 *
 * Usage: pixel viewer.js -- GALLERY_DIR      (scripts/pane.py starts it)
 *
 * scripts/pixelbridge.py lays each page out for the columns the pane has room for: text
 * blocks come back as styled text that PixelGUI wraps, and flows, sequences, trees and bars
 * as rows of monospace text drawn by mdview. The page is laid out again on every resize.
 *
 * Keys (nvim style): h/l page, j/k scroll, Ctrl-d/Ctrl-u half a page, Ctrl-f/Ctrl-b a page,
 * gg/G top/bottom, [N]gt page N, a count repeats a motion, q quits (the pane closes),
 * r switches to the renderer in $EXPLAIN_PANE_NEXT on the same page (scripts/pane.py sets it
 * and starts that viewer; the choice is remembered).
 *
 * The colours, fonts and sizes are the user's, from scripts/config.py --json, and are read again
 * when config.ini changes.
 */
const fs = require("node:fs");
const path = require("node:path");
const { spawn, execFileSync } = require("node:child_process");
const React = require("react");
const hosted = process.argv[3] === "--hosted";
const pixel = require(hosted ? "@zenbu-labs/pixel/core" : "@zenbu-labs/pixel");
const { createRoot, Box, Text, Path, useRect } = pixel;
const notify = (event) => process.stdout.write(JSON.stringify(event) + "\n");
let host, generation = 0;
const arrivals = new Int32Array(new SharedArrayBuffer(4));   // frames the worker has received

const h = React.createElement;
const GALLERY = path.resolve(process.argv[2] || "");
const BRIDGE = path.join(__dirname, "..", "scripts", "pixelbridge.py");
const CONFIG = path.join(__dirname, "..", "scripts", "config.py");
const POLL_MS = 100;
// What r swaps to: a renderer's name, "" when no other one is installed, unset outside pane.py.
const NEXT = process.env.EXPLAIN_PANE_NEXT;
const BUNDLED = { sans: "sans-serif", mono: "monospace" };   // Inter and JetBrains Mono
let SANS = BUNDLED.sans, MONO = BUNDLED.mono;
let SCALE = { text: 1, drawing: 1 };
let T = { bg: "#1e1f24", fg: "#e6e6e6", muted: "#9aa0aa", grey: "#7a7f8a", panel: "#2a2c35",
          dim: "#4a4e58", cell: "#262830", accent: "#4cc9f0", red: "#ff5c5c", box: "#22242a" };
let SETTINGS = null;             // the last config.py --json
let GEN = 0;                     // fonts are registered under a new name each time they are read

if (!GALLERY || !fs.existsSync(GALLERY)) {
  process.stderr.write("usage: pixel viewer.js -- GALLERY_DIR\n");
  process.exit(2);
}
const p = (name) => path.join(GALLERY, name);
const read = (name) => { try { return fs.readFileSync(p(name), "utf8"); } catch { return ""; } };
function writeAtomic(name, text) {
  const tmp = p(`.${name}.tmp`);
  fs.writeFileSync(tmp, text);
  fs.renameSync(tmp, p(name));
}

// -- settings ----------------------------------------------------------------------------
// config.py --json gives [colors], and [pixel]: fonts as files, and sizes as scales. A font the
// user named falls back to the bundled one for what it lacks, or when it cannot be loaded.
function readSettings() {
  try {
    return JSON.parse(execFileSync("python3", [CONFIG, "--json"], { encoding: "utf8" }));
  } catch (e) {
    process.stderr.write(`config.py --json: ${e.message}\n`);
    return null;
  }
}

function blend(a, b, t) {
  const c = (h, i) => parseInt(h.slice(1 + 2 * i, 3 + 2 * i), 16);
  return "#" + [0, 1, 2].map((i) => Math.round(c(a, i) * (1 - t) + c(b, i) * t)
    .toString(16).padStart(2, "0")).join("");
}

// Takes the settings in; returns the font faces to register.
function useSettings(s) {
  if (!s) return [];
  SETTINGS = s;
  GEN += 1;
  const c = s.colors, px = s.pixel, faces = [];
  T = { bg: c.background, fg: c.text, muted: c.muted, grey: c.grey, panel: c.panel, dim: c.rule,
        cell: c.cell, accent: c.accent, red: c.red, box: blend(c.background, c.panel, 0.37) };
  SCALE = { text: px["text-scale"], drawing: px["drawing-scale"] };
  const family = (font, role, bundled) => {
    if (!font) return bundled;
    const name = `explain-${role}-${GEN}`;
    for (const f of font.faces) faces.push({ family: name, src: f.src, weight: f.weight });
    return [name, bundled];
  };
  SANS = family(px.font, "sans", BUNDLED.sans);
  MONO = family(px["mono-font"], "mono", BUNDLED.mono);
  for (const w of s.warnings) process.stderr.write(`config.ini: ${w}\n`);
  return faces;
}

function settingsStamp() {
  try {
    const st = fs.statSync(SETTINGS.path);
    return `${st.mtimeMs} ${st.size}`;
  } catch {
    return "";
  }
}

async function reloadSettings() {
  const faces = useSettings(readSettings());
  await Promise.allSettled(faces.map((f) => root.registerFont(f)));
  S.cache.clear();
  S.monoAdvance = null;                // measure the mono font again
  refresh();
}

// -- the Python side ---------------------------------------------------------------------
class Bridge {
  constructor() {
    this.next = 1;
    this.waiting = new Map();
    this.buf = "";
    this.proc = spawn("python3", [BRIDGE], { stdio: ["pipe", "pipe", "inherit"] });
    this.proc.stdout.setEncoding("utf8");
    this.proc.stdout.on("data", (chunk) => {
      this.buf += chunk;
      let i;
      while ((i = this.buf.indexOf("\n")) >= 0) {
        const line = this.buf.slice(0, i);
        this.buf = this.buf.slice(i + 1);
        if (!line.trim()) continue;
        const res = JSON.parse(line);
        const w = this.waiting.get(res.id);
        this.waiting.delete(res.id);
        if (w) res.error ? w.reject(Object.assign(new Error(res.error), { trace: res.trace }))
                         : w.resolve(res.plan);
      }
    });
    this.proc.on("exit", () => {
      for (const w of this.waiting.values()) w.reject(new Error("pixelbridge.py exited"));
      this.waiting.clear();
    });
  }
  plan(file, cols, rows) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.waiting.set(id, { resolve, reject });
      this.proc.stdin.write(JSON.stringify({ id, path: file, cols, rows }) + "\n");
    });
  }
  stop() { try { this.proc.kill(); } catch {} }
}

// -- sizes -------------------------------------------------------------------------------
// The monospace drawings keep the terminal's cell width, times drawing-scale, so a drawing laid
// out for N columns is as wide as N terminal columns at scale 1. Text sizes scale from the
// terminal's font size, times text-scale.
function metrics(info, monoAdvance) {
  const cw0 = info.cellWidth || 8, ch0 = info.cellHeight || 18;
  const cw = cw0 * SCALE.drawing, ch = ch0 * SCALE.drawing, base = (info.basePx || 13.5) * SCALE.text;
  const monoSize = cw / (monoAdvance || 0.6), small = Math.round(base * 0.94);
  return {
    cw, ch, base, monoSize, rowH: ch,       // a drawing keeps the terminal's cell proportions
    title: Math.round(base * 2.0), h2: Math.round(base * 1.45), h3: Math.round(base * 1.12),
    body: Math.round(base * 1.08), small,
    padX: 3 * cw0, padTop: Math.round(ch0 * 1.4), footer: Math.round(Math.max(ch0 * 1.5, small * 2)),
    textMax: Math.round(base * 58),
  };
}

// -- drawing a plan ----------------------------------------------------------------------
function rich(t, style, key) {
  return h(Text, { key, style: { wrap: true, fontFamily: SANS, ...style }, spans: t.spans }, t.text || " ");
}

function gapBefore(prev, b, m) {
  if (!prev) return 0;
  if (b.k === "h2") return Math.round(m.base * 2.2);
  if (prev.k === "h2") return Math.round(m.base * 0.7);
  if (prev.k === "li" && b.k === "li") return Math.round(m.base * 0.3);
  if (b.k === "caption") return Math.round(m.base * 0.8);
  return Math.round(m.base * 1.0);
}

function blocks(list, m, width) {
  let prev = null;
  return list.map((b, i) => {
    const el = block(b, m, width, i);
    const top = gapBefore(prev, b, m);
    prev = b;
    return h(Box, { key: i, style: { margin: { top }, flexDirection: "column" } }, el);
  });
}

function block(b, m, width) {
  const textW = Math.min(width, m.textMax);
  switch (b.k) {
    case "h2":
      return h(Box, { style: { flexDirection: "row", gap: Math.round(m.base * 0.5), maxWidth: textW } },
        b.num ? h(Text, { style: { fontFamily: SANS, fontSize: m.h2, fontWeight: 700, color: T.accent } }, b.num) : null,
        h(Box, { style: { flexGrow: 1, flexShrink: 1, flexBasis: 0 } },
          rich(b.text, { fontSize: m.h2, fontWeight: 650, color: T.fg })));
    case "h3":
      return rich(b.text, { fontSize: m.h3, fontWeight: 600, color: T.muted, maxWidth: textW });
    case "p":
      return rich(b.text, { fontSize: m.body, color: T.fg, maxWidth: textW });
    case "caption":
      return h(Box, { style: { border: { left: [3, b.color] }, padding: { left: Math.round(m.base * 0.8) },
                               maxWidth: textW } },
        rich(b.text, { fontSize: Math.round(m.body * 1.05), fontWeight: 550, color: b.color }));
    case "li":
      return h(Box, { style: { flexDirection: "row", gap: Math.round(m.base * 0.55),
                               padding: { left: b.level * Math.round(m.base * 1.4) }, maxWidth: textW } },
        h(Text, { style: { fontFamily: SANS, fontSize: m.body, color: T.muted } }, b.mark),
        h(Box, { style: { flexGrow: 1, flexShrink: 1, flexBasis: 0 } },
          rich(b.text, { fontSize: m.body, color: T.fg })));
    case "note":
      return h(Box, { style: { border: { left: [2, T.dim] }, padding: { left: Math.round(m.base * 0.8) },
                               maxWidth: textW } },
        rich(b.text, { fontSize: m.small, color: T.grey }));
    case "hr":
      return h(Box, { style: { height: 1, width: "100%", background: T.dim } });
    case "code":
      return h(Box, { style: { background: T.cell, cornerRadius: 6, padding: { left: m.cw, right: m.cw, top: 6, bottom: 6 },
                               overflow: "hidden", maxWidth: width, flexDirection: "column" } },
        b.lines.map((ln, i) => h(Box, { key: i, style: { height: m.rowH } },
          h(Text, { style: { fontFamily: MONO, fontSize: m.monoSize, color: T.fg, wrap: false } }, ln || " "))));
    case "art":
      return art(b, m);
    case "table":
      return table(b, m, width);
    case "panels":
      return panels(b, m, width);
    default:
      return h(Text, { style: { color: T.red } }, `unknown block ${b.k}`);
  }
}

// A drawing from mdview: rectangles, then lines as one Path per colour and width, then the
// labels as monospace text, all on the same grid of cells. Lines are geometry rather than
// box-drawing glyphs, so they run straight and unbroken from one row to the next.
const STROKE_W = { solid: 1, dash: 1, dot: 1, heavy: 2.5 };
const DASH = { dash: [4, 3], dot: [1.5, 2.5] };

function art(b, m) {
  const cw = m.cw, rh = m.rowH, n = b.rows.length;
  const X = (x) => Math.round(x * cw * 100) / 100, Y = (y) => Math.round(y * rh * 100) / 100;
  const paths = new Map();                       // "colour width" -> path commands
  const add = (color, w, d) => {
    const key = `${color} ${w}`;
    if (!paths.has(key)) paths.set(key, { color, w, d: [] });
    paths.get(key).d.push(d);
  };
  const line = (x0, y0, x1, y1, color, st) => {
    const w = STROKE_W[st] || 1, dash = DASH[st];
    if (!dash) return add(color, w, `M${x0} ${y0} L${x1} ${y1}`);
    const len = Math.hypot(x1 - x0, y1 - y0), ux = (x1 - x0) / len, uy = (y1 - y0) / len;
    for (let t = 0; t < len; t += dash[0] + dash[1]) {
      const e = Math.min(len, t + dash[0]);
      add(color, w, `M${x0 + ux * t} ${y0 + uy * t} L${x0 + ux * e} ${y0 + uy * e}`);
    }
  };
  for (const [y, color, st, x0, x1] of b.hs) line(X(x0), Y(y + 0.5), X(x1), Y(y + 0.5), color, st);
  for (const [x, color, st, y0, y1] of b.vs) line(X(x + 0.5), Y(y0), X(x + 0.5), Y(y1), color, st);
  const r = Math.min(cw, rh) / 2;
  for (const [x, y, ch, color] of b.corners) {
    const cx = X(x + 0.5), cy = Y(y + 0.5), l = X(x), rt = X(x + 1), t = Y(y), bt = Y(y + 1);
    const d = {
      "╭": `M${rt} ${cy} L${cx + r} ${cy} Q${cx} ${cy} ${cx} ${cy + r} L${cx} ${bt}`,
      "╮": `M${l} ${cy} L${cx - r} ${cy} Q${cx} ${cy} ${cx} ${cy + r} L${cx} ${bt}`,
      "╰": `M${cx} ${t} L${cx} ${cy - r} Q${cx} ${cy} ${cx + r} ${cy} L${rt} ${cy}`,
      "╯": `M${cx} ${t} L${cx} ${cy - r} Q${cx} ${cy} ${cx - r} ${cy} L${l} ${cy}`,
    }[ch];
    add(color, 1, d);
  }
  for (const [x, y, dir, color] of b.heads) {     // a filled triangle, drawn as a fan of lines
    const cx = X(x + 0.5), cy = Y(y + 0.5);
    const across = dir === "l" || dir === "r" ? Math.max(3, rh * 0.22) : Math.max(3, cw * 0.44);
    const along = dir === "l" || dir === "r" ? cw * 0.8 : Math.max(6, rh * 0.36);
    const s = dir === "r" || dir === "d" ? 1 : -1;
    for (let k = -across; k <= across + 1e-6; k += 0.5) {
      if (dir === "l" || dir === "r") add(color, 1, `M${cx - s * along / 2} ${cy + k} L${cx + s * along / 2} ${cy}`);
      else add(color, 1, `M${cx + k} ${cy - s * along / 2} L${cx} ${cy + s * along / 2}`);
    }
  }
  for (const [x, y, color] of b.diags) add(color, 1, `M${X(x)} ${Y(y + 1)} L${X(x + 1)} ${Y(y)}`);
  const W = X(b.cols), H = Y(n);
  const abs = (style) => ({ position: "absolute", ...style });
  return h(Box, { style: { width: W, height: H, overflow: "hidden" } },
    b.rects.map(([x, y, w, hh, color], i) => h(Box, { key: `r${i}`, style: abs({
      inset: { left: X(x), top: Y(y) }, width: X(w), height: Y(hh), background: color }) })),
    [...paths.values()].map((p, i) => h(Path, { key: `p${i}`, d: p.d.join(" "),
      stroke: { width: p.w, color: p.color, cap: "butt", join: "round" },
      style: abs({ inset: { left: 0, top: 0 }, width: W, height: H }) })),
    h(Box, { style: abs({ inset: { left: 0, top: 0 }, width: W, flexDirection: "column" }) },
      b.rows.map((row, i) => h(Box, { key: i, style: { height: rh, flexDirection: "column", justifyContent: "center" } },
        row.text.trim() ? h(Text, { style: { fontFamily: MONO, fontSize: m.monoSize, color: T.fg, wrap: false },
                                    spans: row.spans }, row.text) : null))));
}

function table(b, m, width) {
  const n = (b.head || b.rows[0] || []).length;
  const cellText = (c, j, head) => h(Box, {
    key: j, style: { flexGrow: b.widths[j], flexShrink: 1, flexBasis: 0, flexDirection: "column",
                     alignItems: b.right[j] ? "end" : "start" } },
    rich(c, head ? { fontSize: m.small, fontWeight: 650, color: T.muted } : { fontSize: m.body, color: T.fg }));
  if (b.widths) {                                    // a grid, with the columns' share of the width
    const gap = Math.round(m.cw * 2.5);
    const natural = (b.widths.reduce((a, w) => a + w, 0) + 3 * (n - 1)) * m.cw;
    const rowStyle = (last) => ({ flexDirection: "row", gap, padding: { top: 7, bottom: 7 },
                                  border: last ? undefined : { bottom: [1, T.panel] } });
    return h(Box, { style: { flexDirection: "column", width: Math.min(width, natural) } },
      b.head ? h(Box, { style: { flexDirection: "row", gap, padding: { bottom: 7 }, border: { bottom: [1, T.dim] } } },
        b.head.map((c, j) => cellText(c, j, true))) : null,
      b.rows.map((r, i) => h(Box, { key: i, style: rowStyle(i === b.rows.length - 1) },
        r.map((c, j) => cellText(c, j, false)))));
  }
  return h(Box, { style: { flexDirection: "column", gap: Math.round(m.base * 0.9), maxWidth: width } },
    b.rows.map((r, i) => h(Box, { key: i, style: { flexDirection: "column", gap: 3 } },
      rich(r[0], { fontSize: m.body, fontWeight: 650, color: T.fg }),
      r.slice(1).map((c, j) => c.text.trim() ? h(Box, { key: j, style: { flexDirection: "row", gap: 8,
                                                                        padding: { left: m.cw * 2 } } },
        b.head && b.head[j + 1].text ? h(Text, { style: { fontFamily: SANS, fontSize: m.small, color: T.muted } }, b.head[j + 1].text) : null,
        h(Box, { style: { flexGrow: 1, flexShrink: 1, flexBasis: 0 } }, rich(c, { fontSize: m.body, color: T.fg })))
        : null))));
}

function panels(b, m, width) {
  const pw = b.pw * m.cw, inner = (b.pw - 4) * m.cw;
  const pad = 2 * m.cw - 1;
  return h(Box, { style: { flexDirection: b.side ? "row" : "column", gap: 2 * m.cw,
                           alignItems: b.side ? "stretch" : "start" } },
    b.panels.map((q, i) => h(Box, { key: i, style: {
      width: Math.min(pw, width), flexDirection: "column", border: { width: 1, color: q.color },
      cornerRadius: 8, background: T.box, padding: { left: pad, right: pad, top: 10, bottom: 14 } } },
      rich(q.title, { fontSize: m.h3, fontWeight: 650, color: q.color }),
      h(Box, { style: { flexDirection: "column", margin: { top: Math.round(m.base * 0.7) } } },
        blocks(q.blocks, m, inner)))));
}

// -- the viewer --------------------------------------------------------------------------
const bridge = new Bridge();
const S = {
  names: [], idx: 0, request: null, answer: null, count: "", pending: "",
  cache: new Map(), top: new Map(), size: "", drawing: false, again: false,
  monoAdvance: null, view: null, resumeTo: null, quitting: false, settings: "",
  want: null,                           // hosted: the size resident.py last announced
  frame: 0, waits: [],                  // hosted: the newest frame passed on; drawn notices held back
};
const scroller = React.createRef();
const current = () => S.names[S.idx] ?? null;

function Probe({ size, onAdvance }) {          // measures the monospace font's advance once
  const ref = React.useRef(null);
  const rect = useRect(ref);
  React.useEffect(() => { if (rect && rect.width > 0) onAdvance(rect.width / 100 / size); },
                  [rect && rect.width]);
  return h(Box, { style: { position: "absolute", inset: { left: 0, top: 0 }, flexDirection: "row" } },
    h(Text, { ref, style: { fontFamily: MONO, fontSize: size, color: T.bg, wrap: false } }, "0".repeat(100)));
}

function pageStamp(name) {
  try {
    const st = fs.statSync(p(name), { bigint: true });
    return `${st.ino} ${st.mtimeNs} ${st.size}`;
  } catch { return ""; }
}

function poll() {
  const stamp = settingsStamp();
  if (stamp !== S.settings) {
    S.settings = stamp;
    reloadSettings();
  }
  const line = read("focus").trim(); // published last, so read it before the order
  const names = read("order").split(/\s+/).filter((n) => n && fs.existsSync(p(n)));
  let changed = false;
  if (names.join(" ") !== S.names.join(" ")) {
    const cur = current();
    S.names = names;
    S.idx = names.includes(cur) ? names.indexOf(cur) : Math.min(S.idx, Math.max(0, names.length - 1));
    changed = true;
  }
  if (S.resumeTo) {
    if (S.names.includes(S.resumeTo)) S.idx = S.names.indexOf(S.resumeTo);
    S.resumeTo = null;
  }
  if (line && line !== S.request) {
    S.request = line;
    const [name, token] = line.split(" ");
    if (S.names.includes(name)) {
      S.idx = S.names.indexOf(name);
      S.top.set(name, 0);
    }
    S.answer = { token, name };
    changed = true;
  }
  const info = root.info || {};
  const size = `${info.width}x${info.height}@${info.cellWidth}x${info.cellHeight}`;
  if (size !== S.size && info.width) { S.size = size; changed = true; }
  const name = current();
  if (name) {
    if (S.currentStamp !== pageStamp(name)) changed = true;
  }
  if (changed) refresh();
}

async function refresh() {
  if (S.drawing) { S.again = true; return; }
  S.drawing = true;
  try {
    do {
      S.again = false;
      await draw();
    } while (S.again);
  } finally {
    S.drawing = false;
  }
}

async function draw() {
  const drawingGeneration = generation;
  const info = root.info || {};
  if (!info.width || S.quitting) return;
  // The engine learns a new size a moment after the page that follows it. A page drawn before
  // then is laid out for the old size and shown at the new one: onResize draws it again. If the
  // engine never reports the size it was given, draw for the size it has after SIZE_WAIT_MS.
  const want = S.want;
  if (hosted && !want.late && (info.width !== want.width || info.height !== want.height)) {
    want.timer ??= setTimeout(() => { want.late = true; if (want === S.want) refresh(); }, SIZE_WAIT_MS);
    return;
  }
  if (hosted) clearTimeout(want.timer);
  const m = metrics(info, S.monoAdvance);
  const contentW = Math.max(20 * m.cw, info.width - 2 * m.padX - 12);
  const cols = Math.floor(contentW / m.cw);
  const rows = Math.max(1, Math.floor((info.height - m.footer) / m.ch));
  const name = current();
  let entry = null;
  if (name) {
    const stamp = pageStamp(name);
    // Match the cells cache. Height matters only for custom Python drawings.
    const markdown = name.endsWith(".md");
    const key = markdown ? `${cols}:${name}` : name;
    entry = S.cache.get(key);
    S.cache.delete(key);
    if (!entry || entry.stamp !== stamp || entry.cols !== cols || (!markdown && entry.rows !== rows)) {
      const settings = GEN;
      try {
        entry = { stamp, cols, rows, plan: await bridge.plan(p(name), cols, rows), error: null };
      } catch (e) {
        entry = { stamp, cols, rows, plan: null, error: e.message, trace: e.trace || "" };
      }
      if (settings !== GEN) return; // a settings reload invalidated this in-flight plan
    }
    S.cache.set(key, entry);
    if (S.cache.size > 16) S.cache.delete(S.cache.keys().next().value);
    S.currentStamp = stamp;
  }
  if (S.quitting || drawingGeneration !== generation) return;
  const submitted = Atomics.load(arrivals, 0);
  root.render(page(entry, m, contentW, name));
  if (hosted) pixel.requestIdle(() => {
    const wait = { generation: drawingGeneration, submitted, name, error: entry?.error, late: false };
    S.waits.push(wait);
    setTimeout(() => { wait.late = true; announce(); }, FRAME_WAIT_MS);
    announce();
  });

  const top = S.top.get(name) || 0;
  setImmediate(() => scroller.current?.scrollTo(top));
  if (S.answer && S.answer.name === name) {
    writeAtomic("shown", `${S.answer.token} ${entry && !entry.error ? "ok" : `error ${entry ? entry.error : "no page"}`}\n`);
    S.answer = null;
  } else if (S.answer && !S.names.includes(S.answer.name)) {
    writeAtomic("shown", `${S.answer.token} error ${S.answer.name} is not in the gallery\n`);
    S.answer = null;
  }
}

// resident.py paints the newest frame when it hears `drawn`. The engine is idle before the frame
// of the page it has just built reaches the worker, and the frame in hand until then is the old
// page laid out again at the new size. So the notice waits for a frame that arrived after the
// render was submitted: it follows that frame's own notice. If the engine sends none because
// nothing changed, the notice goes out anyway after FRAME_WAIT_MS.
const FRAME_WAIT_MS = 100, SIZE_WAIT_MS = 250;
function announce() {
  S.waits = S.waits.filter((w) => {
    if (w.generation !== generation) return false;
    if (S.frame <= w.submitted && !w.late) return true;
    notify({ drawn: w.generation, name: w.name, error: w.error });
    return false;
  });
}

function page(entry, m, contentW, name) {
  let body;
  if (!name) {
    body = h(Text, { style: { fontFamily: SANS, fontSize: m.body, color: T.muted } }, "No diagrams yet.");
  } else if (entry.error) {
    body = h(Box, { style: { flexDirection: "column", gap: 10 } },
      h(Text, { style: { fontFamily: SANS, fontSize: m.h2, fontWeight: 700, color: T.red } }, `${name} failed to draw`),
      h(Text, { style: { fontFamily: MONO, fontSize: m.monoSize, color: T.muted, wrap: true } },
        entry.trace || entry.error));
  } else {
    body = h(Box, { style: { flexDirection: "column" } },
      rich(entry.plan.title, { fontSize: m.title, fontWeight: 750, color: T.fg, maxWidth: m.textMax }),
      h(Box, { style: { height: 2, width: Math.round(m.base * 3), background: T.accent, cornerRadius: 1,
                        margin: { top: Math.round(m.base * 0.6), bottom: Math.round(m.base * 1.6) } } }),
      blocks(entry.plan.blocks, m, contentW));
  }
  const title = entry && entry.plan ? entry.plan.plain : (name || "");
  return h(Box, { style: { flexDirection: "column", width: "100%", height: "100%", background: T.bg } },
    S.monoAdvance ? null : h(Probe, { key: `probe${GEN}`, size: 20, onAdvance: (a) => { S.monoAdvance = a; S.cache.clear(); refresh(); } }),
    h(Box, { ref: scroller, style: { flexGrow: 1, flexShrink: 1, flexBasis: 0, overflow: "scroll", flexDirection: "column",
                                     scrollbar: { width: 6, thumbColor: T.dim, trackColor: T.bg } },
             onScroll: (e) => { if (name) S.top.set(name, e.offset); S.view = e; } },
      h(Box, { style: { flexDirection: "column", padding: { left: m.padX, right: m.padX, top: m.padTop, bottom: m.padTop * 2 } } },
        body)),
    footer(m, title));
}

function footer(m, title) {
  const n = S.names.length;
  const pos = n ? `${S.idx + 1}/${n}` : "0/0";
  const t = { fontFamily: SANS, fontSize: m.small, color: T.fg };
  const button = (label, d) => h(Text, { style: { ...t, color: T.accent, fontWeight: 700, hoverColor: T.fg },
                                         onClick: () => go(S.idx + d) }, label);
  return h(Box, { style: { flexDirection: "row", alignItems: "center", gap: 10, height: m.footer, background: T.panel,
                           padding: { left: m.padX - 6, right: m.padX - 6 } } },
    button("◀", -1), h(Text, { style: t }, pos), button("▶", 1),
    h(Box, { style: { flexGrow: 1, flexShrink: 1, flexBasis: 0 } },
      h(Text, { style: { ...t, fontWeight: 650, wrap: false, ellipsis: true } }, title)),
    h(Text, { style: { ...t, color: T.grey, wrap: false } },
      `h/l page · j/k scroll · ${NEXT ? `r ${NEXT} · ` : ""}q quit`));
}

// -- input -------------------------------------------------------------------------------
function go(i) {
  if (!S.names.length) return;
  S.idx = Math.max(0, Math.min(S.names.length - 1, i));
  if (hosted) { notify({ select: S.idx }); return; }
  refresh();
}

function scroll(d) {
  const name = current();
  if (!name) return;
  scroller.current?.scrollBy(d);
}

function scrollTo(y) {
  const name = current();
  if (!name) return;
  S.top.set(name, y);
  scroller.current?.scrollTo(y);
}

function key(k, ctrl) {
  const info = root.info || {};
  const view = Math.max(40, (info.height || 600) - metrics(info, S.monoAdvance).footer);
  const line = Math.round((info.cellHeight || 18) * 2);
  if (!ctrl && /^[0-9]$/.test(k) && (k !== "0" || S.count)) { S.count += k; return; }
  const n = parseInt(S.count || "1", 10), counted = Boolean(S.count);
  S.count = "";
  if (S.pending === "g") {
    S.pending = "";
    if (k === "g") scrollTo(counted ? (n - 1) * line : 0);
    else if (k === "t") go(counted ? n - 1 : S.idx + 1);
    else if (k === "T") go(S.idx - n);
    return;
  }
  if (ctrl) {
    if (k === "d") scroll(n * view / 2);
    else if (k === "u") scroll(-n * view / 2);
    else if (k === "f") scroll(n * view);
    else if (k === "b") scroll(-n * view);
    else if (k === "e") scroll(n * line);
    else if (k === "y") scroll(-n * line);
    return;
  }
  switch (k) {
    case "g": S.pending = "g"; if (counted) S.count = String(n); break;
    case "j": case "down": scroll(n * line); break;
    case "k": case "up": scroll(-n * line); break;
    case "pagedown": case " ": scroll(n * view); break;
    case "pageup": scroll(-n * view); break;
    case "G": case "end": scrollTo(counted ? (n - 1) * line : 1e9); break;
    case "home": scrollTo(0); break;
    case "l": case "right": go(S.idx + n); break;
    case "h": case "left": go(S.idx - n); break;
    case "q": quit(); break;
    case "r": swap(); break;
    case "escape": S.count = ""; S.pending = ""; break;
  }
}

let root;
function startRoot(options) {
  root = createRoot({
    ...options,
    name: "explain",
    fonts: useSettings(readSettings()),
    onKey(e) {
      if (e.kind === "release") return false;
      const ctrl = e.mods && e.mods.ctrl;
      const k = !ctrl && e.text && e.text.length === 1 ? e.text : e.key;
      key(k, ctrl);
      return true;
    },
    onResize() {
      if (!hosted) poll();
      refresh();
    },
});
}

// -- swapping renderers ------------------------------------------------------------------
// `r` writes the page it is on to `resume` and `switch`, then quits: scripts/pane.py starts the
// next renderer's viewer. A viewer that starts after a swap opens on the page in `resume`,
// unless show.py has asked for another page since.
function swap() {
  if (!NEXT) return;                  // outside pane.py, or no other renderer is installed
  writeAtomic("resume", `${current() || ""}\n${S.request || ""}\n`);
  writeAtomic("switch", "next\n");
  quit();
}

function loadResume() {
  const lines = read("resume").split("\n");
  try { fs.unlinkSync(p("resume")); } catch { return; }
  if (lines.length > 1 && lines[1] && lines[1] === read("focus").trim()) {
    S.request = lines[1];
    S.resumeTo = lines[0];
  }
}

function quit() {
  S.quitting = true;
  cleanup();
  root.stop(0);
}

let cleaned = false;
function cleanup() {
  if (cleaned) return;
  cleaned = true;
  bridge.stop();
}
process.on("exit", cleanup);
for (const sig of ["SIGTERM", "SIGHUP", "SIGINT"]) process.on(sig, () => { cleanup(); process.exit(0); });

if (hosted) {
  const { Worker } = require("node:worker_threads");
  const dir = process.argv[4], socket = path.join(dir, "host.sock");
  const size = S.want = JSON.parse(process.argv[5]);
  const native = require(`@zenbu-labs/pixel-native-${process.platform}-${process.arch}/pixel.node`);
  pixel.setBinding(native);
  host = new Worker(path.join(__dirname, "frame-host.js"), {
    workerData: { socket, size, frame: path.join(dir, "frame"), arrivals: arrivals.buffer },
  });
  host.on("message", (message) => {
    if (message.frame) { S.frame = message.frame; notify({ frame: true }); announce(); return; }
    startRoot({ engine: new native.PixelEngine(undefined, undefined, process.env,
      { socket, pane: "explain", name: "explain" }), keyEventTypes: true });
    require("node:readline").createInterface({ input: process.stdin }).on("line", (line) => {
      const event = JSON.parse(line);
      if (event.type === "page") {
        generation = event.generation;
        S.names = event.names;
        S.idx = event.idx;
        if (event.reset) S.top.set(current(), 0);
        if (event.settings) reloadSettings();
        else refresh();
      } else if (event.type === "key") {
        S.count = event.count;
        S.pending = event.pending;
        key(event.key, event.ctrl);
      } else {
        if (event.type === "size") S.want = event;
        host.postMessage(event);
      }
    }).on("close", () => { cleanup(); host.postMessage({ type: "stop" }); root.stop(); process.exit(0); });
  });
} else {
  startRoot({});
  S.settings = settingsStamp();
  loadResume();
  // Native events cut latency for atomic gallery writes. Keep the timer for
  // settings, in-place changes and filesystems without notifications.
  try {
    const watcher = fs.watch(GALLERY, (_, name) => {
      if (!name || name === "focus" || name === "order" || name === current()) poll();
    });
    watcher.on("error", () => watcher.close());
  } catch {}
  setInterval(poll, POLL_MS);
  poll();
}
