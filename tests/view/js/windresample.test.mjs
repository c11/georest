import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SRC = readFileSync(new URL("../../../src/georest/view/static/js/wind-particles.js", import.meta.url), "utf8");

function particles() {
  const win = { setInterval: () => 0, requestAnimationFrame: () => 0, cancelAnimationFrame: () => {}, console };
  win.window = win;
  vm.runInNewContext(SRC, { window: win, console, Math, Float32Array, Uint8Array, Array, Object, String, Number, JSON, Date, isFinite, parseFloat, parseInt });
  return win.geeVizWindParticles;
}

// comments out, so an explanation that mentions the code cannot pass for it
const code = SRC.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'])\/\/.*$/gm, "$1");

test("the comment stripper keeps code and drops comments", () => {
  assert.ok(code.includes("function cfgFrom"));
  assert.ok(!code.includes("Ceiling on the zoom of the u/v tiles"));
});

test("a layer sets how deep its u/v tiles go; Earth Engine wind keeps zoom 10", () => {
  const W = particles();
  assert.equal(W._cfgFrom({ windMaxTileZoom: 15 }).maxTileZoom, 15);
  assert.equal(W._cfgFrom({}).maxTileZoom, 10);
  assert.equal(W._tileZoomFor({ maxTileZoom: 15 }, 18), 15);
  assert.equal(W._tileZoomFor({ maxTileZoom: 15 }, 12), 12);
  assert.equal(W._tileZoomFor({ maxTileZoom: 10 }, 12), 10);
  assert.equal(W._tileZoomFor({ maxTileZoom: 10 }, 0), 0);
});

test("nearest draws the speed colors without the browser's smoothing; anything else keeps it", () => {
  const W = particles();
  assert.equal(W._cfgFrom({ windResample: "nearest" }).smooth, false);
  assert.equal(W._cfgFrom({ windResample: "bilinear" }).smooth, true);
  assert.equal(W._cfgFrom({ windResample: "cubic" }).smooth, true);
  assert.equal(W._cfgFrom({}).smooth, true); // Earth Engine tiles: already bicubic
});

test("the tile zoom and the speed paint use them", () => {
  assert.match(code, /st\.tileZoom = tileZoomFor\(st\.cfg,/);
  assert.match(code, /imageSmoothingEnabled = st\.cfg\.smooth/);
  assert.ok(!/Math\.min\(MAX_TILE_ZOOM,/.test(code), "the fixed ceiling is still applied");
});
