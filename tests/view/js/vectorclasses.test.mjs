// One GeoJSON layer colored by a property: each feature drawn in its class's
// color (classProperty, class_values, class_palette), the rest in the layer's
// own style, on the 2D map's tiles and in 3D.
import { test } from "node:test";
import assert from "node:assert/strict";
import { classStyler, classColor, rampColors } from "../../../src/georest/view/static/js/engine/vectorclasses.js";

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

// styles (with styleProperty, else the classProperty): a look of its own for
// some values of a field, over the class or ramp color, so one layer can show
// what used to take a layer per class (counties too uncertain to report
// outlined in orange, counties with none drawn as an outline only).
test("styles give some values of a field their own stroke and fill, over the class color", () => {
  const viz = {
    classProperty: "forest land class",
    class_values: ["under 250,000 acres", "Too uncertain to report", "No forest land sampled"],
    class_palette: ["edf8e9", "d9480f", "bdbdbd"],
    styles: {
      "under 250,000 acres": { strokeColor: "555555" },
      "Too uncertain to report": { strokeWeight: 3, fillOpacity: 0.25 },
      "No forest land sampled": { strokeColor: "#555555", fillOpacity: 0 },
    },
  };
  const styleFor = classStyler(viz);
  const base = { strokeColor: "#9e9e9e", strokeWeight: 1, strokeOpacity: 1, fillOpacity: 0.8 };
  const low = styleFor({ props: { "forest land class": "under 250,000 acres" } }, 8, base);
  assert.equal(low.fillColor, "#edf8e9");
  assert.equal(low.strokeColor, "#555555");
  assert.equal(low.fillOpacity, 0.8);
  const shaky = styleFor({ props: { "forest land class": "Too uncertain to report" } }, 8, base);
  assert.equal(shaky.strokeColor, "#d9480f");
  assert.equal(shaky.strokeWeight, 3);
  assert.equal(shaky.fillOpacity, 0.25);
  const none = styleFor({ props: { "forest land class": "No forest land sampled" } }, 8, base);
  assert.equal(none.strokeColor, "#555555");
  assert.equal(none.fillOpacity, 0);
  assert.equal(styleFor({ props: { "forest land class": "Too uncertain to report" } }, 9, base), shaky); // cached
  // the opacity slider fades a value's own opacities with the layer's
  const faded = styleFor({ props: { "forest land class": "Too uncertain to report" } }, 8, { ...base, strokeOpacity: 0.5, fillOpacity: 0.5 });
  assert.equal(faded.fillOpacity, 0.125);
  assert.equal(faded.strokeOpacity, 0.5);
});

test("styles on another field than the colors: a ramp of numbers, with unreportable counties outlined", () => {
  const viz = { colorProperty: "tons", min: 0, max: 100, palette: ["000000", "ffffff"],
    styleProperty: "reportable", styles: { no: { strokeColor: "d62728", strokeWeight: 3 }, false: { strokeWeight: 5 } } };
  const styleFor = classStyler(viz);
  const base = { strokeColor: "#555555", strokeWeight: 1 };
  const bad = styleFor({ props: { tons: 100, reportable: "no" } }, 8, base);
  assert.equal(bad.fillColor, "#ffffff");
  assert.equal(bad.strokeColor, "#d62728");
  assert.equal(bad.strokeWeight, 3);
  const good = styleFor({ props: { tons: 100, reportable: "yes" } }, 8, base);
  assert.equal(good.strokeColor, "#ffffff");
  assert.equal(good.strokeWeight, 1);
  assert.equal(styleFor({ props: { tons: 0, reportable: false } }, 8, base).strokeWeight, 5); // a boolean's text
  // with no colors at all, styles alone
  const only = classStyler({ styleProperty: "kind", styles: { gage: { strokeColor: "d9480f", strokeWeight: 9 } } });
  assert.equal(only({ props: { kind: "gage" } }, 8, base).strokeWeight, 9);
  assert.equal(only({ props: { kind: "site" } }, 8, base), base);
});

test("short hex colors (F00, #0f0) ramp and class-color features like their six-digit forms", () => {
  const short = rampColors({ palette: ["F00", "#0f0"], min: 0, max: 10 });
  const long = rampColors({ palette: ["FF0000", "00FF00"], min: 0, max: 10 });
  [0, 5, 10].forEach((v) => assert.equal(short(v), long(v)));
  assert.equal(short(0), "#ff0000");
  const viz = { classProperty: "k", class_values: ["a"], class_palette: ["F00"] };
  assert.deepEqual(classColor(viz, { properties: { k: "a" } }), [255, 0, 0]);
  const styled = classStyler(viz)({ props: { k: "a" } }, 5, { strokeColor: "#000" });
  assert.equal(styled.fillColor, "#ff0000");
});
