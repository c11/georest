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
  let rs = await p.query(await loader.queryTarget(), layer(), at, qctx);
  assert.match(JSON.stringify(rs), /40/);
  frame = 1;
  rs = await p.query(await loader.queryTarget(), layer(), at, qctx);
  assert.match(JSON.stringify(rs), /60/);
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
