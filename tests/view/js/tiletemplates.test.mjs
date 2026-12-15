// Tile templates beyond {z}/{x}/{y}: a WMS GetMap per map tile through
// {bbox-epsg-3857} (and {bbox}), filled wherever the viewer fills a template;
// and tile archives (PMTiles, MBTiles) served by georest's view server or
// baked into a saved page.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createStore } from "../../../src/georest/view/static/js/state.js";
import { createMapApi } from "../../../src/georest/view/static/js/api.js";
import { applyDocument } from "../../../src/georest/view/static/js/document.js";
import { templateUrl, framesOf } from "../../../src/georest/view/static/js/engine/tileframes.js";

const R = 20037508.342789244;
const WMS = "https://w.example.com/wms?SERVICE=WMS&REQUEST=GetMap&LAYERS=a&CRS=EPSG:3857&BBOX={bbox-epsg-3857}&WIDTH=256&HEIGHT=256";

function setup() {
  const store = createStore();
  const api = createMapApi(store, {});
  return { store, api, notes: [] };
}

const bboxOf = (url) => new URL(url).searchParams.get("BBOX").split(",").map(Number);

test("{bbox-epsg-3857} is the map tile's box in Web Mercator meters", () => {
  const fill = templateUrl(WMS);
  assert.deepEqual(bboxOf(fill({ x: 0, y: 0 }, 0)), [-R, -R, R, R]);
  assert.deepEqual(bboxOf(fill({ x: 1, y: 0 }, 1)), [0, 0, R, R]);
  const [w, s, e, n] = bboxOf(fill({ x: 3, y: 5 }, 3));
  assert.ok(Math.abs(w - (-R + (3 * 2 * R) / 8)) < 1e-6 && Math.abs(e - w - (2 * R) / 8) < 1e-6);
  assert.ok(Math.abs(n - (R - (5 * 2 * R) / 8)) < 1e-6 && Math.abs(n - s - (2 * R) / 8) < 1e-6);
});

test("{bbox} is the same box, and {z}/{x}/{y} still fill every occurrence", () => {
  assert.equal(templateUrl("https://t/{bbox}")({ x: 1, y: 1 }, 1), `https://t/0,${-R},${R},0`);
  assert.equal(templateUrl("https://t/{z}/{x}/{y}/{z}")({ x: 2, y: 3 }, 4), "https://t/4/2/3/4");
});

test("a document's WMS tile layer asks for each tile's box", () => {
  const s = setup();
  applyDocument({ api: s.api }, { geoview: 1, layers: [{ id: "l1", type: "xyz", name: "Fires", visible: true, viz: {}, source: { url: WMS, maxZoom: 18 } }] });
  const layer = s.store.get().layers[0];
  assert.equal(layer.kind, "tile");
  assert.deepEqual(bboxOf(layer.item({ x: 1, y: 0 }, 1)), [0, 0, R, R]);
  // Chart area reads the same tiles through the layer's frames
  assert.deepEqual(bboxOf(framesOf(layer)[0].urlFor({ x: 1, y: 0 }, 1)), [0, 0, R, R]);
});

test("a tile time lapse of WMS frames fills each frame's box", () => {
  const s = setup();
  const frames = [{ label: "2020", url: WMS + "&TIME=2020" }, { label: "2021", url: WMS + "&TIME=2021" }];
  applyDocument({ api: s.api }, { geoview: 1, layers: [{ id: "l1", type: "xyz.timelapse", name: "T", visible: true, viz: {}, source: { frames, maxZoom: 9 } }] });
  const urls = framesOf(s.store.get().layers[0]).map((f) => f.urlFor({ x: 0, y: 0 }, 0));
  assert.deepEqual(urls.map(bboxOf), [[-R, -R, R, R], [-R, -R, R, R]]);
  assert.ok(urls[1].endsWith("TIME=2021"));
});

const ARCHIVE = { id: "layer-1", type: "tilearchive", name: "Land cover", visible: true, viz: { classLegendDict: { Forest: "228b22" } }, source: { id: "Ab_9", bounds: [-105.5, 40, -104.5, 40.8], maxZoom: 6, minZoom: 0, format: "png" } };

test("a served tile archive draws from the view server as a tile layer", () => {
  const s = setup();
  const out = applyDocument({ api: s.api }, { geoview: 1, cog: { base: "http://127.0.0.1:8765/" }, layers: [ARCHIVE] });
  assert.deepEqual(out, { layers: 1, skipped: 0 });
  const layer = s.store.get().layers[0];
  assert.equal(layer.kind, "tile");
  assert.equal(layer.viz.maxZoom, 6);
  assert.deepEqual(layer.viz.classLegendDict, { Forest: "228b22" });
  // tile colors answer Query and Chart area, as for any tile layer: not a COG's values
  assert.equal(layer.viz.cog, undefined);
  assert.equal(layer.item({ x: 3, y: 5 }, 4), "http://127.0.0.1:8765/pmtiles/Ab_9/4/3/5");
});

test("a saved page's tile archive draws its baked tiles", () => {
  const s = setup();
  const folder = { ...ARCHIVE, source: { bounds: ARCHIVE.source.bounds, baked: { url: "map_tiles/layer-1/{z}/{x}/{y}.png", maxZoom: 4 } } };
  const inline = { ...ARCHIVE, id: "layer-2", source: { bounds: ARCHIVE.source.bounds, baked: { tiles: { "2/0/1": "data:image/png;base64,AAA" }, maxZoom: 2 } } };
  applyDocument({ api: s.api }, { geoview: 1, cog: { base: null }, layers: [folder, inline] });
  const [a, b] = s.store.get().layers;
  assert.equal(a.item({ x: 1, y: 2 }, 3), "map_tiles/layer-1/3/1/2.png");
  assert.equal(a.viz.maxZoom, 4);
  assert.equal(b.item({ x: 0, y: 1 }, 2), "data:image/png;base64,AAA");
  assert.ok(b.item({ x: 1, y: 1 }, 2).startsWith("data:image/png;base64,"));
});

test("a tile archive with no server and nothing baked is skipped, saying why", () => {
  const s = setup();
  const notes = [];
  const out = applyDocument({ api: s.api }, { geoview: 1, layers: [ARCHIVE] }, { notify: (m) => notes.push(m) });
  assert.deepEqual(out, { layers: 0, skipped: 1 });
  assert.match(notes[0], /view server/);
});
