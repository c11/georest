// Query on a tile layer: the color under the click, from the tile the map
// shows, and the legend class nearest that color.
import { test } from "node:test";
import assert from "node:assert/strict";
import { tileAt, nearestClass, queryTile, NEAREST_MAX } from "../../../src/georest/view/static/js/engine/tilequery.js";
import { pluginFor } from "../../../src/georest/view/static/js/plugins/index.js";

test("the tile and pixel under a point", () => {
  // (0, 0) at zoom 1 is the corner shared by four tiles: the one to its southeast
  assert.deepEqual(tileAt(0, 0, 1, 20), { z: 1, x: 1, y: 1, px: 0, py: 0 });
  // zoom is capped at the layer's maxZoom, and rounded
  assert.equal(tileAt(-105, 40, 14.6, 12).z, 12);
  assert.equal(tileAt(-105, 40, 9.4, 20).z, 9);
  const t = tileAt(-105.08, 40.58, 12, 20);
  assert.ok(t.px >= 0 && t.px < 256 && t.py >= 0 && t.py < 256);
});

test("the nearest legend class, within a small color distance", () => {
  const legend = { Water: "0000ff", Forest: "#228b22", Urban: "ff0000" };
  assert.equal(nearestClass([0, 0, 250], legend), "Water");
  assert.equal(nearestClass([40, 140, 40], legend), "Forest");
  // too far from every class: no name, rather than a wrong one
  assert.equal(nearestClass([128, 128, 128], legend), null);
  assert.equal(nearestClass([0, 0, 255 - NEAREST_MAX - 1], legend), null);
  assert.equal(nearestClass([0, 0, 255], null), null);
});

const target = (viz) => ({ type: "tileMapService", item: (c, z) => `https://t/${z}/${c.x}/${c.y}.png`, viz: { maxZoom: 16, ...viz } });
const layer = { id: "layer-1", name: "Hydro" };
const point = { lng: -105.08, lat: 40.58 };

test("a pixel with a legend reads as its class, with its swatch and hex", async () => {
  const asked = [];
  const rs = await queryTile(target({ classLegendDict: { Water: "0000ff" } }), layer, point, { zoom: 12 }, {
    loadPixel: async (url, px, py) => (asked.push([url, px, py]), [3, 2, 250, 255]),
  });
  assert.equal(asked.length, 1);
  assert.match(asked[0][0], /^https:\/\/t\/12\/\d+\/\d+\.png$/);
  assert.equal(rs.length, 1);
  const r = rs[0];
  assert.equal(r.kind, "value");
  assert.equal(r.title, "Hydro");
  const b = r.data.bands[0];
  assert.equal(b.label, "Water");
  assert.equal(b.color, "#0302fa");
  assert.equal(b.display, "#0302fa");
});

test("a pixel with no legend reads as its hex and swatch", async () => {
  const [r] = await queryTile(target({}), layer, point, { zoom: 12 }, { loadPixel: async () => [16, 32, 48, 255] });
  assert.deepEqual([r.data.bands[0].label, r.data.bands[0].color, r.data.bands[0].display], [null, "#102030", "#102030"]);
});

test("a transparent pixel is no data", async () => {
  const [r] = await queryTile(target({}), layer, point, { zoom: 12 }, { loadPixel: async () => [0, 0, 0, 0] });
  assert.deepEqual(r.data.bands, []);
  assert.equal(r.meta, "No data");
});

test("an unreadable tile says so", async () => {
  const [r] = await queryTile(target({}), layer, point, { zoom: 12 }, { loadPixel: async () => { throw new TypeError("Failed to fetch"); } });
  assert.match(r.data.error, /colors could not be read/);
});

test("tile layers can be queried", () => {
  assert.equal(typeof pluginFor("tile").query, "function");
});

test("the layer engine gives a tile layer a Query target", async () => {
  const { NOT_QUERYABLE } = await import("../../../src/georest/view/static/js/engine/layers.js");
  assert.equal(NOT_QUERYABLE.indexOf("tileMapService"), -1);
});

// colorValues: the value (or value range) a service publishes for each color
// it draws (georest.tiles, from a GIBS colormap), reported exactly.
const ranged = { colorValues: [["f1ecec", 0.0001, 0.0051], ["001801", 0.9901, 1.0001], ["0a0b0c", 42], ["001a69", null]], units: "NDVI" };

test("a color the service publishes reads as its own value range", async () => {
  const [r] = await queryTile(target(ranged), layer, point, { zoom: 12 }, { loadPixel: async () => [0, 24, 1, 255] });
  const b = r.data.bands[0];
  assert.equal(b.band, "Value");
  assert.equal(b.display, "0.9901 to 1.0001 NDVI");
  assert.equal(b.value, (0.9901 + 1.0001) / 2);
  assert.equal(b.color, "#001801");
  assert.equal(r.meta, "Value");
});

test("a single published value, and a published no-data color", async () => {
  const [one] = await queryTile(target(ranged), layer, point, { zoom: 12 }, { loadPixel: async () => [10, 11, 12, 255] });
  assert.equal(one.data.bands[0].display, "42 NDVI");
  const [none] = await queryTile(target(ranged), layer, point, { zoom: 12 }, { loadPixel: async () => [0, 26, 105, 255] });
  assert.deepEqual(none.data.bands, []);
  assert.equal(none.meta, "No data");
});

test("a color the service does not publish falls back to the color", async () => {
  const [r] = await queryTile(target(ranged), layer, point, { zoom: 12 }, { loadPixel: async () => [16, 32, 48, 255] });
  assert.equal(r.data.bands[0].display, "#102030");
});

test("a missing tile (404) is no data, not a server that refuses", async () => {
  const gone = Object.assign(new Error("tile 404"), { status: 404 });
  const [r] = await queryTile(target({}), layer, point, { zoom: 12 }, { loadPixel: async () => { throw gone; } });
  assert.deepEqual(r.data.bands, []);
  assert.equal(r.data.error, undefined);
  assert.equal(r.meta, "No data");
});

test("a tile missing at the map's zoom is read from its parent, as the map draws it", async () => {
  // The National Map's shaded relief stops at zoom 16: at 18 the map shows
  // zoom 16's tile enlarged, and Query reads that tile's pixel
  const asked = [];
  const loadPixel = async (url, px, py) => {
    asked.push([url, px, py]);
    if (!url.startsWith("https://t/16/")) throw Object.assign(new Error("tile 404"), { status: 404 });
    return [200, 200, 200, 255];
  };
  const [r] = await queryTile(target({ maxZoom: undefined }), layer, point, { zoom: 18 }, { loadPixel });
  assert.equal(r.data.bands[0].value, "#c8c8c8");
  assert.deepEqual(asked.map((a) => a[0]), [18, 17, 16].map((z) => {
    const t = tileAt(point.lng, point.lat, z);
    return `https://t/${z}/${t.x}/${t.y}.png`;
  }));
  const t16 = tileAt(point.lng, point.lat, 16);
  assert.deepEqual(asked[2].slice(1), [t16.px, t16.py]);
});

test("a tile missing at every level Query steps up is no data", async () => {
  let n = 0;
  const loadPixel = async () => { n++; throw Object.assign(new Error("tile 404"), { status: 404 }); };
  const [r] = await queryTile(target({ maxZoom: undefined }), layer, point, { zoom: 18 }, { loadPixel });
  assert.equal(r.meta, "No data");
  assert.equal(n, 4); // zoom 18 and the three levels the map steps up
});

test("a class color with a published value reads as the class, with its value", async () => {
  // MRLC's NLCD (georest.tiles, from GeoServer's JSON legend): each class's color and its code
  const nlcd = { classLegendDict: { "Evergreen Forest (42)": "1c6330", "Open Water (11)": "476ba0" },
                 colorValues: [["1c6330", 42], ["476ba0", 11]] };
  const [r] = await queryTile(target(nlcd), layer, point, { zoom: 12 }, { loadPixel: async () => [28, 99, 48, 255] });
  const b = r.data.bands[0];
  assert.equal(b.value, 42);
  assert.equal(b.label, "Evergreen Forest (42)");
});
