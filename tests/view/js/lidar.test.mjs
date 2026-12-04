// Lidar points on the map (js/plugins/lidar.js): the view server's binary
// answer, the colors, the legend, and how a document's lidar.points layer
// becomes a layer the plug-in draws.
import { test } from "node:test";
import assert from "node:assert/strict";
import { parsePoints, pointColors, lidarLegend, pointsUrl, passes, ASPRS_CLASSES, lidarPlugin, queryRadius } from "../../../src/georest/view/static/js/plugins/lidar.js";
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
  const buf = new ArrayBuffer(off + n * (8 + 8 + 4 + 4 + 2 + 1));
  new DataView(buf).setUint32(0, meta.length, true);
  new Uint8Array(buf, 4, meta.length).set(meta);
  new Float64Array(buf, off, n).set(pts.lon); off += 8 * n;
  new Float64Array(buf, off, n).set(pts.lat); off += 8 * n;
  new Float32Array(buf, off, n).set(pts.z); off += 4 * n;
  new Float32Array(buf, off, n).set(pts.hag || pts.z.map(() => 0)); off += 4 * n;
  new Uint16Array(buf, off, n).set(pts.intensity); off += 2 * n;
  new Uint8Array(buf, off, n).set(pts.classification);
  return buf;
}

const PTS = { lon: [-105.2901234567, -105.29], lat: [40.0012345678, 40.002], z: [1700, 1720], hag: [0, 18.5], intensity: [10, 300], classification: [2, 5] };
const HEAD = { n: 2, z: [1700, 1720], height_above_ground: [0, 18.5], intensity: [10, 300], classes: [2, 5], thinned: false };

test("the server's points are read back exactly, positions to the centimeter", () => {
  const p = parsePoints(encode(HEAD, PTS));
  assert.equal(p.n, 2);
  assert.equal(p.head.thinned, false);
  assert.equal(p.positions.length, 4); // lon, lat interleaved
  assert.equal(p.positions[0], -105.2901234567);
  assert.equal(p.positions[1], 40.0012345678);
  assert.deepEqual(Array.from(p.z), [1700, 1720]);
  assert.deepEqual(Array.from(p.classification), [2, 5]);
  assert.deepEqual(Array.from(p.hag), [0, 18.5]);
});

test("height above ground colors run from 0 (the ground) to the view's tallest, in meters", () => {
  const p = parsePoints(encode({ ...HEAD, height_above_ground: [-0.4, 18.5] }, PTS));
  const c = pointColors(p, { color: "height_above_ground", palette: ["000000", "ffffff"] });
  assert.deepEqual(Array.from(c.slice(0, 4)), [0, 0, 0, 255]); // the ground, at 0
  assert.deepEqual(Array.from(c.slice(4, 8)), [255, 255, 255, 255]);
  const lg = lidarLegend({ color: "height_above_ground" }, "Canopy", p.head);
  assert.equal(lg.min, 0);
  assert.deepEqual(lg.labels, ["0 m", "19 m"]);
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

test("before any points are read (a hidden layer) the legend comes from the viz, so its toggle shows from the start", () => {
  const h = lidarLegend({ color: "height" }, "Lidar", null);
  assert.equal(h.type, "ramp");
  assert.equal(h.palette.length, 5);
  assert.deepEqual(h.labels, ["Low", "High"]); // the view's range is not known yet
  const hag = lidarLegend({ color: "height_above_ground", max: 25 }, "Lidar", null);
  assert.deepEqual(hag.labels, ["0 m", "25 m"]);
  const fixed = lidarLegend({ color: "intensity", min: 10, max: 900 }, "Lidar", null);
  assert.deepEqual(fixed.labels, ["10", "900"]);
  const cls = lidarLegend({ color: "classification" }, "Lidar", null);
  assert.deepEqual(cls.items.map((i) => i.label), ["Unclassified", "Ground", "Low vegetation", "Medium vegetation", "High vegetation", "Building", "Water"]);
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
import { positions3d, viewState3d, drapeLayers, USGS_IMAGERY, BASEMAPS_3D, basemap3dFor, TERRARIUM, terrainDecoder, layers3d, terrariumMeters, tilePixel, googleSpec, googleTileUrl, googleLabelsSpec, paintTile, mercator } from "../../../src/georest/view/static/js/plugins/lidar.js";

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

test("on relief, points sit at their true heights, exaggerated about the ground in view", () => {
  const p = parsePoints(encode(HEAD, PTS));
  assert.deepEqual(Array.from(positions3d(p, 1, true, 1650)).filter((_, i) => i % 3 === 2), [1700, 1720]);
  // the ground stays put; heights above it double
  assert.deepEqual(Array.from(positions3d(p, 2, true, 1650)).filter((_, i) => i % 3 === 2), [1750, 1790]);
});

test("the terrain is AWS's open Terrarium tiles, decoded to meters and exaggerated alike", () => {
  assert.match(TERRARIUM, /elevation-tiles-prod\/terrarium\/\{z\}\/\{x\}\/\{y\}\.png/);
  const d = terrainDecoder(1);
  // Terrarium: (R * 256 + G + B / 256) - 32768 meters
  assert.equal(130 * d.rScaler + 0 * d.gScaler + 0 * d.bScaler + d.offset, 130 * 256 - 32768);
  // exaggerated about the ground: an elevation of 1700 m over ground at 1650 becomes 1750 at 2x
  const d2 = terrainDecoder(2, 1650);
  const elev = (e) => {
    const v = e + 32768;
    const r = Math.floor(v / 256), g = Math.floor(v - r * 256), b = (v - r * 256 - g) * 256;
    return r * d2.rScaler + g * d2.gScaler + b * d2.bScaler + d2.offset;
  };
  assert.ok(Math.abs(elev(1700) - 1750) < 1e-6 && Math.abs(elev(1650) - 1650) < 1e-6);
});

test("the 3D basemap follows the 2D basemap menu, among USGS's public basemaps", () => {
  assert.equal(basemap3dFor("satellite", false), "imagery");
  assert.equal(basemap3dFor("satellite", true), "imagery"); // USGS's imagery-with-labels tiles answer 404
  assert.equal(basemap3dFor("map", true), "topo");
  assert.equal(basemap3dFor("terrain", false), "relief");
  assert.equal(basemap3dFor("darkterrain", true), "relief");
  assert.equal(basemap3dFor("something-else", false), "imagery");
  assert.deepEqual(Object.keys(BASEMAPS_3D).sort(), ["imagery", "relief", "topo"]);
  for (const key of ["imagery", "topo", "relief"]) {
    assert.match(BASEMAPS_3D[key].url, /basemap\.nationalmap\.gov.*\{z\}\/\{y\}\/\{x\}/);
  }
});

test("on relief the camera looks at the ground's height, or it would sit under the terrain", () => {
  const map = { getCenter: () => ({ lat: () => 40, lng: () => -105 }), getZoom: () => 17 };
  assert.deepEqual(viewState3d(map).position, [0, 0, 0]);
  assert.deepEqual(viewState3d(map, 1700).position, [0, 0, 1700]);
});

// deck.gl stand-ins that keep what they were made with
const fakeDeck = Object.fromEntries(["TerrainLayer", "TileLayer", "BitmapLayer", "PointCloudLayer", "_TerrainExtension", "ScatterplotLayer", "PathLayer", "GeoJsonLayer"].map((name) => [
  name, class { constructor(props) { this.kind = name; this.props = props || {}; } },
]));

test("the 3D layers: terrain textured with the basemap, drapes on it, then the points at their heights", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const active = new Map([["l1", { viz: { pointSize: 3 }, last: () => p }]]);
  const drapes = [{ id: "a", urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`, opacity: 0.5 }];
  const relief = layers3d(fakeDeck, { exaggeration: 2, relief: true, base: "topo" }, drapes, active, 1650);
  assert.deepEqual(relief.map((l) => l.kind), ["TerrainLayer", "TileLayer", "PointCloudLayer"]);
  assert.equal(relief[0].props.texture, BASEMAPS_3D.topo.url);
  assert.equal(relief[0].props.elevationDecoder.offset, terrainDecoder(2, 1650).offset);
  // one terrain mesh, with the rasters painted on it (deck.gl's terrain extension): each raster
  // at its own tiles' detail (not the terrain's zoom 15), and its opacity its own
  assert.equal(relief[0].props.operation, "terrain+draw");
  assert.ok(relief[1].props.extensions.some((e) => e.kind === "_TerrainExtension"));
  // painted per terrain tile, so each zoom deeper is four times the tiles in a tilted view: 17 (a meter or so)
  assert.equal(relief[1].props.maxZoom, 17);
  assert.equal(relief[1].props.opacity, 0.5);
  const z = relief[2].props.data.attributes.getPosition.value;
  assert.deepEqual([z[2], z[5]], [1750, 1790]);
  assert.equal(relief[2].props.pointSize, 3);
  const flat = layers3d(fakeDeck, { exaggeration: 1, relief: false, base: "imagery" }, drapes, active, 1650);
  assert.deepEqual(flat.map((l) => l.kind), ["TileLayer", "TileLayer", "PointCloudLayer"]);
  assert.equal(flat[1].props.opacity, 0.5);
  assert.equal(flat[2].props.data.attributes.getPosition.value[2], 0); // the lowest point, on the flat basemap
});

test("in 3D the points take the lidar layer's opacity", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const active = new Map([["l1", { viz: {}, last: () => p, opacity: () => 0.4 }]]);
  const out = layers3d(fakeDeck, { exaggeration: 1, relief: false, base: "imagery" }, [], active, 0);
  assert.equal(out[out.length - 1].props.opacity, 0.4);
});

test("the ground under the camera is read from one Terrarium pixel", () => {
  // Terrarium: (R * 256 + G + B / 256) - 32768
  assert.equal(terrariumMeters(134, 196, 128), 134 * 256 + 196 + 0.5 - 32768);
  // Boulder at zoom 12: column (180 - 105.29) / 360 * 4096 = 850.06, row 1550
  const t = tilePixel(-105.29, 40.004, 12);
  assert.deepEqual([t.x, t.y], [850, 1550]);
  assert.ok(t.px >= 0 && t.px < 256 && t.py >= 0 && t.py < 256);
  // the tile's west edge is pixel 0
  const west = tilePixel(-180, 0, 1);
  assert.deepEqual([west.x, west.px], [0, 0]);
});

test("Google's tiles in 3D: the 2D map's basemap, its labels drawn apart, above every layer", () => {
  // the basemap never carries labels: they are their own layer, on top
  assert.deepEqual(googleSpec("satellite"), { mapType: "satellite", language: "en-US", region: "US" });
  assert.equal(googleSpec("map").mapType, "roadmap");
  assert.ok(googleSpec("map").styles.some((s) => s.elementType === "labels"));
  const dark = googleSpec("darkterrain");
  assert.equal(dark.mapType, "terrain");
  assert.deepEqual(dark.layerTypes, ["layerRoadmap"]); // terrain needs it
  assert.ok(dark.styles.some((s) => s.elementType === "labels"));
  // labels: a transparent roadmap overlay, styled as the 2D labels overlay is
  const sat = googleLabelsSpec("satellite");
  assert.equal(sat.overlay, true);
  assert.deepEqual(sat.layerTypes, ["layerRoadmap"]);
  assert.ok(sat.styles.some((s) => s.elementType === "labels.text.fill")); // light text on imagery
  assert.ok(!googleLabelsSpec("map").styles.some((s) => s.elementType === "labels.text.fill"));
  // the Map Tiles API takes whole-number weights only (0.01 is refused with a 400):
  // the 2D overlay's hairline strokes are left out instead
  for (const k of ["satellite", "map", "terrain", "darkterrain"]) {
    for (const rule of googleLabelsSpec(k).styles) {
      for (const st of rule.stylers) if ("weight" in st) assert.ok(Number.isInteger(st.weight), JSON.stringify(rule));
    }
  }
  assert.ok(googleLabelsSpec("map").styles.some((r) => r.elementType === "geometry" && r.stylers[0].visibility === "off"));
  assert.equal(googleTileUrl("SESSION", "KEY"), "https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=SESSION&key=KEY");
});

test("in 3D the labels are the top layer, over the drapes and points, and absent when labels are off", () => {
  const drapes = [{ id: "h", urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`, opacity: 1 }];
  const base = { exaggeration: 1, relief: true, base: "imagery", baseUrl: "B/{z}/{x}/{y}", baseMaxZoom: 20 };
  const on = layers3d(fakeDeck, { ...base, labelsUrl: "L/{z}/{x}/{y}" }, drapes, new Map(), 0).filter(Boolean);
  const top = on[on.length - 1];
  assert.equal(top.props.texture, "L/{z}/{x}/{y}");
  assert.equal(top.props.parameters.depthCompare, "always"); // over everything, as on the 2D map
  const flat = layers3d(fakeDeck, { ...base, relief: false, labelsUrl: "L/{z}/{x}/{y}" }, drapes, new Map(), 0).filter(Boolean);
  assert.equal(flat[flat.length - 1].props.id.startsWith("labels"), true);
  const off = layers3d(fakeDeck, base, drapes, new Map(), 0).filter(Boolean);
  assert.ok(!off.some((l) => String(l.props.id).startsWith("labels")));
});

test("in 2D points are painted into map tiles, so they stack with the layers and labels cover them", () => {
  // Boulder at zoom 12 is in tile (850, 1550); a point there lands on its pixel, in its color
  const p = { n: 2, positions: new Float64Array([-105.29, 40.004, 0, 0]), colors: new Uint8Array([255, 0, 0, 255, 0, 255, 0, 255]) };
  const m = mercator(p);
  const px = new Uint32Array(256 * 256);
  const drawn = paintTile(px, 256, m, p.colors, p.n, { x: 850, y: 1550 }, 12, 1);
  assert.equal(drawn, 1); // only the Boulder point is in this tile
  const x = Math.floor(((-105.29 + 180) / 360) * 4096 * 256 - 850 * 256);
  const i = px.findIndex((v) => v !== 0);
  assert.equal(i % 256, x);
  const bytes = new Uint8Array(px.buffer, i * 4, 4);
  assert.deepEqual([...bytes], [255, 0, 0, 255]);
  // a point 3 px across covers 9 pixels; tiles wrap around the date line
  const big = new Uint32Array(256 * 256);
  paintTile(big, 256, m, p.colors, p.n, { x: 850 + 4096, y: 1550 }, 12, 3);
  assert.equal(big.filter((v) => v !== 0).length, 9);
});

test("a Google basemap in 3D replaces USGS's, and a new session draws new tiles", () => {
  const dk = fakeDeck;
  const g1 = { exaggeration: 1, relief: true, base: "imagery", baseUrl: "https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=A&key=K", baseMaxZoom: 20 };
  const g2 = { ...g1, baseUrl: g1.baseUrl.replace("session=A", "session=B") };
  const a = layers3d(dk, g1, [], new Map(), 0);
  const b = layers3d(dk, g2, [], new Map(), 0);
  assert.equal(a[0].props.texture, g1.baseUrl);
  assert.notEqual(a[0].props.id, b[0].props.id);
  const flat = layers3d(dk, { ...g1, relief: false }, [], new Map(), 0);
  assert.equal(flat[0].props.maxZoom, 20);
});

test("in 3D the layer list's order stacks rasters and points: a raster above the points covers them", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const active = new Map([["pts", { viz: {}, last: () => p }]]);
  const drapes = [{ id: "ras", urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`, opacity: 1 }];
  for (const relief of [true, false]) {
    const st = { exaggeration: 1, relief, base: "imagery" };
    // the raster on top of the list: drawn after the points, over them
    const over = layers3d(fakeDeck, { ...st, order: ["ras", "pts"] }, drapes, active, 0);
    assert.deepEqual(over.map((l) => l.props.id.split("-")[0]), [relief ? "terrain" : "basemap", "points", "drape"]);
    assert.equal(over[2].props.parameters.depthCompare, "always");
    // the points on top: the raster lies on the ground under them
    const under = layers3d(fakeDeck, { ...st, order: ["pts", "ras"] }, drapes, active, 0);
    assert.deepEqual(under.map((l) => l.props.id.split("-")[0]), [relief ? "terrain" : "basemap", "drape", "points"]);
    assert.ok(!under[1].props.parameters);
  }
});

test("points take their colors from another layer: the pixel under each point, in that layer's tiles", async () => {
  const { colorsFromLayer, layerTiles } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const p = parsePoints(encode(HEAD, PTS));
  const z = 18;
  const tiles = layerTiles(p, z);
  assert.ok(tiles.length >= 1 && tiles.every((t) => t.z === z));
  // every tile is solid: red in one, blue elsewhere; a missing tile leaves its points gray
  const asked = [];
  const red = (url) => (asked.push(url), { width: 256, height: 256, data: new Uint8ClampedArray(256 * 256 * 4).fill(0).map((v, i) => (i % 4 === 0 || i % 4 === 3 ? 255 : 0)) });
  const colors = await colorsFromLayer(p, (c, zz) => `L/${zz}/${c.x}/${c.y}`, z, red);
  assert.deepEqual(Array.from(colors.slice(0, 4)), [255, 0, 0, 255]);
  assert.equal(new Set(asked).size, tiles.length); // each tile read once
  const none = await colorsFromLayer(p, (c, zz) => `L/${zz}/${c.x}/${c.y}`, z, () => null);
  assert.deepEqual(Array.from(none.slice(0, 4)), [128, 128, 128, 255]);
});

test("the zoom read for a layer's colors keeps the tiles to a few dozen", async () => {
  const { colorZoom } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const near = { n: 2, positions: new Float64Array([-105.29, 40.0, -105.2895, 40.0005]) };
  const wide = { n: 2, positions: new Float64Array([-105.4, 39.9, -105.2, 40.1]) };
  assert.equal(colorZoom(near), 18);
  assert.ok(colorZoom(wide) < 15);
});

test("a lidar layer shown as a surface is its surface model in 3D, draped with its color layer", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const active = new Map([["l1", { viz: { show: "surface", color: { layer: "naip" } }, lidar: { base: "http://127.0.0.1:1", id: "abc", bounds: [-105.3, 40.0, -105.29, 40.01] }, last: () => p }]]);
  const st = { exaggeration: 1, relief: true, base: "imagery", templateFor: (id) => (id === "naip" ? "N/{z}/{x}/{y}" : null) };
  const out = layers3d(fakeDeck, st, [], active, 1650);
  const surf = out.find((l) => l.props.id.startsWith("surface-"));
  assert.ok(surf && !out.some((l) => l.kind === "PointCloudLayer"));
  assert.equal(surf.props.elevationData, "http://127.0.0.1:1/cog/lidar/abc/surface/{z}/{x}/{y}.png");
  assert.equal(surf.props.texture, "N/{z}/{x}/{y}");
  assert.ok(surf.props.meshMaxError <= 0.5); // keeps roofs and crowns
  // only the tiles over the lidar (a tilted view would ask for hundreds), at most zoom 16
  assert.deepEqual(surf.props.extent, [-105.3, 40.0, -105.29, 40.01]);
  assert.ok(surf.props.maxZoom <= 16);
  // the heights it spans, known before any tile loads: tiles are picked where
  // the view meets the ground, not sea level (or none fall in the extent)
  const [lo, hi] = surf.props.zRange;
  assert.ok(lo <= 1700 && hi >= 1720 && hi - lo < 500);
  // with no color layer, the basemap is laid on the surface
  const plain = new Map([["l1", { ...active.get("l1"), viz: { show: "surface" } }]]);
  const out2 = layers3d(fakeDeck, { ...st, baseUrl: "B/{z}/{x}/{y}" }, [], plain, 1650);
  assert.equal(out2.find((l) => l.props.id.startsWith("surface-")).props.texture, "B/{z}/{x}/{y}");
});

test("every terrain layer starts knowing the ground's height, so the tiles under the camera load first", () => {
  // deck.gl otherwise picks tiles where the view meets sea level, far from
  // ground 1,650 m up: the foreground stays black while they load
  const drapes = [{ id: "a", urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`, opacity: 1 }];
  const st = { exaggeration: 2, relief: true, base: "imagery", labelsUrl: "L/{z}/{x}/{y}" };
  const out = layers3d(fakeDeck, st, drapes, new Map(), 1650);
  // the terrain and the labels over it; the drape is painted on, picking its tiles
  // for each terrain tile from straight above (a height range would cull them all)
  const terrains = out.filter((l) => l.props.elevationData);
  assert.equal(terrains.length, 2);
  const painted = out.find((l) => l.props.extensions && l.props.extensions.length);
  assert.equal(painted.props.zRange, undefined);
  for (const l of terrains) {
    const [lo, hi] = l.props.zRange;
    // the ground, as drawn: exaggerated about itself, so still at 1650
    assert.ok(lo < 1650 && hi > 1650 && hi - lo < 5000, l.props.id);
  }
});

// what /cog/lidar/<id>/column answers (georest.lidar.LidarPoints.column)
const COLUMN = {
  n: 3, lon: -105.296, lat: 40.002, radius_m: 8,
  points: { d: [-2, 0, 3], e: [-2, 0, 3], n: [1, -4, 2], lon: [-105.29602, -105.296, -105.29596], lat: [40.00201, 40.00196, 40.00202],
    z: [1700, 1712, 1715], hag: [0, 12, 15], classification: [2, 5, 5], intensity: [10, 20, 30], return_number: [3, 1, 2] },
  profile: { height_m: [0.5, 12.5, 15.5], count: [1, 1, 1], by_class: { Ground: [1, 0, 0], "High vegetation": [0, 1, 1] } },
  summary: { points: 3, first_returns: 2, max_height_m: 15, mean_height_m: 13.5, p95_height_m: 14.85, canopy_cover: 1, ground_elevation_m: 1700, classes: { Ground: 1, "High vegetation": 2 } },
};

test("a lidar query shows the column's side view, its profile by height, and a summary", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const layer = { id: "l1", name: "Lidar", viz: { color: "height" } };
  const [side, prof, table] = lidarResults(layer, COLUMN, { point: { lat: 40.002, lng: -105.296 } });
  assert.equal(side.kind, "figure");
  const t = side.data.traces[0];
  assert.deepEqual(t.x, [-2, 0, 3]);
  assert.deepEqual(t.y, [1700, 1712, 1715]);
  assert.equal(t.marker.color.length, 3); // colored as the layer is
  assert.match(side.data.layout.xaxis.title.text, /east/);
  assert.match(side.data.csv, /\n-2,-2,1,-105.29602,40.00201,1700,0,Ground,10,3\n/);
  // the profile: one bar trace per class, in the class's color, stacked
  assert.deepEqual(prof.data.traces.map((x) => x.name), ["Ground", "High vegetation"]);
  assert.equal(prof.data.traces[1].marker.color, ASPRS_CLASSES[5].color);
  assert.equal(prof.data.layout.barmode, "stack");
  assert.equal(table.kind, "table");
  const rows = Object.fromEntries(table.data.rows);
  assert.equal(rows["Canopy cover"], "100%");
  assert.equal(rows["Tallest"], "15.0 m");
  assert.match(table.meta, /8 m/); // the radius read
});


test("the query reads a column about 20 pixels across, whatever the zoom", async () => {
  const { queryRadius } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  assert.ok(queryRadius(40, 18) > 2 && queryRadius(40, 18) < 6);
  assert.equal(queryRadius(40, 10), 30); // at most 30 m
  assert.equal(queryRadius(40, 22), 1); // at least 1 m
});

test("lidar layers answer Query and Chart area", () => {
  const store = createStore();
  const api = createMapApi(store, {});
  const doc = { geoview: 1, cog: { base: "http://127.0.0.1:9" }, layers: [{ id: "l1", type: "lidar.points", name: "Lidar", visible: true, viz: {}, source: { id: "abc", bounds: [-105.3, 40, -105.2, 40.1] } }] };
  applyDocument({ api }, doc, {});
  const [layer] = store.get().layers;
  assert.equal(layer.queryable, true);
  assert.equal(layer.chartable, true);
  assert.equal(typeof lidarPlugin.query, "function");
  assert.equal(typeof lidarPlugin.chart, "function");
});

test("in 3D a click with the Query tool queries the ground, surface or point under it", async () => {
  const { queryAt } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  assert.deepEqual(queryAt({ coordinate: [-105.29, 40.0, 1900] }, "query"), { lat: 40.0, lng: -105.29 });
  assert.equal(queryAt({ coordinate: [-105.29, 40.0] }, "chart"), null); // only the Query tool
  assert.equal(queryAt({ coordinate: null }, "query"), null); // nothing under the click (the sky)
  // what can be clicked: the terrain, the points
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const out = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery" }, [], new Map([["l1", { viz: {}, last: () => p }]]), 1650);
  assert.equal(out[0].props.pickable, true);
  assert.equal(out.find((l) => l.kind === "PointCloudLayer").props.pickable, true);
});

test("in 3D the query is marked as on the 2D map: the pin and the box, over everything", async () => {
  const { cursor3d, mapViewOf } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const mark = { lat: 40.002, lng: -105.296, radius: 15, boxColor: "#ffff00", pin: "#ff834c", pinEdge: "#ffffff" };
  const out = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery", mark, markZ: 1910 }, [], new Map(), 1650);
  const [box, pin] = out.slice(-2);
  assert.equal(pin.kind, "ScatterplotLayer");
  assert.deepEqual(pin.props.data[0].position, [-105.296, 40.002, 1910]);
  assert.equal(pin.props.radiusUnits, "pixels");
  assert.equal(pin.props.parameters.depthCompare, "always");
  assert.equal(box.kind, "PathLayer");
  const path = box.props.data[0].path;
  assert.equal(path.length, 5); // a closed square
  const dLat = 15 / 111320;
  assert.ok(Math.abs(path[0][1] - (40.002 - dLat)) < 1e-9 && Math.abs(path[2][1] - (40.002 + dLat)) < 1e-9);
  // nothing marked: no mark layers
  assert.ok(!layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery" }, [], new Map(), 1650).some((l) => l.kind === "PathLayer"));
  // the Query tool's cursor, as on the 2D map; dragging grabs
  assert.equal(cursor3d({ tool: "query", querying: false }, false), "help");
  assert.equal(cursor3d({ tool: "query", querying: true }, false), "progress");
  assert.equal(cursor3d({ tool: null }, true), "grabbing");
  assert.equal(cursor3d({ tool: null }, false), "grab");
  // the 2D map follows the 3D camera (deck.gl's zoom is one less than Google's), so a
  // query reads the column the 3D view is zoomed to
  assert.deepEqual(mapViewOf({ longitude: -105.29, latitude: 40.0, zoom: 16.6 }), { center: { lat: 40.0, lng: -105.29 }, zoom: 18 });
});

test("the side view can be colored six ways: the map's colors, elevation, height, intensity, class, return", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const [side] = lidarResults({ id: "l1", name: "Lidar", viz: { color: "intensity" } }, COLUMN, {});
  const [color, view] = side.data.menus;
  assert.deepEqual(color.options.map((o) => o.value), ["map", "height", "height_above_ground", "intensity", "classification", "return_number"]);
  assert.equal(color.value, "map");
  assert.deepEqual(view.options.map((o) => o.value), ["2d", "3d"]);
  assert.equal(view.value, "2d");
  // a ramp: the values themselves along the palette, with a color bar titled in its unit
  const hag = side.data.figureFor({ color: "height_above_ground", view: "2d" });
  assert.deepEqual(hag.traces[0].marker.color, [0, 12, 15]);
  assert.ok(Array.isArray(hag.traces[0].marker.colorscale));
  assert.equal(hag.traces[0].marker.showscale, true);
  assert.match(hag.traces[0].marker.colorbar.title.text, /\(m\)/);
  // classes: a trace per class, named, in the class's color, with a legend
  const cls = side.data.figureFor({ color: "classification", view: "2d" });
  assert.deepEqual(cls.traces.map((t) => t.name), ["Ground", "High vegetation"]);
  assert.equal(cls.traces[1].marker.color, ASPRS_CLASSES[5].color);
  assert.deepEqual(cls.traces[1].x, [0, 3]);
  assert.equal(cls.layout.showlegend, true);
  // returns: first, second, third... as classes are
  const ret = side.data.figureFor({ color: "return_number", view: "2d" });
  assert.deepEqual(ret.traces.map((t) => t.name), ["1st return", "2nd return", "3rd return"]);
  assert.deepEqual(ret.traces[0].y, [1712]);
  side.data.figureFor({ color: "map", view: "2d" }); // the choice is kept: back to the defaults
});

test("the side view turns into a 3D point cloud at true scale", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const [side] = lidarResults({ id: "l1", name: "Lidar", viz: {} }, COLUMN, {});
  const f = side.data.figureFor({ color: "height", view: "3d" });
  const t = f.traces[0];
  assert.equal(t.type, "scatter3d");
  assert.deepEqual(t.x, [-2, 0, 3]); // east
  assert.deepEqual(t.y, [1, -4, 2]); // north
  assert.deepEqual(t.z, [1700, 1712, 1715]);
  assert.equal(f.layout.scene.aspectmode, "data"); // a meter is a meter on every axis
  assert.match(f.layout.scene.zaxis.title.text, /Elevation/);
  // the class legend works in 3D too
  assert.equal(side.data.figureFor({ color: "classification", view: "3d" }).traces[0].type, "scatter3d");
  side.data.figureFor({ color: "map", view: "2d" });
});

test("heights above the ground lay the ground flat: the side view and 3D plot height above ground, not elevation", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const [side] = lidarResults({ id: "l1", name: "Lidar", viz: {} }, COLUMN, {});
  const heights = side.data.menus.find((m) => m.name === "heights");
  assert.deepEqual(heights.options.map((o) => o.value), ["elevation", "ground"]);
  assert.equal(heights.value, "elevation");
  const flat = side.data.figureFor({ color: "map", view: "2d", heights: "ground" });
  assert.deepEqual(flat.traces[0].y, [0, 12, 15]);
  assert.match(flat.layout.yaxis.title.text, /above ground/);
  const flat3d = side.data.figureFor({ color: "classification", view: "3d", heights: "ground" });
  assert.deepEqual(flat3d.traces[0].z, [0]);
  assert.match(flat3d.layout.scene.zaxis.title.text, /above ground/);
  side.data.figureFor({ color: "map", view: "2d", heights: "elevation" }); // back to the defaults
});

test("the map's colors are the layer's: a layer colored by another layer gives the points that layer's pixels", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const rgba = new Uint8Array([10, 20, 30, 255, 40, 50, 60, 255, 70, 80, 90, 255]);
  const [side] = lidarResults({ id: "l1", name: "Lidar", viz: { color: { layer: "naip" } } }, COLUMN, { colors: rgba });
  assert.deepEqual(side.data.traces[0].marker.color, ["rgb(10,20,30)", "rgb(40,50,60)", "rgb(70,80,90)"]);
  assert.deepEqual(side.data.figureFor({ color: "map", view: "3d" }).traces[0].marker.color, side.data.traces[0].marker.color);
  // the csv has every point's attributes, whatever the coloring
  assert.match(side.data.csv, /^distance_m,east_m,north_m,longitude,latitude,elevation_m,height_above_ground_m,class,intensity,return_number\n-2,-2,1,-105.29602,40.00201,1700,0,Ground,10,3/);
});

test("a query on a layer colored by another layer reads that layer's tiles under the points", async () => {
  const urls = [];
  const fakeFetch = async () => ({ ok: true, json: async () => COLUMN });
  const naip = { id: "naip", item: (t, z) => `tile/${z}/${t.x}/${t.y}` };
  const layer = { id: "l1", name: "Lidar", viz: { color: { layer: "naip" } }, item: { lidar: { base: "http://x", id: "abc" } } };
  const red = async (url) => (urls.push(url), { width: 1, height: 1, data: new Uint8Array([200, 0, 0, 255]) });
  const [side] = await lidarPlugin.query(null, layer, { lat: 40.002, lng: -105.296 }, { fetch: fakeFetch, zoom: 18, layers: [naip, layer], pixels: red });
  assert.ok(urls.length > 0 && urls.every((u) => u.startsWith("tile/")));
  assert.deepEqual(side.data.traces[0].marker.color, ["rgb(200,0,0)", "rgb(200,0,0)", "rgb(200,0,0)"]);
});

test("in 3D a lidar query's mark is the circle it reads", () => {
  const mark = { lat: 40.002, lng: -105.296, radius: 4.6, shape: "circle", boxColor: "#ffff00", pin: "#ff834c", pinEdge: "#ffffff" };
  const out = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery", mark, markZ: 1910 }, [], new Map(), 1650);
  const path = out.find((l) => l.kind === "PathLayer").props.data[0].path;
  assert.ok(path.length > 24);
  for (const [lng, lat] of path) {
    const m = Math.hypot((lng + 105.296) * 111320 * Math.cos((40.002 * Math.PI) / 180), (lat - 40.002) * 111320);
    assert.ok(Math.abs(m - 4.6) < 0.01, String(m));
  }
});

test("the side view's color and view stay chosen from one query to the next", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const layer = { id: "l1", name: "Lidar", viz: {} };
  const [side] = lidarResults(layer, COLUMN, {});
  side.data.figureFor({ color: "classification", view: "3d", heights: "ground" }); // the buttons ask for a figure
  const [next] = lidarResults(layer, COLUMN, {});
  assert.deepEqual(next.data.menus.map((m) => m.value), ["classification", "3d", "ground"]);
  assert.equal(next.data.traces[0].type, "scatter3d");
  assert.equal(next.data.traces[0].name, "Ground");
  next.data.figureFor({ color: "map", view: "2d", heights: "elevation" }); // back to the defaults, for the other tests
});

test("hovering a point shows its elevation, height above ground, intensity and return, the colored one first", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const [side] = lidarResults({ id: "l1", name: "Lidar", viz: {} }, COLUMN, {});
  const t = side.data.figureFor({ color: "intensity", view: "2d" }).traces[0];
  assert.deepEqual(t.customdata[1], [1712, 12, 20, 1]);
  const lines = t.hovertemplate.split("<br>");
  assert.match(lines[1], /Intensity/);
  for (const w of ["Elevation", "Height above ground", "Return"]) assert.ok(t.hovertemplate.includes(w), w);
  const t3 = side.data.figureFor({ color: "map", view: "3d" }).traces[0];
  assert.ok(t3.hovertemplate.includes("Height above ground"));
  side.data.figureFor({ color: "map", view: "2d" });
});

test("a lidar layer marks its query with the column it reads", () => {
  assert.equal(lidarPlugin.markRadius({}, { lat: 40.002, lng: -105.296 }, 18), queryRadius(40.002, 18));
});

test("points in another layer's colors are first drawn in them, never in elevation colors first", async () => {
  const { drawColors } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const p = parsePoints(encode(HEAD, PTS));
  const naip = { id: "naip", item: (t, z) => `tile/${z}/${t.x}/${t.y}` };
  const red = async () => ({ width: 1, height: 1, data: new Uint8Array([200, 0, 0, 255]) });
  // the colors drawn first are the layer's: draw waits for them
  const got = await drawColors(p, { color: { layer: "naip" } }, [naip], red);
  assert.deepEqual(Array.from(got.colors.slice(0, 4)), [200, 0, 0, 255]);
  assert.equal(got.note, null);
  // no such tile layer: elevation colors, and a note saying so
  const none = await drawColors(p, { color: { layer: "gone" } }, [], red);
  assert.deepEqual(Array.from(none.colors), Array.from(pointColors(p, { color: "height" })));
  assert.match(none.note, /elevation/);
  // an attribute: its colors, at once
  assert.deepEqual(Array.from((await drawColors(p, { color: "intensity" }, [], red)).colors), Array.from(pointColors(p, { color: "intensity" })));
});

// a point at the middle of tile (x, y)'s pixel column/row fraction (fx, fy) at zoom z
const pointAt = (x, y, z, fx, fy) => {
  const k = 2 ** z;
  const lon = ((x + fx) / k) * 360 - 180;
  const lat = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + fy)) / k))) * 180) / Math.PI;
  return { n: 1, positions: new Float64Array([lon, lat]) };
};

test("a layer's colors can be sampled nearest, bilinear, or smoothed over a 3x3 1-2-1 kernel", async () => {
  const { colorsFromLayer } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const url = (c, z) => `${z}/${c.x}/${c.y}`;
  // three pixels in a row: dark, bright, dark; the point on the bright one
  const strip = async () => ({ width: 3, height: 1, data: new Uint8Array([0, 0, 0, 255, 200, 200, 200, 255, 0, 0, 0, 255]) });
  const p = pointAt(100, 200, 18, 0.5, 0.5);
  assert.equal((await colorsFromLayer(p, url, 18, strip))[0], 200); // nearest, the default
  assert.equal((await colorsFromLayer(p, url, 18, strip, "smooth"))[0], 100); // (0 + 2 x 200 + 0) / 4
  // two pixels: dark and bright; a point on their shared edge is halfway, bilinear
  const pair = async () => ({ width: 2, height: 1, data: new Uint8Array([0, 0, 0, 255, 200, 200, 200, 255]) });
  assert.equal((await colorsFromLayer(p, url, 18, pair, "bilinear"))[0], 100);
  // pixels the layer has nothing at (transparent) are left out, not averaged in as black
  const gap = async () => ({ width: 3, height: 1, data: new Uint8Array([0, 0, 0, 0, 200, 200, 200, 255, 0, 0, 0, 0]) });
  assert.equal((await colorsFromLayer(p, url, 18, gap, "smooth"))[0], 200);
});

test("points take a layer's colors smoothed unless the viz asks otherwise", async () => {
  const { drawColors } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const p = pointAt(100, 200, 18, 0.5, 0.5);
  const naip = { id: "naip", item: (c, z) => `${z}/${c.x}/${c.y}` };
  const strip = async () => ({ width: 3, height: 1, data: new Uint8Array([0, 0, 0, 255, 200, 200, 200, 255, 0, 0, 0, 255]) });
  assert.equal((await drawColors(p, { color: { layer: "naip" } }, [naip], strip)).colors[0], 100);
  assert.equal((await drawColors(p, { color: { layer: "naip" }, colorSampling: "nearest" }, [naip], strip)).colors[0], 200);
});


test("chart area shows how much of the area is how tall: its canopy heights", async () => {
  const { lidarResults } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const area = { ...COLUMN, area_m2: 20000, axis: "north", canopy: { cell_m: 1, height_m: [0.5, 12.5, 15.5], percent: [70, 20, 10] } };
  const out = lidarResults({ id: "l1", name: "Lidar", viz: {} }, area, { label: "My area" });
  const can = out.find((r) => r.id.endsWith("-lidar-canopy"));
  assert.ok(can);
  assert.match(can.title, /canopy heights/);
  const t = can.data.traces[0];
  assert.equal(t.type, "bar");
  assert.equal(t.orientation, "h");
  assert.deepEqual(t.y, [0.5, 12.5, 15.5]);
  assert.deepEqual(t.x, [70, 20, 10]);
  assert.match(can.data.layout.xaxis.title.text, /Percent of the area/);
  assert.match(can.data.csv, /^height_above_ground_m,percent_of_area\n0.5,70/);
  assert.ok(!out.some((r) => r.id.endsWith("-lidar-heat")));
  assert.match(out[0].data.layout.xaxis.title.text, /north/);
  assert.ok(out.every((r) => r.title.includes("My area")));
  // a query (a column) has none
  assert.ok(!lidarResults({ id: "l1", name: "Lidar", viz: {} }, COLUMN, {}).some((r) => r.id.endsWith("-lidar-canopy")));
});

test("in 3D the map's GeoJSON layers are drawn over everything, at their own heights", async () => {
  const { vectorLayers } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const tops = { id: "tops", name: "Tree tops", kind: "geojson", visible: true, opacity: 1,
    viz: { strokeColor: "ff3b30", strokeWeight: 2 },
    item: { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [-105.29, 40.0, 1670] } }] } };
  const crowns = { id: "crowns", name: "Crowns", kind: "geojson", visible: true, opacity: 0.5,
    viz: { strokeColor: "ffd400", strokeWeight: 1, fillColor: "ffd400", fillOpacity: 0.2 },
    item: { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Polygon",
      coordinates: [[[-105.29, 40.0], [-105.289, 40.0], [-105.289, 40.001], [-105.29, 40.0]]] } }] } };
  const hidden = { ...crowns, id: "h", visible: false };
  const byUrl = { id: "u", kind: "geojson", visible: true, viz: {}, item: { geojsonUrl: "x.geojson" } };
  const layers = [crowns, tops, hidden, byUrl];
  assert.deepEqual(vectorLayers(layers, ["tops", "crowns", "h", "u"]).map((v) => v.id), ["crowns", "tops"]); // bottom first
  const out = layers3d(fakeDeck, { exaggeration: 2, relief: true, base: "imagery", vectors: vectorLayers(layers, ["tops", "crowns", "h", "u"]) }, [], new Map(), 1650);
  const geo = out.filter((l) => l.kind === "GeoJsonLayer");
  assert.equal(geo.length, 2);
  const [c, t] = geo;
  // a tree top at its top, exaggerated about the ground as the points are, seen through the trees
  assert.deepEqual(t.props.data.features[0].geometry.coordinates, [-105.29, 40.0, 1650 + 20 * 2]);
  assert.equal(t.props.parameters.depthCompare, "always");
  assert.ok(!t.props.extensions || !t.props.extensions.length);
  // an outline with no height is painted on the terrain, following it
  assert.ok(c.props.extensions.some((e) => e.kind === "_TerrainExtension"));
  assert.deepEqual(c.props.data, crowns.item);
  assert.deepEqual(t.props.getLineColor, [255, 59, 48, 255]);
  assert.deepEqual(c.props.getFillColor, [255, 212, 0, 51]);
  assert.equal(c.props.opacity, 0.5);
  assert.equal(c.props.lineWidthMinPixels, 1);
  // they sit over the points and under the labels and query mark
  const kinds = out.map((l) => l.kind);
  assert.ok(kinds.lastIndexOf("GeoJsonLayer") > kinds.indexOf("TerrainLayer"));
  // without relief, heights are above the view's lowest ground, as the points are
  const flat = layers3d(fakeDeck, { exaggeration: 1, relief: false, base: "imagery", vectors: vectorLayers(layers, ["tops", "crowns", "h", "u"]) }, [], new Map(), 1650)
    .filter((l) => l.kind === "GeoJsonLayer");
  assert.equal(flat[1].props.data.features[0].geometry.coordinates[2], 20);
  assert.equal(flat[0].props.data.features[0].geometry.coordinates[0][0][2], 0);
});

test("a lidar layer shown as its bare-earth model in 3D reads the ground tiles", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const lidar = { base: "http://x", id: "abc", bounds: [-105.3, 40, -105.2, 40.1] };
  const active = new Map([["l1", { viz: { show: "ground" }, lidar, last: () => p }]]);
  const out = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery" }, [], active, 1650);
  const ground = out.find((l) => String(l.props.elevationData || "").includes("/cog/lidar/"));
  assert.ok(ground && ground.props.elevationData.includes("/ground/{z}/{x}/{y}.png"));
});

test("in 3D the points' positions are kept between redraws while nothing they depend on changes", () => {
  const p = parsePoints(encode(HEAD, PTS));
  p.colors = pointColors(p, {});
  const active = new Map([["l1", { viz: {}, last: () => p, opacity: () => 1 }]]);
  const st = { exaggeration: 1, relief: true, base: "imagery" };
  const pos = (o) => o.find((l) => l.kind === "PointCloudLayer").props.data.attributes.getPosition.value;
  const a = pos(layers3d(fakeDeck, st, [], active, 1650));
  assert.equal(pos(layers3d(fakeDeck, st, [], new Map([["l1", { viz: {}, last: () => p, opacity: () => 0.5 }]]), 1650)), a);
  assert.notEqual(pos(layers3d(fakeDeck, { ...st, exaggeration: 2 }, [], active, 1650)), a);
});

test("the 3D view's cursor reports where it is on what is drawn, as the 2D map's does", async () => {
  const { hoverAt } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  assert.deepEqual(hoverAt({ coordinate: [-105.29, 40.0, 1903.5] }), { lat: 40.0, lng: -105.29 });
  assert.equal(hoverAt(null), null); // the sky
  assert.equal(hoverAt({ coordinate: null }), null);
});

test("intensity is colored along a perceptual ramp, dark to bright", () => {
  const leg = lidarLegend({ color: "intensity" }, "I", HEAD);
  assert.ok(leg.palette.length >= 5);
  assert.notDeepEqual(leg.palette, ["#000000", "#FFFFFF"]);
  const lum = (h) => { const [r, g, b] = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  for (let i = 1; i < leg.palette.length; i++) assert.ok(lum(leg.palette[i]) > lum(leg.palette[i - 1]), leg.palette[i]);
});

test("a color layer's tiles are decoded once and kept for the next views", async () => {
  const { keptPixels } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  let reads = 0;
  const get = keptPixels(async (url) => (reads++, { width: 1, height: 1, data: new Uint8Array([1, 2, 3, 255]), url }), 2);
  await get("a");
  await get("a");
  assert.equal(reads, 1);
  await get("b");
  await get("c"); // over the limit: the least recently used ("a") goes
  await get("a");
  assert.equal(reads, 4);
  // a tile that failed is not kept: it is asked for again
  let fails = 0;
  const flaky = keptPixels(async () => (fails++, null), 4);
  await flaky("x");
  await flaky("x");
  assert.equal(fails, 2);
});

test("a view inside the one already read, at the same zoom, is not read again", async () => {
  const { coveredBy } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const read = { view: [-105.30, 40.00, -105.29, 40.01], zoom: 18, complete: true };
  assert.equal(coveredBy(read, [-105.299, 40.001, -105.291, 40.009], 18), true);
  assert.equal(coveredBy(read, [-105.299, 40.001, -105.285, 40.009], 18), false); // past its east edge
  assert.equal(coveredBy(read, [-105.299, 40.001, -105.291, 40.009], 19), false); // zoomed in: denser points to read
  assert.equal(coveredBy({ ...read, complete: false }, [-105.299, 40.001, -105.291, 40.009], 18), false); // the preview only
  assert.equal(coveredBy(null, [-105.299, 40.001, -105.291, 40.009], 18), false);
});

test("in 3D a GeoJSON layer colored by a property draws each feature in its class's color", async () => {
  const { vectorLayers } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const plots = { id: "sp", name: "Plots", kind: "geojson", visible: true, opacity: 1,
    viz: { strokeColor: "9e9e9e", strokeWeight: 1, classProperty: "species", class_values: ["Douglas-fir"], class_palette: ["1b9e77"] },
    item: { type: "FeatureCollection", features: [
      { type: "Feature", properties: { species: "Douglas-fir" }, geometry: { type: "Point", coordinates: [-122, 44, 300] } },
      { type: "Feature", properties: { species: "grand fir" }, geometry: { type: "Point", coordinates: [-118, 45, 900] } }] } };
  const [layer] = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery", vectors: vectorLayers([plots]) }, [], new Map(), 100)
    .filter((l) => l.kind === "GeoJsonLayer");
  const [df, gf] = layer.props.data.features;
  assert.deepEqual(layer.props.getFillColor(df), [27, 158, 119, 255]); // points are filled in their color
  assert.deepEqual(layer.props.getLineColor(df), [27, 158, 119, 255]);
  assert.deepEqual(layer.props.getFillColor(gf), [158, 158, 158, 255]); // of no class: the layer's color
});

test("in 3D a GeoJSON layer colored by a number draws each feature along its ramp", async () => {
  const { vectorLayers } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const plots = { id: "c", name: "Carbon", kind: "geojson", visible: true, opacity: 1,
    viz: { strokeColor: "9e9e9e", strokeWeight: 1, colorProperty: "tons", min: 0, max: 100, palette: ["000000", "ffffff"] },
    item: { type: "FeatureCollection", features: [
      { type: "Feature", properties: { tons: 100 }, geometry: { type: "Point", coordinates: [-122, 44, 300] } }] } };
  const [layer] = layers3d(fakeDeck, { exaggeration: 1, relief: true, base: "imagery", vectors: vectorLayers([plots]) }, [], new Map(), 100)
    .filter((l) => l.kind === "GeoJsonLayer");
  assert.deepEqual(layer.props.getFillColor(layer.props.data.features[0]), [255, 255, 255, 255]);
});
