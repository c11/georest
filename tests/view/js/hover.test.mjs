// The Query tool's gestures: while Query is on, hovering a vector drawn in
// the browser names the feature under the pointer.
import { test } from "node:test";
import assert from "node:assert/strict";
import { hoverName, topHit, isHoverable } from "../../../src/georest/view/static/js/engine/hover.js";
import { flatten } from "../../../src/georest/view/static/js/engine/vectortiles.js";
import { hintFor } from "../../../src/georest/view/static/js/ui/tools.js";

test("hoverName: name, NAME, title or label, then the display field, then the layer name", () => {
  assert.equal(hoverName({ NAME: "Uinta", other: 1 }, { layerName: "Forests" }), "Uinta");
  assert.equal(hoverName({ name: "a", title: "b" }, {}), "a");
  assert.equal(hoverName({ Title: "Big Fire", label: "x" }, {}), "Big Fire");
  assert.equal(hoverName({ LABEL: "L1" }, {}), "L1");
  assert.equal(hoverName({ FORESTNAME: "Ashley", OBJECTID: 3 }, { displayField: "FORESTNAME", layerName: "Forests" }), "Ashley");
  // empty values do not count
  assert.equal(hoverName({ name: "", NAME: null, ADMIN: "Dixie" }, { displayField: "ADMIN" }), "Dixie");
  assert.equal(hoverName({ OBJECTID: 3 }, { layerName: "Forests" }), "Forests");
  assert.equal(hoverName(null, { layerName: "Forests" }), "Forests");
  assert.equal(hoverName({ name: 42 }, {}), "42");
});

test("isHoverable: visible GeoJSON and ArcGIS feature layers only", () => {
  assert.equal(isHoverable({ kind: "geojson", visible: true }), true);
  assert.equal(isHoverable({ kind: "esri.feature", visible: true }), true);
  assert.equal(isHoverable({ kind: "geojson", visible: false }), false);
  for (const kind of ["ee", "tiles", "esri.map", "esri.tile", "esri.image", "esri.timelapse", "select"]) assert.equal(isHoverable({ kind, visible: true }), false, kind);
  assert.equal(isHoverable({ kind: "geojson", visible: true, chartOnly: true }), false);
});

test("topHit: the top layer's feature under the pointer, with its name", () => {
  const Z = 12;
  const sq = (x0, y0, d) => ({ type: "Polygon", coordinates: [[[x0, y0], [x0 + d, y0], [x0 + d, y0 + d], [x0, y0 + d], [x0, y0]]] });
  const fc = (...features) => ({ type: "FeatureCollection", features });
  const lower = flatten(fc({ type: "Feature", id: 1, geometry: sq(0, 0, 1), properties: { name: "Lower" } }));
  const upper = flatten(fc({ type: "Feature", id: 2, geometry: sq(0.5, 0.5, 1), properties: { OBJECTID: 9 } }));
  const sources = [
    { layer: { id: "u", name: "Upper layer" }, parts: upper },
    { layer: { id: "l", name: "Lower layer" }, parts: lower },
  ];
  const both = topHit(sources, { lng: 0.75, lat: 0.75 }, Z);
  assert.equal(both.layer.id, "u");
  assert.equal(both.name, "Upper layer");
  assert.equal(both.key, "u:2");
  assert.equal(both.feature.type, "Feature");
  const one = topHit(sources, { lng: 0.25, lat: 0.25 }, Z);
  assert.equal(one.name, "Lower");
  assert.equal(topHit(sources, { lng: 5, lat: 5 }, Z), null);
  assert.equal(topHit([], { lng: 0, lat: 0 }, Z), null);
});

test("the Query hint says click, not double-click", () => {
  const hint = hintFor("query", false);
  assert.match(hint, /^Click the map/);
  assert.doesNotMatch(hint, /double/i);
  assert.match(hintFor("query", true), /^Tap the map/);
});

test("a layer colored by a property names a feature by that property's value (FIA plots: their species)", () => {
  const plots = flatten({ type: "FeatureCollection", features: [{ type: "Feature", id: 1,
    geometry: { type: "Point", coordinates: [-122, 44] }, properties: { plot: "p1", species: "Douglas-fir (Pseudotsuga menziesii)" } }] });
  const layer = { id: "sp", name: "FIA plots by dominant species", viz: { classProperty: "species" } };
  const hit = topHit([{ layer, parts: plots }], { lng: -122, lat: 44 }, 10);
  assert.equal(hit.name, "Douglas-fir (Pseudotsuga menziesii)");
  // a name field still comes first; no class value, the layer name
  assert.equal(hoverName({ name: "Plot 7", species: "x" }, { classProperty: "species", layerName: "L" }), "Plot 7");
  assert.equal(hoverName({ plot: "p2" }, { classProperty: "species", layerName: "L" }), "L");
});

test("a layer colored by a number names a feature by it, with the property's name", () => {
  assert.equal(hoverName({ plot: "p1", tons: 51.4 }, { colorProperty: "tons", layerName: "L" }), "tons: 51.4");
});
