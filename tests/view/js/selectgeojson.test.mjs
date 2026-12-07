// Select layers from GeoJSON (Map.addSelectLayer without Earth Engine):
// clicking a polygon of the layer with Chart area's Select source picks it,
// and Chart area charts the other layers over the picked polygons.
import { test } from "node:test";
import assert from "node:assert/strict";
import { isSelectLayer } from "../../../src/georest/view/static/js/util.js";
import { pickGeoJSON, buildSelection, queryableLayers, geodesicArea } from "../../../src/georest/view/static/js/engine/query.js";
import { chartJobs } from "../../../src/georest/view/static/js/engine/areachart.js";

const sq = (x0, y0, d) => ({ type: "Polygon", coordinates: [[[x0, y0], [x0 + d, y0], [x0 + d, y0 + d], [x0, y0 + d], [x0, y0]]] });
const FC = { type: "FeatureCollection", features: [
  { type: "Feature", properties: { NAME: "West" }, geometry: sq(0, 0, 1) },
  { type: "Feature", properties: { NAME: "East" }, geometry: sq(2, 0, 1) },
] };

test("a GeoJSON layer flagged selectLayer is a select layer, as Earth Engine's are", () => {
  assert.equal(isSelectLayer({ kind: "geojson", viz: { selectLayer: true } }), true);
  assert.equal(isSelectLayer({ kind: "select", viz: {} }), true);
  assert.equal(isSelectLayer({ kind: "geojson", viz: {} }), false);
  const sel = { id: "s", kind: "geojson", visible: true, queryable: true, chartable: true, viz: { selectLayer: true } };
  assert.deepEqual(queryableLayers([sel]), []);
  assert.deepEqual(chartJobs({ layers: [sel], order: ["s"], chartChoices: {} }), []);
});

test("a click picks the polygons under it, with their areas", () => {
  const picked = pickGeoJSON(FC, { lng: 0.5, lat: 0.5 });
  assert.deepEqual(picked.map((f) => f.properties.NAME), ["West"]);
  assert.equal(picked[0].id, "0");
  // one degree square at the equator: about 12,364 km2
  assert.ok(Math.abs(picked[0].properties.dz_area_m2 / 1e6 - 12364) < 60, picked[0].properties.dz_area_m2);
  assert.deepEqual(pickGeoJSON(FC, { lng: 1.5, lat: 0.5 }), []);
  assert.ok(Math.abs(geodesicArea(sq(0, 0, 1)) - picked[0].properties.dz_area_m2) < 1);
});

test("a selection keeps the picked polygons, for the layers Chart area charts without Earth Engine", () => {
  const picked = pickGeoJSON(FC, { lng: 2.5, lat: 0.5 });
  const sel = buildSelection({ id: "s", name: "Regions" }, {}, picked);
  assert.deepEqual(sel.names, ["East"]);
  assert.equal(sel.features.length, 1);
  assert.deepEqual(sel.features[0].geometry, sq(2, 0, 1));
  assert.ok(sel.areaM2 > 1e10);
});

test("Chart area offers Select when a GeoJSON select layer is on the map", async () => {
  const { hasSelectLayers } = await import("../../../src/georest/view/static/js/ui/tools.js");
  assert.equal(hasSelectLayers({ layers: [{ kind: "geojson", viz: { selectLayer: true } }] }), true);
  assert.equal(hasSelectLayers({ layers: [{ kind: "geojson", viz: {} }] }), false);
});
