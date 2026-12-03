import { test } from "node:test";
import assert from "node:assert/strict";
import { prepareViz } from "../../../src/georest/view/static/js/engine/viz.js";

// bands and palette take a list or a comma-separated string, spaces or not,
// as Earth Engine's visParams do; both forms become the same list.
for (const bands of ["B4,B3,B2", "B4, B3, B2", " B4 ,B3,  B2 ", ["B4", "B3", "B2"]]) {
  test(`bands ${JSON.stringify(bands)} is a list of trimmed names`, async () => {
    const { viz } = await prepareViz(null, { layerType: "geeImage", bands, min: 0, max: 3000 }, { name: "x" });
    assert.deepEqual(viz.bands, ["B4", "B3", "B2"]);
  });
}

test("a palette string with spaces is a list of trimmed colors", async () => {
  const { viz } = await prepareViz(null, { layerType: "geeImage", min: 0, max: 1, palette: "000000, ffffff" }, { name: "x" });
  assert.deepEqual(viz.palette, ["000000", "ffffff"]);
});
