// COG layers in the viewer: the document turns them into tile layers that
// ask the view server for real values (engine/cog.js), and fall back to the
// tile colors, saying so, when the server cannot answer.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createStore } from "../../../src/georest/view/static/js/state.js";
import { createMapApi } from "../../../src/georest/view/static/js/api.js";
import { NO_TILE, applyDocument } from "../../../src/georest/view/static/js/document.js";
import { COLOR_NOTE, classesOf, cogChart, cogQuery } from "../../../src/georest/view/static/js/engine/cog.js";
import { pluginFor } from "../../../src/georest/view/static/js/plugins/index.js";

const BASE = "http://127.0.0.1:8765";
const LEGEND = { classLegendDict: { Forest: "228b22", Water: "1f78b4" }, cogClassValues: { Forest: 1, Water: 2 } };
const point = { lng: -105.1, lat: 40.5 };
const SQUARE = { type: "Polygon", coordinates: [[[-105.2, 40.4], [-105.0, 40.4], [-105.0, 40.6], [-105.2, 40.6], [-105.2, 40.4]]] };

// a fetch that answers from a table of url prefix -> JSON body, and records calls
function fakeFetch(answers) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init });
    for (const [prefix, body] of Object.entries(answers)) {
      if (url.startsWith(prefix)) {
        if (body instanceof Error) throw body;
        const status = body && body.__status ? body.__status : 200;
        return { ok: status < 400, status, json: async () => body, text: async () => (body && body.__text) || "" };
      }
    }
    throw new Error("no answer for " + url);
  };
  f.calls = calls;
  return f;
}

function setup() {
  const store = createStore();
  const api = createMapApi(store, {});
  const notes = [];
  return { store, api, notes, notify: (m) => notes.push(m) };
}

const single = (viz = LEGEND) => ({ id: "layer-1", type: "cog", name: "Land cover", visible: true, viz, source: { id: "ID1", bounds: [-106, 39, -104, 41], maxZoom: 16 } });
const lapse = (viz = LEGEND) => ({
  id: "layer-2", type: "cog.timelapse", name: "Land cover", visible: true, viz,
  source: { frames: [{ label: "2019", id: "A" }, { label: "2020", id: "B" }], bounds: [-106, 39, -104, 41], maxZoom: 16 },
});
const doc = (layers, base = BASE) => ({ geoview: 1, title: "", layers, commands: [], cog: { base } });

// ---- the document ----

test("a cog layer becomes a tile layer drawing the server's tiles, carrying its ids", () => {
  const s = setup();
  applyDocument({ api: s.api }, doc([single()]), { notify: s.notify });
  const [l] = s.store.get().layers;
  assert.equal(l.kind, "tile");
  assert.equal(l.item({ x: 3, y: 5 }, 9), `${BASE}/cog/ID1/9/3/5.png`);
  assert.deepEqual(l.viz.cog, { base: BASE, ids: ["ID1"], labels: ["Land cover"] });
  assert.equal(l.viz.maxZoom, 16);
  assert.deepEqual(s.notes, []);
});

test("a cog time lapse becomes a tile time lapse with one frame per id", () => {
  const s = setup();
  applyDocument({ api: s.api }, doc([lapse()]), { notify: s.notify });
  const [l] = s.store.get().layers;
  assert.equal(l.kind, "tile.timelapse");
  assert.deepEqual(l.item.map((f) => f.url), [`${BASE}/cog/A/{z}/{x}/{y}.png`, `${BASE}/cog/B/{z}/{x}/{y}.png`]);
  assert.deepEqual(l.viz.cog, { base: BASE, ids: ["A", "B"], labels: ["2019", "2020"] });
});

test("a cog layer with no server and no baked tiles is skipped with a reason", () => {
  const s = setup();
  applyDocument({ api: s.api }, doc([single()], null), { notify: s.notify });
  assert.equal(s.store.get().layers.length, 0);
  assert.match(s.notes[0], /view server/);
});

test("an exported page draws its baked tiles: a folder template or inline data URIs", () => {
  const s = setup();
  const folder = { ...single(), source: { id: "ID1", bounds: [-106, 39, -104, 41], maxZoom: 16, baked: { url: "map_tiles/layer-1/0/{z}/{x}/{y}.png", maxZoom: 12 } } };
  const inline = { ...lapse(), id: "layer-2", source: { ...lapse().source, frames: [
    { label: "2019", id: "A", baked: { tiles: { "9/1/2": "data:image/png;base64,AAA" }, maxZoom: 9 } },
    { label: "2020", id: "B", baked: { tiles: {}, maxZoom: 9 } },
  ] } };
  applyDocument({ api: s.api }, doc([folder, inline], null), { notify: s.notify });
  assert.deepEqual(s.notes, []);
  const [a, b] = s.store.get().layers;
  assert.equal(a.item({ x: 3, y: 5 }, 9), "map_tiles/layer-1/0/9/3/5.png");
  assert.equal(a.viz.maxZoom, 12);
  assert.equal(a.viz.cog.base, null);
  assert.equal(b.item[0].url({ x: 1, y: 2 }, 9), "data:image/png;base64,AAA");
  assert.equal(b.item[1].url({ x: 1, y: 2 }, 9), NO_TILE);
  assert.equal(b.viz.maxZoom, 9);
});

// ---- Query ----

const target = (viz, ids = ["ID1"], labels = ["Land cover"]) => ({
  type: "tileMapService", item: () => "", viz: { ...viz, layerType: "tileMapService", cog: { base: BASE, ids, labels } },
});
const layer = { id: "layer-1", name: "Land cover" };

test("Query on a cog layer reads the value and names its class", async () => {
  const f = fakeFetch({ [`${BASE}/cog/point`]: { bands: ["landcover"], rows: [{ id: "ID1", label: null, values: { landcover: 1 } }] } });
  const [r] = await cogQuery(target(LEGEND), layer, point, {}, { fetch: f });
  assert.equal(f.calls[0].url, `${BASE}/cog/point?ids=ID1&lon=-105.1&lat=40.5`);
  assert.equal(r.kind, "value");
  const [b] = r.data.bands;
  assert.equal(b.band, "landcover");
  assert.equal(b.value, 1);
  assert.equal(b.label, "Forest");
  assert.equal(b.color, "#228b22");
});

test("Query on nodata is a No data card", async () => {
  const f = fakeFetch({ [`${BASE}/cog/point`]: { bands: ["ndvi"], rows: [{ id: "ID1", values: { ndvi: null } }] } });
  const [r] = await cogQuery(target({ min: 0, max: 1 }), layer, point, {}, { fetch: f });
  assert.equal(r.meta, "No data");
});

test("Query on a cog time lapse is the value series over its frames", async () => {
  const f = fakeFetch({
    [`${BASE}/cog/point`]: { bands: ["landcover"], rows: [{ id: "A", label: "2019", values: { landcover: 1 } }, { id: "B", label: "2020", values: { landcover: 2 } }] },
  });
  const [r] = await cogQuery(target(LEGEND, ["A", "B"], ["2019", "2020"]), layer, point, {}, { fetch: f });
  assert.match(f.calls[0].url, /ids=A,B&/);
  assert.equal(r.kind, "series");
  assert.deepEqual(r.data.x, ["2019", "2020"]);
  assert.deepEqual(r.data.series[0].y, [1, 2]);
  assert.deepEqual(r.data.series[0].labels, ["Forest", "Water"]);
});

test("Query on a wind layer is speed and direction in its units", async () => {
  const f = fakeFetch({ [`${BASE}/cog/point`]: { bands: ["u", "v"], rows: [{ id: "W", values: { u: 10, v: 0 }, speed: 36, direction: 270, units: "km/hr" }] } });
  const [r] = await cogQuery(target({ windParticles: true }, ["W"]), layer, point, {}, { fetch: f });
  const byBand = Object.fromEntries(r.data.bands.map((b) => [b.band, b]));
  assert.equal(byBand.Speed.value, 36);
  assert.match(byBand.Speed.display, /km\/hr/);
  assert.equal(byBand.Direction.value, 270);
  // just degrees: "degrees from" read as unfinished (from what?)
  assert.match(byBand.Direction.display, /degrees$/);
});

test("Query on a decibel layer shows dB after the value", async () => {
  const f = fakeFetch({ [`${BASE}/cog/point`]: { bands: ["vv"], drawn: ["vv"], rows: [{ id: "S", values: { vv: -10.5 }, band_units: { vv: "dB" } }] } });
  const [r] = await cogQuery(target({ db: true, min: -25, max: 0 }, ["S"]), layer, point, {}, { fetch: f });
  const [b] = r.data.bands;
  assert.equal(b.value, -10.5);
  assert.match(b.display, /dB/);
});

test("Query on a multi-band time lapse leads with the band the layer draws", async () => {
  const vals = (u, p) => ({ u, v: -3, wind_gust: 20, precipitation: p });
  const f = fakeFetch({
    [`${BASE}/cog/point`]: { bands: ["u", "v", "wind_gust", "precipitation"], drawn: ["precipitation"],
      rows: [{ id: "A", label: "12:00", values: vals(5, 2) }, { id: "B", label: "13:00", values: vals(6, 3) }] },
  });
  const [r] = await cogQuery(target({ bands: ["precipitation"], min: 0, max: 25 }, ["A", "B"], ["12:00", "13:00"]), layer, point, {}, { fetch: f });
  // every band is charted, named, with the drawn one first: the headline is the rain, not u
  assert.deepEqual(r.data.series.map((s) => s.name), ["precipitation", "u", "v", "wind_gust"]);
  assert.deepEqual(r.data.series[0].y, [2, 3]);
  assert.equal(r.data.latest.value, 3);
});

// ---- Chart area ----

const chartLayer = (viz, ids = ["ID1"], labels = ["Land cover"]) => ({
  id: "layer-1", name: "Land cover", kind: ids.length > 1 ? "tile.timelapse" : "tile", viz: { ...viz, cog: { base: BASE, ids, labels } },
});
const ctx = { units: "Hectares", showAs: "area", areaLabel: "Square", areaKey: "k" };

test("Chart area on a classed cog is class areas from the server", async () => {
  const f = fakeFetch({
    [`${BASE}/cog/stats`]: { rows: [{ id: "ID1", band: "landcover", value: 1, pixels: 10, area_m2: 9000 }, { id: "ID1", band: "landcover", value: 2, pixels: 5, area_m2: 4500 }], scale_m: 30 },
  });
  const out = await cogChart(chartLayer(LEGEND), { geojson: SQUARE }, { params: {} }, { fetch: f });
  const body = JSON.parse(f.calls[0].init.body);
  assert.deepEqual(body, { ids: ["ID1"], geometry: SQUARE, stat: "histogram" });
  const [r] = out.results(ctx);
  assert.equal(r.kind, "chart");
  assert.match(r.meta, /30 m/);
  assert.ok(r.data.columns.includes("Forest") && r.data.columns.includes("Water"));
});

test("Chart area on a continuous cog time lapse is the mean per frame", async () => {
  const f = fakeFetch({
    [`${BASE}/cog/stats`]: { rows: [{ id: "A", band: "ndvi", mean: 0.25, count: 9 }, { id: "B", band: "ndvi", mean: 0.5, count: 9 }], scale_m: 30 },
  });
  const out = await cogChart(chartLayer({ min: 0, max: 1, palette: ["000000", "ffffff"] }, ["A", "B"], ["2019", "2020"]), { geojson: SQUARE }, { params: {} }, { fetch: f });
  assert.equal(JSON.parse(f.calls[0].init.body).stat, "mean");
  const [r] = out.results(ctx);
  assert.deepEqual(r.data.rows.map((row) => row.x), ["2019", "2020"]);
});

test("a Sankey of a classed cog time lapse comes from the transitions route", async () => {
  const f = fakeFetch({
    [`${BASE}/cog/transitions`]: { rows: [{ from_id: "A", to_id: "B", from_value: 1, to_value: 2, pixels: 3, area_m2: 2700 }, { from_id: "A", to_id: "B", from_value: 1, to_value: 1, pixels: 7, area_m2: 6300 }], scale_m: 30 },
  });
  const out = await cogChart(chartLayer(LEGEND, ["A", "B"], ["2019", "2020"]), { geojson: SQUARE }, { kind: "sankey", periods: [2019, 2020], params: {} }, { fetch: f });
  assert.deepEqual(JSON.parse(f.calls[0].init.body).ids, ["A", "B"]);
  const [r] = out.results(ctx);
  assert.equal(r.kind, "sankey");
  assert.ok(r.data.links.length >= 1);
});

test("a server error is an error, not a silent color answer", async () => {
  const f = fakeFetch({ [`${BASE}/cog/stats`]: { __status: 400, __text: "stat 'x' is not one of histogram, mean" } });
  await assert.rejects(cogChart(chartLayer(LEGEND), { geojson: SQUARE }, { params: {} }, { fetch: f }), /is not one of/);
});

// ---- falling back to colors ----

test("an unreachable server falls back to the tile colors, and the card says so", async () => {
  const plugin = pluginFor("tile");
  const t = { type: "tileMapService", item: () => "http://127.0.0.1:1/t.png", viz: { ...LEGEND, maxZoom: 16, cog: { base: "http://127.0.0.1:1", ids: ["X"], labels: ["L"] } } };
  const rs = await plugin.query(t, layer, point, { zoom: 12 });
  assert.equal(rs.length, 1);
  assert.ok(rs[0].meta.endsWith(COLOR_NOTE), rs[0].meta);
});

test("an exported page (no server) reads colors and says so", async () => {
  const plugin = pluginFor("tile");
  const t = { type: "tileMapService", item: () => "http://127.0.0.1:1/t.png", viz: { ...LEGEND, maxZoom: 16, cog: { base: null, ids: ["X"], labels: ["L"] } } };
  const rs = await plugin.query(t, layer, point, { zoom: 12 });
  assert.ok(rs[0].meta.endsWith(COLOR_NOTE));
});

test("a wind layer with no server refuses rather than reading encoded colors", async () => {
  const plugin = pluginFor("tile");
  const t = { type: "tileMapService", item: () => "", viz: { windParticles: true, cog: { base: null, ids: ["X"], labels: ["L"] } } };
  await assert.rejects(plugin.query(t, layer, point, { zoom: 12 }), /not reachable/);
});

test("classes in legend order, only those with values", () => {
  assert.deepEqual(classesOf({ classLegendDict: { B: "00f", A: "#f00" }, cogClassValues: { A: 3, B: 7 } }), {
    names: ["B", "A"], values: [7, 3], colors: ["#00f", "#f00"],
  });
  assert.equal(classesOf({ classLegendDict: { A: "f00" } }), null);
});

test("a COG wind layer hands the particles its tile URLs", () => {
  const plugin = pluginFor("tile");
  const item = (c, z) => `${BASE}/cog/W/${z}/${c.x}/${c.y}.png`;
  const ctx = { tileOverlay: () => ({}), setLoading: () => {}, sync: () => {} };
  const r = { layerType: "tileMapService", viz: { windParticles: true, maxZoom: 24 } };
  plugin.draw(r, item, ctx);
  assert.equal(r.tileUrl({ x: 1, y: 2 }, 13), `${BASE}/cog/W/13/1/2.png`);
  const plain = { layerType: "tileMapService", viz: { maxZoom: 24 } };
  plugin.draw(plain, item, ctx);
  assert.equal(plain.tileUrl, undefined);
});

test("Query names classes on the band the layer draws, not the file's first", async () => {
  const f = fakeFetch({ [`${BASE}/cog/point`]: { bands: ["change", "landcover"], drawn: ["landcover"], rows: [{ id: "ID1", values: { change: 1, landcover: 2 } }] } });
  const [r] = await cogQuery(target(LEGEND), layer, point, {}, { fetch: f });
  const byBand = Object.fromEntries(r.data.bands.map((b) => [b.band, b]));
  assert.equal(byBand.landcover.label, "Water");
  assert.equal(byBand.change.label, null);
});

// ---- the chart's pixel size ----

// one map pixel in ground meters at the area's middle latitude (40.5) and zoom 12
const MAP_PIXEL_Z12 = (156543.03392804097 / 4096) * Math.cos((40.5 * Math.PI) / 180);

test("Chart area sends the map's pixel size, so a zoomed-out chart reads overviews", async () => {
  const f = fakeFetch({ [`${BASE}/cog/stats`]: { rows: [{ id: "ID1", band: "landcover", value: 1, pixels: 10, area_m2: 9000 }], scale_m: 30 } });
  await cogChart(chartLayer(LEGEND), { geojson: SQUARE }, { zoom: 12, params: {} }, { fetch: f });
  const body = JSON.parse(f.calls[0].init.body);
  assert.ok(Math.abs(body.scale - MAP_PIXEL_Z12) < 1e-9, `scale ${body.scale}`);
});

test("a Sankey sends the map's pixel size too", async () => {
  const f = fakeFetch({ [`${BASE}/cog/transitions`]: { rows: [{ from_id: "A", to_id: "B", from_value: 1, to_value: 2, pixels: 3, area_m2: 2700 }], scale_m: 30 } });
  await cogChart(chartLayer(LEGEND, ["A", "B"], ["2019", "2020"]), { geojson: SQUARE }, { kind: "sankey", periods: [2019, 2020], zoom: 12, params: {} }, { fetch: f });
  const body = JSON.parse(f.calls[0].init.body);
  assert.ok(Math.abs(body.scale - MAP_PIXEL_Z12) < 1e-9, `scale ${body.scale}`);
});

test("with no zoom known, the chart reads the file's own pixels (no scale sent)", async () => {
  const f = fakeFetch({ [`${BASE}/cog/stats`]: { rows: [{ id: "ID1", band: "landcover", value: 1, pixels: 10, area_m2: 9000 }], scale_m: 30 } });
  await cogChart(chartLayer(LEGEND), { geojson: SQUARE }, { zoom: null, params: {} }, { fetch: f });
  assert.equal("scale" in JSON.parse(f.calls[0].init.body), false);
});
