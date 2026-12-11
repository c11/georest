// Query on a tile layer (an XYZ template): the color of the pixel under the
// click, read from the tile the map shows at its zoom (capped at the layer's
// maxZoom), and the classLegendDict class whose color is nearest, when one is
// close enough. Reading a tile's pixels needs the tile server to allow it
// (CORS); most public tile servers do.
import { MISSING, MISSING_LEVELS } from "./tiles.js";

// Euclidean RGB distance under which a pixel is a legend class: absorbs
// resampling and JPEG noise, well under the gap between distinct classes.
export const NEAREST_MAX = 24;

const hex2 = (v) => v.toString(16).padStart(2, "0");
const toHex = (rgb) => "#" + hex2(rgb[0]) + hex2(rgb[1]) + hex2(rgb[2]);

function parseHex(h) {
  const s = String(h).trim().replace(/^#/, "");
  const full = s.length === 3 ? s.split("").map((c) => c + c).join("") : s.slice(0, 6);
  if (!/^[0-9a-f]{6}$/i.test(full)) return null;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
}

// The tile at a zoom holding a point, and the point's pixel in it.
export function tileAt(lng, lat, zoom, maxZoom) {
  const cap = Number.isFinite(Number(maxZoom)) ? Number(maxZoom) : 20;
  const z = Math.max(0, Math.min(cap, Math.round(zoom)));
  const n = Math.pow(2, z);
  const s = Math.min(Math.max(Math.sin((lat * Math.PI) / 180), -0.9999), 0.9999);
  const X = ((lng + 180) / 360) * n;
  const Y = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * n;
  const x = Math.floor(X);
  const y = Math.min(n - 1, Math.max(0, Math.floor(Y)));
  return { z, x: ((x % n) + n) % n, y, px: Math.min(255, Math.floor((X - x) * 256)), py: Math.min(255, Math.floor((Y - Math.floor(Y)) * 256)) };
}

// The legend class nearest a color, or null when none is within NEAREST_MAX.
export function nearestClass(rgb, legend) {
  if (!legend || typeof legend !== "object") return null;
  let best = null;
  let bestD = Infinity;
  Object.keys(legend).forEach((name) => {
    const c = parseHex(legend[name]);
    if (!c) return;
    const d = Math.hypot(rgb[0] - c[0], rgb[1] - c[1], rgb[2] - c[2]);
    if (d < bestD) {
      bestD = d;
      best = name;
    }
  });
  return bestD <= NEAREST_MAX ? best : null;
}

// The values a service publishes for its colors (viz.colorValues, from
// georest.tiles: [hex, value], [hex, low, high] or [hex, null] for no data)
// as a Map from 0xRRGGBB to {value, low, high} or {nodata: true}.
export function publishedValues(viz) {
  const out = new Map();
  const list = viz && Array.isArray(viz.colorValues) ? viz.colorValues : [];
  list.forEach((e) => {
    const c = Array.isArray(e) ? parseHex(e[0]) : null;
    if (!c) return;
    const key = (c[0] << 16) | (c[1] << 8) | c[2];
    if (e.length < 2 || e[1] === null || e[1] === undefined) out.set(key, { nodata: true });
    else if (e.length >= 3 && e[2] !== null && e[2] !== undefined) out.set(key, { low: Number(e[1]), high: Number(e[2]), value: (Number(e[1]) + Number(e[2])) / 2 });
    else out.set(key, { value: Number(e[1]) });
  });
  return out;
}

// [r, g, b, a] of one pixel of a tile image, fetched with CORS.
export async function loadPixel(url, px, py) {
  const res = await fetch(url, { mode: "cors" });
  if (!res.ok) throw Object.assign(new Error("tile " + res.status), { status: res.status });
  const bmp = await createImageBitmap(await res.blob());
  const w = bmp.width;
  const h = bmp.height;
  const c = typeof OffscreenCanvas === "function" ? new OffscreenCanvas(w, h) : Object.assign(document.createElement("canvas"), { width: w, height: h });
  const ctx = c.getContext("2d");
  ctx.drawImage(bmp, 0, 0);
  // a 512 px tile holds the same area as a 256 px one
  return Array.from(ctx.getImageData(Math.floor((px * w) / 256), Math.floor((py * h) / 256), 1, 1).data);
}

// Tiles read at once for a time lapse's series: a long one (World Imagery
// Wayback has about 200 frames) reads every frame, this many at a time.
export const SERIES_CONCURRENCY = 8;
// A color's place on the spectrum, for a chart of colors through time: its
// hue in degrees (red 0, orange 30, yellow 60, green 120, blue 220, indigo
// 260, violet 290), pinks and magentas past 330 just below red, and colors
// with too little color to have a hue (gray, black, white: shadow, cloud,
// pavement) on a row of their own below the spectrum.
export const GRAY_ROW = -60;
// how far apart a color's brightest and dimmest channels are, at least, to have a hue
const MIN_CHROMA = 16;
export const SPECTRUM_TICKS = {
  vals: [GRAY_ROW, 0, 30, 60, 120, 220, 260, 290],
  text: ["Gray", "Red", "Orange", "Yellow", "Green", "Blue", "Indigo", "Violet"],
  range: [GRAY_ROW - 15, 335],
};

export function colorHue(rgb) {
  const [r, g, b] = rgb;
  const max = Math.max(r, g, b);
  const d = max - Math.min(r, g, b);
  if (d < MIN_CHROMA) return GRAY_ROW;
  let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  h *= 60;
  if (h < 0) h += 360;
  if (h >= 330) h -= 360;
  return Math.round(h);
}

// The spectrum's name for a color: the nearest of the named hues, or gray.
export function colorName(rgb) {
  const h = colorHue(rgb);
  if (h === GRAY_ROW) return "Gray";
  let best = 1;
  SPECTRUM_TICKS.vals.forEach((v, k) => {
    if (k > 0 && Math.abs(v - h) < Math.abs(SPECTRUM_TICKS.vals[best] - h)) best = k;
  });
  return SPECTRUM_TICKS.text[best];
}

// fn over items, at most `limit` at once; results in item order.
async function eachLimited(items, limit, fn) {
  const out = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i], i);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return out;
}

// A small view around a point, to identify in when the map gives none.
const viewAround = (p) => ({ bounds: { west: p.lng - 0.01, south: p.lat - 0.01, east: p.lng + 0.01, north: p.lat + 0.01 }, width: 256, height: 256 });

// A map service's answer at a point (ArcGIS identify), loaded on first use.
async function identifyService(url, point, layer, qctx) {
  const [{ identifyMap }, { serviceInfo }] = await Promise.all([import("../esri/identify.js"), import("../esri/rest.js")]);
  const info = await serviceInfo(url, { fetch: qctx.fetch });
  return identifyMap(url, point, qctx.view || viewAround(point), {}, {
    fetch: qctx.fetch, info, layer, precision: qctx.query && qctx.query.precision, onVectors: qctx.onVectors,
  });
}

// The Query tool's result for a tile time lapse: the color under the click
// in the frame on the map, the color in every frame as a series of red,
// green and blue over the frame labels (a frame with no tile there is a
// gap), and, when the frame on the map names a service (its metadata, as
// each World Imagery Wayback release has), that service's answer there.
export async function queryTileFrames(target, layer, point, qctx, deps = {}) {
  const load = deps.loadPixel || loadPixel;
  const identify = deps.identify || ((url, pt, l) => identifyService(url, pt, l, qctx));
  const viz = target.viz || {};
  const frames = target.frames || [];
  const i = Math.min(Math.max(Number(target.shown()) || 0, 0), frames.length - 1);
  const t = tileAt(point.lng, point.lat, qctx.zoom, viz.maxZoom);
  const read = async (f) => {
    try {
      const px = await load(f.urlFor({ x: t.x, y: t.y }, t.z), t.px, t.py);
      return px && px[3] !== 0 ? px : null;
    } catch (e) {
      return null; // no tile there, or the server would not answer: a gap
    }
  };
  const pixels = await eachLimited(frames, SERIES_CONCURRENCY, read);
  // the frame on the map: its color card from the pixel already read
  const shownCards = await queryTile(target, layer, point, qctx, {
    loadPixel: async () => {
      if (!pixels[i]) throw Object.assign(new Error("no tile"), { status: 404 });
      return pixels[i];
    },
  });
  // every frame's color along the spectrum (its hue), each point in the color itself
  const ids = frames.map((f, k) => "f" + k);
  const hexes = pixels.map((px) => (px ? toHex(px) : null));
  const values = {};
  pixels.forEach((px, k) => {
    if (px) values[ids[k] + "_Color"] = colorHue(px);
  });
  const { seriesResult } = await import("./query.js");
  const series = seriesResult(
    { id: layer.id, name: layer.name },
    { ...viz, queryParams: { ...(viz.queryParams || {}), yLabel: "Color" } },
    { ids, labels: frames.map((f) => f.label), bands: ["Color"], values, hasTime: true },
    point,
  );
  if (series.data.series.length) {
    const s = series.data.series[0];
    s.classColors = hexes;
    s.labels = hexes;
    series.data.yTicks = SPECTRUM_TICKS;
    const k = hexes.map((h, n) => (h ? n : -1)).filter((n) => n >= 0).pop();
    series.data.latest = k === undefined ? null
      : { x: frames[k].label, band: "Color", value: hexes[k], how: "latest", label: colorName(pixels[k]), color: hexes[k] };
  }
  const cards = [...shownCards, series];
  const shown = frames[i];
  if (shown && shown.service) {
    const named = { id: layer.id + "-m", layerId: layer.id, name: `${layer.name}, ${shown.label}` };
    try {
      cards.push(...(await identify(shown.service, point, named)));
    } catch (e) {
      cards.push({ id: named.id, layerId: layer.id, title: named.name, meta: "No metadata", kind: "value",
                   data: { point, bands: [], error: "This frame's service could not be read (" + String((e && e.message) || e) + ")." },
                   actions: [] });
    }
  }
  return cards;
}

// The Query tool's result for a tile layer: one value card.
export async function queryTile(target, layer, point, qctx, deps = {}) {
  const viz = target.viz || {};
  const t = tileAt(point.lng, point.lat, qctx.zoom, viz.maxZoom);
  const url = target.item({ x: t.x, y: t.y }, t.z);
  const card = (bands, extra) => ({
    id: layer.id + "-v",
    layerId: layer.id,
    title: layer.name,
    meta: bands.length ? "Color" : "No data",
    kind: "value",
    data: { point, bands, ...extra },
    actions: ["copy"],
  });
  let px;
  // a tile the server says is not there is drawn from its parent, up to
  // MISSING_LEVELS levels (engine/tiles.js): read the pixel the map shows
  for (let up = 0; ; up++) {
    const at = up ? tileAt(point.lng, point.lat, t.z - up) : t;
    try {
      px = await (deps.loadPixel || loadPixel)(up ? target.item({ x: at.x, y: at.y }, at.z) : url, at.px, at.py);
      break;
    } catch (e) {
      // no tile there, nor in the levels above: the service has nothing at this point
      if (e && MISSING.includes(e.status)) {
        if (up < MISSING_LEVELS && at.z > 0) continue;
        return [card([])];
      }
      return [card([], { error: "This layer's colors could not be read: its tile server does not allow it (" + String((e && e.message) || e) + ")." })];
    }
  }
  if (!px || px[3] === 0) return [card([])];
  const hex = toHex(px);
  const published = publishedValues(viz).get((px[0] << 16) | (px[1] << 8) | px[2]);
  if (published && published.nodata) return [card([])];
  if (published) {
    const units = viz.units ? " " + viz.units : "";
    const display = published.low !== undefined ? `${published.low} to ${published.high}${units}` : `${published.value}${units}`;
    // a class color with a value (NLCD's code): named by its class too
    const r = card([{ band: "Value", value: published.value, display, label: nearestClass(px, viz.classLegendDict), color: hex }]);
    r.meta = "Value";
    return [r];
  }
  return [card([{ band: "Color", value: hex, display: hex, label: nearestClass(px, viz.classLegendDict), color: hex }])];
}
