// The Query tool on ArcGIS map, tile and image services, as the ArcGIS JS
// API's popups ask them: identify at the clicked point, within geoView's point
// tolerance in screen pixels. Answers become geoView's own result cards.
import { esriRequest, toGeoJSON } from "./rest.js";
import { layerChoice } from "./legend.js";
import { tableResults, imageResult, seriesResult, POINT_TOLERANCE_PX } from "../engine/query.js";
import { exportUrl, isClassLike } from "./draw.js";

const pointGeometry = (p) => ({ x: p.lng, y: p.lat, spatialReference: { wkid: 4326 } });

// The `layers` an identify asks: the sublayers the layer draws.
function identifyLayers(info, spec) {
  if (!info || !Array.isArray(info.layers) || !info.layers.length) return "visible";
  const ids = [...layerChoice(info.layers, spec)].sort((a, b) => a - b);
  return ids.length ? "visible:" + ids.join(",") : "visible";
}

// One screen pixel of the view, in degrees: how far identify may generalize
// the shapes it returns (an outline drawn on the map needs no more).
function pixelDegrees(view) {
  const b = view.bounds;
  const span = b.east >= b.west ? b.east - b.west : b.east + 360 - b.west;
  const px = span / Math.max(1, view.width);
  return px > 0 && Number.isFinite(px) ? px : null;
}

// identifyMap(url, point, view, esriOpts, {fetch, info, layer, precision, onVectors})
// -> result cards: one attribute table per feature hit. The features' shapes,
// in WGS84 GeoJSON, go to onVectors (the Query tool's outline of what was hit).
export async function identifyMap(url, point, view, esriOpts = {}, opts = {}) {
  const o = esriOpts || {};
  const b = view.bounds;
  const offset = pixelDegrees(view);
  const params = {
    geometry: pointGeometry(point),
    geometryType: "esriGeometryPoint",
    sr: 4326,
    layers: identifyLayers(opts.info, o.layers),
    tolerance: POINT_TOLERANCE_PX,
    mapExtent: [b.west, b.south, b.east, b.north].join(","),
    imageDisplay: `${Math.round(view.width)},${Math.round(view.height)},96`,
    returnGeometry: true,
  };
  if (offset) params.maxAllowableOffset = offset;
  if (Array.isArray(o.time) && o.time.length === 2) params.time = o.time.join(",");
  const out = await esriRequest(url + "/identify", params, { fetch: opts.fetch, signal: opts.signal });
  const layer = opts.layer;
  const hits = out.results || [];
  const features = hits
    .map((h) => ({ type: "Feature", properties: h.attributes || {}, geometry: toGeoJSON(h.geometry) }))
    .filter((f) => f.geometry);
  if (features.length && opts.onVectors) opts.onVectors({ type: "FeatureCollection", features });
  if (!hits.length) return tableResults(layer, { features: [] }, point, opts.precision);
  return hits.map((h, i) => {
    const r = tableResults(layer, { features: [{ properties: h.attributes || {} }] }, point, opts.precision)[0];
    const value = h.value === undefined || h.value === null || h.value === "" ? "" : `: ${h.value}`;
    return { ...r, id: `${layer.id}-t${i}`, meta: `${h.layerName || "Layer " + h.layerId}${value}` };
  });
}

// A class map's values, names and colors from its legend (items with a
// value); null when the legend does not number its classes.
export function classInfoOf(legend) {
  const items = legend && legend.type === "images" ? legend.items || [] : [];
  if (!items.length || items.some((it) => !Number.isFinite(it.value))) return null;
  return {
    values: items.map((it) => it.value),
    names: items.map((it) => it.label),
    colors: items.map((it) => it.color || null),
  };
}

const num = (v) => (v === null || v === undefined || v === "" || /^nodata$/i.test(String(v)) ? null : Number.isFinite(Number(v)) ? Number(v) : null);

// The viz keys query.js reads class names and colors from.
function classViz(ci, band) {
  if (!ci) return {};
  const queryDict = {};
  ci.values.forEach((v, i) => (queryDict[v] = ci.names[i]));
  const viz = { queryDict };
  // the classes whose swatch has a color (a class without one draws grey)
  const known = ci.values.map((v, i) => [v, ci.colors[i]]).filter(([, c]) => !!c);
  if (known.length) {
    viz.class_values = { [band]: known.map(([v]) => v) };
    viz.class_palette = { [band]: known.map(([, c]) => c) };
  }
  return viz;
}

// A class map whose legend names its classes but not their values (its
// items do not line up with the service's minimum and maximum, as RAVG's six
// items for values 1 to 9): the class at a point is the legend swatch whose
// color the service draws there. Each layer remembers what each value turned
// out to be, so a value is looked up once.
const CLASS_BY_VALUE = new Map(); // layer id -> Map(value -> {name, color}, or null)
// Euclidean RGB distance under which a drawn color is a swatch's (as tile Query's)
const SWATCH_MAX = 24;
// How long Query waits for the drawn color before showing the value alone:
// a busy service (RAVG's, behind the map's own image requests) must not hold
// up the card.
export const PIXEL_TIMEOUT_MS = 8000;
const within = (p, ms) => Promise.race([p, new Promise((resolve) => setTimeout(() => resolve(null), ms))]);

const rgbOf = (hex) => {
  const h = String(hex || "").replace(/^#/, "");
  return /^[0-9a-f]{6}/i.test(h) ? [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) : null;
};

// The drawn color at the center of a small export around the point (browser only).
async function drawnPixel(url, signal) {
  if (typeof fetch !== "function" || typeof createImageBitmap !== "function") return null;
  const res = await fetch(url, { mode: "cors", signal });
  if (!res.ok) return null;
  const bmp = await createImageBitmap(await res.blob());
  const c = typeof OffscreenCanvas === "function" ? new OffscreenCanvas(bmp.width, bmp.height)
    : Object.assign(document.createElement("canvas"), { width: bmp.width, height: bmp.height });
  const ctx = c.getContext("2d");
  ctx.drawImage(bmp, 0, 0);
  return Array.from(ctx.getImageData(Math.floor(bmp.width / 2), Math.floor(bmp.height / 2), 1, 1).data);
}

const MERC = 6378137;
function aroundPoint(p, half = 15) {
  const x = (p.lng * Math.PI * MERC) / 180;
  const y = MERC * Math.log(Math.tan(Math.PI / 4 + (p.lat * Math.PI) / 360));
  return { xmin: x - half, ymin: y - half, xmax: x + half, ymax: y + half };
}

async function classByColor(url, point, o, legend, info, layer, value, pixelAt, pixelTimeout = PIXEL_TIMEOUT_MS) {
  const items = legend && legend.type === "images" ? legend.items || [] : [];
  if (!Number.isInteger(value) || !items.some((it) => rgbOf(it.color))) return null;
  const key = (layer && layer.id) || url;
  if (!CLASS_BY_VALUE.has(key)) CLASS_BY_VALUE.set(key, new Map());
  const known = CLASS_BY_VALUE.get(key);
  if (known.has(value)) return known.get(value);
  let rgba = null;
  try {
    // given up in time, the request is cancelled: it would hold one of the few connections to a busy service
    const stop = typeof AbortController === "function" ? new AbortController() : null;
    const ask = (pixelAt || drawnPixel)(exportUrl(url, "esri.image", o, aroundPoint(point), 3, info), stop && stop.signal);
    rgba = await within(Promise.resolve(ask).catch(() => null), pixelTimeout);
    if (rgba === null && stop) stop.abort();
  } catch (e) {
    rgba = null;
  }
  let found = null;
  if (rgba && rgba[3]) {
    let best = Infinity;
    items.forEach((it) => {
      const c = rgbOf(it.color);
      if (!c) return;
      const d = Math.hypot(rgba[0] - c[0], rgba[1] - c[1], rgba[2] - c[2]);
      if (d < best) {
        best = d;
        found = { name: it.label, color: it.color };
      }
    });
    if (best > SWATCH_MAX) found = null;
    known.set(value, found); // a missing pixel is not remembered: the next click asks again
  }
  return found;
}

// The year (or date) of a catalog item, for the x axis.
function itemTime(attrs, info) {
  const keys = Object.keys(attrs || {});
  const yk = keys.find((k) => k.toLowerCase() === "year");
  if (yk && attrs[yk] !== null) return Number(attrs[yk]);
  const sf = info && info.timeInfo && info.timeInfo.startTimeField;
  const v = sf ? attrs[sf] : null;
  if (v === null || v === undefined) return null;
  if (/^\d{8}$/.test(String(v))) return Number(String(v).slice(0, 4));
  return new Date(v).getUTCFullYear();
}

// identifyImage(url, point, esriOpts, legend, {fetch, info, layer, precision, pixelAt})
// -> the pixel value with its class, or with time, the values over time.
export async function identifyImage(url, point, esriOpts = {}, legend = null, opts = {}) {
  const o = esriOpts || {};
  const info = opts.info || {};
  const timed = !!info.timeInfo;
  const params = {
    geometry: pointGeometry(point),
    geometryType: "esriGeometryPoint",
    returnGeometry: false,
    returnCatalogItems: timed,
    returnPixelValues: true,
  };
  if (o.renderingRule) params.renderingRule = o.renderingRule;
  if (o.mosaicRule) params.mosaicRule = o.mosaicRule;
  if (Array.isArray(o.time) && o.time.length === 2) params.time = o.time.join(",");
  const out = await esriRequest(url + "/identify", params, { fetch: opts.fetch, signal: opts.signal });
  const layer = opts.layer;
  const band = "value";
  const viz = classViz(classInfoOf(legend), band);
  const items = (out.catalogItems && out.catalogItems.features) || [];
  const values = (out.properties && out.properties.Values) || [];
  if (timed && items.length && values.length === items.length && !(Array.isArray(o.time) && o.time.length === 2)) {
    const rows = items
      .map((f, i) => ({ t: itemTime(f.attributes, info), v: num(values[i]) }))
      .filter((r) => r.t !== null)
      .sort((a, b) => a.t - b.t);
    const ids = rows.map((r) => String(r.t));
    const vals = {};
    rows.forEach((r) => (vals[`${r.t}_${band}`] = r.v));
    return [seriesResult(layer, viz, { ids, labels: ids, bands: [band], values: vals, hasTime: true }, point, opts.precision)];
  }
  const v = num(out.value);
  if (!viz.queryDict && v !== null && isClassLike(info)) {
    const found = await classByColor(url, point, o, legend, info, layer, v, opts.pixelAt, opts.pixelTimeout);
    if (found) {
      // the class's name and its swatch, as a class map with numbered classes shows them
      const classViz = { ...viz, queryDict: { [v]: found.name }, class_values: { [band]: [v] }, class_palette: { [band]: [found.color] } };
      return [imageResult(layer, classViz, { [band]: v }, point, opts.precision)];
    }
  }
  return [imageResult(layer, viz, { [band]: v }, point, opts.precision)];
}
