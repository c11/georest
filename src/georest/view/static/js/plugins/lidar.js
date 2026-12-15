// Lidar points (georest Map.addLidarPoints): each view's points come from
// the view server (/cog/lidar/<id>, read from USGS 3DEP's COPC files at a
// level of detail that keeps to a point budget) and are drawn in WebGL by
// deck.gl over the Google map. deck.gl is loaded the first time a lidar
// layer is drawn, so maps without lidar never fetch it.

import { LABELS_STYLE, mapStylesFor, SATELLITE_LABELS_STYLE, TERRAIN_URL, terrariumMeters as terrariumOf } from "../engine/maps.js";
import { cursorFor } from "../engine/cursor.js";
import { normVecStyle } from "../engine/viz.js";
import { classColor as featureClassColor } from "../engine/vectorclasses.js";

//: deck.gl's standalone build, for the 3D view, pinned.
export const DECK_URL = "https://cdn.jsdelivr.net/npm/deck.gl@9.1.14/dist.min.js";

//: ASPRS LAS point classes, as lidar viewers color them.
export const ASPRS_CLASSES = {
  0: { label: "Never classified", color: "#C8C8C8" },
  1: { label: "Unclassified", color: "#AAAAAA" },
  2: { label: "Ground", color: "#A0522D" },
  3: { label: "Low vegetation", color: "#C5E384" },
  4: { label: "Medium vegetation", color: "#5FB848" },
  5: { label: "High vegetation", color: "#1F7A1F" },
  6: { label: "Building", color: "#E0533B" },
  7: { label: "Low noise", color: "#FF00FF" },
  9: { label: "Water", color: "#2E86DE" },
  10: { label: "Rail", color: "#7F5A3B" },
  11: { label: "Road surface", color: "#555555" },
  13: { label: "Wire guard", color: "#F5D800" },
  14: { label: "Wire conductor", color: "#F5B700" },
  15: { label: "Transmission tower", color: "#B0B0B0" },
  17: { label: "Bridge deck", color: "#8E44AD" },
  18: { label: "High noise", color: "#FF00FF" },
};
const OTHER_CLASS = { label: "Other", color: "#808080" };
// the classes most collections use, for a legend before any points are read
const COMMON_CLASSES = [1, 2, 3, 4, 5, 6, 9];
const HEIGHT_PALETTE = ["440154", "3B528B", "21918C", "5EC962", "FDE725"];
// inferno: dark to bright, perceptually even, so bright paint and dark asphalt read apart
const INTENSITY_PALETTE = ["000004", "420A68", "932667", "DD513A", "FCA50A", "FCFFA4"];
const HAG_PALETTE = ["F7F4E9", "C7E9A0", "6BBF59", "238B45", "00441B"];
// a point attribute's values, the header's range for it, its palette, and
// the lowest its color range starts at by default
const ATTRIBUTES = {
  height: { key: "z", range: "z", palette: HEIGHT_PALETTE },
  height_above_ground: { key: "hag", range: "height_above_ground", palette: HAG_PALETTE, floor: 0, meters: true },
  intensity: { key: "intensity", range: "intensity", palette: INTENSITY_PALETTE },
};

const rgb = (hex) => {
  const h = String(hex).replace(/^#/, "");
  const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
};

// The view server's answer: a uint32 header length, a JSON header, padding to
// 8 bytes, then lon, lat (float64), z and height above ground (float32),
// intensity (uint16) and classification (uint8). Positions come back
// interleaved for deck.gl.
export function parsePoints(buffer) {
  const len = new DataView(buffer).getUint32(0, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, len)));
  let off = 4 + len;
  off += (8 - (off % 8)) % 8;
  const n = head.n || 0;
  const lon = new Float64Array(buffer, off, n);
  off += 8 * n;
  const lat = new Float64Array(buffer, off, n);
  off += 8 * n;
  const z = new Float32Array(buffer, off, n);
  off += 4 * n;
  const hag = new Float32Array(buffer, off, n);
  off += 4 * n;
  const intensity = new Uint16Array(buffer, off, n);
  off += 2 * n;
  const classification = new Uint8Array(buffer, off, n);
  const positions = new Float64Array(2 * n);
  for (let i = 0; i < n; i++) {
    positions[2 * i] = lon[i];
    positions[2 * i + 1] = lat[i];
  }
  return { n, head, positions, z, hag, intensity, classification };
}

function ramp(values, lo, hi, palette, out) {
  const stops = palette.map(rgb);
  const span = hi - lo || 1;
  const last = stops.length - 1;
  for (let i = 0; i < values.length; i++) {
    let t = (values[i] - lo) / span;
    t = t < 0 ? 0 : t > 1 ? 1 : t;
    const x = t * last;
    const k = Math.min(Math.floor(x), last - 1 < 0 ? 0 : last - 1);
    const f = last ? x - k : 0;
    const a = stops[k];
    const b = stops[Math.min(k + 1, last)];
    out[4 * i] = Math.round(a[0] + (b[0] - a[0]) * f);
    out[4 * i + 1] = Math.round(a[1] + (b[1] - a[1]) * f);
    out[4 * i + 2] = Math.round(a[2] + (b[2] - a[2]) * f);
    out[4 * i + 3] = 255;
  }
  return out;
}

const rangeOf = (viz, head, key, floor) => {
  const r = (head && head[key]) || [0, 1];
  const lo = floor !== undefined ? Math.max(floor, r[0]) : r[0];
  return [viz.min !== undefined && viz.min !== null ? viz.min : lo, viz.max !== undefined && viz.max !== null ? viz.max : r[1]];
};
const attributeOf = (viz) => ATTRIBUTES[typeof viz.color === "string" ? viz.color : "height"] || ATTRIBUTES.height;

// RGBA per point: by height, height above ground or intensity along a
// palette (min/max, else the view's range), or by ASPRS class. A layer's
// colors (color: {layer}) come later (colorsFromLayer); until then, height.
export function pointColors(p, viz) {
  viz = viz || {};
  const out = new Uint8Array(4 * p.n);
  const how = viz.color || "height";
  if (how === "classification") {
    const lut = {};
    for (let i = 0; i < p.n; i++) {
      const c = p.classification[i];
      const col = lut[c] || (lut[c] = rgb((ASPRS_CLASSES[c] || OTHER_CLASS).color));
      out.set([col[0], col[1], col[2], 255], 4 * i);
    }
    return out;
  }
  const a = attributeOf(viz);
  const [lo, hi] = rangeOf(viz, p.head, a.range, a.floor);
  return ramp(p[a.key], lo, hi, (typeof how === "string" && viz.palette) || a.palette, out);
}

// The legend for what is drawn: a ramp (height, in meters; intensity) or the
// classes present in the view.
export function lidarLegend(viz, name, head) {
  viz = viz || {};
  const how = viz.color || "height";
  if (typeof how === "object") return null; // another layer's colors: that layer's legend
  if (how === "classification") {
    // the classes in the view; before any are read, the usual ones
    const classes = (head && head.classes) || COMMON_CLASSES;
    return { type: "classes", title: name, items: classes.map((c) => ({ label: (ASPRS_CLASSES[c] || OTHER_CLASS).label, color: (ASPRS_CLASSES[c] || OTHER_CLASS).color })) };
  }
  const a = attributeOf(viz);
  const intensity = a.key === "intensity";
  const fmt = (v) => (intensity ? String(Math.round(v)) : `${Math.round(v)} m`);
  const palette = (viz.palette || a.palette).map((c) => "#" + String(c).replace(/^#/, ""));
  if (!head || !head[a.range]) {
    // no view read yet (a hidden layer): the ends the viz fixes, else Low and High
    const has = (v) => v !== undefined && v !== null;
    const lo = has(viz.min) ? viz.min : a.floor;
    const hi = has(viz.max) ? viz.max : undefined;
    return { type: "ramp", title: name, min: has(lo) ? lo : null, max: has(hi) ? hi : null, palette,
      labels: [has(lo) ? fmt(lo) : "Low", has(hi) ? fmt(hi) : "High"] };
  }
  const [lo, hi] = rangeOf(viz, head, a.range, a.floor);
  return { type: "ramp", title: name, min: lo, max: hi, palette, labels: [fmt(lo), fmt(hi)] };
}

// ---- points in another layer's colors (draping, one way) ----

// The web map tiles at zoom z that hold the points.
export function layerTiles(p, z) {
  const k = 2 ** z;
  const seen = new Map();
  for (let i = 0; i < p.n; i++) {
    const lon = p.positions[2 * i];
    const s = Math.sin((Math.max(-85.0511, Math.min(85.0511, p.positions[2 * i + 1])) * Math.PI) / 180);
    const x = Math.floor(((lon + 180) / 360) * k);
    const y = Math.floor((0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * k);
    const key = x + "/" + y;
    if (!seen.has(key)) seen.set(key, { x, y, z });
  }
  return [...seen.values()];
}

//: the most tiles read for one view's colors
const COLOR_TILES = 64;

// The zoom a layer's colors are read at: as fine as 18 (about half a meter a
// pixel, NAIP's own), coarser while the points would need more than
// COLOR_TILES tiles.
export function colorZoom(p) {
  let w = Infinity, e = -Infinity, s = Infinity, n = -Infinity;
  for (let i = 0; i < p.n; i++) {
    const lon = p.positions[2 * i];
    const lat = p.positions[2 * i + 1];
    if (lon < w) w = lon;
    if (lon > e) e = lon;
    if (lat < s) s = lat;
    if (lat > n) n = lat;
  }
  // the tiles the points' extent spans (dense points fill it)
  const span = (z) => {
    const t = layerTiles({ n: 2, positions: [w, n, e, s] }, z);
    return t.length < 2 ? 1 : (Math.abs(t[1].x - t[0].x) + 1) * (Math.abs(t[1].y - t[0].y) + 1);
  };
  let z = 18;
  while (z > 8 && p.n && span(z) > COLOR_TILES) z--;
  return z;
}

// How a point's color is read from the layer's pixels around it: the pixel
// under it; the four nearest, weighted by distance (bilinear); or the 3x3
// around it, weighted 1-2-1 each way (a small Gaussian: smooths the
// pixel-to-pixel speckle of imagery as each point is drawn a few pixels wide).
// Each writes its pixels (x, y) and weights into xs, ys, ws, and says how many.
const SAMPLERS = {
  nearest: (u, v, xs, ys, ws) => {
    xs[0] = Math.floor(u);
    ys[0] = Math.floor(v);
    ws[0] = 1;
    return 1;
  },
  bilinear: (u, v, xs, ys, ws) => {
    const x = Math.floor(u - 0.5);
    const y = Math.floor(v - 0.5);
    const fx = u - 0.5 - x;
    const fy = v - 0.5 - y;
    xs[0] = x; ys[0] = y; ws[0] = (1 - fx) * (1 - fy);
    xs[1] = x + 1; ys[1] = y; ws[1] = fx * (1 - fy);
    xs[2] = x; ys[2] = y + 1; ws[2] = (1 - fx) * fy;
    xs[3] = x + 1; ys[3] = y + 1; ws[3] = fx * fy;
    return 4;
  },
  smooth: (u, v, xs, ys, ws) => {
    const x = Math.floor(u);
    const y = Math.floor(v);
    let k = 0;
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        xs[k] = x + dx;
        ys[k] = y + dy;
        ws[k++] = (dx ? 1 : 2) * (dy ? 1 : 2);
      }
    }
    return 9;
  },
};

export async function colorsFromLayer(p, urlFor, z, getPixels, sampling = "nearest") {
  const sample = SAMPLERS[sampling] || SAMPLERS.nearest;
  const out = new Uint8Array(4 * p.n);
  const tiles = new Map();
  await Promise.all(layerTiles(p, z).map(async (t) => {
    let img = null;
    try {
      img = await getPixels(urlFor({ x: t.x, y: t.y }, z));
    } catch (e) {
      img = null;
    }
    tiles.set(t.x + "/" + t.y, img);
  }));
  const k = 2 ** z;
  // the tiles' pixel size (the same for every tile of a layer)
  const any = [...tiles.values()].find(Boolean);
  const W = any ? any.width : 256;
  const H = any ? any.height : 256;
  const xs = new Int32Array(9);
  const ys = new Int32Array(9);
  const ws = new Float64Array(9);
  let lastX = NaN, lastY = NaN, img = null; // the tile last read, most often the next one's too
  for (let i = 0; i < p.n; i++) {
    const s = Math.sin((Math.max(-85.0511, Math.min(85.0511, p.positions[2 * i + 1])) * Math.PI) / 180);
    const fx = ((p.positions[2 * i] + 180) / 360) * k;
    const fy = (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * k;
    // in pixels across all the tiles, so a kernel reads over a tile's edge
    let r = 0, g = 0, b = 0, w = 0;
    const m = sample(fx * W, fy * H, xs, ys, ws);
    for (let q = 0; q < m; q++) {
      const px = xs[q];
      const py = ys[q];
      const tx = Math.floor(px / W);
      const ty = Math.floor(py / H);
      if (tx !== lastX || ty !== lastY) {
        lastX = tx;
        lastY = ty;
        img = tiles.get(tx + "/" + ty) || null;
      }
      if (!img) continue;
      const j = 4 * ((py - ty * H) * img.width + (px - tx * W));
      const d = img.data;
      if (!(d[j + 3] > 0)) continue;
      const wt = ws[q];
      r += wt * d[j];
      g += wt * d[j + 1];
      b += wt * d[j + 2];
      w += wt;
    }
    const o = 4 * i;
    if (w) {
      out[o] = Math.round(r / w);
      out[o + 1] = Math.round(g / w);
      out[o + 2] = Math.round(b / w);
    } else {
      out[o] = out[o + 1] = out[o + 2] = 128;
    }
    out[o + 3] = 255;
  }
  return out;
}

// The colors a view's points are drawn in: an attribute's at once; a color
// layer's pixels (color: {layer}) once read, or elevation colors with a note
// when that layer is not a tile layer on the map. pixels stands in for
// tilePixels. {colors, note}
export async function drawColors(p, viz, layers, pixels) {
  viz = viz || {};
  const color = viz.color;
  if (!color || typeof color !== "object") return { colors: pointColors(p, viz), note: null };
  const byHeight = () => pointColors(p, { ...viz, color: "height" });
  const src = (layers || []).find((l) => l.id === color.layer);
  if (!src || typeof src.item !== "function") return { colors: byHeight(), note: "Its color layer is not a tile layer on this map; colored by elevation" };
  if (!p.n) return { colors: new Uint8Array(0), note: null };
  try {
    return { colors: await colorsFromLayer(p, src.item, colorZoom(p), pixels || KEPT_PIXELS, viz.colorSampling || "smooth"), note: null };
  } catch (e) {
    return { colors: byHeight(), note: "Its color layer could not be read; colored by elevation" };
  }
}

// getPixels, keeping the last ``max`` tiles' pixels: the next view mostly
// overlaps this one, and decoding a tile again costs more than reading it.
// A tile that failed is asked for again next time.
export function keptPixels(getPixels, max) {
  const kept = new Map();
  return async (url) => {
    if (kept.has(url)) {
      const hit = kept.get(url);
      kept.delete(url); // most recently used: to the end
      kept.set(url, hit);
      return hit;
    }
    const img = await getPixels(url);
    if (img) {
      kept.set(url, img);
      if (kept.size > max) kept.delete(kept.keys().next().value);
    }
    return img;
  };
}

// the color layers' decoded tiles, kept across views (about 25 MB at most)
const KEPT_PIXELS = keptPixels((url) => tilePixels(url), 96);

// Whether a view lies inside the one last read in full (``read``: {view,
// zoom, complete}) at the same zoom: its points are all there already.
export function coveredBy(read, view, zoom) {
  if (!read || !read.complete || read.zoom !== zoom) return false;
  const [w, s, e, n] = read.view;
  return view[0] >= w && view[1] >= s && view[2] <= e && view[3] <= n;
}

// A tile's RGBA pixels, in the browser.
async function tilePixels(url) {
  const res = await fetch(url);
  if (!res.ok) return null;
  const bmp = await createImageBitmap(await res.blob());
  const cv = new OffscreenCanvas(bmp.width, bmp.height);
  const c = cv.getContext("2d");
  c.drawImage(bmp, 0, 0);
  return c.getImageData(0, 0, bmp.width, bmp.height);
}

// ---- Query and Chart area ----

//: the Query tool reads a column this many screen pixels across
const QUERY_PIXELS = 20;

// The radius of the column a click reads, in meters: QUERY_PIXELS across
// at this zoom, 1 to 30 m.
export function queryRadius(lat, zoom) {
  const mpp = (156543.03392 * Math.cos((lat * Math.PI) / 180)) / 2 ** zoom;
  return Math.round(Math.min(30, Math.max(1, (mpp * QUERY_PIXELS) / 2)) * 10) / 10;
}

const classColor = (label) => {
  const hit = Object.values(ASPRS_CLASSES).find((c) => c.label === label);
  return hit ? hit.color : OTHER_CLASS.color;
};
const classLabel = (c) => (ASPRS_CLASSES[c] || { label: "Class " + c }).label;
const csvOf = (header, rows) => [header.join(","), ...rows.map((r) => r.map((v) => (/[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : v)).join(","))].join("\n");
const pctl = (a, q) => {
  if (!a.length) return 0;
  const s = Array.from(a).sort((x, y) => x - y);
  return s[Math.min(s.length - 1, Math.floor(q * (s.length - 1)))];
};

// What the side view can be colored by
const SIDE_COLORS = [
  { value: "map", label: "Map", title: "As the layer is colored on the map" },
  { value: "height", label: "Elevation", title: "Elevation above sea level, in meters" },
  { value: "height_above_ground", label: "Above ground", title: "Height above the bare ground (the ground returns under it), in meters" },
  { value: "intensity", label: "Intensity", title: "How strongly each point returned the pulse" },
  { value: "classification", label: "Class", title: "ASPRS class (ground, vegetation, building...)" },
  { value: "return_number", label: "Return", title: "First returns are the tops of things; later ones reach down through them" },
];
const RETURN_COLORS = ["#1B9E77", "#D95F02", "#7570B3", "#E7298A", "#66A61E", "#E6AB02", "#A6761D"];
const ordinal = (k) => {
  const t = k % 100;
  return k + (t > 10 && t < 14 ? "th" : ["th", "st", "nd", "rd"][k % 10] || "th");
};
const RAMP_TITLES = { height: "Elevation (m)", height_above_ground: "Height above ground (m)", intensity: "Intensity" };
// A card's last choices (Color by, Side/3D), kept from one query to the next
// and, in this browser, across visits. ok(saved) says a stored one is valid.
function remembered(key, defaults, ok) {
  let now = { ...defaults };
  try {
    const saved = JSON.parse(globalThis.localStorage.getItem(key) || "null");
    if (saved && ok(saved)) now = { ...defaults, ...saved };
  } catch (e) {
    // no storage here: the defaults
  }
  return {
    get: () => now,
    keep(sel) {
      now = { ...now, ...sel };
      try {
        globalThis.localStorage.setItem(key, JSON.stringify(now));
      } catch (e) {
        // kept for this page only
      }
      return now;
    },
  };
}
const isView = (v) => v === "2d" || v === "3d";
// Heights: elevation (the ground follows the terrain) or above ground (the
// ground laid flat at 0, so trees and roofs stand on the same line)
const HEIGHTS = [
  { value: "elevation", label: "Elevation", title: "Points at their elevation above sea level: the ground follows the terrain" },
  { value: "ground", label: "Above ground", title: "Points at their height above the bare ground: the ground is flat at 0" },
];
const sideChoice = remembered("georest.lidar.side", { color: "map", view: "2d", heights: "elevation" },
  (s) => SIDE_COLORS.some((o) => o.value === s.color) && isView(s.view) && (s.heights === undefined || HEIGHTS.some((o) => o.value === s.heights)));
// A point's hover: its class, then the value it is colored by, then the rest
const HOVER_LINES = [
  ["height", "Elevation %{customdata[0]:.1f} m"],
  ["height_above_ground", "Height above ground %{customdata[1]:.1f} m"],
  ["intensity", "Intensity %{customdata[2]}"],
  ["return_number", "Return %{customdata[3]}"],
];
const hoverFor = (color) => {
  const first = HOVER_LINES.filter(([k]) => k === color).map(([, t]) => `<b>${t}</b>`);
  return ["%{text}", ...first, ...HOVER_LINES.filter(([k]) => k !== color).map(([, t]) => t)].join("<br>") + "<extra></extra>";
};

// The side view's figure for a choice of colors (sel.color: map, an
// attribute, classification or return_number) and view (sel.view: 2d, a side
// view looking north or along the area; 3d, a point cloud at true scale).
function sideFigure(fig, sel) {
  const { pts, p, viz, names, along, mapColors } = fig;
  const three = sel.view === "3d";
  const flat = sel.heights === "ground";
  const up = flat ? pts.hag : pts.z;
  const upTitle = flat ? "Height above ground (m)" : "Elevation (m)";
  const all = pts.z.map((_, i) => i);
  const at = (a, idx) => idx.map((i) => a[i]);
  const place = (idx) => ({ customdata: at(custom, idx),
    ...(three ? { x: at(pts.e, idx), y: at(pts.n, idx), z: at(up, idx) } : { x: at(pts.d, idx), y: at(up, idx) }) });
  const custom = pts.z.map((z, i) => [z, pts.hag[i], pts.intensity[i], pts.return_number ? pts.return_number[i] : null]);
  const mark = { type: three ? "scatter3d" : "scattergl", mode: "markers", hovertemplate: hoverFor(sel.color) };
  const size = three ? 2 : 3;
  let traces;
  const grouped = sel.color === "classification" || sel.color === "return_number";
  if (grouped) {
    const cls = sel.color === "classification";
    const keys = cls ? pts.classification : pts.return_number;
    const groups = new Map();
    keys.forEach((k, i) => (groups.get(k) || groups.set(k, []).get(k)).push(i));
    traces = [...groups.keys()].sort((a, b) => a - b).map((k) => {
      const idx = groups.get(k);
      const color = cls ? (ASPRS_CLASSES[k] || OTHER_CLASS).color : RETURN_COLORS[(k - 1) % RETURN_COLORS.length] || OTHER_CLASS.color;
      return { ...mark, ...place(idx), name: cls ? classLabel(k) : `${ordinal(k)} return`, text: at(names, idx), marker: { color, size } };
    });
  } else if (sel.color === "map") {
    traces = [{ ...mark, ...place(all), text: names, marker: { color: mapColors, size } }];
  } else {
    const a = ATTRIBUTES[sel.color];
    const [lo, hi] = rangeOf(viz.color === sel.color ? viz : {}, p.head, a.range, a.floor);
    const palette = (viz.color === sel.color && viz.palette) || a.palette;
    const colorscale = palette.map((c, i) => [palette.length > 1 ? i / (palette.length - 1) : 0, "#" + String(c).replace(/^#/, "")]);
    traces = [{ ...mark, ...place(all), text: names, marker: { color: Array.from(p[a.key]), colorscale, cmin: lo, cmax: hi, size,
      showscale: true, colorbar: { title: { text: RAMP_TITLES[sel.color], side: "right" }, thickness: 10, outlinewidth: 0 } } }];
  }
  const layout = three
    ? { scene: { aspectmode: "data", xaxis: { title: { text: "East (m)" } }, yaxis: { title: { text: "North (m)" } },
      zaxis: { title: { text: upTitle } } }, margin: { l: 0, r: 0, t: grouped ? 28 : 0, b: 0 } }
    : { xaxis: { title: { text: along } }, yaxis: { title: { text: upTitle } }, margin: { l: 48, r: 12, t: grouped ? 28 : 8, b: 40 } };
  if (grouped) Object.assign(layout, { showlegend: true, legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom", itemsizing: "constant" } });
  return { traces, layout };
}

// The cards for a Query (a column around the click) or Chart area (the
// points in a polygon) answer from the view server (georest.lidar's
// column and within): the side view colored as the layer is, the counts by
// height above ground per class, the canopy heights (areas), and the
// summary numbers. opts: point (Query) or label (Chart area).
export function lidarResults(layer, q, opts = {}) {
  const pts = q.points;
  const n = pts.z.length;
  const where = opts.label ? ` (${opts.label})` : "";
  const area = q.area_m2 !== undefined;
  const meta = area ? `${Math.round(q.area_m2).toLocaleString("en-US")} m\u00b2, ${q.n.toLocaleString("en-US")} points`
    : `${q.radius_m} m around the spot, ${q.n.toLocaleString("en-US")} points`;
  const base = { layerId: layer.id, actions: ["csv", "png", "expand"], data: { point: opts.point || null } };
  const p = { n, z: Float32Array.from(pts.z), hag: Float32Array.from(pts.hag), intensity: Uint16Array.from(pts.intensity),
    classification: Uint8Array.from(pts.classification),
    head: { z: [pctl(pts.z, 0.02), pctl(pts.z, 0.98)], height_above_ground: [pctl(pts.hag, 0.02), pctl(pts.hag, 0.98)],
      intensity: [pctl(pts.intensity, 0.02), pctl(pts.intensity, 0.98)] } };
  // the map's colors: the layer's own, or its color layer's pixels (opts.colors);
  // a color layer not read yet, by elevation
  const viz = layer.viz || {};
  const byLayer = typeof viz.color === "object" && viz.color !== null;
  const rgba = byLayer && opts.colors ? opts.colors : pointColors(p, byLayer ? { ...viz, color: "height" } : viz);
  const mapColors = [];
  for (let i = 0; i < n; i++) mapColors.push(`rgb(${rgba[4 * i]},${rgba[4 * i + 1]},${rgba[4 * i + 2]})`);
  const names = pts.classification.map(classLabel);
  const along = area ? `Distance ${q.axis === "north" ? "north" : "east"} along the area (m)` : "Distance east of the spot (m)";
  const fig = { pts, p, viz, names, along, mapColors };
  const menus = [
    { name: "color", label: "Color by", value: sideChoice.get().color, options: SIDE_COLORS },
    { name: "view", label: "View", value: sideChoice.get().view, options: [{ value: "2d", label: "Side", title: "Looking north at the points" },
      { value: "3d", label: "3D", title: "The points in 3D, at true scale: drag to turn them" }] },
    { name: "heights", label: "Heights", value: sideChoice.get().heights || "elevation", options: HEIGHTS },
  ];
  // the card's buttons ask for a figure: the choice is kept for the next query
  const figureFor = (sel) => {
    return sideFigure(fig, sideChoice.keep(sel));
  };
  const side = {
    ...base,
    id: layer.id + "-lidar-side",
    title: `${layer.name}: side view${where}`,
    meta,
    kind: "figure",
    data: {
      ...base.data,
      ...sideFigure(fig, sideChoice.get()),
      menus,
      figureFor,
      csv: csvOf(["distance_m", "east_m", "north_m", "longitude", "latitude", "elevation_m", "height_above_ground_m", "class", "intensity", "return_number"],
        pts.d.map((d, i) => [d, pts.e[i], pts.n[i], pts.lon[i], pts.lat[i], pts.z[i], pts.hag[i], names[i], pts.intensity[i], pts.return_number[i]])),
    },
  };
  const classes = Object.keys(q.profile.by_class);
  const prof = {
    ...base,
    id: layer.id + "-lidar-profile",
    title: `${layer.name}: points by height above ground${where}`,
    meta,
    kind: "figure",
    data: {
      ...base.data,
      traces: classes.map((c) => ({ type: "bar", orientation: "h", name: c, y: q.profile.height_m, x: q.profile.by_class[c],
        marker: { color: classColor(c) }, hovertemplate: `${c}<br>%{y} m: %{x} points<extra></extra>` })),
      layout: { barmode: "stack", showlegend: true, bargap: 0.05, margin: { l: 48, r: 12, t: 28, b: 40 },
        legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom" }, // above the plot, clear of the axis title
        xaxis: { title: { text: "Points" } }, yaxis: { title: { text: "Height above ground (m)" } } },
      csv: csvOf(["height_above_ground_m", ...classes], q.profile.height_m.map((h, i) => [h, ...classes.map((c) => q.profile.by_class[c][i])])),
    },
  };
  const out = [side, prof];
  if (q.canopy && q.canopy.height_m.length) {
    // Chart area: how much of the area is how tall (each cell's tallest
    // return, a canopy height model), unlike the profile's point counts
    const c = q.canopy;
    out.push({
      ...base,
      id: layer.id + "-lidar-canopy",
      title: `${layer.name}: canopy heights${where}`,
      meta: `${meta}, ${c.cell_m} m cells`,
      kind: "figure",
      data: {
        ...base.data,
        traces: [{ type: "bar", orientation: "h", y: c.height_m, x: c.percent, marker: { color: "#238B45" },
          hovertemplate: "%{y} m: %{x:.1f}% of the area<extra></extra>" }],
        layout: { bargap: 0.05, xaxis: { title: { text: "Percent of the area" } },
          yaxis: { title: { text: "Canopy height: tallest return above ground (m)" } } },
        csv: csvOf(["height_above_ground_m", "percent_of_area"], c.height_m.map((h, i) => [h, c.percent[i]])),
      },
    });
  }
  const s = q.summary;
  const m = (v) => (v === null || v === undefined ? "None" : `${Number(v).toFixed(1)} m`);
  const rows = [
    ["Points", s.points.toLocaleString("en-US")],
    ["First returns", s.first_returns.toLocaleString("en-US")],
    ["Tallest", m(s.max_height_m)],
    ["Mean height (above 2 m)", m(s.mean_height_m)],
    ["95th percentile height (above 2 m)", m(s.p95_height_m)],
    ["Canopy cover", s.canopy_cover === null ? "None" : `${Math.round(s.canopy_cover * 100)}%`],
    ["Ground elevation", m(s.ground_elevation_m)],
    ...Object.entries(s.classes).map(([k, v]) => [k, `${v.toLocaleString("en-US")} points`]),
  ];
  out.push({ ...base, id: layer.id + "-lidar-summary", title: `${layer.name}: summary${where}`, meta, kind: "table",
    actions: ["copy", "csv"], data: { ...base.data, rows } });
  return out;
}

const serverOf = (layer) => {
  const lidar = (layer.item && layer.item.lidar) || {};
  return `${String(lidar.base || "").replace(/\/$/, "")}/cog/lidar/${encodeURIComponent(lidar.id)}`;
};

// The 3D view's cursor: the 2D map's for the tool on (engine/cursor.js),
// else a hand that grabs.
export function cursor3d(state, dragging) {
  if (dragging) return "grabbing";
  return cursorFor(state) || "grab";
}

// The 2D map's center and zoom for a 3D camera (deck.gl's zoom is one less
// than Google's): the 2D map follows the 3D view, so a query reads the column
// the 3D view is zoomed to, and 2D opens where 3D was.
export function mapViewOf(vs) {
  return { center: { lat: vs.latitude, lng: vs.longitude }, zoom: Math.round(vs.zoom + 1) };
}

// The Query tool's mark (engine/query.js queryMark): its box and pin, at
// height z, drawn over everything as on the 2D map.
function markLayers(deck, state) {
  const m = state.mark;
  if (!m || !deck.PathLayer || !deck.ScatterplotLayer) return [];
  const z = state.markZ || 0;
  const dLat = m.radius / 111320;
  const dLng = m.radius / (111320 * Math.cos((m.lat * Math.PI) / 180));
  const [w, e, so, n] = [m.lng - dLng, m.lng + dLng, m.lat - dLat, m.lat + dLat];
  // a lidar query's column is a circle; a raster query's box, a square
  const ring = m.shape === "circle"
    ? Array.from({ length: 49 }, (_, i) => [m.lng + dLng * Math.cos((i / 48) * 2 * Math.PI), m.lat + dLat * Math.sin((i / 48) * 2 * Math.PI), z])
    : [[w, so, z], [e, so, z], [e, n, z], [w, n, z], [w, so, z]];
  const top = { depthCompare: "always", depthWriteEnabled: false };
  return [
    new deck.PathLayer({
      id: "query-box",
      data: [{ path: ring }],
      getPath: (d) => d.path,
      getColor: rgb(m.boxColor),
      getWidth: 2,
      widthUnits: "pixels",
      parameters: top,
    }),
    new deck.ScatterplotLayer({
      id: "query-pin",
      data: [{ position: [m.lng, m.lat, z] }],
      getPosition: (d) => d.position,
      radiusUnits: "pixels",
      getRadius: 7,
      getFillColor: rgb(m.pin),
      stroked: true,
      getLineColor: rgb(m.pinEdge),
      lineWidthUnits: "pixels",
      getLineWidth: 3,
      parameters: top,
    }),
  ];
}

// Where a click in 3D queries (the ground, surface or point deck.gl picked
// under it), when the Query tool is on; null otherwise.
// Where the 3D cursor is, on what is drawn under it (terrain, surface, a
// point): for the bottom bar's coordinates and elevation. null on the sky.
export function hoverAt(info) {
  if (!info || !Array.isArray(info.coordinate)) return null;
  return { lat: info.coordinate[1], lng: info.coordinate[0] };
}

export function queryAt(info, tool) {
  if (tool !== "query" || !info || !Array.isArray(info.coordinate)) return null;
  return { lat: info.coordinate[1], lng: info.coordinate[0] };
}

// The budgets a view loads in: a quick coarse preview (a sixth of the
// budget, from the files' top levels), then the full budget. Small budgets
// load in one pass.
export function passes(maxPoints) {
  const preview = Math.round(maxPoints / 6);
  return preview >= 10000 ? [preview, maxPoints] : [maxPoints];
}

export function pointsUrl(lidar, view, maxPoints) {
  const base = String(lidar.base || "").replace(/\/$/, "");
  return `${base}/cog/lidar/${encodeURIComponent(lidar.id)}?bbox=${view.join(",")}&max=${maxPoints}`;
}

// ---- the 3D view ----

//: USGS's public basemaps (public domain), for the 3D view: Google's tiles
//: can only be shown on Google's own map. Their deepest tiles are zoom 16;
//: deck.gl stretches them past it.
const NATIONALMAP = "https://basemap.nationalmap.gov/arcgis/rest/services/";
export const BASEMAPS_3D = {
  imagery: { label: "Imagery", url: NATIONALMAP + "USGSImageryOnly/MapServer/tile/{z}/{y}/{x}" },
  topo: { label: "Topo", url: NATIONALMAP + "USGSTopo/MapServer/tile/{z}/{y}/{x}" },
  relief: { label: "Shaded relief", url: NATIONALMAP + "USGSShadedReliefOnly/MapServer/tile/{z}/{y}/{x}" },
};
export const USGS_IMAGERY = BASEMAPS_3D.imagery.url;
export const USGS_IMAGERY_MAX_ZOOM = 16;

//: AWS's open Terrain Tiles (Mapzen Terrarium encoding), worldwide, for relief:
//: the same tiles the viewer's elevation readout uses (engine/maps.js).
export const TERRARIUM = TERRAIN_URL;
const TERRARIUM_MAX_ZOOM = 15;

// Terrarium's meters, (R * 256 + G + B / 256) - 32768, exaggerated about
// base (the ground in view): base + (elevation - base) * exaggeration.
export function terrainDecoder(exaggeration = 1, base = 0) {
  return { rScaler: 256 * exaggeration, gScaler: exaggeration, bScaler: exaggeration / 256,
    offset: -32768 * exaggeration + base * (1 - exaggeration) };
}

// Terrarium's encoding, in meters (engine/maps.js).
export const terrariumMeters = terrariumOf;

// ---- Google's basemap tiles in 3D (the Map Tiles API) ----

const GOOGLE_TILES = "https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}";
const GOOGLE_MAX_ZOOM = 20;
// the finest tiles read for rasters painted onto the terrain: they are
// painted per terrain tile, far ones too, so each zoom deeper is four times
// the tiles (612 at 18 for one tilted view, 175 at 17)
const PAINTED_MAX_ZOOM = 17;
const NO_LABELS = [{ elementType: "labels", stylers: [{ visibility: "off" }] }];

// The Map Tiles API session for the 2D map's basemap (engine/maps.js BASEMAPS
// keys), without labels: they are their own layer, above every other
// (googleLabelsSpec), as the 2D map's labels overlay is.
export function googleSpec(key) {
  const spec = { mapType: "satellite", language: "en-US", region: "US" };
  if (key === "map") {
    spec.mapType = "roadmap";
    spec.styles = NO_LABELS;
  } else if (key === "terrain" || key === "darkterrain") {
    spec.mapType = "terrain";
    spec.layerTypes = ["layerRoadmap"]; // the API's terrain needs it
    spec.styles = mapStylesFor(key, false);
  }
  return spec;
}

// The labels alone, on transparent tiles: light text on imagery and the dark
// terrain, dark text elsewhere (engine/maps.js's labels overlay styles).
// The Map Tiles API takes whole-number weights only, so the overlay's
// hairline strokes (weight 0.01) become no geometry at all.
export function googleLabelsSpec(key) {
  const light = key === "satellite" || key === "darkterrain";
  const styles = (light ? SATELLITE_LABELS_STYLE : LABELS_STYLE).filter((r) => !String(r.elementType).startsWith("geometry"));
  return { mapType: "roadmap", language: "en-US", region: "US", layerTypes: ["layerRoadmap"], overlay: true,
    styles: [{ elementType: "geometry", stylers: [{ visibility: "off" }] }, ...styles] };
}

export const googleTileUrl = (session, key) => `${GOOGLE_TILES}?session=${session}&key=${key}`;

// The page's Google Maps key (the one the 2D map loads with).
function googleKey() {
  const src = [...document.scripts].map((x) => x.src).find((x) => x.includes("maps.googleapis.com/maps/api/js"));
  return src ? new URL(src).searchParams.get("key") : null;
}

// A tile URL template for a session, kept until it expires; null when the
// key cannot open one (the Map Tiles API not enabled), so USGS is used.
const SESSIONS = new Map();
async function googleTemplate(spec) {
  const key = googleKey();
  if (!key) return null;
  const id = JSON.stringify(spec);
  const hit = SESSIONS.get(id);
  if (hit && hit.expiry > Date.now() / 1000 + 60) return hit;
  try {
    const res = await fetch(`https://tile.googleapis.com/v1/createSession?key=${key}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(spec),
    });
    if (!res.ok) return null;
    const j = await res.json();
    const out = { url: googleTileUrl(j.session, key), session: j.session, key, expiry: Number(j.expiry) };
    SESSIONS.set(id, out);
    return out;
  } catch (e) {
    return null;
  }
}

// Google's attribution for what the 3D view shows (the terms require it).
async function googleCopyright(g, bounds, zoom) {
  const [w, s, e, n] = bounds;
  const u = `https://tile.googleapis.com/tile/v1/viewport?session=${g.session}&key=${g.key}&zoom=${Math.round(zoom)}` +
    `&north=${n}&south=${s}&east=${e}&west=${w}`;
  try {
    const j = await (await fetch(u)).json();
    return j.copyright || "";
  } catch (e) {
    return "";
  }
}

// The web-mercator tile holding (lon, lat) at zoom z, and the pixel in it.
export function tilePixel(lon, lat, z) {
  const n = 2 ** z;
  const fx = ((lon + 180) / 360) * n;
  const rad = (lat * Math.PI) / 180;
  const fy = ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n;
  const x = Math.floor(fx);
  const y = Math.floor(fy);
  return { x, y, px: Math.min(255, Math.floor((fx - x) * 256)), py: Math.min(255, Math.floor((fy - y) * 256)) };
}

// The terrain's height (meters) at a place, from one Terrarium pixel; null
// when it cannot be read.
async function groundAt(lon, lat) {
  try {
    const t = tilePixel(lon, lat, 12);
    const url = TERRARIUM.replace("{z}", 12).replace("{x}", t.x).replace("{y}", t.y);
    const img = await createImageBitmap(await (await fetch(url)).blob());
    const c = new OffscreenCanvas(1, 1).getContext("2d");
    c.drawImage(img, -t.px, -t.py);
    const [r, g, b] = c.getImageData(0, 0, 1, 1).data;
    return terrariumMeters(r, g, b);
  } catch (e) {
    return null;
  }
}

// The 3D basemap for the 2D basemap menu's choice (engine/maps.js BASEMAPS
// keys). USGS has no dark relief, so dark terrain shows the same shaded
// relief as terrain; its imagery with labels (USGSImageryTopo) answers 404
// for tiles, so satellite is imagery whatever the labels toggle says.
export function basemap3dFor(key) {
  if (key === "terrain" || key === "darkterrain") return "relief";
  if (key === "map") return "topo";
  return "imagery";
}

// [lon, lat, height] per point. On relief, the point's own height (meters
// above sea level, as the terrain is), exaggerated about base (the ground
// in view) as the terrain is; flat, the height above the view's lowest point
// times exaggeration, so the relief stands on the flat basemap.
// positions3d, kept per point set while its exaggeration, relief and ground
// stay the same: a redraw for anything else (an opacity, a query) reuses them
const POSITIONS = new WeakMap();
function positionsOf(p, exaggeration, absolute, base) {
  const key = `${exaggeration}|${absolute}|${base}`;
  const hit = POSITIONS.get(p);
  if (hit && hit.key === key) return hit.value;
  const value = positions3d(p, exaggeration, absolute, base);
  POSITIONS.set(p, { key, value });
  return value;
}

export function positions3d(p, exaggeration = 1, absolute = false, base = 0) {
  let lo = base;
  if (!absolute) {
    lo = Infinity;
    for (let i = 0; i < p.n; i++) if (p.z[i] < lo) lo = p.z[i];
  }
  const add = absolute ? base : 0;
  const out = new Float64Array(3 * p.n);
  for (let i = 0; i < p.n; i++) {
    out[3 * i] = p.positions[2 * i];
    out[3 * i + 1] = p.positions[2 * i + 1];
    out[3 * i + 2] = add + (p.z[i] - lo) * exaggeration;
  }
  return out;
}

// The 3D view's camera, where the 2D map is: deck.gl's 512 px tiles put its
// zoom one below Google's. groundZ (meters) lifts what the camera looks at
// to the ground: on relief the terrain stands at its true height, and a
// camera looking at sea level would sit under it.
export function viewState3d(map, groundZ = 0) {
  const c = map.getCenter();
  return { longitude: c.lng(), latitude: c.lat(), zoom: map.getZoom() - 1, pitch: 55, bearing: 0, maxPitch: 85,
    position: [0, 0, groundZ] };
}

// The visible tile layers (COGs, tile services) to drape under the points,
// bottom first. orderTopFirst: layer ids, top of the list first.
export function drapeLayers(layers, orderTopFirst) {
  const byId = new Map(layers.map((l) => [l.id, l]));
  const ids = (orderTopFirst && orderTopFirst.length ? orderTopFirst : layers.map((l) => l.id)).slice().reverse();
  return ids
    .map((id) => byId.get(id))
    .filter((l) => l && l.visible && l.kind === "tile" && typeof l.item === "function")
    .map((l) => ({ id: l.id, name: l.name, urlFor: l.item, opacity: l.opacity === undefined || l.opacity === null ? 1 : l.opacity }));
}

// The visible GeoJSON layers (Map.addLayer with GeoJSON data: tree crowns
// and tops, boundaries), bottom first, for the 3D view.
export function vectorLayers(layers, orderTopFirst) {
  const byId = new Map(layers.map((l) => [l.id, l]));
  const ids = (orderTopFirst && orderTopFirst.length ? orderTopFirst : layers.map((l) => l.id)).slice().reverse();
  return ids
    .map((id) => byId.get(id))
    .filter((l) => l && l.visible && l.kind === "geojson" && l.item && typeof l.item.type === "string")
    .map((l) => ({ id: l.id, name: l.name, geojson: l.item, viz: l.viz || {}, opacity: l.opacity === undefined || l.opacity === null ? 1 : l.opacity }));
}

// A GeoJSON's coordinates for the 3D view: a height (a third coordinate)
// exaggerated about the ground as the points are; none, on the ground.
const LIFTED = new WeakMap();
function lifted(geojson, state, ground) {
  const key = `${state.exaggeration}|${!!state.relief}|${ground}`;
  const hit = LIFTED.get(geojson);
  if (hit && hit.key === key) return hit.data;
  const z = (h) => (state.relief ? ground + (h === undefined ? 0 : (h - ground) * state.exaggeration)
    : h === undefined ? 0 : (h - ground) * state.exaggeration);
  const walk = (c) => (typeof c[0] === "number" ? [c[0], c[1], z(c[2])] : c.map(walk));
  const geom = (g) => (!g ? g : g.type === "GeometryCollection" ? { ...g, geometries: g.geometries.map(geom) } : { ...g, coordinates: walk(g.coordinates) });
  const feats = geojson.type === "FeatureCollection" ? geojson.features : geojson.type === "Feature" ? [geojson] : [{ type: "Feature", properties: {}, geometry: geojson }];
  const data = { type: "FeatureCollection", features: feats.map((f) => ({ ...f, geometry: geom(f.geometry) })) };
  LIFTED.set(geojson, { key, data });
  return data;
}

// A color as deck.gl takes it, the same array each time for the same color:
// deck.gl compares props by identity, and a new array for an unchanged color
// makes it recompute the color of every vertex (a thousand crowns, each redraw)
const COLORS = new Map();
const colorOf = (c, alpha) => {
  const key = `${c}|${alpha}`;
  if (!COLORS.has(key)) {
    const hex = String(c || "").replace(/^#/, "");
    COLORS.set(key, /^[0-9a-f]{3}([0-9a-f]{3})?$/i.test(hex) ? [...rgb(hex), Math.round(alpha * 255)] : [0, 0, 0, Math.round(alpha * 255)]);
  }
  return COLORS.get(key);
};
const OVER_ALL = { depthCompare: "always", depthWriteEnabled: false };

// The GeoJSON layers in 3D, styled as on the 2D map (engine/viz.js
// normVecStyle) and drawn over the terrain and points, as the 2D map draws
// vectors over its tiles.
// Whether any of a GeoJSON's coordinates has a height (a third value).
const HAS_Z = new WeakMap();
function hasHeights(geojson) {
  if (!HAS_Z.has(geojson)) {
    const any = (c) => (typeof c[0] === "number" ? c.length > 2 && Number.isFinite(c[2]) : c.some(any));
    const geomZ = (g) => !!g && (g.type === "GeometryCollection" ? g.geometries.some(geomZ) : Array.isArray(g.coordinates) && g.coordinates.length > 0 && any(g.coordinates));
    const feats = geojson.type === "FeatureCollection" ? geojson.features : geojson.type === "Feature" ? [geojson] : [{ geometry: geojson }];
    HAS_Z.set(geojson, feats.some((f) => geomZ(f.geometry)));
  }
  return HAS_Z.get(geojson);
}
// A layer colored by a property (viz.classProperty, or a number: colorProperty): each feature's line
// A layer colored by a property (viz.classProperty): each feature's line
// and fill color, else the layer's; the same functions every redraw for a
// viz, as deck.gl recolors every feature when an accessor changes.
const CLASS_ACCESSORS = new WeakMap();
function classAccessors(viz, line, fill) {
  const key = `${line}|${fill}`;
  const hit = CLASS_ACCESSORS.get(viz);
  if (hit && hit.key === key) return hit;
  const of = (base) => (f) => {
    const c = featureClassColor(viz, f);
    return c ? [...c, base[3]] : base;
  };
  const made = { key, line: of(line), fill: of(fill) };
  CLASS_ACCESSORS.set(viz, made);
  return made;
}

function vectorLayers3d(deck, vectors, state, ground) {
  if (!deck.GeoJsonLayer) return [];
  return (vectors || []).map((v) => {
    const st = normVecStyle(v.viz);
    // with heights: where they are, seen through what is in front; without,
    // on relief: painted onto the terrain, following it
    const draped = state.relief && !hasHeights(v.geojson) && onTerrain(deck);
    const data = draped ? v.geojson : lifted(v.geojson, state, ground);
    const feats = data.type === "FeatureCollection" ? data.features : [data];
    const polygons = feats.some((f) => f.geometry && /Polygon/.test(f.geometry.type));
    const line = colorOf(st.strokeColor, st.strokeOpacity);
    // polygons in their fill; points (drawn as dots) in their stroke color
    const fill = polygons ? colorOf(st.fillColor || st.strokeColor, st.fillOpacity) : colorOf(st.strokeColor, 1);
    const colored = (k) => v.viz && v.viz[k] !== undefined && v.viz[k] !== null;
    const byClass = colored("classProperty") || colored("colorProperty")
      ? classAccessors(v.viz, line, fill) : null;
    return new deck.GeoJsonLayer({
      id: "vector-" + v.id,
      data,
      stroked: true,
      filled: true,
      getLineColor: byClass ? byClass.line : line,
      getFillColor: byClass ? byClass.fill : fill,
      lineWidthUnits: "pixels",
      getLineWidth: st.strokeWeight,
      lineWidthMinPixels: st.strokeWeight,
      pointType: "circle",
      pointRadiusUnits: "pixels",
      getPointRadius: 4 + st.strokeWeight / 2, // as engine/vectortiles.js draws a point
      opacity: v.opacity,
      ...(draped ? { extensions: terrainExtensions(deck) } : { parameters: OVER_ALL }),
    });
  });
}

// lidar layers drawn now: rec id -> {name, viz, last()}
const ACTIVE = new Map();
// while the 3D view is open: its redraw for new points, and the 2D layers
// whose tiles wait to be painted (hidden under it, painting them is wasted)
const THREE_D = { open: null, stale: new Set() };

async function tileImage(url, signal) {
  const res = await fetch(url, { signal });
  if (!res.ok) return null;
  return createImageBitmap(await res.blob());
}

const fill = (tmpl) => (c, z) => tmpl.replace("{z}", z).replace("{y}", c.y).replace("{x}", c.x);

// A tile layer's URL template, from its url function ({x}, {y}, {z} kept);
// null when the function builds something else.
const templateOf = (urlFor) => {
  const t = String(urlFor({ x: "{x}", y: "{y}" }, "{z}"));
  return t.includes("{x}") && t.includes("{y}") && t.includes("{z}") ? t : null;
};

// A raster draped over the relief: the same terrain, textured with the
// raster's tiles and lifted a meter so the basemap does not show through.
// Tiles outside the raster are transparent, so only the raster shows.
function drapeOnTerrain(deck, d, state, ground, parameters) {
  const texture = templateOf(d.urlFor);
  if (!texture) return null;
  const dec = terrainDecoder(state.exaggeration, ground);
  const Terrain = seededTerrain(deck);
  return new Terrain({
    zRange: groundRange(dec, ground, state.exaggeration),
    id: "drape-" + d.id + "-" + state.exaggeration + (parameters ? "-over" : ""),
    minZoom: 0,
    maxZoom: TERRARIUM_MAX_ZOOM,
    elevationData: TERRARIUM,
    texture,
    elevationDecoder: { ...dec, offset: dec.offset + 1 },
    strategy: "no-overlap",
    opacity: d.opacity,
    ...(parameters ? { parameters } : {}),
  });
}

// The labels, above every layer, the points included (drawn without the depth
// test), on the relief or flat; none when labels are off or not Google's.
// The map's labels in 3D: their own terrain drawn over everything, as the 2D
// map's labels cover its layers. (Painted onto the terrain they were sharper,
// but repainting the terrain for each label tile as it loads stalled every
// drag: 2.3 s of a 5 s pan.)
function labelsLayer(deck, state, ground) {
  const url = state.labelsUrl;
  if (!url) return null;
  if (!state.relief) return tileLayer(deck, "labels-" + url, fill(url), 1, GOOGLE_MAX_ZOOM, OVER_ALL);
  const dec = terrainDecoder(state.exaggeration, ground);
  const Terrain = seededTerrain(deck);
  return new Terrain({
    zRange: groundRange(dec, ground, state.exaggeration),
    id: "labels-" + url + "-" + state.exaggeration,
    minZoom: 0,
    maxZoom: TERRARIUM_MAX_ZOOM,
    elevationData: TERRARIUM,
    texture: url,
    elevationDecoder: { ...dec, offset: dec.offset + 2 },
    strategy: "no-overlap",
    parameters: OVER_ALL,
  });
}

// deck.gl's terrain extension, one per deck.gl: a layer with it is painted
// onto the terrain mesh (a new instance each redraw would rebuild shaders)
const TERRAIN_EXT = new WeakMap();
function onTerrain(deck) {
  if (!deck._TerrainExtension) return null;
  if (!TERRAIN_EXT.has(deck)) TERRAIN_EXT.set(deck, [new deck._TerrainExtension()]);
  return TERRAIN_EXT.get(deck)[0];
}
// the extensions prop for a painted layer: the same array every redraw
const terrainExtensions = (deck) => (onTerrain(deck) ? TERRAIN_EXT.get(deck) : undefined);

function tileLayer(deck, id, urlFor, opacity, maxZoom, parameters, pickable, extensions, zRange) {
  return new deck.TileLayer({
    id,
    pickable: !!pickable,
    tileSize: 256,
    minZoom: 0,
    maxZoom,
    opacity,
    ...(parameters ? { parameters } : {}),
    ...(extensions ? { extensions } : {}),
    ...(zRange ? { zRange } : {}), // painted on relief: choose tiles at the ground's height, not sea level
    getTileData: ({ index, signal }) => tileImage(urlFor({ x: index.x, y: index.y }, index.z), signal),
    renderSubLayers: (props) => {
      const b = props.tile.boundingBox;
      return new deck.BitmapLayer(props, { data: null, image: props.data, bounds: [b[0][0], b[0][1], b[1][0], b[1][1]] });
    },
  });
}

// The 3D view's layers, from bottom to top: the ground (terrain, or a flat
// basemap), the draped tile layers, the points. Kept apart from open3d so it
// can be checked without a browser.
export function layers3d(deck, state, drapes, active, ground) {
  const baseUrl = state.baseUrl || BASEMAPS_3D[state.base].url;
  const baseMax = state.baseMaxZoom || USGS_IMAGERY_MAX_ZOOM;
  const Terrain = seededTerrain(deck);
  const floor = state.relief
    ? new Terrain({
        zRange: groundRange(terrainDecoder(state.exaggeration, ground), ground, state.exaggeration),
        id: "terrain-" + baseUrl + "-" + state.exaggeration, // a new basemap or session: new tiles
        minZoom: 0,
        maxZoom: TERRARIUM_MAX_ZOOM,
        elevationData: TERRARIUM,
        texture: baseUrl,
        elevationDecoder: terrainDecoder(state.exaggeration, ground),
        meshMaxError: TERRAIN_MESH_ERROR_M, // deck.gl's default, 4 m, shows through draped lidar
        strategy: "no-overlap",
        pickable: true, // a click with the Query tool queries the ground
        // the one terrain mesh: rasters, labels and flat vectors are painted onto it
        operation: "terrain+draw",
      })
    : tileLayer(deck, "basemap-" + baseUrl, fill(baseUrl), 1, baseMax, undefined, true);
  // rasters and point layers stacked as the layer list has them (state.order,
  // top first; layers it does not name: rasters at the bottom, points on top)
  const pts = [...active.entries()].map(([id, a]) => [id, a, a.last()]).filter(([, , p]) => p && p.n);
  const items = [...drapes.map((d) => ({ id: d.id, drape: d })), ...pts.map(([id, a, p]) => ({ id, a, p }))];
  const rank = new Map((state.order || []).slice().reverse().map((id, i) => [id, i]));
  const at = (it, i) => (rank.has(it.id) ? rank.get(it.id) : it.drape ? -1 : 1e6 + i);
  const stack = items.map((it, i) => [at(it, i), i, it]).sort((x, y) => x[0] - y[0] || x[1] - y[1]).map((x) => x[2]);
  // a raster above points in the list covers them, as in 2D: drawn after
  // them without the depth test (points stand above the ground it lies on)
  const over = { depthCompare: "always", depthWriteEnabled: false };
  let abovePoints = false;
  const drawn = stack.map((it) => {
    if (it.drape) {
      const prm = abovePoints ? over : undefined;
      // on relief, painted onto the terrain at the raster's own detail; one
      // above the points (prm) is its own terrain drawn over them
      if (state.relief && prm) return drapeOnTerrain(deck, it.drape, state, ground, prm);
      const ext = state.relief ? terrainExtensions(deck) : undefined;
      // (no zRange: a painted layer picks its tiles for each terrain tile,
      // seen from straight above, and a height range culls them all)
      return tileLayer(deck, "drape-" + it.id + (prm ? "-over" : ""), it.drape.urlFor, it.drape.opacity, ext ? PAINTED_MAX_ZOOM : 22, prm, false,
        ext);
    }
    abovePoints = true;
    if (it.a.viz && (it.a.viz.show === "surface" || it.a.viz.show === "ground")) return surfaceLayer(deck, it, state, ground, baseUrl);
    return new deck.PointCloudLayer({
      id: "points-" + it.id,
      data: { length: it.p.n, attributes: { getPosition: { value: positionsOf(it.p, state.exaggeration, state.relief, ground), size: 3 }, getColor: { value: it.p.colors, size: 4, normalized: true } } },
      pointSize: (it.a.viz && it.a.viz.pointSize) || 2,
      sizeUnits: "pixels",
      opacity: it.a.opacity ? it.a.opacity() : 1,
      pickable: true,
    });
  });
  return [floor, ...drawn, ...vectorLayers3d(deck, state.vectors, state, ground), labelsLayer(deck, state, ground),
    ...markLayers(deck, state)].filter(Boolean); // no labels, or a drape without a tile template
}

//: how far the lidar surface is lifted over the terrain, in meters: the
//: terrain's mesh strays up to TERRAIN_MESH_ERROR_M from its elevations, and
//: would show through open ground otherwise
const TERRAIN_MESH_ERROR_M = 2;
const SURFACE_LIFT_M = 2.5;

// deck.gl's TerrainLayer learns the heights it spans (zRange) only from tiles
// it has loaded, and until then picks tiles where the view meets sea level:
// far off for ground 2 km up, and none at all inside a small extent. This
// one starts from props.zRange.
const SEEDED = new WeakMap();
function seededTerrain(deck) {
  if (!SEEDED.has(deck)) {
    class SeededTerrainLayer extends deck.TerrainLayer {
      updateState(params) {
        super.updateState(params);
        if (!this.state.zRange && this.props.zRange) this.setState({ zRange: this.props.zRange });
      }
    }
    SeededTerrainLayer.layerName = "SeededTerrainLayer";
    SEEDED.set(deck, SeededTerrainLayer);
  }
  return SEEDED.get(deck);
}

// The heights a terrain layer is drawn over, before it knows (see
// seededTerrain): some hundreds of meters below the ground in view to a
// mountain above it, through the layer's decoder.
function groundRange(dec, ground, exaggeration) {
  const drawn = (m) => (m + 32768) * exaggeration + dec.offset;
  return [drawn(ground - 500), drawn(ground + 1500)];
}

// The lidar's surface model (draping, the other way): the view server's
// surface tiles as terrain, textured with the color layer's tiles (or the
// basemap), a little above the ground so open ground shows the drape. On a
// flat view it sits where the points would, above their lowest.
function surfaceLayer(deck, it, state, ground, baseUrl) {
  const lidar = it.a.lidar || {};
  const color = it.a.viz.color;
  const texture = (color && typeof color === "object" && state.templateFor && state.templateFor(color.layer)) || baseUrl;
  let dec = terrainDecoder(state.exaggeration, ground);
  if (!state.relief) {
    let lo = Infinity;
    for (let i = 0; i < it.p.n; i++) if (it.p.z[i] < lo) lo = it.p.z[i];
    dec = terrainDecoder(state.exaggeration, 0);
    dec = { ...dec, offset: dec.offset - lo * state.exaggeration };
  }
  const base = String(lidar.base || "").replace(/\/$/, "");
  // the heights drawn: the points' lowest to highest, through the decoder
  let zlo = Infinity, zhi = -Infinity;
  for (let i = 0; i < it.p.n; i++) {
    if (it.p.z[i] < zlo) zlo = it.p.z[i];
    if (it.p.z[i] > zhi) zhi = it.p.z[i];
  }
  const drawn = (m) => (m + 32768) * state.exaggeration + dec.offset + SURFACE_LIFT_M;
  const Surface = seededTerrain(deck);
  return new Surface({
    zRange: [drawn(zlo) - 20, drawn(zhi) + 20],
    id: "surface-" + it.a.viz.show + "-" + it.id + "-" + texture + "-" + state.exaggeration + (state.relief ? "" : "-flat"),
    minZoom: 12,
    maxZoom: 16, // about 2 m a pixel: crowns and roofs; finer asks for far more tiles
    // only the tiles over the lidar: a tilted view would ask for hundreds
    ...(Array.isArray(lidar.bounds) ? { extent: lidar.bounds } : {}),
    // the surface model (tree tops, roofs) or the bare-earth model
    elevationData: `${base}/cog/lidar/${encodeURIComponent(lidar.id)}/${it.a.viz.show === "ground" ? "ground" : "surface"}/{z}/{x}/{y}.png`,
    texture,
    elevationDecoder: { ...dec, offset: dec.offset + SURFACE_LIFT_M },
    meshMaxError: 0.5, // fine enough for roofs and crowns
    pickable: true,
    strategy: "no-overlap",
    opacity: it.a.opacity ? it.a.opacity() : 1,
  });
}

// The basemap menu's state (engine/maps.js), when the viewer passes it.
const basemapOf = (ctx) => {
  const b = ctx.basemap;
  return basemap3dFor(b && b.current ? b.current() : "satellite");
};

// Opens the 3D view over the map; resolves to its controls (close, setRelief).
async function open3d(ctx, opts) {
  const deck = await loadDeck(); // only the 3D view uses deck.gl; 2D paints map tiles
  const gmap = ctx.gmap;
  const host = gmap.getDiv();
  const pane = document.createElement("div");
  pane.className = "lidar-3d";
  pane.style.cssText = "position:absolute;inset:0;z-index:50;background:#0b0f14";
  host.appendChild(pane);
  // the layer list's visible tile layers, read again whenever it changes
  const drapesNow = () => {
    const st = ctx.store.get();
    return drapeLayers(st.layers || [], st.order || (st.layers || []).map((l) => l.id));
  };
  const state = { exaggeration: 1, relief: opts.relief, base: basemapOf(ctx) };
  // Google's tiles for the 2D map's basemap and labels when the key opens a
  // Map Tiles API session; USGS's otherwise
  const credit = document.createElement("div");
  credit.className = "lidar-3d-credit";
  pane.appendChild(credit);
  const key2d = () => (ctx.basemap && ctx.basemap.current ? ctx.basemap.current() : "satellite");
  const labels2d = () => (ctx.basemap && ctx.basemap.labelsOn ? !!ctx.basemap.labelsOn() : true);
  const useBase = async () => {
    const g = await googleTemplate(googleSpec(key2d()));
    const l = g && labels2d() ? await googleTemplate(googleLabelsSpec(key2d())) : null;
    state.baseUrl = g ? g.url : null;
    state.baseMaxZoom = g ? GOOGLE_MAX_ZOOM : null;
    state.labelsUrl = l ? l.url : null;
    state.google = g;
  };
  await useBase();
  // the ground in view, which the camera looks at (on relief the terrain
  // stands at its true height, and a camera looking at sea level is under
  // it): the lowest of the points' 2nd percentiles, else the terrain's own
  // height at the center, else 0
  const lows = [...ACTIVE.values()].map((a) => a.last()).filter((p) => p && p.n && p.head.z).map((p) => p.head.z[0]);
  const c = gmap.getCenter();
  const ground = lows.length ? Math.min(...lows) : (await groundAt(c.lng(), c.lat())) || 0;
  // a layer's tile template, visible or not (a surface's drape)
  const templateFor = (id) => {
    const l = (ctx.store.get().layers || []).find((x) => x.id === id);
    return l && typeof l.item === "function" ? templateOf(l.item) : null;
  };
  // the Query tool's mark, at the height clicked in 3D (else the ground)
  let lastHit = null;
  const markNow = () => {
    const m = ctx.store.get().queryMark || null;
    const z = m && lastHit && lastHit.lat === m.lat && lastHit.lng === m.lng ? lastHit.z : state.relief ? ground : 0;
    return { mark: m, markZ: z };
  };
  const vectorsNow = () => {
    const st = ctx.store.get();
    return vectorLayers(st.layers || [], st.order || (st.layers || []).map((l) => l.id));
  };
  const layers = () => layers3d(deck, { ...state, order: ctx.store.get().order, templateFor, vectors: vectorsNow(), ...markNow() },
    drapesNow(), ACTIVE, ground);
  const groundZ = () => (state.relief ? ground : 0);
  let current = viewState3d(gmap, groundZ());
  const view = new deck.Deck({
    parent: pane,
    views: new deck.MapView({ repeat: false }),
    initialViewState: current,
    controller: true,
    getCursor: ({ isDragging }) => cursor3d(ctx.store.get(), isDragging),
    onViewStateChange: ({ viewState }) => {
      current = viewState;
    },
    // a click with the Query tool queries the spot, as a click on the 2D map does
    onClick: (info) => {
      // the spot the click hit, from the depth of what is drawn there (a
      // click's own coordinate is where its ray meets sea level, kilometers off)
      const hit = view.pickObject({ x: info.x, y: info.y, radius: 2, unproject3D: true });
      const at = queryAt(hit, ctx.store.get().tool);
      if (at) lastHit = { ...at, z: hit.coordinate[2] || 0 };
      const g = globalThis.google && globalThis.google.maps;
      if (at && g) g.event.trigger(gmap, "click", { latLng: new g.LatLng(at.lat, at.lng) });
    },
    layers: layers(),
  });
  let closed = false;
  // the layers again, once a frame however many changes ask (an opacity
  // slider sends dozens); the camera is left where it is
  let queued = false;
  const redraw = () => {
    if (closed || queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (!closed) view.setProps({ layers: layers() });
    });
  };
  THREE_D.open = { pointsChanged: redraw };
  // the cursor's place on what is drawn, for the bottom bar's coordinates
  // and elevation (the 2D map's mousemove, which the 3D view covers). Read
  // from the pane's own pointer moves, not deck.gl's onHover (which picks on
  // every move), a few times a second, and never while dragging: picking
  // redraws everything to find what is under the cursor
  let hoverTimer = null;
  let hoverAtXY = null;
  const onMove = (ev) => {
    if (ev.buttons) return; // dragging the view
    const r = pane.getBoundingClientRect();
    hoverAtXY = { x: ev.clientX - r.left, y: ev.clientY - r.top };
    if (hoverTimer) return;
    hoverTimer = setTimeout(() => {
      hoverTimer = null;
      if (closed || !hoverAtXY) return;
      const at = hoverAt(view.pickObject({ ...hoverAtXY, radius: 1, unproject3D: true }));
      const g = globalThis.google && globalThis.google.maps;
      if (at && g) g.event.trigger(gmap, "mousemove", { latLng: new g.LatLng(at.lat, at.lng) });
    }, 150);
  };
  pane.addEventListener("pointermove", onMove);
  // Google's attribution for the area in view, as its terms require
  let creditTimer = null;
  const updateCredit = () => {
    clearTimeout(creditTimer);
    creditTimer = setTimeout(async () => {
      if (!state.google) {
        credit.textContent = "Imagery: USGS The National Map";
        return;
      }
      const vp = view.getViewports()[0];
      if (!vp) return;
      const text = await googleCopyright(state.google, vp.getBounds(), current.zoom);
      credit.textContent = "Map data: Google" + (text ? ", " + text : "");
    }, 400);
  };
  // the 2D map follows the camera, once it rests
  let syncTimer = null;
  const syncMap = () => {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(() => {
      if (closed) return;
      const v = mapViewOf(current);
      gmap.setCenter(v.center);
      gmap.setZoom(v.zoom);
    }, 700); // a real pause, not a breath mid-drag: each one reads the view's points again
  };
  view.setProps({ onViewStateChange: ({ viewState }) => {
    current = viewState;
    syncMap();
    updateCredit();
  } });
  updateCredit();
  // the 2D basemap menu picks the 3D basemap too
  const follow = async () => {
    state.base = basemapOf(ctx);
    await useBase();
    redraw();
    updateCredit();
  };
  if (ctx.basemap && ctx.basemap.onBasemap) ctx.basemap.onBasemap(follow);
  if (ctx.basemap && ctx.basemap.onLabels) ctx.basemap.onLabels(follow);
  // the layer list's controls (visibility, opacity, order) act on the 3D view too
  const unsubscribe = [ctx.store.on("change:layers", redraw), ctx.store.on("change:order", redraw),
    ctx.store.on("change:queryMark", redraw), ctx.store.on("change:querying", redraw)];
  return {
    setRelief(on) {
      state.relief = on;
      // the camera looks at the ground's height on relief, sea level off it
      current = { ...current, position: [0, 0, groundZ()] };
      view.setProps({ layers: layers(), initialViewState: current });
    },
    close() {
      closed = true;
      clearTimeout(creditTimer);
      clearTimeout(syncTimer);
      clearTimeout(hoverTimer);
      THREE_D.open = null;
      THREE_D.stale.forEach((paint) => paint());
      THREE_D.stale.clear();
      unsubscribe.forEach((off) => off());
      view.finalize();
      pane.remove();
    },
  };
}

// The 2D / 3D toggle on the map, shown while a lidar layer is drawn, with
// Relief beside it in 3D.
function ensureButton(ctx) {
  const host = ctx.gmap.getDiv();
  let bar = host.querySelector(".lidar-3d-toggle");
  if (!bar) {
    bar = document.createElement("div");
    bar.className = "lidar-3d-toggle"; // styled in css/delta.css, like the viewer's other controls
    bar.innerHTML = '<button type="button" data-d="2">2D</button><button type="button" data-d="3">3D</button>' +
      '<label class="relief" title="Terrain from AWS Terrain Tiles; points at their true heights"><input type="checkbox" checked> Relief</label>';
    // the toggle sits beside the 3D view, and nothing on it drags the view
    for (const type of ["pointerdown", "mousedown", "touchstart", "wheel", "contextmenu", "dblclick"]) {
      bar.addEventListener(type, (e) => e.stopPropagation());
    }
    let view3d = null;
    const relief = bar.querySelector(".relief input");
    const show = (three) => {
      for (const b of bar.querySelectorAll("button")) b.classList.toggle("on", (b.dataset.d === "3") === three);
      bar.querySelector(".relief").style.display = three ? "" : "none";
    };
    let opening = false;
    bar.querySelector('[data-d="3"]').addEventListener("click", async () => {
      if (view3d || opening) return;
      opening = true;
      show(true);
      try {
        view3d = await open3d(ctx, { relief: relief.checked });
      } finally {
        opening = false;
      }
    });
    bar.querySelector('[data-d="2"]').addEventListener("click", () => {
      if (!view3d) return;
      view3d.close();
      view3d = null;
      show(false);
    });
    relief.addEventListener("change", () => view3d && view3d.setRelief(relief.checked));
    show(false);
    host.appendChild(bar);
  }
  bar.style.display = ACTIVE.size ? "flex" : "none";
}

let deckPromise = null;
function loadDeck() {
  if (globalThis.deck && globalThis.deck.Deck) return Promise.resolve(globalThis.deck);
  if (!deckPromise) {
    deckPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = DECK_URL;
      s.onload = () => resolve(globalThis.deck);
      s.onerror = () => {
        deckPromise = null;
        reject(new Error(`deck.gl, which draws lidar points, could not be loaded from ${DECK_URL}`));
      };
      document.head.appendChild(s);
    });
  }
  return deckPromise;
}

// ---- 2D: points painted into map tiles ----
// Drawn as a map type in the layer stack, not a deck.gl overlay (which sits
// above every map type), so the points take their place in the layer order
// and the labels overlay covers them like any other layer.

// Each point's Web Mercator position, 0 to 1 across the world (x east, y south).
export function mercator(p) {
  const m = new Float64Array(2 * p.n);
  for (let i = 0; i < p.n; i++) {
    const lat = Math.max(-85.0511, Math.min(85.0511, p.positions[2 * i + 1]));
    const s = Math.sin((lat * Math.PI) / 180);
    m[2 * i] = (p.positions[2 * i] + 180) / 360;
    m[2 * i + 1] = 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI);
  }
  return m;
}

// Paints the points that fall on one tile into its pixels (RGBA as uint32,
// size x size), each a square `side` pixels across, in its own color. Returns
// how many points have their center on the tile.
export function paintTile(px, size, m, colors, n, coord, zoom, side) {
  const scale = 2 ** zoom;
  const x0 = (((coord.x % scale) + scale) % scale) * size;
  const y0 = coord.y * size;
  const k = scale * size;
  const lo = Math.floor((side - 1) / 2);
  let drawn = 0;
  for (let i = 0; i < n; i++) {
    const fx = m[2 * i] * k - x0;
    const fy = m[2 * i + 1] * k - y0;
    if (fx < -side || fy < -side || fx >= size + side || fy >= size + side) continue;
    const cx = Math.floor(fx);
    const cy = Math.floor(fy);
    if (cx >= 0 && cy >= 0 && cx < size && cy < size) drawn++;
    const c = ((colors[4 * i + 3] << 24) | (colors[4 * i + 2] << 16) | (colors[4 * i + 1] << 8) | colors[4 * i]) >>> 0;
    const ya = Math.max(0, cy - lo);
    const yb = Math.min(size, cy - lo + side);
    const xa = Math.max(0, cx - lo);
    const xb = Math.min(size, cx - lo + side);
    for (let y = ya; y < yb; y++) for (let x = xa; x < xb; x++) px[y * size + x] = c;
  }
  return drawn;
}

// A Google map type whose tiles are canvases the points are painted on,
// repainted when new points arrive.
function pointsMapType(g, side) {
  const live = new Set();
  const dpr = Math.min(2, globalThis.devicePixelRatio || 1);
  const size = Math.round(256 * dpr);
  const px = Math.max(1, Math.round(side * dpr));
  let data = null;
  let opacity = 1;
  const paint = (cv) => {
    const c = cv.getContext("2d");
    c.clearRect(0, 0, size, size);
    if (!data || !data.n) return;
    const img = c.createImageData(size, size);
    paintTile(new Uint32Array(img.data.buffer), size, data.m, data.colors, data.n, cv._coord, cv._zoom, px);
    c.putImageData(img, 0, 0);
  };
  return {
    tileSize: new g.Size(256, 256),
    maxZoom: 24,
    minZoom: 0,
    name: "Lidar points",
    getTile(coord, zoom, doc) {
      const cv = doc.createElement("canvas");
      cv.width = cv.height = size;
      cv.style.width = cv.style.height = "256px";
      cv.style.opacity = String(opacity);
      cv._coord = { x: coord.x, y: coord.y };
      cv._zoom = zoom;
      live.add(cv);
      paint(cv);
      return cv;
    },
    releaseTile(cv) {
      live.delete(cv);
    },
    setPoints(p) {
      data = p && p.n ? { n: p.n, m: mercator(p), colors: p.colors } : null;
      live.forEach(paint);
    },
    setOpacity(a) {
      opacity = a;
      live.forEach((cv) => (cv.style.opacity = String(a)));
    },
    getOpacity: () => opacity,
  };
}

// The map's layers, for a query's colors (set when a lidar layer is drawn)
let mapLayers = () => [];

// A query's or chart's points in their color layer's colors, when the lidar
// layer is colored by another layer (its pixel under each point); else null.
// ctx.layers and ctx.pixels stand in for the map's layers and tilePixels.
async function answerColors(layer, q, ctx = {}) {
  const color = layer.viz && layer.viz.color;
  if (!color || typeof color !== "object" || !q.points || !q.points.lon) return null;
  const src = (ctx.layers || mapLayers()).find((l) => l.id === color.layer);
  if (!src || typeof src.item !== "function") return null;
  const n = q.points.lon.length;
  const positions = new Float64Array(2 * n);
  for (let i = 0; i < n; i++) {
    positions[2 * i] = q.points.lon[i];
    positions[2 * i + 1] = q.points.lat[i];
  }
  const p = { n, positions };
  try {
    return await colorsFromLayer(p, src.item, colorZoom(p), ctx.pixels || KEPT_PIXELS, layer.viz.colorSampling || "smooth");
  } catch (e) {
    return null; // colored by elevation instead
  }
}

export const lidarPlugin = {
  kinds: ["lidar"],
  needsEE: false,
  ownsViz: true,
  // the Query tool marks the column a click reads (engine/query.js)
  markRadius: (layer, point, zoom) => queryRadius(point.lat, zoom || 18),
  // Query: the column of points around the click, about QUERY_PIXELS across
  async query(target, layer, point, qctx) {
    const f = qctx.fetch || fetch;
    const radius = queryRadius(point.lat, qctx.zoom || 18);
    const res = await f(`${serverOf(layer)}/column?lon=${point.lng}&lat=${point.lat}&radius=${radius}`);
    if (!res.ok) throw new Error(await res.text());
    const q = await res.json();
    return lidarResults(layer, q, { point, colors: await answerColors(layer, q, qctx) });
  },
  // Chart area: the points inside the area
  async chart(layer, area, cctx) {
    const f = cctx.fetch || fetch;
    const res = await f(`${serverOf(layer)}/area`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ geometry: area.geojson }) });
    if (!res.ok) throw new Error(await res.text());
    const q = await res.json();
    const colors = await answerColors(layer, q, cctx);
    return { results: () => lidarResults(layer, q, { label: area.label, colors }) };
  },
  async draw(r, item, ctx) {
    const lidar = item && item.lidar;
    if (!lidar || !lidar.base) throw new Error("Lidar points are read from the view server; an exported page cannot draw them.");
    const viz = r.viz || {};
    const gmap = ctx.gmap;
    mapLayers = () => ctx.store.get().layers || [];
    const tiles = pointsMapType(ctx.g, 2 * (viz.pointSize || 2)); // as wide as deck.gl's radius-2 dots were
    let on = !!r.visible;
    let opacity = r.opacity === undefined || r.opacity === null ? 1 : r.opacity;
    let last = null;
    let ctl = null;
    let read = null; // the view last read in full, and its zoom
    const paint2d = () => tiles.setPoints(last);
    // in 3D the new points go to the 3D view; the hidden 2D tiles wait
    const render = () => {
      if (THREE_D.open) {
        THREE_D.stale.add(paint2d);
        THREE_D.open.pointsChanged();
      } else paint2d();
    };
    let colorNote = null;
    const refresh = async () => {
      if (!on || !r.listener) return;
      const b = gmap.getBounds();
      if (!b) return;
      const ne = b.getNorthEast();
      const sw = b.getSouthWest();
      const view = [sw.lng(), sw.lat(), ne.lng(), ne.lat()];
      const zoom = gmap.getZoom();
      // the map rested where its points are all read already (a panel
      // opened, a query, a nudge): nothing to read again
      if (last && coveredBy(read, view, zoom)) return;
      if (ctl) ctl.abort();
      const mine = (ctl = new AbortController());
      read = null;
      ctx.setLoading(r, true);
      try {
        const budgets = passes(viz.maxPoints || 300000);
        for (let i = 0; i < budgets.length; i++) {
          const res = await fetch(pointsUrl(lidar, view, budgets[i]), { signal: mine.signal });
          if (!res.ok) throw new Error(await res.text());
          const p = parsePoints(await res.arrayBuffer());
          if (mine.signal.aborted) return;
          // drawn once its colors are ready (a color layer's pixels take a
          // moment): the points before stay up meanwhile
          const got = await drawColors(p, viz, ctx.store.get().layers || []);
          if (mine.signal.aborted) return;
          p.colors = got.colors;
          colorNote = got.note;
          last = p;
          render();
          const more = i < budgets.length - 1;
          const legend = p.n ? lidarLegend(viz, r.name, p.head) : null;
          if (legend) ctx.setLegend(r, legend);
          const count = p.n ? `${p.n.toLocaleString("en-US")} points${more ? ", loading more" : p.head.thinned ? " (thinned to fit; zoom in for all)" : ""}` : "No lidar points in this view";
          if (ctx.setNote) ctx.setNote(r, colorNote ? `${count}. ${colorNote}` : count);
          if (!p.n || !p.head.thinned) break; // the preview already has every point
        }
        read = { view, zoom, complete: true };
        ctx.setLoading(r, false);
      } catch (e) {
        if (e && e.name === "AbortError") return;
        ctx.setLoading(r, false);
        ctx.fail(r, e);
      }
    };
    // the legend from the start, so a hidden layer shows its toggle; the
    // view's own range replaces it once points are read
    const first = lidarLegend(viz, r.name, null);
    if (first) ctx.setLegend(r, first);
    r.listener = gmap.addListener("idle", refresh);
    ACTIVE.set(r.id, { name: r.name, viz, lidar, last: () => (on ? last : null), opacity: () => opacity });
    ensureButton(ctx);
    // the map type is the layer's slot in the stack (engine/layers.js sync);
    // setMap turns reading points on and off with the layer's visibility
    tiles.setMap = (m) => {
      on = !!m;
      if (!m && !ctx.recs.has(r.id)) ACTIVE.delete(r.id); // removed
      ensureButton(ctx);
      if (on) refresh();
      else if (ctl) ctl.abort();
    };
    const setTileOpacity = tiles.setOpacity;
    tiles.setOpacity = (a) => {
      opacity = a;
      setTileOpacity(a);
    };
    tiles.setOpacity(opacity);
    r.overlay = tiles;
    ctx.sync();
    if (on) await refresh();
    else ctx.setLoading(r, false);
  },
};
