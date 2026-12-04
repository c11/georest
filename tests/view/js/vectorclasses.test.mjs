// One GeoJSON layer colored by a property: each feature drawn in its class's
// color (classProperty, class_values, class_palette), the rest in the layer's
// own style, on the 2D map's tiles and in 3D.
import { test } from "node:test";
import assert from "node:assert/strict";
import { classStyler, classColor } from "../../../src/georest/view/static/js/engine/vectorclasses.js";

const VIZ = { classProperty: "species", class_values: ["Douglas-fir", "ponderosa pine"], class_palette: ["1b9e77", "#d95f02"] };

test("each feature is drawn in its class's color, keeping the layer's weights and opacities", () => {
  const styleFor = classStyler(VIZ);
  const base = { strokeColor: "#9e9e9e", strokeWeight: 1, strokeOpacity: 0.5, fillOpacity: 0.2 };
  const df = styleFor({ props: { species: "Douglas-fir" } }, 8, base);
  assert.equal(df.strokeColor, "#1b9e77");
  assert.equal(df.fillColor, "#1b9e77");
  assert.equal(df.strokeWeight, 1);
  assert.equal(df.strokeOpacity, 0.5);
  assert.equal(styleFor({ props: { species: "ponderosa pine" } }, 8, base).strokeColor, "#d95f02");
  // none of the classes: the layer's own style
  assert.equal(styleFor({ props: { species: "grand fir" } }, 8, base), base);
  // the same style object each time for a class and base (thousands of plots, every tile)
  assert.equal(styleFor({ props: { species: "Douglas-fir" } }, 9, base), df);
});

test("no classProperty, no styler; and the classes are numbers or text alike", () => {
  assert.equal(classStyler({ strokeColor: "ff0000" }), null);
  const byCode = classStyler({ classProperty: "spcd", class_values: [202, 122], class_palette: ["111111", "222222"] });
  assert.equal(byCode({ props: { spcd: 122 } }, 8, {}).strokeColor, "#222222");
  assert.equal(byCode({ props: { spcd: "122" } }, 8, {}).strokeColor, "#222222"); // a CSV's text code
});

test("in 3D a feature's color is its class's, as deck.gl takes it", () => {
  assert.deepEqual(classColor(VIZ, { properties: { species: "ponderosa pine" } }), [217, 95, 2]);
  assert.equal(classColor(VIZ, { properties: { species: "grand fir" } }), null);
});

test("colorProperty colors each feature by a number along a palette (carbon per acre), like a raster's min, max and palette", () => {
  const viz = { colorProperty: "tons", min: 0, max: 100, palette: ["000000", "#ffffff"] };
  const styleFor = classStyler(viz);
  const base = { strokeColor: "#9e9e9e", strokeWeight: 1 };
  assert.equal(styleFor({ props: { tons: 0 } }, 8, base).strokeColor, "#000000");
  assert.equal(styleFor({ props: { tons: 100 } }, 8, base).fillColor, "#ffffff");
  assert.equal(styleFor({ props: { tons: 250 } }, 8, base).strokeColor, "#ffffff"); // past max: the last color
  const mid = styleFor({ props: { tons: 50 } }, 8, base).strokeColor;
  assert.ok(["#7f7f7f", "#808080"].includes(mid), mid);
  assert.equal(styleFor({ props: { tons: 50.2 } }, 8, base), styleFor({ props: { tons: 50.2 } }, 9, base)); // cached
  assert.equal(styleFor({ props: { tons: null } }, 8, base), base); // no value: the layer's own style
  assert.equal(styleFor({ props: { tons: "n/a" } }, 8, base), base);
  assert.deepEqual(classColor(viz, { properties: { tons: 100 } }), [255, 255, 255]);
  assert.equal(classColor(viz, { properties: {} }), null);
  // a comma-separated palette, as geeViz takes it
  assert.equal(classStyler({ colorProperty: "t", min: 0, max: 1, palette: "ff0000,0000ff" })({ props: { t: 1 } }, 8, {}).strokeColor, "#0000ff");
});
