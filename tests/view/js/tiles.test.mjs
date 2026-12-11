import { test } from "node:test";
import assert from "node:assert/strict";
import { createTileOverlay, createTileQueue, wrapTile, progressOf } from "../../../src/georest/view/static/js/engine/tiles.js";
import { progressView } from "../../../src/georest/view/static/js/ui/layers.js";

// A minimal document: images "load" or "fail" when the test says so.
function fakeDoc() {
  const imgs = [];
  const mk = (tag) => {
    const e = { tag, style: {}, children: [], ownerDocument: null, replaceChildren(...c) { this.children = c; } };
    if (tag === "img") imgs.push(e);
    return e;
  };
  const doc = { createElement: (t) => { const e = mk(t); e.ownerDocument = doc; return e; }, imgs };
  return doc;
}
const google = { Size: function (w, h) { this.width = w; this.height = h; } };

function setup(delays = [10, 20], autoRetry = 30) {
  const reports = [];
  let requests = 0;
  const o = createTileOverlay({
    google,
    urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`,
    delays,
    autoRetry,
    random: () => 0.5, // no jitter
    onRequest: () => requests++,
    onProgress: (s) => reports.push(s),
  });
  return { o, reports, requests: () => requests };
}
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

test("x wraps around the world; rows past the poles have no tile", () => {
  assert.deepEqual(wrapTile({ x: -1, y: 0 }, 2), { x: 3, y: 0 });
  assert.deepEqual(wrapTile({ x: 5, y: 1 }, 2), { x: 1, y: 1 });
  assert.equal(wrapTile({ x: 0, y: 4 }, 2), null);
  assert.equal(wrapTile({ x: 0, y: -1 }, 2), null);
});

test("progress counts the tiles on screen: loaded over total", async () => {
  const { o } = setup();
  const doc = fakeDoc();
  const tiles = [0, 1, 2, 3].map((x) => o.getTile({ x, y: 0 }, 2, doc));
  assert.deepEqual(o.stats(), { total: 4, loaded: 0, failed: 0 });
  doc.imgs[0].onload();
  doc.imgs[1].onload();
  assert.deepEqual(o.stats(), { total: 4, loaded: 2, failed: 0 });
  // a released tile leaves the count (the view moved)
  o.releaseTile(tiles[3]);
  assert.deepEqual(o.stats(), { total: 3, loaded: 2, failed: 0 });
  assert.equal(progressOf([o.stats()]).done, 2 / 3);
});

test("a failed tile is asked for again with backoff, then counted as failed", async () => {
  const { o, requests } = setup([10, 20]);
  const doc = fakeDoc();
  o.getTile({ x: 0, y: 0 }, 1, doc);
  assert.equal(requests(), 1);
  doc.imgs[0].onerror();
  await tick(15);
  assert.equal(requests(), 2, "first retry after the first delay");
  doc.imgs[1].onerror();
  await tick(5);
  assert.equal(requests(), 2, "second retry waits for the longer delay");
  await tick(25);
  assert.equal(requests(), 3);
  doc.imgs[2].onerror(); // out of backoff: one late try after a pause
  await tick(15);
  assert.equal(requests(), 3, "the late try waits for its pause");
  assert.deepEqual(o.stats(), { total: 1, loaded: 0, failed: 0 }, "not failed while the late try is pending");
  await tick(25);
  assert.equal(requests(), 4);
  doc.imgs[3].onerror(); // the late try failed too
  await tick(60);
  assert.equal(requests(), 4, "only once");
  assert.deepEqual(o.stats(), { total: 1, loaded: 0, failed: 1 });
  // retryFailed asks again; a load then counts
  assert.equal(o.retryFailed(), 1);
  assert.equal(requests(), 5);
  doc.imgs[4].onload();
  assert.deepEqual(o.stats(), { total: 1, loaded: 1, failed: 0 });
});

test("the late try loads a tile the backoff gave up on", async () => {
  const { o, requests } = setup([5], 20);
  const doc = fakeDoc();
  o.getTile({ x: 0, y: 0 }, 1, doc);
  doc.imgs[0].onerror();
  await tick(10);
  doc.imgs[1].onerror();
  await tick(30);
  assert.equal(requests(), 3);
  doc.imgs[2].onload();
  assert.deepEqual(o.stats(), { total: 1, loaded: 1, failed: 0 });
});

test("a retry succeeding loads the tile", async () => {
  const { o } = setup([5]);
  const doc = fakeDoc();
  o.getTile({ x: 0, y: 0 }, 1, doc);
  doc.imgs[0].onerror();
  await tick(15);
  doc.imgs[1].onload();
  assert.deepEqual(o.stats(), { total: 1, loaded: 1, failed: 0 });
});

test("a released tile is never retried", async () => {
  const { o, requests } = setup([5]);
  const doc = fakeDoc();
  const t = o.getTile({ x: 0, y: 0 }, 1, doc);
  doc.imgs[0].onerror();
  o.releaseTile(t);
  await tick(20);
  assert.equal(requests(), 1);
  assert.deepEqual(o.stats(), { total: 0, loaded: 0, failed: 0 });
});

test("opacity applies to every tile, now and later", () => {
  const { o } = setup();
  const doc = fakeDoc();
  const a = o.getTile({ x: 0, y: 0 }, 1, doc);
  o.setOpacity(0.4);
  assert.equal(a.style.opacity, "0.4");
  assert.equal(o.getOpacity(), 0.4);
  const b = o.getTile({ x: 1, y: 0 }, 1, doc);
  assert.match(b.style.cssText, /opacity:0\.4/);
});

test("the row: fills while tiles load, shows failures, nothing for hidden layers", () => {
  assert.deepEqual(progressView({ visible: true, progress: { total: 8, loaded: 2, failed: 0 } }), { show: true, pct: 25, failed: 0, loading: true });
  // nothing in yet: a sliver shows, so the row reads as loading from the start
  assert.deepEqual(progressView({ visible: true, progress: { total: 8, loaded: 0, failed: 0 } }), { show: true, pct: 5, failed: 0, loading: true });
  assert.deepEqual(progressView({ visible: true, progress: { total: 8, loaded: 6, failed: 2 } }), { show: true, pct: 100, failed: 2, loading: false });
  // the fill stays once every tile is in, and stops pulsing
  assert.deepEqual(progressView({ visible: true, progress: { total: 8, loaded: 8, failed: 0 } }), { show: true, pct: 100, failed: 0, loading: false });
  assert.deepEqual(progressView({ visible: false, progress: { total: 8, loaded: 2, failed: 0 } }), { show: false, pct: 0, failed: 0, loading: false });
  assert.deepEqual(progressView({ visible: true, progress: null }), { show: false, pct: 0, failed: 0, loading: false });
});

test("block tiles: one request per block, each tile showing its piece", async () => {
  let requests = 0;
  const o = createTileOverlay({
    google,
    // a 1024 px image for each 4 by 4 block of map tiles
    urlFor: (c, z) => ({ url: `b/${z}/${c.x >> 2}/${c.y >> 2}`, block: { size: 1024, x: (c.x & 3) * 256, y: (c.y & 3) * 256 } }),
    delays: [10],
    autoRetry: 30,
    random: () => 0.5,
    onRequest: () => requests++,
  });
  const doc = fakeDoc();
  const divs = [0, 1, 2, 3].map((x) => o.getTile({ x, y: 1 }, 5, doc));
  assert.equal(requests, 1, "four tiles in one block: one request");
  assert.equal(doc.imgs.length, 1);
  doc.imgs[0].onload();
  await tick();
  assert.deepEqual(o.stats(), { total: 4, loaded: 4, failed: 0 });
  const shown = divs[2].children[0];
  assert.equal(shown.src, "b/5/0/0");
  assert.equal(shown.style.width, "1024px");
  assert.equal(shown.style.left, "-512px");
  assert.equal(shown.style.top, "-256px");
  assert.equal(divs[2].style.overflow, "hidden");
  // a block that fails is asked again for its tiles, once per block
  const more = [0, 1].map((x) => o.getTile({ x: x + 4, y: 0 }, 5, doc));
  const blockImg = doc.imgs[doc.imgs.length - 1];
  assert.equal(requests, 2);
  blockImg.onerror();
  await tick(20);
  assert.equal(requests, 3);
  void more;
});

// A cache missing a whole zoom level (The National Map's shaded relief has no
// zoom 9): a tile the server says is not there (404) is drawn from its parent,
// one level up, enlarged, instead of retried and left empty.
test("a missing tile (404) is drawn from its parent, enlarged", async () => {
  const asked = [];
  const o = createTileOverlay({
    google,
    urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`,
    delays: [10, 20],
    autoRetry: 30,
    random: () => 0.5,
    statusOf: async (url) => (asked.push(url), url.startsWith("t/9/") ? 404 : 200),
  });
  const doc = fakeDoc();
  const div = o.getTile({ x: 105, y: 193 }, 9, doc);
  doc.imgs[0].onerror();
  await tick(5);
  assert.deepEqual(asked, ["t/9/105/193"]);
  // the parent at zoom 8 holds this tile in its lower right quarter (x and y odd)
  const parent = doc.imgs[1];
  assert.equal(parent.src, "t/8/52/96");
  parent.onload();
  const piece = div.children[0];
  assert.equal(piece.src, "t/8/52/96");
  assert.deepEqual([piece.style.width, piece.style.left, piece.style.top], ["512px", "-256px", "-256px"]);
  assert.deepEqual(o.stats(), { total: 1, loaded: 1, failed: 0 });
});

test("a tile that fails for another reason is retried, not replaced by its parent", async () => {
  let requests = 0;
  const o = createTileOverlay({
    google,
    urlFor: (c, z) => `t/${z}/${c.x}/${c.y}`,
    delays: [10],
    autoRetry: 30,
    random: () => 0.5,
    onRequest: () => requests++,
    statusOf: async () => { throw new TypeError("Failed to fetch"); },
  });
  const doc = fakeDoc();
  o.getTile({ x: 3, y: 4 }, 5, doc);
  doc.imgs[0].onerror();
  await tick(20);
  assert.equal(doc.imgs[1].src, "t/5/3/4");
  assert.equal(requests, 2);
});

// The frame on screen first: a layer that is not showing (opacity 0: a time
// lapse's next frames, kept on the map so they are ready) asks for its tiles
// only once the showing layers' tiles are in.
function pair(queue) {
  const docs = { shown: fakeDoc(), hidden: fakeDoc() };
  const urlFor = (name) => (c, z) => `${name}/${z}/${c.x}/${c.y}`;
  const shown = createTileOverlay({ google, urlFor: urlFor("a"), queue });
  const hidden = createTileOverlay({ google, urlFor: urlFor("b"), queue, opacity: 0 });
  return { docs, shown, hidden };
}

test("a hidden layer's tiles wait until the showing layers' tiles are in", async () => {
  const { docs, shown, hidden } = pair(createTileQueue());
  [0, 1].forEach((x) => shown.getTile({ x, y: 0 }, 3, docs.shown));
  [0, 1].forEach((x) => hidden.getTile({ x, y: 0 }, 3, docs.hidden));
  assert.equal(docs.shown.imgs.length, 2, "the showing layer's tiles at once");
  await tick(5);
  assert.equal(docs.hidden.imgs.length, 0, "the hidden layer's wait");
  assert.deepEqual(hidden.stats(), { total: 2, loaded: 0, failed: 0 }, "counted as loading while they wait");
  docs.shown.imgs[0].onload();
  await tick(5);
  assert.equal(docs.hidden.imgs.length, 0);
  docs.shown.imgs[1].onload();
  await tick(5);
  assert.deepEqual(docs.hidden.imgs.map((i) => i.src), ["b/3/0/0", "b/3/1/0"], "then theirs");
  docs.hidden.imgs.forEach((i) => i.onload());
  assert.deepEqual(hidden.stats(), { total: 2, loaded: 2, failed: 0 });
});

test("with nothing showing loading, hidden tiles are asked for at once", async () => {
  const { docs, hidden } = pair(createTileQueue());
  hidden.getTile({ x: 0, y: 0 }, 3, docs.hidden);
  await tick(5);
  assert.equal(docs.hidden.imgs.length, 1);
});

test("a hidden layer turned up asks for its waiting tiles at once", async () => {
  const { docs, shown, hidden } = pair(createTileQueue());
  shown.getTile({ x: 0, y: 0 }, 3, docs.shown);
  hidden.getTile({ x: 0, y: 0 }, 3, docs.hidden);
  hidden.setOpacity(1);
  assert.equal(docs.hidden.imgs.length, 1);
  // and it is now a showing layer: another hidden one waits for it too
  const other = createTileOverlay({ google, urlFor: (c, z) => `c/${z}/${c.x}/${c.y}`, queue: hidden.queue, opacity: 0 });
  const doc = fakeDoc();
  other.getTile({ x: 0, y: 0 }, 3, doc);
  docs.shown.imgs[0].onload();
  await tick(5);
  assert.equal(doc.imgs.length, 0, "waits for the layer turned up");
  docs.hidden.imgs[0].onload();
  await tick(5);
  assert.equal(doc.imgs.length, 1);
});

test("a hidden tile released while it waits is never asked for", async () => {
  const { docs, shown, hidden } = pair(createTileQueue());
  shown.getTile({ x: 0, y: 0 }, 3, docs.shown);
  const div = hidden.getTile({ x: 0, y: 0 }, 3, docs.hidden);
  hidden.releaseTile(div);
  docs.shown.imgs[0].onload();
  await tick(5);
  assert.equal(docs.hidden.imgs.length, 0);
});

test("a showing layer's tile that fails lets the hidden tiles go; its retry is a showing tile again", async () => {
  const queue = createTileQueue();
  const shown = createTileOverlay({ google, urlFor: (c, z) => `a/${z}/${c.x}/${c.y}`, queue, delays: [20], random: () => 0.5 });
  const hidden = createTileOverlay({ google, urlFor: (c, z) => `b/${z}/${c.x}/${c.y}`, queue, opacity: 0 });
  const docA = fakeDoc();
  const docB = fakeDoc();
  shown.getTile({ x: 0, y: 0 }, 3, docA);
  hidden.getTile({ x: 0, y: 0 }, 3, docB);
  docA.imgs[0].onerror();
  await tick(5);
  assert.equal(docB.imgs.length, 1, "not held behind a failed tile");
  await tick(30);
  assert.equal(docA.imgs.length, 2, "the retry");
  hidden.getTile({ x: 1, y: 0 }, 3, docB);
  await tick(5);
  assert.equal(docB.imgs.length, 1, "waits for the retry");
});

// A document whose canvases record what is drawn on them.
function canvasDoc() {
  const doc = fakeDoc();
  const make = doc.createElement;
  doc.canvases = [];
  doc.createElement = (t) => {
    const e = make(t);
    if (t === "canvas") {
      e.draws = [];
      e.getContext = () => ({
        drawImage: (...a) => e.draws.push(a),
        getImageData: () => ({ data: new Uint8ClampedArray([1, 2, 3, 255]) }),
        putImageData: (d) => (e.put = d.data),
        set imageSmoothingEnabled(v) { e.smooth = v; },
      });
      doc.canvases.push(e);
    }
    return e;
  };
  return doc;
}

test("a recolored tile is read with CORS, its pixels rewritten, and shown as a canvas", () => {
  const seen = [];
  const recolor = (data) => { seen.push([...data]); data[0] = 9; };
  const o = createTileOverlay({ google, urlFor: (c, z) => ({ url: `t/${z}/${c.x}/${c.y}`, recolor }) });
  const doc = canvasDoc();
  const div = o.getTile({ x: 0, y: 0 }, 1, doc);
  assert.equal(doc.imgs[0].crossOrigin, "anonymous");
  doc.imgs[0].onload();
  assert.deepEqual(seen, [[1, 2, 3, 255]]);
  assert.equal(div.children[0].tag, "canvas");
  assert.equal(div.children[0].put[0], 9);
  assert.deepEqual(o.stats(), { total: 1, loaded: 1, failed: 0 });
});

test("a recolored block (an enlarged tile past maxZoom) is recolored once and each tile shows its piece", () => {
  let calls = 0;
  const recolor = () => calls++;
  const block = (c) => ({ size: 512, x: (c.x % 2) * 256, y: (c.y % 2) * 256 });
  const o = createTileOverlay({ google, urlFor: (c) => ({ url: "t/parent", block: block(c), recolor }) });
  const doc = canvasDoc();
  const a = o.getTile({ x: 0, y: 0 }, 2, doc);
  const b = o.getTile({ x: 1, y: 0 }, 2, doc);
  assert.equal(doc.imgs.length, 1, "the block is asked for once");
  doc.imgs[0].onload();
  assert.equal(calls, 1, "and recolored once");
  assert.equal(a.children[0].tag, "canvas");
  assert.equal(b.children[0].tag, "canvas");
  // tile (1, 0) shows the right half of the block: source x 128 of the 256 px image, scaled 2x
  const [, sx, sy, sw, sh] = b.children[0].draws[0];
  assert.deepEqual([sx, sy, sw, sh], [128, 0, 128, 128]);
  assert.equal(b.children[0].smooth, false);
});
