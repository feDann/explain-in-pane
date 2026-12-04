"use strict";

// Run Pixel's guest-frame host on a worker. The native engine can synchronously ask
// the host for terminal geometry while the main JS thread is constructing its root.
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");
const { workerData, parentPort } = require("node:worker_threads");
const { OwnerServer } = require(path.join(path.dirname(require.resolve("@zenbu-labs/pixel")), "host/server.js"));
// Frames received so far, shared with the main thread: it reads the count when it submits a
// render, to tell the frames that came before it from the ones that show it.
const arrivals = new Int32Array(workerData.arrivals);
let size = workerData.size, guest;
const server = new OwnerServer(workerData.socket, () => ({
  width: size.width / size.cols, height: size.height / size.rows,
}));
server.onJoin = (joined) => {
  guest = joined;
  guest.onFrame = (frame) => {
    const number = Atomics.add(arrivals, 0, 1) + 1;
    try {
      const rgba = fs.readFileSync(frame.path);
      for (let i = 0; i < rgba.length; i += 4) {
        const blue = rgba[i];
        rgba[i] = rgba[i + 2];
        rgba[i + 2] = blue;
      }
      const encoded = zlib.deflateSync(rgba, { level: 1 }).toString("base64");
      const chunks = [];
      for (let i = 0; i < encoded.length; i += 4096) {
        const header = i ? "" : `a=T,f=32,o=z,s=${frame.width},v=${frame.height},p=1,C=1,q=2,`;
        chunks.push(`\x1b_G${header}m=${i + 4096 < encoded.length ? 1 : 0};${encoded.slice(i, i + 4096)}\x1b\\`);
      }
      fs.writeFileSync(workerData.frame + ".tmp", chunks.join(""));
      fs.renameSync(workerData.frame + ".tmp", workerData.frame);
      parentPort.postMessage({ frame: number });
    } finally { frame.ack(); }
  };
  guest.send({ type: "init", ...size, colors: { foreground: null, background: null, palette: [] }, focused: true });
};
parentPort.on("message", (event) => {
  if (event.type === "size") size = event;
  if (event.type === "stop") { server.stop(); parentPort.close(); }
  else guest?.send(event);
});
server.server.once("listening", () => parentPort.postMessage("ready"));
