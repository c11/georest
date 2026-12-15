// The Query tool on ArcGIS map, tile and image services: identify, on
// recorded answers (js/esri/identify.js, js/plugins/esri.js).
import { test } from "node:test";
import assert from "node:assert/strict";
import { fakeFetch, fixture, response } from "./esrifake.mjs";
import { identifyMap, identifyImage, classInfoOf } from "../../../src/georest/view/static/js/esri/identify.js";
import { queryPoint } from "../../../src/georest/view/static/js/engine/query.js";

const NFHL = fixture("nfhl_info").request.url;
const TOPO = fixture("topo_info").request.url;
const LCMS = fixture("lcms_info").request.url;
const ZONE = { lng: -105.068, lat: 40.59 };
const VIEW = { bounds: { west: -105.08, south: 40.58, east: -105.056, north: 40.596 }, width: 800, height: 600 };
const LAYER = { id: "layer-1", name: "Flood" };

test("identifyMap asks the visible sublayers within 8 pixels in this view", async () => {
  const fetch = fakeFetch([[NFHL + "/identify", "nfhl_identify"]]);
  const rs = await identifyMap(NFHL, ZONE, VIEW, { layers: "show:28" }, { fetch, info: response("nfhl_info"), layer: LAYER });
  const p = fetch.calls[0].params;
  assert.equal(p.tolerance, "8");
  assert.equal(p.layers, "visible:28");
  assert.equal(p.imageDisplay, "800,600,96");
  assert.equal(p.mapExtent, "-105.08,40.58,-105.056,40.596");
  assert.equal(p.sr, "4326");
  assert.equal(p.returnGeometry, "true");
  assert.deepEqual(JSON.parse(p.geometry), { x: -105.068, y: 40.59, spatialReference: { wkid: 4326 } });
  const hits = response("nfhl_identify").results;
  assert.equal(rs.length, hits.length);
  assert.equal(rs[0].kind, "table");
  assert.equal(rs[0].layerId, "layer-1");
  assert.equal(rs[0].meta, `${hits[0].layerName}: ${hits[0].value}`);
  const keys = rs[0].data.rows.map((r) => r[0]);
  assert.ok(keys.includes("FLD_ZONE"), keys.join(","));
  assert.equal(rs[0].data.rows.find((r) => r[0] === "FLD_ZONE")[1], "AE");
});

test("identifyMap with nothing hit says so", async () => {
  const fetch = fakeFetch([[() => true, { results: [] }]]);
  const rs = await identifyMap(NFHL, ZONE, VIEW, {}, { fetch, info: response("nfhl_info"), layer: LAYER });
  assert.equal(rs.length, 1);
  assert.equal(rs[0].meta, "No features here");
  // no choice: the sublayers drawn by default
  const want = response("nfhl_info").layers.filter((l) => l.defaultVisibility).map((l) => l.id).sort((a, b) => a - b);
  assert.equal(fetch.calls[0].params.layers, "visible:" + want.join(","));
});

test("a tile service answers from the map service behind its tiles", async () => {
  const fetch = fakeFetch([[TOPO + "/identify", "topo_identify"]]);
  const rs = await identifyMap(TOPO, ZONE, VIEW, {}, { fetch, info: response("topo_info"), layer: LAYER });
  assert.equal(rs.length, response("topo_identify").results.length);
});

const LEGEND = {
  type: "images",
  items: response("lcms_legend").layers[0].legend.map((it, i) => ({ label: it.label, src: "data:image/png;base64,", value: i + 1 })),
};

test("classInfoOf reads class values and names from a legend", () => {
  const ci = classInfoOf(LEGEND);
  assert.equal(ci.values.length, 16);
  assert.equal(ci.names[0], "Wind");
  assert.equal(ci.values[0], 1);
  assert.equal(classInfoOf({ type: "images", items: [{ label: "a", src: "" }] }), null);
});

test("identifyImage on a time-enabled class map: the classes over time", async () => {
  const fetch = fakeFetch([[LCMS + "/identify", "lcms_identify"]]);
  const rs = await identifyImage(LCMS, ZONE, {}, LEGEND, { fetch, info: response("lcms_info"), layer: LAYER });
  assert.equal(fetch.calls[0].params.returnCatalogItems, "true");
  assert.equal(fetch.calls[0].params.returnPixelValues, "true");
  assert.equal(rs.length, 1);
  const s = rs[0];
  assert.equal(s.kind, "series");
  const id = response("lcms_identify");
  const years = id.catalogItems.features.map((f) => f.attributes.year).sort((a, b) => a - b);
  assert.deepEqual(s.data.x, years.map(String));
  // values follow their catalog items, then sorted by year
  const byYear = new Map(id.catalogItems.features.map((f, i) => [f.attributes.year, Number(id.properties.Values[i])]));
  assert.deepEqual(s.data.series[0].y, years.map((y) => byYear.get(y)));
  const names = s.data.series[0].labels;
  assert.equal(names[0], LEGEND.items[byYear.get(years[0]) - 1].label);
});

test("identifyImage with no time: one value with its class name; NoData says so", async () => {
  const info = { ...response("lcms_info"), timeInfo: undefined };
  const fetch = fakeFetch([[() => true, { value: "15", properties: null, catalogItems: null }]]);
  const rs = await identifyImage(LCMS, ZONE, {}, LEGEND, { fetch, info, layer: LAYER });
  assert.equal(fetch.calls[0].params.returnCatalogItems, "false");
  assert.equal(rs[0].kind, "value");
  assert.equal(rs[0].data.bands[0].value, 15);
  assert.equal(rs[0].data.bands[0].label, "Stable");
  const none = await identifyImage(LCMS, ZONE, {}, LEGEND, { fetch: fakeFetch([[() => true, { value: "NoData" }]]), info, layer: LAYER });
  assert.equal(none[0].data.bands[0].display, "No data");
});

// queryPoint through the plug-in: errors become one card, stale answers are dropped
function engineFor(layers) {
  return { layers: { queryTarget: async (id) => ({ type: layers.find((l) => l.id === id).kind, item: layers.find((l) => l.id === id).item, viz: {} }) } };
}

test("a service error is one Query failed card, not a rejection", async () => {
  const layers = [{ id: "a", name: "Flood", kind: "esri.map", item: NFHL, visible: true, queryable: true, viz: {} }];
  const fetch = fakeFetch([[NFHL, "nfhl_info"], [NFHL + "/identify", "error_body"]]);
  const got = [];
  const rs = await queryPoint(engineFor(layers), layers, ZONE, {}, { fetch, view: VIEW, onResult: (r) => got.push(r) });
  assert.equal(rs.length, 1);
  assert.equal(rs[0].meta, "Query failed");
  assert.match(rs[0].data.error, /Invalid URL/);
  assert.equal(got.length, 1);
});

test("an identify answer for an old click is dropped", async () => {
  const layers = [{ id: "a", name: "Flood", kind: "esri.map", item: NFHL, visible: true, queryable: true, viz: {} }];
  let current = true;
  const fetch = fakeFetch([[NFHL, "nfhl_info"], [NFHL + "/identify", () => ((current = false), response("nfhl_identify"))]]);
  const got = [];
  const rs = await queryPoint(engineFor(layers), layers, ZONE, {}, { fetch, view: VIEW, token: { isCurrent: () => current }, onResult: (r) => got.push(r) });
  assert.deepEqual(rs, []);
  assert.deepEqual(got, []);
});

test("the values over time are colored by class, even when a swatch has no color", async () => {
  const colors = LEGEND.items.map((it, i) => ({ ...it, color: i === 2 ? null : "#" + String(i).padStart(2, "0") + "aa00" }));
  const fetch = fakeFetch([[LCMS + "/identify", "lcms_identify"]]);
  const [s] = await identifyImage(LCMS, ZONE, {}, { ...LEGEND, items: colors }, { fetch, info: response("lcms_info"), layer: LAYER });
  const cc = s.data.series[0].classColors;
  assert.ok(cc, "class colors on the line");
  const y = s.data.series[0].y;
  y.forEach((v, i) => assert.equal(cc[i], v === 3 ? null : colors[v - 1].color, `value ${v}`));
});

// The Query tool's halo: what identify hits on a map or tile service is
// outlined on the map, as a feature layer's hits are.
const CW_SQUARE = [[-105.07, 40.585], [-105.07, 40.595], [-105.06, 40.595], [-105.06, 40.585], [-105.07, 40.585]]; // Esri outer ring
const CCW_HOLE = [[-105.068, 40.588], [-105.062, 40.588], [-105.062, 40.592], [-105.068, 40.592], [-105.068, 40.588]];
const twiceArea = (ring) => ring.reduce((a, [x, y], i) => {
  const [x2, y2] = ring[(i + 1) % ring.length];
  return a + (x * y2 - x2 * y);
}, 0);
const withGeometry = () => {
  const r = response("nfhl_identify");
  return { ...r, results: r.results.map((h) => ({ ...h, geometryType: "esriGeometryPolygon", geometry: { rings: [CW_SQUARE, CCW_HOLE], spatialReference: { wkid: 4326 } } })) };
};

test("identifyMap asks for geometry in WGS84, generalized to about a screen pixel", async () => {
  const fetch = fakeFetch([[NFHL + "/identify", withGeometry()]]);
  await identifyMap(NFHL, ZONE, VIEW, { layers: "show:28" }, { fetch, info: response("nfhl_info"), layer: LAYER, onVectors: () => {} });
  const p = fetch.calls[0].params;
  assert.equal(p.returnGeometry, "true");
  assert.equal(p.sr, "4326");
  const px = (VIEW.bounds.east - VIEW.bounds.west) / VIEW.width;
  assert.ok(Math.abs(Number(p.maxAllowableOffset) - px) < px * 1e-6, p.maxAllowableOffset);
});

test("identifyMap sends the features it hits to onVectors as GeoJSON, rings in GeoJSON winding", async () => {
  const fetch = fakeFetch([[NFHL + "/identify", withGeometry()]]);
  const got = [];
  const rs = await identifyMap(NFHL, ZONE, VIEW, { layers: "show:28" }, { fetch, info: response("nfhl_info"), layer: LAYER, onVectors: (v) => got.push(v) });
  assert.equal(got.length, 1);
  const fc = got[0];
  assert.equal(fc.type, "FeatureCollection");
  assert.equal(fc.features.length, response("nfhl_identify").results.length);
  const g = fc.features[0].geometry;
  assert.equal(g.type, "Polygon");
  assert.equal(g.coordinates.length, 2, "outer ring and hole");
  assert.ok(twiceArea(g.coordinates[0]) > 0, "outer ring counterclockwise");
  assert.ok(twiceArea(g.coordinates[1]) < 0, "hole clockwise");
  assert.equal(fc.features[0].properties.FLD_ZONE, "AE");
  // the cards are what they were without geometry
  const plain = await identifyMap(NFHL, ZONE, VIEW, { layers: "show:28" }, { fetch: fakeFetch([[NFHL + "/identify", "nfhl_identify"]]), info: response("nfhl_info"), layer: LAYER });
  assert.deepEqual(rs, plain);
});

test("identifyMap with no geometry in the answer sends nothing to onVectors", async () => {
  const got = [];
  await identifyMap(NFHL, ZONE, VIEW, {}, { fetch: fakeFetch([[NFHL + "/identify", "nfhl_identify"]]), info: response("nfhl_info"), layer: LAYER, onVectors: (v) => got.push(v) });
  await identifyMap(NFHL, ZONE, VIEW, {}, { fetch: fakeFetch([[() => true, { results: [] }]]), info: response("nfhl_info"), layer: LAYER, onVectors: (v) => got.push(v) });
  assert.deepEqual(got, []);
});

test("Query on a map service outlines what it hit (queryPoint onVectors)", async () => {
  const layers = [{ id: "a", name: "Flood", kind: "esri.map", item: NFHL, visible: true, queryable: true, viz: {} }];
  const fetch = fakeFetch([[NFHL, "nfhl_info"], [NFHL + "/identify", withGeometry()]]);
  const vectors = [];
  const rs = await queryPoint(engineFor(layers), layers, ZONE, {}, { fetch, view: VIEW, onVectors: (v) => vectors.push(v) });
  assert.equal(rs.length, response("nfhl_identify").results.length);
  assert.equal(vectors.length, 1);
  assert.equal(vectors[0].features[0].geometry.type, "Polygon");
});

test("Query on a tile service outlines what the map service behind it hit", async () => {
  const layers = [{ id: "t", name: "Topo", kind: "esri.tile", item: TOPO, visible: true, queryable: true, viz: {} }];
  const hits = response("topo_identify");
  const answer = { ...hits, results: hits.results.slice(0, 2).map((h) => ({ ...h, geometry: { x: -105.068, y: 40.59, spatialReference: { wkid: 4326 } } })) };
  const fetch = fakeFetch([[TOPO, "topo_info"], [TOPO + "/identify", answer]]);
  const vectors = [];
  await queryPoint(engineFor(layers), layers, ZONE, {}, { fetch, view: VIEW, onVectors: (v) => vectors.push(v) });
  assert.equal(vectors.length, 1);
  assert.deepEqual(vectors[0].features[0].geometry, { type: "Point", coordinates: [-105.068, 40.59] });
});

test("Query on an image service asks for no geometry and outlines nothing", async () => {
  const layers = [{ id: "i", name: "LCMS", kind: "esri.image", item: LCMS, visible: true, queryable: true, viz: {} }];
  const fetch = fakeFetch([[LCMS, "lcms_info"], [LCMS + "/identify", "lcms_identify"], [() => true, { layers: [] }]]);
  const vectors = [];
  await queryPoint(engineFor(layers), layers, ZONE, {}, { fetch, view: VIEW, onVectors: (v) => vectors.push(v) });
  const id = fetch.calls.find((c) => c.base === LCMS + "/identify");
  assert.equal(id.params.returnGeometry, "false");
  assert.deepEqual(vectors, []);
});

// A class map whose legend names its classes but not their values (RAVG:
// six legend items, values 1 to 9): the class is the legend swatch whose
// color the service draws at the point.
const RAVG = "https://imagery.example/arcgis/rest/services/RAVG/ImageServer";
const RAVG_INFO = { pixelType: "U8", bandCount: 1, minValues: [1], maxValues: [9] };
const RAVG_LEGEND = { type: "images", title: "RAVG", items: [
  { label: "0% CC mortality", src: "", color: "#38a800" },
  { label: "0% < CC mortality < 25%", src: "", color: "#ffff00" },
  { label: "25% <= CC mortality < 50%", src: "", color: "#ffaa00" },
  { label: "50% <= CC mortality < 75%", src: "", color: "#ff5500" },
  { label: "CC mortality >= 75%", src: "", color: "#a80000" },
  { label: "Masked", src: "", color: "#9c9c9c" }] };

test("identifyImage names a class by the color drawn there when the legend has no values", async () => {
  const asked = [];
  const pixelAt = async (url) => { asked.push(url); return [170, 2, 1, 255]; };   // near #a80000
  const fetch = fakeFetch([[() => true, { value: "5" }]]);
  const rs = await identifyImage(RAVG, ZONE, { mosaicRule: { mosaicMethod: "esriMosaicAttribute" } }, RAVG_LEGEND,
                                 { fetch, info: RAVG_INFO, layer: LAYER, pixelAt });
  assert.equal(rs[0].data.bands[0].value, 5);
  assert.equal(rs[0].data.bands[0].label, "CC mortality >= 75%");
  // the card shows the class's swatch, as a class map with numbered classes does
  assert.equal(rs[0].data.bands[0].color, "#a80000");
  // the color comes from the layer as drawn: an exportImage with its mosaic rule, nearest neighbor
  assert.match(asked[0], /exportImage\?/);
  assert.match(decodeURIComponent(asked[0]), /mosaicRule=\{"mosaicMethod":"esriMosaicAttribute"\}/);
  assert.match(asked[0], /interpolation=RSP_NearestNeighbor/);
});

test("a value's class found by color is remembered for the layer, not asked again", async () => {
  let n = 0;
  const pixelAt = async () => { n += 1; return [255, 85, 0, 255]; };   // #ff5500
  const fetch = fakeFetch([[() => true, { value: "4" }]]);
  const layer = { id: "ravg-cache", name: "RAVG" };
  await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND, { fetch, info: RAVG_INFO, layer, pixelAt });
  const rs = await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND, { fetch, info: RAVG_INFO, layer, pixelAt });
  assert.equal(rs[0].data.bands[0].label, "50% <= CC mortality < 75%");
  assert.equal(n, 1);
});

test("a drawn color near no swatch, or no color at all, leaves the number alone", async () => {
  const fetch = fakeFetch([[() => true, { value: "7" }]]);
  const far = await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND,
                                  { fetch, info: RAVG_INFO, layer: { id: "far" }, pixelAt: async () => [0, 0, 255, 255] });
  assert.equal(far[0].data.bands[0].value, 7);
  assert.equal(far[0].data.bands[0].label, null);
  const none = await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND,
                                   { fetch, info: RAVG_INFO, layer: { id: "none" }, pixelAt: async () => null });
  assert.equal(none[0].data.bands[0].label, null);
});

// The legend a Query needs, when the layer's own did not arrive (RAVG's
// /legend is slow: one of two layers on the service timed out and kept none).
const RAVG_LEGEND_ANSWER = { layers: [{ layerId: 0, layerName: "RAVG", legendType: "Unique Values",
  legend: RAVG_LEGEND.items.map((it) => ({ label: it.label, imageData: "", contentType: "image/png" })) }] };
const COLORS = Object.fromEntries(RAVG_LEGEND.items.map((it) => [it.label, it.color]));
const paint = async (lg) => ({ ...lg, items: lg.items.map((it) => ({ ...it, color: COLORS[it.label] })) });

test("Query on an image layer with no legend yet asks for the legend, then names the class", async () => {
  const { esriPlugin } = await import("../../../src/georest/view/static/js/plugins/esri.js");
  const url = "https://imagery.example/arcgis/rest/services/RAVG2/ImageServer";
  const fetch = fakeFetch([[url, RAVG_INFO], [url + "/legend", RAVG_LEGEND_ANSWER], [url + "/identify", { value: "5" }]]);
  const layer = { id: "ravg-nolegend", name: "RAVG 2020", kind: "esri.image", item: url, viz: { esri: { time: [0, 1] } }, legend: null };
  const rs = await esriPlugin.query({}, layer, ZONE, { fetch, swatchColors: paint, pixelAt: async () => [168, 0, 0, 255] });
  assert.equal(rs[0].data.bands[0].label, "CC mortality >= 75%");
  assert.equal(fetch.calls.filter((c) => c.base === url + "/legend").length, 1);
});

test("layers on the same service share one legend request, and a failed one is asked again", async () => {
  const { esriPlugin } = await import("../../../src/georest/view/static/js/plugins/esri.js");
  const url = "https://imagery.example/arcgis/rest/services/RAVG3/ImageServer";
  let legendAsks = 0;
  const fetch = fakeFetch([[url + "/legend", () => (++legendAsks === 1 ? new Error("timed out") : RAVG_LEGEND_ANSWER)]]);
  const ctx = { fetch, swatchColors: paint };
  const a = { id: "a", name: "RAVG 2020", url, info: RAVG_INFO, viz: { esri: { time: [0, 1] } } };
  const b = { id: "b", name: "RAVG newest", url, info: RAVG_INFO, viz: { esri: { mosaicRule: { m: 1 } } } };
  const [la, lb] = await Promise.all([esriPlugin.legend(a, ctx), esriPlugin.legend(b, ctx)]);
  assert.equal(legendAsks, 2); // the first failed, one retry served both
  assert.equal(la.items.length, 6);
  assert.equal(lb.items[4].label, "CC mortality >= 75%");
});

test("a color lookup that does not answer in time leaves the value, and is asked again next time", async () => {
  const fetch = fakeFetch([[() => true, { value: "5" }]]);
  const never = () => new Promise(() => {});
  const layer = { id: "slow-pixel", name: "RAVG" };
  const t0 = Date.now();
  const rs = await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND, { fetch, info: RAVG_INFO, layer, pixelAt: never, pixelTimeout: 50 });
  assert.ok(Date.now() - t0 < 1000);
  assert.equal(rs[0].data.bands[0].value, 5);
  assert.equal(rs[0].data.bands[0].label, null);
  const again = await identifyImage(RAVG, ZONE, {}, RAVG_LEGEND,
                                    { fetch, info: RAVG_INFO, layer, pixelAt: async () => [168, 0, 0, 255], pixelTimeout: 50 });
  assert.equal(again[0].data.bands[0].label, "CC mortality >= 75%");
});
