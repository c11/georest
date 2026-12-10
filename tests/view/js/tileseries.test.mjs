import { test } from "node:test";
import assert from "node:assert/strict";
import { framesOf, tileFrameLoader } from "../../../src/georest/view/static/js/engine/tileframes.js";
import { queryTileFrames } from "../../../src/georest/view/static/js/engine/tilequery.js";

// A tile time lapse's Query: the color under the click in every frame, as a
// series of red, green and blue over the frame labels, and the metadata of
// the frame on the map when that frame names a service (World Imagery
// Wayback's releases each have one).

const FRAMES = [
  { label: "2014-02-20", url: "https://t.example.com/10/{z}/{y}/{x}", service: "https://m.example.com/R2014/MapServer" },
  { label: "2019-01-09", url: "https://t.example.com/20/{z}/{y}/{x}", service: "https://m.example.com/R2019/MapServer" },
  { label: "2023-05-03", url: "https://t.example.com/30/{z}/{y}/{x}" },
];
const layer = { id: "wb", name: "World Imagery (Wayback)", kind: "tile.timelapse", item: FRAMES, viz: { maxZoom: 18 } };
const point = { lng: -105.6, lat: 40.6 };

test("a frame keeps the service it names", () => {
  const f = framesOf(layer);
  assert.deepEqual(f.map((x) => x.service || null), [FRAMES[0].service, FRAMES[1].service, null]);
});

test("the frame loader's query target carries every frame and which one is shown", async () => {
  const engine = { store: { get: () => ({ layers: [{ id: "wb", timelapse: { frame: 1 } }] }) } };
  const t = await tileFrameLoader(engine, layer).queryTarget();
  assert.equal(t.frames.length, 3);
  assert.equal(t.shown(), 1);
  assert.equal(t.item({ x: 1, y: 2 }, 3), "https://t.example.com/20/3/2/1");
});

function target(shown = 1) {
  const frames = framesOf(layer);
  return { type: "tileMapService", viz: layer.viz, frames, shown: () => shown, item: (c, z) => frames[shown].urlFor(c, z) };
}

test("Query charts red, green and blue in every frame, a missing tile a gap", async () => {
  const colors = { 10: [10, 20, 30, 255], 20: [40, 50, 60, 255] };
  const loadPixel = async (url) => {
    const release = url.split("/")[3];
    if (!colors[release]) throw Object.assign(new Error("tile 404"), { status: 404 });
    return colors[release];
  };
  const cards = await queryTileFrames(target(), layer, point, { zoom: 14 }, { loadPixel, identify: async () => [] });
  const series = cards.find((c) => c.kind === "series");
  assert.ok(series, "a series card");
  const byName = Object.fromEntries(series.data.series.map((s) => [s.band, s.y]));
  assert.deepEqual(byName, { Red: [10, 40, null], Green: [20, 50, null], Blue: [30, 60, null] });
  assert.deepEqual(series.data.x, FRAMES.map((f) => f.label));
  // the frame on the map keeps its color card
  assert.ok(cards.some((c) => c.kind === "value" && c.data.bands[0].value === "#28323c"));
});

test("every frame is read, at most 8 at a time", async () => {
  const many = Array.from({ length: 40 }, (_, i) => ({ label: `f${i}`, url: `https://t.example.com/${i}/{z}/{y}/{x}` }));
  const big = { ...layer, item: many };
  const frames = framesOf(big);
  let now = 0, most = 0, calls = 0;
  const loadPixel = async () => {
    calls++; now++; most = Math.max(most, now);
    await new Promise((r) => setTimeout(r, 2));
    now--;
    return [1, 2, 3, 255];
  };
  const t = { type: "tileMapService", viz: {}, frames, shown: () => 0, item: (c, z) => frames[0].urlFor(c, z) };
  await queryTileFrames(t, big, point, { zoom: 10 }, { loadPixel, identify: async () => [] });
  assert.equal(calls, 40); // every frame once; the shown frame's color card reuses its pixel
  assert.ok(most <= 8, `at most 8 at once, saw ${most}`);
});

test("the shown frame's service answers with its metadata, named for the frame", async () => {
  const asked = [];
  const identify = async (url, pt, l) => {
    asked.push(url);
    return [{ id: l.id + "-t0", kind: "table", title: l.name, data: { rows: [["SRC_DATE2", "5/11/2025"]] } }];
  };
  const cards = await queryTileFrames(target(1), layer, point, { zoom: 14 }, { loadPixel: async () => [1, 2, 3, 255], identify });
  assert.deepEqual(asked, [FRAMES[1].service]);
  const meta = cards.find((c) => c.kind === "table");
  assert.equal(meta.title, "World Imagery (Wayback), 2019-01-09");
  // a frame with no service adds no metadata card
  const none = await queryTileFrames(target(2), layer, point, { zoom: 14 }, { loadPixel: async () => [1, 2, 3, 255], identify });
  assert.ok(!none.some((c) => c.kind === "table"));
});
