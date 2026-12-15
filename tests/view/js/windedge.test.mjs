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

test("a particle disappears at the edge of the wind data: never past it, never parked along it", () => {
  const W = particles();
  const st = stateWithHalfAField();
  const p = { x: 30, y: 50, hx: 30, hy: 50, xs: [], ys: [], age: 0, maxAge: 1000, dead: false, retiring: false, retire: 0 };
  st.particles = [p];
  const xs = [];
  let frames = 0;
  while (!p.dead && frames < 40) {
    W._frame(st);
    frames += 1;
    if (!p.dead) xs.push(p.x);
  }
  assert.ok(p.dead, `it was still going after ${frames} frames, at x ${p.x.toFixed(1)}`);
  // every place it was drawn has wind: it never stepped off the data
  for (const x of xs) assert.ok(W._fieldAt(st, x, 50), `drawn at x ${x.toFixed(1)}, where there is no wind`);
  // it got right up to the edge (one 2 px step from it) before it went
  assert.ok(!W._fieldAt(st, Math.max(...xs) + 2, 50), `it stopped short of the edge, at ${Math.max(...xs).toFixed(1)}`);
  // and it leaves no trail behind in the frame it goes
  assert.equal(p.xs.length, 0);
});

test("where the wind runs past the screen, a particle slides off the screen instead of vanishing at its border", () => {
  const W = particles();
  const st = stateWithHalfAField();
  st.fieldOk.fill(1);
  for (let i = 0; i < st.fieldOk.length; i++) st.field[i * 2] = 2;
  const p = { x: 80, y: 50, hx: 80, hy: 50, xs: [], ys: [], age: 0, maxAge: 1000, dead: false, retiring: false, retire: 0 };
  st.particles = [p];
  let furthest = 0;
  for (let i = 0; i < 60 && !p.dead; i++) {
    W._frame(st);
    if (!p.dead) furthest = Math.max(furthest, p.x);
  }
  assert.ok(furthest > st.w, `it vanished at x ${furthest.toFixed(1)}, inside the ${st.w} px screen`);
});
