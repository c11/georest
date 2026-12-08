// The browser side of bench_tiles.mjs: runs the viewer's own modules (from
// `root`, the old or the new tree, served by bench_tiles.mjs) in a real
// browser, against live tile services. Requests are counted by the driver
// (the DevTools protocol) and here, per phase, by Resource Timing.

const CTX = { units: "metric", showAs: "area", areaLabel: "Bench", areaKey: "bench", precision: null };

// ---- requests per phase (Resource Timing: every network fetch, images too) ----
try {
  performance.setResourceTimingBufferSize(1000000);
} catch (e) {
  /* older browsers: the default buffer */
}
const external = () => performance.getEntriesByType("resource").filter((e) => !e.name.startsWith(location.origin));
const mark = () => external().length;

// a result with its functions dropped, for comparison and JSON
const plain = (v) => JSON.parse(JSON.stringify(v, (k, x) => (typeof x === "function" ? undefined : x)));

// ---- Chart area: line and (for a thematic time lapse) Sankey, run together as
// engine/areachart.js runs them: both jobs started at once, for one area and zoom ----
export async function runChart(root, spec) {
  const { pluginFor } = await import(`${root}/plugins/index.js`);
  const { chartParams } = await import(`${root}/engine/areachart.js`);
  const { templateUrl } = await import(`${root}/engine/tileframes.js`);
  const layer = { id: "bench", name: spec.name, kind: spec.kind, viz: { canAreaChart: true, ...spec.viz } };
  layer.item = spec.kind === "tile.timelapse" ? spec.frames.map((f) => ({ label: f.label, url: f.url })) : templateUrl(spec.template);
  const params = chartParams(layer);
  const pl = pluginFor(layer.kind);
  // one chart run's shared state, as chartArea passes it to every job (a tree
  // that has none ignores it)
  const run = {};
  const before = mark();
  const t0 = performance.now();
  const jobs = spec.kinds.map((kind) =>
    Promise.resolve()
      .then(() => pl.chart(layer, spec.area, { zoom: spec.zoom, kind, params, periods: kind === "sankey" ? spec.periods : null, run }))
      .then(
        (entry) => ({ kind, ok: true, ms: performance.now() - t0, results: plain(entry.results(CTX)) }),
        (e) => ({ kind, ok: false, ms: performance.now() - t0, error: String((e && e.message) || e) })
      )
  );
  const out = await Promise.all(jobs);
  return { ms: performance.now() - t0, requests: mark() - before, jobs: out };
}

// ---- Tile time lapse playback through the real layer engine (engine/layers.js,
// engine/timelapse.js, engine/tiles.js) on a stand-in for Google Maps: it asks
// each overlay on the map for the tiles of the view (getTile) and releases them
// when the overlay leaves the map or the view moves, as Google Maps does ----
function fakeMap(view) {
  const arr = [];
  const live = new Map(); // overlay -> divs
  const host = document.createElement("div");
  document.body.append(host);
  let current = view;
  function add(o) {
    if (!o || live.has(o)) return;
    const divs = [];
    live.set(o, divs);
    // Google Maps asks for an overlay's tiles after it is set, not during
    queueMicrotask(() => {
      if (live.get(o) !== divs) return;
      current.tiles.forEach((c) => {
        const d = o.getTile({ x: c.x, y: c.y }, current.z, document);
        host.append(d);
        divs.push(d);
      });
    });
  }
  function remove(o) {
    const divs = live.get(o);
    if (!divs) return;
    live.delete(o);
    divs.forEach((d) => {
      if (o.releaseTile) o.releaseTile(d);
      d.remove();
    });
  }
  const sync = () => {
    const want = new Set(arr.filter(Boolean));
    [...live.keys()].forEach((o) => !want.has(o) && remove(o));
    want.forEach(add);
  };
  const omt = {
    getLength: () => arr.length,
    push: (o) => {
      arr.push(o);
      sync();
    },
    getAt: (i) => arr[i],
    setAt: (i, o) => {
      arr[i] = o;
      sync();
    },
    removeAt: (i) => {
      arr.splice(i, 1);
      sync();
    },
    getArray: () => arr.slice(),
  };
  let zoom = view.z;
  return {
    overlayMapTypes: omt,
    getZoom: () => zoom,
    setZoom: (z) => (zoom = z),
    // the view moves: every overlay's tiles are released and the new view's asked for
    move(next) {
      current = next;
      const os = [...live.keys()];
      os.forEach(remove);
      os.forEach(add);
    },
    divsOf: (o) => live.get(o) || [],
  };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(pred, timeout = 120000) {
  const t0 = performance.now();
  while (!pred()) {
    if (performance.now() - t0 > timeout) throw new Error("timed out");
    await sleep(5);
  }
}

export async function runTimelapse(root, spec) {
  const { createLayerEngine } = await import(`${root}/engine/layers.js`);
  const { createStore } = await import(`${root}/state.js`);
  const google = { Size: class { constructor(w, h) { this.width = w; this.height = h; } } };
  const map = fakeMap(spec.view);
  const store = createStore();
  const engine = createLayerEngine(map, store, { google, ee: null });
  const layer = {
    id: "tl", name: spec.name, kind: "tile.timelapse", viz: { ...spec.viz }, visible: false, opacity: 1,
    item: spec.frames.map((f) => ({ label: f.label, url: f.url })), timelapse: {}, chartable: false, queryable: true,
  };
  store.set({ layers: [layer], order: [layer.id] });
  await engine.addLayerToMap(layer);
  const tl = engine.timelapse(layer.id);
  await until(() => tl.state().loaded);
  const n = spec.frames.length;
  const overlays = () => map.overlayMapTypes.getArray();
  const frameDone = (i) => {
    const o = overlays()[i];
    if (!o) return false;
    const s = o.stats();
    return s.total > 0 && s.loaded + s.failed === s.total;
  };
  const onMap = () => overlays().map((o, i) => (o ? i : -1)).filter((i) => i >= 0);
  const allDone = () => onMap().every(frameDone);
  const srcs = (i) => map.divsOf(overlays()[i]).map((d) => { const img = d.querySelector("img"); return img ? img.src : null; }).sort();
  const failedOf = () => overlays().reduce((s, o) => s + (o ? o.stats().failed : 0), 0);
  const out = { frames: [], phases: {} };

  // turned on: the first frame, then its prefetch window
  let m0 = mark();
  const t0 = performance.now();
  store.update((s) => ({ ...s, layers: s.layers.map((l) => ({ ...l, visible: true })) }));
  await until(() => frameDone(0));
  const first = performance.now() - t0;
  await until(allDone);
  out.phases.on = { firstFrameMs: first, windowMs: performance.now() - t0, requests: mark() - m0, onMap: onMap().length };
  out.frames[0] = srcs(0);

  // stepping through every frame, each as soon as the one before is in
  m0 = mark();
  const t1 = performance.now();
  const per = [];
  for (let i = 1; i < n; i++) {
    const ts = performance.now();
    tl.setFrame(i);
    await until(() => frameDone(i));
    per.push(performance.now() - ts);
    out.frames[i] = srcs(i);
  }
  await until(allDone);
  out.phases.step = { allFramesMs: performance.now() - t0, stepMs: performance.now() - t1, perFrameMs: per, requests: mark() - m0, onMap: onMap().length };

  // back to the first frame: already there
  m0 = mark();
  const t2 = performance.now();
  tl.setFrame(0);
  await until(() => frameDone(0));
  await sleep(200);
  out.phases.revisit = { ms: performance.now() - t2, requests: mark() - m0 };

  // the view moves: the frame shown first, then every frame on the map
  m0 = mark();
  const t3 = performance.now();
  map.move(spec.pan);
  await sleep(0);
  await until(() => frameDone(0));
  const panFirst = performance.now() - t3;
  await until(allDone);
  out.phases.pan = { firstFrameMs: panFirst, allMs: performance.now() - t3, requests: mark() - m0, onMap: onMap().length };
  out.panFrame0 = srcs(0);
  out.failed = failedOf();
  return out;
}
