// A time lapse of vectors (Map.addTimeLapse with {label: GeoJSON}): a
// "geojson.timelapse" layer whose frames are drawn as vector overlays and
// played by the time lapse controller; Query hit-tests the frame on the map,
// and Chart area charts every frame, over time.
import { test } from "node:test";
import assert from "node:assert/strict";
import { pluginFor } from "../../../src/georest/view/static/js/plugins/index.js";
import { vectorFrameLoader } from "../../../src/georest/view/static/js/engine/vectorframes.js";
import { featureChart } from "../../../src/georest/view/static/js/engine/featurechart.js";
import { isTimelapseKind } from "../../../src/georest/view/static/js/util.js";
import { showAsChoices } from "../../../src/georest/view/static/js/ui/tools.js";

const pt = (lon, lat, props) => ({ type: "Feature", properties: props, geometry: { type: "Point", coordinates: [lon, lat] } });
const fc = (...features) => ({ type: "FeatureCollection", features });
const FRAMES = [
  { label: "2015", geojson: fc(pt(0.5, 0.5, { species: "fir", tons: 40 }), pt(0.6, 0.4, { species: "pine", tons: 20 })) },
  { label: "2020", geojson: fc(pt(0.5, 0.5, { species: "fir", tons: 60 }), pt(0.6, 0.4, { species: "fir", tons: 30 }),
    pt(5, 5, { species: "oak", tons: 90 })) },
];
const layer = (viz = {}) => ({ id: "tl", name: "Plots", kind: "geojson.timelapse", item: { frames: FRAMES },
  viz: { canAreaChart: true, chartField: "species", ...viz } });
const AREA = { geojson: { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]] }, label: "Box" };
const CTX = { units: "metric", showAs: "area", areaLabel: "Box", areaKey: "k" };

test("a vector time lapse is a time lapse the GeoJSON plug-in starts", () => {
  assert.ok(isTimelapseKind("geojson.timelapse"));
  const p = pluginFor("geojson.timelapse");
  const started = [];
  assert.equal(p.start(layer(), { addTimelapse: (l, loader) => started.push([l.id, loader]) }), true);
  assert.deepEqual(started, [["tl", vectorFrameLoader]]);
  assert.equal(p.start({ kind: "geojson" }, { addTimelapse: () => assert.fail("not a time lapse") }), false);
});

test("its frames are the labels, each a vector to draw", async () => {
  const loader = vectorFrameLoader({ store: { get: () => ({ layers: [] }) } }, layer());
  assert.deepEqual(await loader.years(), ["2015", "2020"]);
  const f = await loader.frame(1);
  assert.equal(f.vector, FRAMES[1].geojson);
  const p = await loader.prepare();
  assert.equal(p.viz.layerType, "geoJSONVector");
});

test("Query hit-tests the frame on the map", async () => {
  let frame = 0;
  const store = { get: () => ({ layers: [{ id: "tl", timelapse: { frame } }] }) };
  const loader = vectorFrameLoader({ store }, layer());
  const at = { lat: 0.5, lng: 0.5 };
  const qctx = { zoom: 10, query: { precision: 4 } };
  const p = pluginFor("geojson.timelapse");
  const table = (rs) => JSON.stringify(rs.filter((r) => r.kind === "table"));
  let rs = await p.query(await loader.queryTarget(), layer(), at, qctx);
  assert.match(table(rs), /40/);
  frame = 1;
  rs = await p.query(await loader.queryTarget(), layer(), at, qctx);
  assert.match(table(rs), /60/);
});

test("Query charts what was clicked over the frames: chartField's values, a line over time", async () => {
  const store = { get: () => ({ layers: [{ id: "tl", timelapse: { frame: 1 } }] }) };
  const l = layer({ chartField: "tons" });
  const loader = vectorFrameLoader({ store }, l);
  const p = pluginFor("geojson.timelapse");
  const rs = await p.query(await loader.queryTarget(), l, { lat: 0.5, lng: 0.5 }, { zoom: 10 });
  const s = rs.find((r) => r.kind === "series");
  assert.ok(s, "a series result");
  assert.deepEqual(s.data.x, ["2015", "2020"]);
  assert.deepEqual(s.data.series.map((t) => [t.name, t.y]), [["tons", [40, 60]]]);
  // the frame on the map keeps its attribute table, first
  assert.equal(rs[0].kind, "table");
  // a frame with nothing at the point is a gap
  const r2 = await p.query(await loader.queryTarget(), l, { lat: 5, lng: 5 }, { zoom: 10 });
  assert.deepEqual(r2.find((r) => r.kind === "series").data.series[0].y, [null, 90]);
  // nothing hit in any frame: the table alone
  const none = await p.query(await loader.queryTarget(), l, { lat: -40, lng: 100 }, { zoom: 10 });
  assert.equal(none.some((r) => r.kind === "series"), false);
});

test("without chartField or classes, the property the map colors by is charted, by Query and Chart area alike", async () => {
  const store = { get: () => ({ layers: [{ id: "tl", timelapse: { frame: 0 } }] }) };
  const l = layer({ chartField: undefined, colorProperty: "tons" });
  const rs = await pluginFor("geojson.timelapse").query(await vectorFrameLoader({ store }, l).queryTarget(), l, { lat: 0.5, lng: 0.5 }, { zoom: 10 });
  assert.deepEqual(rs.find((r) => r.kind === "series").data.series[0].y, [40, 60]);
  const [line] = (await featureChart(l, AREA, {})).results(CTX);
  assert.match(JSON.stringify(line.data), /Mean of tons/);
});

test("Chart area charts each frame's classes over time, one line a class", async () => {
  const c = await featureChart(layer(), AREA, {});
  const [r] = c.results(CTX);
  assert.equal(r.kind, "chart");
  assert.equal(r.data.isCollection, true);
  const text = JSON.stringify(r.data);
  assert.match(text, /2015/);
  assert.match(text, /2020/);
  assert.match(text, /fir/);
  assert.match(text, /pine/);
  assert.doesNotMatch(text, /oak/); // outside the area
  // as percents of each frame's features
  const [p] = c.results({ ...CTX, showAs: "pct" });
  assert.match(JSON.stringify(p.data), /100/);
});

test("a number field charts each frame's mean over time, with a table of frames", async () => {
  const c = await featureChart(layer({ chartField: "tons" }), AREA, {});
  const [line, table] = c.results(CTX);
  assert.equal(line.kind, "chart");
  assert.match(JSON.stringify(line.data), /45/); // 2020's mean of 60 and 30
  assert.equal(table.kind, "table");
  assert.deepEqual(table.data.rows[0], ["Frame", "Features", "Mean", "Median", "Minimum", "Maximum", "Sum"]);
  assert.deepEqual(table.data.rows[1].slice(0, 3), ["2015", "2", "30"]);
});

test("Show as names features for a vector time lapse", () => {
  const l = { chartable: true, visible: true, kind: "geojson.timelapse" };
  assert.deepEqual(showAsChoices({ units: "metric", layers: [l] }), [["area", "Features"], ["pct", "% of features"]]);
});

// Classes, in an order: the map's classes, else by the number the map colors by
const BANDS = [
  { label: "2015", geojson: fc(pt(0.5, 0.5, { band: "high", tons: 40 }), pt(0.6, 0.4, { band: "low", tons: 5 }), pt(0.7, 0.3, { band: "low", tons: 8 }),
    pt(0.8, 0.2, { band: "low", tons: 9 }), pt(0.3, 0.3, { band: "mid", tons: 20 })) },
  { label: "2020", geojson: fc(pt(0.5, 0.5, { band: "mid", tons: 25 }), pt(0.6, 0.4, { band: "low", tons: 6 })) },
  // more "high" than "mid": by size the order would be low, high, mid
  { label: "2025", geojson: fc(pt(0.6, 0.4, { band: "low", tons: 7 }), pt(0.2, 0.8, { band: "high", tons: 45 }),
    pt(0.25, 0.85, { band: "high", tons: 42 }), pt(0.15, 0.9, { band: "high", tons: 41 })) },
];
const banded = (viz = {}) => ({ id: "b", name: "Banded", kind: "geojson.timelapse", item: { frames: BANDS },
  viz: { canAreaChart: true, chartField: "band", colorProperty: "tons", ...viz } });
const queryAt = async (l, at, frame = 0) => {
  const store = { get: () => ({ layers: [{ id: l.id, timelapse: { frame } }] }) };
  return pluginFor("geojson.timelapse").query(await vectorFrameLoader({ store }, l).queryTarget(), l, at, { zoom: 10 });
};

test("Query charts the field Chart area charts, classes too: a step between classes, named on the axis", async () => {
  const rs = await queryAt(banded(), { lat: 0.5, lng: 0.5 });
  const s = rs.find((r) => r.kind === "series");
  assert.ok(s, "a series result for a class field");
  assert.deepEqual(s.data.series[0].name, "band");
  // low, mid, high: ranked by the mean of tons, the number the map colors by
  assert.deepEqual(s.data.queryDict, { 0: "low", 1: "mid", 2: "high" });
  assert.deepEqual(s.data.series[0].y, [2, 1, null]);
  assert.deepEqual(s.data.series[0].labels, ["high", "mid", null]);
});

test("the map's own classes set the order and the colors", async () => {
  const l = banded({ classProperty: "band", class_values: ["high", "mid", "low"], class_palette: ["ff0000", "00ff00", "0000ff"] });
  const s = (await queryAt(l, { lat: 0.5, lng: 0.5 })).find((r) => r.kind === "series");
  assert.deepEqual(s.data.queryDict, { 0: "high", 1: "mid", 2: "low" });
  assert.deepEqual(s.data.series[0].y, [0, 1, null]);
  assert.deepEqual(s.data.series[0].classColors, ["#ff0000", "#00ff00", null]);
});

test("Chart area lists the classes in the same order", async () => {
  const [r] = (await featureChart(banded(), AREA, {})).results(CTX);
  assert.deepEqual(r.data.columns, ["low", "mid", "high"]);
});

test("classes ranked by the map's number take the map's color at their mean, in Chart area and Query", async () => {
  const l = banded({ min: 0, max: 50, palette: ["000000", "ffffff"] });
  // means of tons: low 7, mid 22.5, high 42
  const [r] = (await featureChart(l, AREA, {})).results(CTX);
  assert.deepEqual(r.data.columns, ["low", "mid", "high"]);
  assert.deepEqual(r.data.colors, ["#242424", "#737373", "#d6d6d6"]);
  const s = (await queryAt(l, { lat: 0.5, lng: 0.5 })).find((x) => x.kind === "series");
  assert.deepEqual(s.data.series[0].classColors, ["#d6d6d6", "#737373", null]);
  // the class is named, never its code
  assert.equal(s.data.classAxis, true);
  assert.equal(s.data.latest.label, "mid");
});
