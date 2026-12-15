// A legend the service draws as one picture (a WMS or WMTS legend graphic,
// georest.tiles): shown whole, at its own size, across the legend; the
// layer row's preview shows the picture.
import { test } from "node:test";
import assert from "node:assert/strict";
import { legendMarkup, swatchColors } from "../../../src/georest/view/static/js/ui/legend.js";

const SRC = "data:image/png;base64,iVBORw0KGgo=";

test("a picture legend is the picture, whole", () => {
  const html = legendMarkup({ type: "picture", title: "NLCD", src: SRC });
  assert.equal(html, `<img class="lgpic" src="${SRC}" alt="NLCD legend">`);
});

test("only an inline picture is shown", () => {
  assert.equal(legendMarkup({ type: "picture", title: "x", src: "https://evil.example/a.png" }), "");
  assert.equal(swatchColors({ type: "picture", title: "x", src: "javascript:alert(1)" }), null);
});

test("the row's preview of a picture legend is the picture", () => {
  assert.deepEqual(swatchColors({ type: "picture", title: "NLCD", src: SRC }), { kind: "images", srcs: [SRC], colors: [SRC] });
});
