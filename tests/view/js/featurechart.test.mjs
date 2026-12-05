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

test("Show as % gives a percent of the features (or of the sum), as % of area does for rasters", async () => {
  const layer = { id: "p", name: "FIA plots", item: PLOTS, viz: { chartField: "species" } };
  const pct = { ...CTX, showAs: "pct" };
  const [bar] = (await featureChart(layer, AREA, { params: {} })).results(pct);
  assert.deepEqual(bar.data.rows[0].values.map((v) => Math.round(v * 100) / 100), [66.67, 33.33]);
  assert.match(bar.data.yLabel, /% of features/);
  const sums = { ...layer, viz: { chartField: "species", chartStatistic: "sum", chartValueField: "ba" } };
  const [s] = (await featureChart(sums, AREA, { params: {} })).results(pct);
  assert.deepEqual(s.data.rows[0].values, [80, 20]);
  assert.match(s.data.yLabel, /% of the sum of ba/);
  const [hist] = (await featureChart({ ...layer, viz: { chartField: "tons" } }, AREA, { params: {} })).results(pct);
  assert.equal(hist.data.traces[0].histnorm, "percent");
  assert.equal(hist.data.layout.yaxis.title.text, "% of features");
});

test("a class bar chart names its classes on the axis, so it has no legend under it; a series does", async () => {
  const { needsLegend } = await import("../../../src/georest/view/static/js/charts/plotly.js");
  assert.equal(needsLegend({ data: { isCollection: false, columns: ["a", "b"] } }), false);
  assert.equal(needsLegend({ data: { isCollection: true, columns: ["a", "b"] } }), true);
});

test("Show as reads Features | % of features when every layer charted is a vector", async () => {
  const { showAsChoices } = await import("../../../src/georest/view/static/js/ui/tools.js");
  const vec = { chartable: true, visible: true, kind: "geojson" };
  const img = { chartable: true, visible: true, kind: "cog" };
  assert.deepEqual(showAsChoices({ units: "metric", layers: [vec] }), [["area", "Features"], ["pct", "% of features"]]);
  // a raster and features: one choice for both, named for both
  assert.deepEqual(showAsChoices({ units: "imperial", layers: [vec, img] }), [["area", "Acres, features"], ["pct", "%"]]);
  assert.deepEqual(showAsChoices({ units: "metric", layers: [img, vec] }), [["area", "Hectares, features"], ["pct", "%"]]);
  // a raster that does not chart, or is off, leaves the feature labels
  assert.deepEqual(showAsChoices({ units: "metric", layers: [vec, { ...img, chartable: false }] }), [["area", "Features"], ["pct", "% of features"]]);
  // features that do not chart leave the raster labels
  assert.deepEqual(showAsChoices({ units: "metric", layers: [img, { ...vec, chartable: false }] }), [["area", "Hectares"], ["pct", "% of area"]]);
  // rasters only
  assert.deepEqual(showAsChoices({ units: "metric", layers: [img] }), [["area", "Hectares"], ["pct", "% of area"]]);
  assert.deepEqual(showAsChoices({ units: "metric", layers: [vec, { ...img, visible: false }] })[1], ["pct", "% of features"]);
});

test("Units show only where a length or an area is shown: measuring, a raster charted, the elevation with no tool", async () => {
  const { unitsApply } = await import("../../../src/georest/view/static/js/ui/tools.js");
  const vec = { id: "v", chartable: true, visible: true, kind: "geojson" };
  const img = { id: "i", chartable: true, visible: true, kind: "cog" };
  const at = (tool, layers, extra = {}) => unitsApply({ tool, layers, order: layers.map((l) => l.id), ...extra });
  // Query reports values, never a length or an area
  assert.equal(at("query", [img]), false);
  assert.equal(at("distance", []), true);
  assert.equal(at("area", [vec]), true);
  assert.equal(at(null, []), true);
  // Chart area: features are counted, so units apply only with a raster charted
  assert.equal(at("chart", [vec]), false);
  assert.equal(at("chart", [vec, img]), true);
  assert.equal(at("chart", [vec, { ...img, visible: false }]), false);
  assert.equal(at("chart", [vec, { ...img, chartable: false }]), false);
  assert.equal(at("chart", [vec, img], { chartChoices: { i: false } }), false);
  assert.equal(at("chart", [{ ...vec, kind: "geojson.timelapse" }, { ...vec, id: "e", kind: "esri.feature" }]), false);
});
