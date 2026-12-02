import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

// wind-particles.js is a browser script (an IIFE on window); run it with a
// stand-in window and reach its testing seams.
function particles() {
  const src = readFileSync(new URL("../../../src/georest/view/static/js/wind-particles.js", import.meta.url), "utf8");
  const win = { setInterval: () => 0, requestAnimationFrame: () => 0, cancelAnimationFrame: () => {}, console };
  win.window = win;
  vm.runInNewContext(src, { window: win, console, Math, Float32Array, Uint8Array, Array, Object, String, Number, JSON, Date, isFinite, parseFloat, parseInt });
  return win.geeVizWindParticles;
}

// a canvas 100 px wide with wind toward the east (2 px a frame) over its left half only
function stateWithHalfAField() {
  const sp = 10, gw = 11, gh = 11;
  const field = new Float32Array(gw * gh * 2);
  const ok = new Uint8Array(gw * gh);
  for (let y = 0; y < gh; y++) {
    for (let x = 0; x < gw; x++) {
      const i = y * gw + x;
      if (x <= 5) { field[i * 2] = 2; ok[i] = 1; }
    }
  }
  const ctx = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => {}), set: (t, k, v) => ((t[k] = v), true) });
  return {
    ctx, w: 100, h: 100, field, fieldOk: ok, fieldAny: true, fieldSpacing: sp, fieldW: gw, fieldH: gh,
    cfg: { trailLength: 8, lineCap: "round", rgb: [255, 255, 255], lineWidth: 1, alpha: 1, minAge: 1000, maxAge: 1001 },
  };
}

test("a particle reaching the edge of the wind data carries on a little, then retires instead of piling up", () => {
  const W = particles();
  const st = stateWithHalfAField();
  const p = { x: 30, y: 50, hx: 30, hy: 50, xs: [], ys: [], age: 0, maxAge: 1000, dead: false, retiring: false, retire: 0 };
  st.particles = [p];
  const edge = 50; // the field's last whole cell ends here
  const xs = [];
  for (let i = 0; i < 40 && !p.dead && !p.retiring; i++) {
    W._frame(st);
    xs.push(p.x);
  }
  assert.ok(Math.max(...xs) > edge, `it stopped at the edge (${Math.max(...xs).toFixed(1)})`);
  assert.ok(Math.max(...xs) < edge + 30, "and only a little past it");
  assert.ok(p.retiring || p.dead, "then it fades out rather than sitting at the edge until it is old");
});
