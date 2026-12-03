// Lidar points on the map (js/plugins/lidar.js): the view server's binary
// answer, the colors, the legend, and how a document's lidar.points layer
// becomes a layer the plug-in draws.
import { test } from "node:test";
import assert from "node:assert/strict";
import { parsePoints, pointColors, lidarLegend, pointsUrl, passes, ASPRS_CLASSES, lidarPlugin } from "../../../src/georest/view/static/js/plugins/lidar.js";
import { pluginFor } from "../../../src/georest/view/static/js/plugins/index.js";
import { createStore } from "../../../src/georest/view/static/js/state.js";
import { createMapApi } from "../../../src/georest/view/static/js/api.js";
import { applyDocument } from "../../../src/georest/view/static/js/document.js";

// what georest.lidar.encode_points writes
function encode(head, pts) {
  const meta = new TextEncoder().encode(JSON.stringify(head));
  let off = 4 + meta.length;
  off += (8 - (off % 8)) % 8;
  const n = head.n;
  const buf = new ArrayBuffer(off + n * (8 + 8 + 4 + 2 + 1));
  new DataView(buf).setUint32(0, meta.length, true);
  new Uint8Array(buf, 4, meta.length).set(meta);
  new Float64Array(buf, off, n).set(pts.lon); off += 8 * n;
  new Float64Array(buf, off, n).set(pts.lat); off += 8 * n;
  new Float32Array(buf, off, n).set(pts.z); off += 4 * n;
  new Uint16Array(buf, off, n).set(pts.intensity); off += 2 * n;
  new Uint8Array(buf, off, n).set(pts.classification);
  return buf;
}

const PTS = { lon: [-105.2901234567, -105.29], lat: [40.0012345678, 40.002], z: [1700, 1720], intensity: [10, 300], classification: [2, 5] };
const HEAD = { n: 2, z: [1700, 1720], intensity: [10, 300], classes: [2, 5], thinned: false };

test("the server's points are read back exactly, positions to the centimeter", () => {
  const p = parsePoints(encode(HEAD, PTS));
  assert.equal(p.n, 2);
  assert.equal(p.head.thinned, false);
  assert.equal(p.positions.length, 4); // lon, lat interleaved
  assert.equal(p.positions[0], -105.2901234567);
  assert.equal(p.positions[1], 40.0012345678);
  assert.deepEqual(Array.from(p.z), [1700, 1720]);
  assert.deepEqual(Array.from(p.classification), [2, 5]);
});

test("an empty view parses to no points", () => {
  const p = parsePoints(encode({ n: 0, thinned: false }, { lon: [], lat: [], z: [], intensity: [], classification: [] }));
  assert.equal(p.n, 0);
  assert.equal(p.positions.length, 0);
});

test("height colors run the palette from min to max, defaulting to the view's range", () => {
  const p = parsePoints(encode(HEAD, PTS));
  const c = pointColors(p, { color: "height", palette: ["000000", "ffffff"] });
  assert.deepEqual(Array.from(c.slice(0, 4)), [0, 0, 0, 255]);
  assert.deepEqual(Array.from(c.slice(4, 8)), [255, 255, 255, 255]);
  const fixed = pointColors(p, { color: "height", palette: ["000000", "ffffff"], min: 1690, max: 1710 });
  assert.deepEqual(Array.from(fixed.slice(4, 8)), [255, 255, 255, 255]); // clamped past max
  assert.ok(fixed[0] > 0 && fixed[0] < 255);
});

test("classification colors are the ASPRS classes", () => {
  const p = parsePoints(encode(HEAD, PTS));
  const c = pointColors(p, { color: "classification" });
  const hex = (i) => "#" + Array.from(c.slice(i * 4, i * 4 + 3)).map((v) => v.toString(16).padStart(2, "0")).join("");
  assert.equal(hex(0), ASPRS_CLASSES[2].color.toLowerCase());
  assert.equal(hex(1), ASPRS_CLASSES[5].color.toLowerCase());
});

test("the legend is a ramp for height and intensity, the classes present for classification", () => {
  const ramp = lidarLegend({ color: "height", palette: ["000000", "ffffff"] }, "Lidar", HEAD);
  assert.equal(ramp.type, "ramp");
  assert.deepEqual([ramp.min, ramp.max], [1700, 1720]);
  assert.match(ramp.labels[0], /m$/);
  const cls = lidarLegend({ color: "classification" }, "Lidar", HEAD);
  assert.equal(cls.type, "classes");
  assert.deepEqual(cls.items.map((i) => i.label), ["Ground", "High vegetation"]);
});

test("each view is asked for by its bounds and the point budget", () => {
  const url = pointsUrl({ base: "http://127.0.0.1:9/", id: "abc" }, [-105.3, 40, -105.2, 40.1], 300000);
  assert.equal(url, "http://127.0.0.1:9/cog/lidar/abc?bbox=-105.3,40,-105.2,40.1&max=300000");
});

test("a document's lidar.points layer becomes a lidar layer the plug-in draws", () => {
  const store = createStore();
  const api = createMapApi(store, {});
  const doc = {
    geoview: 1, cog: { base: "http://127.0.0.1:9" },
    layers: [{ id: "l1", type: "lidar.points", name: "Lidar", visible: true, viz: { color: "height", pointSize: 2 }, source: { id: "abc", bounds: [-105.3, 40, -105.2, 40.1] } }],
  };
  const out = applyDocument({ api }, doc, {});
  assert.equal(out.skipped, 0);
  const [layer] = store.get().layers;
  assert.equal(layer.kind, "lidar");
  assert.deepEqual(layer.item.lidar, { base: "http://127.0.0.1:9", id: "abc", bounds: [-105.3, 40, -105.2, 40.1] });
  assert.equal(pluginFor("lidar"), lidarPlugin);
  assert.equal(lidarPlugin.needsEE, false);
});

test("a view loads in two passes: a quick coarse preview, then the full budget", () => {
  assert.deepEqual(passes(300000), [50000, 300000]);
  assert.deepEqual(passes(60000), [10000, 60000]);
  assert.deepEqual(passes(20000), [20000]); // small budgets need no preview
});

// ---- the 3D view ----
import { positions3d, viewState3d, drapeLayers, USGS_IMAGERY } from "../../../src/georest/view/static/js/plugins/lidar.js";

test("3D positions put each point at its height above the view's lowest point, exaggerated if asked", () => {
  const p = parsePoints(encode(HEAD, PTS));
  const xyz = positions3d(p, 1);
  assert.equal(xyz.length, 6);
  assert.deepEqual([xyz[0], xyz[1], xyz[2]], [-105.2901234567, 40.0012345678, 0]);
  assert.equal(xyz[5], 20);
  assert.equal(positions3d(p, 3)[5], 60);
});

test("the 3D view opens where the 2D map is, tilted (deck.gl zoom is one less than Google's)", () => {
  const map = { getCenter: () => ({ lat: () => 40.004, lng: () => -105.29 }), getZoom: () => 17 };
  const v = viewState3d(map);
  assert.deepEqual([v.longitude, v.latitude, v.zoom], [-105.29, 40.004, 16]);
  assert.ok(v.pitch >= 45 && v.pitch <= 60);
  assert.equal(v.bearing, 0);
});

test("the visible tile layers are draped under the points, bottom first, with their opacity", () => {
  const url = (c, z) => `t/${z}/${c.x}/${c.y}.png`;
  const layers = [
    { id: "a", name: "Height above ground", kind: "tile", visible: true, opacity: 0.7, item: url },
    { id: "b", name: "Off", kind: "tile", visible: false, opacity: 1, item: url },
    { id: "c", name: "Points", kind: "lidar", visible: true, opacity: 1, item: { lidar: {} } },
    { id: "d", name: "EE", kind: "ee", visible: true, opacity: 1, item: {} },
  ];
  const d = drapeLayers(layers, ["c", "a", "b", "d"]); // order: top first
  assert.deepEqual(d.map((x) => x.id), ["a"]);
  assert.equal(d[0].opacity, 0.7);
  assert.equal(d[0].urlFor({ x: 3, y: 4 }, 12), "t/12/3/4.png");
  assert.match(USGS_IMAGERY, /basemap\.nationalmap\.gov.*USGSImageryOnly.*\{z\}\/\{y\}\/\{x\}/);
});
