// A tile overlay that loads its own tiles, so a layer knows how many of the
// tiles on screen have loaded (a true progress bar) and can retry the ones
// that fail. Google's ImageMapType hides both: it only says "tilesloaded".
//
// The progress counts the tiles Google is showing right now: every getTile
// that has not been released. Panning or zooming releases the old tiles and
// asks for new ones, so the count follows the view. Retries are the only
// requests added: a failed tile is asked for again after 0.5, 1, 2 and 4 s
// (with jitter), then once more after a pause of 8 s (a service that was
// briefly overloaded has usually recovered), then counted as failed;
// retryFailed() asks again for those.

export const RETRY_DELAYS = [500, 1000, 2000, 4000];
export const AUTO_RETRY_MS = 8000;

// The frame on screen first. A layer that is not showing (opacity 0: a time
// lapse's next frames, which stay on the map so they are ready) asks for its
// tiles only once the tiles of the layers showing are in, so a frame shown
// or a view moved is not queued behind every other frame's tiles. A layer
// turned up asks for its waiting tiles at once. One queue for the map
// (overlays share it). (A cap on the hidden tiles asked for at a time was
// measured and dropped: it slowed the next frames and sped nothing up.)
export function createTileQueue() {
  let shown = 0; // tiles of showing layers loading
  const waiting = []; // [{overlay, start}]
  let timer = null;
  const none = () => {};
  function pump() {
    timer = null;
    if (shown) return;
    waiting.splice(0).forEach((w) => w.start(none));
  }
  // after the current task: the tiles a view asks for arrive together
  const later = () => {
    if (timer === null) timer = setTimeout(pump, 0);
  };
  return {
    // a tile of a showing layer is asked for: done() when it is in or failed
    shown() {
      shown++;
      let open = true;
      return () => {
        if (!open) return;
        open = false;
        if (--shown === 0) later();
      };
    },
    // a hidden tile: start(done) when its turn comes
    wait(overlay, start) {
      waiting.push({ overlay, start });
      later();
    },
    // a layer turned up: its waiting tiles are asked for now, as a showing
    // layer's
    promote(overlay) {
      const out = waiting.filter((w) => w.overlay === overlay);
      out.forEach((w) => waiting.splice(waiting.indexOf(w), 1));
      out.forEach((w) => w.start(this.shown()));
    },
  };
}
const mapQueue = createTileQueue();

// Earth Engine and tile services number x around the world; Google asks for
// tiles past the antimeridian and above or below the poles.
export function wrapTile(coord, zoom) {
  const n = 1 << zoom;
  if (coord.y < 0 || coord.y >= n) return null;
  return { x: ((coord.x % n) + n) % n, y: coord.y };
}

// Progress of a set of tiles: {total, loaded, failed, done} with done in 0..1
// (1 when there is nothing to load).
export function progressOf(stats) {
  const total = stats.reduce((a, s) => a + s.total, 0);
  const loaded = stats.reduce((a, s) => a + s.loaded, 0);
  const failed = stats.reduce((a, s) => a + s.failed, 0);
  return { total, loaded, failed, done: total ? (loaded + failed) / total : 1 };
}

// A tile the server says is not there (404, 400 or 410) is drawn from its
// parent one level up, enlarged (up to MISSING_LEVELS levels): a cache can
// skip a whole zoom level (The National Map's shaded relief has no zoom 9).
export const MISSING_LEVELS = 3;
export const MISSING = [400, 404, 410];

// The HTTP status of a tile URL (rejects when the browser cannot ask: a
// server that does not allow it, or the network).
async function fetchStatus(url) {
  const res = await fetch(url, { method: "GET", mode: "cors", cache: "force-cache" });
  return res.status;
}

// opts: google, urlFor(coord, zoom) -> url, {url, block?, recolor?} or null
// (recolor: engine/recolor.js), maxZoom, minZoom,
// opacity, onRequest(), onProgress({total, loaded, failed}), delays, autoRetry
// (ms before the one late retry), random(), statusOf(url) -> HTTP status,
// queue (createTileQueue: the map's by default)
export function createTileOverlay(opts) {
  const g = opts.google || globalThis.google.maps;
  const queue = opts.queue || mapQueue;
  const delays = opts.delays || RETRY_DELAYS;
  const random = opts.random || Math.random;
  const autoRetry = opts.autoRetry === undefined ? AUTO_RETRY_MS : opts.autoRetry;
  const size = 256;
  let opacity = opts.opacity === undefined ? 1 : opts.opacity;
  const tiles = new Map(); // div -> {div, url, state, tries, timer, released}
  let queued = false;

  function stats() {
    let loaded = 0;
    let failed = 0;
    tiles.forEach((t) => {
      if (t.state === "loaded") loaded++;
      else if (t.state === "failed") failed++;
    });
    return { total: tiles.size, loaded, failed };
  }
  // one report per frame, however many tiles settle in it
  function report() {
    if (queued || !opts.onProgress) return;
    queued = true;
    const run = () => {
      queued = false;
      opts.onProgress(stats());
    };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
    else setTimeout(run, 0);
  }

  // a failed request: tried again with backoff, then once more late, then failed
  function retryOrFail(t) {
    if (t.released) return;
    if (t.tries < delays.length) {
      const wait = delays[t.tries] * (0.75 + random() * 0.5);
      t.tries++;
      t.timer = setTimeout(() => !t.released && load(t), wait);
    } else if (!t.late) {
      // the backoff ran out: one more try after a pause, once per tile
      t.late = true;
      t.timer = setTimeout(() => !t.released && load(t), autoRetry);
    } else {
      t.state = "failed";
      report();
    }
  }

  // A tile's image: asked for now while the layer shows, else when the
  // queue gives it a turn.
  function load(t) {
    if (t.block) return loadBlock(t);
    if (opacity > 0) return request(t, queue.shown());
    // a tile released while it waits is never asked for
    queue.wait(overlay, (done) => {
      if (t.released) return done();
      request(t, done);
    });
  }
  // A tile drawn on a ramp of its viz's own (engine/recolor.js): the image,
  // read with CORS, drawn to a canvas whose pixels recolor rewrites.
  function recolored(img, recolor, doc) {
    const canvas = doc.createElement("canvas");
    canvas.width = img.naturalWidth || size;
    canvas.height = img.naturalHeight || size;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
    recolor(pixels.data);
    ctx.putImageData(pixels, 0, 0);
    return canvas;
  }
  function request(t, done) {
    const img = t.div.ownerDocument.createElement("img");
    if (t.recolor) img.crossOrigin = "anonymous";
    img.alt = "";
    img.draggable = false;
    img.width = size;
    img.height = size;
    img.style.cssText = "display:block;width:256px;height:256px;border:0;user-select:none;pointer-events:none";
    img.onload = () => {
      done();
      if (t.released) return;
      let shown = img;
      if (t.recolor) {
        shown = recolored(img, t.recolor, t.div.ownerDocument);
        shown.style.cssText = "display:block;width:256px;height:256px;pointer-events:none";
      }
      t.state = "loaded";
      t.div.replaceChildren(shown);
      report();
    };
    img.onerror = () => {
      done();
      missingOrRetry(t);
    };
    if (opts.onRequest) opts.onRequest();
    img.src = t.url;
  }

  // The first failure of a tile: when the server says it is not there, draw
  // its parent (enlarged); otherwise retry as usual.
  const statusOf = opts.statusOf || fetchStatus;
  function missingOrRetry(t) {
    if (t.released) return;
    const askable = opts.statusOf || /^https?:\/\//i.test(t.url);
    if (!askable || t.tries > 0 || t.block || !t.coord || (t.up || 0) >= MISSING_LEVELS || t.zoom - (t.up || 0) <= 0) {
      return retryOrFail(t);
    }
    Promise.resolve()
      .then(() => statusOf(t.url))
      .then(
        (status) => (MISSING.includes(status) ? fromParent(t) : retryOrFail(t)),
        () => retryOrFail(t)
      );
  }
  function fromParent(t) {
    if (t.released) return;
    const up = (t.up || 0) + 1;
    const k = 1 << up;
    const px = Math.floor(t.coord.x / k);
    const py = Math.floor(t.coord.y / k);
    const u = opts.urlFor({ x: px, y: py }, t.zoom - up);
    const url = u && typeof u === "object" ? u.url : u;
    if (!url || (u && typeof u === "object" && u.block)) return retryOrFail(t);
    t.up = up;
    t.url = url;
    t.block = { size: size * k, x: (t.coord.x - px * k) * size, y: (t.coord.y - py * k) * size };
    // a parent that is missing too: its parent, one more level up
    t.parentMissing = () => {
      t.block = null;
      missingOrRetry(t);
    };
    loadBlock(t);
  }

  // Block tiles: urlFor may give {url, block: {size, x, y}}, one image for a
  // block of map tiles (a service that answers each request slowly whatever
  // its size: an ArcGIS export). The block is asked for once; each tile shows
  // its piece of it.
  const blocks = new Map(); // url -> {state, waiters}
  function showPiece(t) {
    if (t.released) return;
    const b = blocks.get(t.url);
    if (b && b.canvas) {
      // a recolored block: this tile's piece of it, enlarged without smoothing
      const src = b.canvas;
      const piece = t.div.ownerDocument.createElement("canvas");
      piece.width = size;
      piece.height = size;
      piece.style.cssText = "display:block;width:256px;height:256px;pointer-events:none";
      const ctx = piece.getContext("2d");
      ctx.imageSmoothingEnabled = false;
      const k = src.width / t.block.size;
      ctx.drawImage(src, t.block.x * k, t.block.y * k, size * k, size * k, 0, 0, size, size);
      t.state = "loaded";
      t.div.replaceChildren(piece);
      report();
      return;
    }
    const img = t.div.ownerDocument.createElement("img");
    img.alt = "";
    img.draggable = false;
    const st = img.style;
    st.position = "absolute";
    st.left = -t.block.x + "px";
    st.top = -t.block.y + "px";
    st.width = t.block.size + "px";
    st.height = t.block.size + "px";
    st.maxWidth = "none";
    st.border = "0";
    st.pointerEvents = "none";
    img.src = t.url;
    t.div.style.position = "relative";
    t.div.style.overflow = "hidden";
    t.state = "loaded";
    t.div.replaceChildren(img);
    report();
  }
  function loadBlock(t) {
    let b = blocks.get(t.url);
    if (!b || b.state === "failed") {
      const img = t.div.ownerDocument.createElement("img");
      if (t.recolor) img.crossOrigin = "anonymous";
      b = { state: "loading", waiters: new Set() };
      blocks.set(t.url, b);
      while (blocks.size > 256) blocks.delete(blocks.keys().next().value);
      const block = b;
      const recolor = t.recolor;
      const doc = t.div.ownerDocument;
      img.onload = () => {
        if (recolor) block.canvas = recolored(img, recolor, doc);
        block.state = "loaded";
        const ws = [...block.waiters];
        block.waiters.clear();
        ws.forEach(showPiece);
      };
      img.onerror = () => {
        block.state = "failed";
        const ws = [...block.waiters];
        block.waiters.clear();
        ws.forEach((w) => (w.parentMissing ? w.parentMissing() : retryOrFail(w)));
      };
      if (opts.onRequest) opts.onRequest();
      img.src = t.url;
    }
    if (b.state === "loaded") return showPiece(t);
    b.waiters.add(t);
  }

  const overlay = {
    tileSize: new g.Size(size, size),
    maxZoom: opts.maxZoom === undefined ? 24 : opts.maxZoom,
    minZoom: opts.minZoom === undefined ? 0 : opts.minZoom,
    name: opts.name || null,
    getTile(coord, zoom, doc) {
      const div = doc.createElement("div");
      div.style.cssText = `width:${size}px;height:${size}px;opacity:${opacity}`;
      const c = wrapTile(coord, zoom);
      const u = c ? opts.urlFor(c, zoom) : null;
      const url = u && typeof u === "object" ? u.url : u;
      if (!url) return div; // nothing to load: not counted
      const t = { div, url, coord: c, zoom, block: u && typeof u === "object" ? u.block || null : null,
        recolor: u && typeof u === "object" ? u.recolor || null : null, state: "loading", tries: 0, late: false, timer: 0, released: false };
      tiles.set(div, t);
      load(t);
      report();
      return div;
    },
    releaseTile(div) {
      const t = tiles.get(div);
      if (!t) return;
      t.released = true;
      clearTimeout(t.timer);
      tiles.delete(div);
      report();
    },
    setOpacity(v) {
      opacity = v;
      tiles.forEach((t) => (t.div.style.opacity = String(v)));
      // turned up: its waiting tiles now, as a showing layer's
      if (v > 0) queue.promote(overlay);
    },
    queue,
    getOpacity: () => opacity,
    stats,
    // Ask again for the tiles that ran out of retries.
    retryFailed() {
      let n = 0;
      tiles.forEach((t) => {
        if (t.state !== "failed") return;
        t.state = "loading";
        t.tries = 0;
        n++;
        load(t);
      });
      if (n) report();
      return n;
    },
  };
  return overlay;
}
