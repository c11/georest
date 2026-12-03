// A query or chart card that is a Plotly figure of its own (lidar's side
// view, profile and heatmap): the viewer's theme on its layout.
import { test } from "node:test";
import assert from "node:assert/strict";
import { figureLayout } from "../../../src/georest/view/static/js/charts/plotly.js";

const THEME = { ink: "#111", mute: "#666", line: "#ddd", font: "Roboto" };

test("a figure takes the viewer's theme, keeping its own titles and settings", () => {
  const l = figureLayout({ xaxis: { title: { text: "Distance (m)" } }, barmode: "stack" }, THEME);
  assert.equal(l.barmode, "stack");
  assert.equal(l.xaxis.title.text, "Distance (m)");
  assert.equal(l.xaxis.gridcolor, "#ddd");
  assert.equal(l.yaxis.gridcolor, "#ddd");
  assert.equal(l.font.color, "#111");
  assert.equal(l.paper_bgcolor, "rgba(0,0,0,0)");
});
