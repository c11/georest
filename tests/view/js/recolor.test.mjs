// A tile layer drawn on a ramp of your own: each pixel's color is read back
// to the value the service publishes for it (colorValues), and that value is
// drawn on viz.palette from viz.min to viz.max. Colors with no value (no
// data, cloud, night) and colors the service never published are left
// transparent, so nothing is drawn as a value it is not.
import { test } from "node:test";
import assert from "node:assert/strict";
import { recolorer, withRecolor } from "../../../src/georest/view/static/js/engine/recolor.js";

const VIZ = {
  recolor: true,
  colorValues: [["f0f080", 0, 2], ["f08181", 50, 51], ["ff0000", 99, 101], ["00bfff", null]],
  palette: ["000000", "ffffff"],
  min: 0,
  max: 100,
};
const px = (...rgba) => new Uint8ClampedArray(rgba);

test("each published color is drawn as its value on the viz's own ramp", () => {
  const recolor = recolorer(VIZ);
  const data = px(240, 240, 128, 255, 240, 129, 129, 255, 255, 0, 0, 255);
  recolor(data);
  assert.deepEqual([...data], [3, 3, 3, 255, 129, 129, 129, 255, 255, 255, 255, 255]); // values 1, 50.5, 100
});

test("no-data colors, unpublished colors and transparent pixels are left transparent", () => {
  const recolor = recolorer(VIZ);
  const data = px(0, 191, 255, 255, 12, 34, 56, 255, 240, 240, 128, 0);
  recolor(data);
  assert.deepEqual([data[3], data[7], data[11]], [0, 0, 0]);
});

test("a viz that is not marked recolor, or lacks a ramp or values, recolors nothing", () => {
  assert.equal(recolorer({ ...VIZ, recolor: false }), null);
  assert.equal(recolorer({ ...VIZ, colorValues: [] }), null);
  assert.equal(recolorer({ ...VIZ, min: undefined }), null);
});

test("a tile url function carries the recolor to the overlay, beside an overzoomed block", () => {
  const fn = () => {};
  assert.deepEqual(withRecolor(() => "https://t/1", fn)({ x: 0, y: 0 }, 1), { url: "https://t/1", recolor: fn });
  const block = { size: 512, x: 0, y: 256 };
  assert.deepEqual(withRecolor(() => ({ url: "https://t/2", block }), fn)({ x: 0, y: 1 }, 2), { url: "https://t/2", block, recolor: fn });
  assert.equal(withRecolor(() => null, fn)({ x: 0, y: 0 }, 1), null);
  const plain = () => "https://t/3";
  assert.equal(withRecolor(plain, null), plain);
});

test("a tile time lapse draws its frames recolored, while Query reads the service's own tiles", async () => {
  const { tileFrameLoader } = await import("../../../src/georest/view/static/js/engine/tileframes.js");
  const layer = { id: "snow", name: "Snow", kind: "tile.timelapse", viz: { ...VIZ, maxZoom: 6 },
                  item: [{ label: "2021-01", url: "https://t/1/{z}/{y}/{x}" }, { label: "2021-02", url: "https://t/2/{z}/{y}/{x}" }] };
  const loader = tileFrameLoader({ store: { get: () => ({ layers: [] }) } }, layer);
  const drawn = (await loader.frame(1))({ x: 1, y: 2 }, 3);
  assert.equal(drawn.url, "https://t/2/3/2/1");
  assert.equal(typeof drawn.recolor, "function");
  const target = await loader.queryTarget();
  assert.equal(target.item({ x: 1, y: 2 }, 3), "https://t/1/3/2/1");
});
