// Chart area for a GeoJSON layer (FIA plots, any vector given as data): the
// features in the area, by a field (viz.chartField), as classes (thematic:
// a bar of counts, or sums of chartValueField) or as numbers (continuous: a
// histogram and summary numbers). Computed in the browser from the layer's
// own features; a line or polygon counts where its center is.
import { test } from "node:test";
import assert from "node:assert/strict";
import { featureChart, featuresIn, isThematic } from "../../../src/georest/view/static/js/engine/featurechart.js";
import { geojsonPlugin } from "../../../src/georest/view/static/js/plugins/geojson.js";

const pt = (lon, lat, props) => ({ type: "Feature", properties: props, geometry: { type: "Point", coordinates: [lon, lat] } });
const PLOTS = { type: "FeatureCollection", features: [
  pt(0.5, 0.5, { species: "Douglas-fir", ba: 120, tons: 40 }),
  pt(0.6, 0.4, { species: "Douglas-fir", ba: 80, tons: 30 }),
  pt(0.2, 0.8, { species: "ponderosa pine", ba: 50, tons: 10 }),
  pt(5, 5, { species: "grand fir", ba: 300, tons: 90 }), // outside the area
] };
const SQUARE = { type: "Polygon", coordinates: [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]] };
const AREA = { geojson: SQUARE, label: "My area" };
const CTX = { units: "metric", showAs: "Hectares", areaLabel: "My area", areaKey: "k" };

test("the features in an area: points inside it, lines and polygons by their center", () => {
  assert.equal(featuresIn(PLOTS, SQUARE).length, 3);
  const poly = { type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [[[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6], [0.4, 0.4]]] } };
  const far = { ...poly, geometry: { type: "Polygon", coordinates: [[[3, 3], [4, 3], [4, 4], [3, 4], [3, 3]]] } };
  assert.equal(featuresIn({ type: "FeatureCollection", features: [poly, far] }, SQUARE).length, 1);
  // an uploaded area: a FeatureCollection of (Multi)Polygons
  const fc = { type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "MultiPolygon", coordinates: [SQUARE.coordinates] } }] };
  assert.equal(featuresIn(PLOTS, fc).length, 3);
});

test("text is thematic, numbers continuous, unless the viz says", () => {
  assert.equal(isThematic({ chartField: "species" }, ["a", "b"]), true);
  assert.equal(isThematic({ chartField: "ba" }, [1, 2.5]), false);
  assert.equal(isThematic({ chartField: "spcd", thematic: true }, [202, 122]), true);
  assert.equal(isThematic({ chartField: "x", areaChartParams: { thematic: false } }, ["1", "2"]), false);
});

test("thematic: a bar of the features in the area by class, in the map's colors", async () => {
  const layer = { id: "p", name: "FIA plots", item: PLOTS,
    viz: { chartField: "species", classProperty: "species", class_values: ["Douglas-fir", "ponderosa pine"], class_palette: ["1b9e77", "d95f02"] } };
  const [bar] = (await featureChart(layer, AREA, { params: {} })).results(CTX);
  assert.equal(bar.kind, "chart");
  assert.deepEqual(bar.data.columns, ["Douglas-fir", "ponderosa pine"]);
  assert.deepEqual(bar.data.rows[0].values, [2, 1]);
  assert.deepEqual(bar.data.colors, ["#1b9e77", "#d95f02"]);
  assert.match(bar.data.yLabel, /Features/);
});

test("thematic sums: a field summed by class (basal area by species)", async () => {
  const layer = { id: "p", name: "FIA plots", item: PLOTS, viz: { chartField: "species", chartStatistic: "sum", chartValueField: "ba" } };
  const [bar] = (await featureChart(layer, AREA, { params: {} })).results(CTX);
  assert.deepEqual(bar.data.rows[0].values, [200, 50]);
  assert.match(bar.data.yLabel, /Sum of ba/);
});

test("continuous: a histogram of the field and its summary numbers", async () => {
  const layer = { id: "p", name: "FIA plots", item: PLOTS, viz: { chartField: "tons" } };
  const [hist, table] = (await featureChart(layer, AREA, { params: {} })).results(CTX);
  assert.equal(hist.kind, "figure");
  assert.equal(hist.data.traces[0].type, "histogram");
  assert.deepEqual(hist.data.traces[0].x, [40, 30, 10]);
  const rows = Object.fromEntries(table.data.rows);
  assert.equal(rows["Features"], "3");
  assert.equal(rows["Mean"], "26.67");
  assert.equal(rows["Median"], "30");
  assert.equal(rows["Sum"], "80");
  assert.ok(hist.title.includes("My area") || hist.meta.includes("3 features"));
});

test("no features in the area says so; a GeoJSON layer answers Chart area", async () => {
  const empty = { geojson: { type: "Polygon", coordinates: [[[10, 10], [11, 10], [11, 11], [10, 10]]] }, label: "Away" };
  const [r] = (await featureChart({ id: "p", name: "Plots", item: PLOTS, viz: { chartField: "species" } }, empty, { params: {} })).results(CTX);
  assert.match(r.meta || r.title, /No features/i);
  assert.equal(typeof geojsonPlugin.chart, "function");
  await assert.rejects(featureChart({ id: "p", name: "Plots", item: PLOTS, viz: {} }, AREA, { params: {} }), /chartField/);
});
