// COG layers: Query and Chart area from the file's real values, asked of the
// view server that draws the tiles (georest.view._cogroutes):
//   GET  <base>/cog/point?ids=a,b&lon=&lat=
//   POST <base>/cog/stats        {ids, geometry, stat, scale}
//   POST <base>/cog/transitions  {ids, geometry, scale}
// scale is one map pixel in ground meters at the chart's zoom, as ArcGIS
// image charts ask for (esri/charts.js): a zoomed-out chart reads the file's
// overviews, and the server never reads finer than the file's own pixels.
// A COG layer is a tile layer (or tile time lapse) whose viz carries
// cog: {base, ids, labels}. When base is null (an exported page) or the
// server cannot be reached, plugins/tiles.js falls back to reading tile
// colors, and says so on the card (COLOR_NOTE).
import { imageResult, seriesResult } from "./query.js";
import { lineResult, sankeyResult } from "./areachart.js";
import { CLASS_BASE, MAX_CLASSES, bboxOf, ringsOf, yearOf } from "./tilechart.js";
import { SPLIT_STR } from "./charts.js";
import { formatPeriod, transitionBandNames } from "./sankey.js";

export const COLOR_NOTE = "Read from tile colors: the data server is not reachable.";
const MEAN = "Mean";

// The layer's cog info when its server can answer, else null.
export const cogOf = (viz) => (viz && viz.cog && viz.cog.base ? viz.cog : null);
// A COG layer at all (served or baked).
export const isCog = (viz) => !!(viz && viz.cog);

// The layer's classes in legend order: {names, values, colors}, or null.
export function classesOf(viz) {
  const legend = viz && viz.classLegendDict;
  const values = viz && viz.cogClassValues;
  if (!legend || !values) return null;
  const names = Object.keys(legend).filter((n) => values[n] !== undefined);
  if (!names.length) return null;
  return {
    names,
    values: names.map((n) => Number(values[n])),
    colors: names.map((n) => "#" + String(legend[n]).replace(/^#/, "")),
  };
}

// The viz query.js reads class names and colors from, for one band.
export function queryViz(viz, band) {
  const c = classesOf(viz);
  if (!c) return { ...(viz || {}) };
  const dict = {};
  c.values.forEach((v, i) => (dict[v] = c.names[i]));
  return { ...viz, bands: band, queryDict: dict, class_values: { [band]: c.values }, class_palette: { [band]: c.colors } };
}

// JSON from the server; a network failure is marked unreachable, so the
// caller can fall back to colors. An answer with an error status is a real
// error, with the server's reason.
export async function askServer(url, init, fetchImpl) {
  const f = fetchImpl || globalThis.fetch;
  let res;
  try {
    res = await f(url, { mode: "cors", ...(init || {}) });
  } catch (e) {
    const err = new Error(String((e && e.message) || e));
    err.unreachable = true;
    throw err;
  }
  if (!res.ok) {
    const text = typeof res.text === "function" ? await res.text() : "";
    if (res.status === 404) {
      const err = new Error("The data server no longer has this layer (was the map's Python session restarted?).");
      err.unreachable = true;
      throw err;
    }
    throw new Error(text || `The data server answered ${res.status}.`);
  }
  return res.json();
}

const post = (url, body, fetchImpl) =>
  askServer(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, fetchImpl);

// Query: one value card for a layer, the value series for a time lapse, speed
// and direction for wind.
export async function cogQuery(target, layer, point, qctx = {}, deps = {}) {
  const viz = (target && target.viz) || layer.viz || {};
  const cog = cogOf(viz);
  const q = qctx.query || {};
  const url = `${cog.base}/cog/point?ids=${cog.ids.map(encodeURIComponent).join(",")}&lon=${point.lng}&lat=${point.lat}`;
  const out = await askServer(url, null, deps.fetch || qctx.fetch);
  const rows = out.rows || [];
  const wind = !!viz.windParticles;
  const valuesOf = (r) => {
    if (wind) return { Speed: r.speed, Direction: r.direction };
    return r.values || {};
  };
  // the band(s) the layer draws first: the headline and the first line are what the map shows
  const drawn = (out.drawn || []).filter((b) => (out.bands || []).includes(b));
  const bands = wind ? ["Speed", "Direction"] : [...drawn, ...(out.bands || []).filter((b) => !drawn.includes(b))];
  const units = wind && rows.length ? { Speed: rows[0].units, Direction: "degrees" } : (rows.length && rows[0].band_units) || null;
  // the classes belong to the band the layer draws, not to the file's first
  const qv = queryViz(viz, wind ? bands[0] : (out.drawn || [])[0] || bands[0]);
  if (rows.length === 1) {
    const vals = valuesOf(rows[0]);
    const has = Object.keys(vals).some((k) => vals[k] !== null && vals[k] !== undefined);
    return [imageResult(layer, qv, has ? vals : {}, point, q.precision, units)];
  }
  const values = {};
  rows.forEach((r) => {
    const v = valuesOf(r);
    bands.forEach((b) => (values[r.id + "_" + b] = v[b] === undefined ? null : v[b]));
  });
  const series = { ids: rows.map((r) => r.id), labels: rows.map((r) => r.label), hasTime: true, bands, values };
  return [seriesResult(layer, qv, series, point, q.precision, q.dateFormat, units)];
}

// Web Mercator meters per pixel of a 256 px tile at zoom 0, at the equator
const MPP0 = 156543.03392804097;

// One map pixel in ground meters at the area's middle latitude, or null when
// the zoom is not known (the server then reads the file's own pixels).
export function mapPixelMeters(geometry, zoom) {
  if (zoom === undefined || zoom === null || !Number.isFinite(Number(zoom))) return null;
  const rings = ringsOf(geometry);
  if (!rings.length) return null;
  const [, s, , n] = bboxOf(rings);
  return (MPP0 / Math.pow(2, Number(zoom))) * Math.cos((((s + n) / 2) * Math.PI) / 180);
}

const keyOf = (timed, label, band) => (timed ? `${label}${SPLIT_STR}${band}` : band);

// Chart area: class areas (classes), the mean (continuous), or class
// transitions between periods (Sankey), from the file's values.
export async function cogChart(layer, area, cctx = {}, deps = {}) {
  const viz = layer.viz || {};
  const cog = cogOf(viz);
  const name = layer.name;
  const geometry = area && area.geojson;
  if (!geometry) throw new Error("This area has no outline to chart.");
  const timed = cog.ids.length > 1;
  const labels = timed ? cog.labels : null;
  const cls = classesOf(viz);
  const f = deps.fetch || cctx.fetch;
  const params = { ...(cctx.params || {}) };
  if (timed && !params.xAxisLabel && !labels.every((l) => /^\d{4}$/.test(String(l)))) params.xAxisLabel = "Date";
  const scale = mapPixelMeters(geometry, cctx.zoom);
  const sized = (body) => (scale ? { ...body, scale } : body);
  if (cctx.kind === "sankey") return sankey();
  if (cls && cls.names.length > MAX_CLASSES) throw new Error(`${name} has more than ${MAX_CLASSES} classes, too many to chart.`);
  const out = await post(`${cog.base}/cog/stats`, sized({ ids: cog.ids, geometry, stat: cls ? "histogram" : "mean" }), f);
  const rows = out.rows || [];
  if (!rows.length) throw new Error(`${name} has no pixels in this area.`);
  const nominal = Math.round(out.scale_m || 0);
  const labelOf = (id) => (timed ? cog.labels[cog.ids.indexOf(id)] : null);
  const raw = {};
  if (!cls) {
    const bands = [...new Set(rows.map((r) => r.band))];
    rows.forEach((r) => (raw[keyOf(timed, labelOf(r.id), bands.length > 1 ? r.band : MEAN)] = r.mean));
    const entry = { raw, objInfo: { objType: timed ? "ImageCollection" : "Image", bandNames: bands.length > 1 ? bands : [MEAN] }, labels, isHistogram: false, reducerLabel: MEAN };
    return { results: (ctx) => [lineResult(layer, params, entry, { ...ctx, nominalScale: nominal })] };
  }
  const band = rows[0].band;
  const at = new Map(cls.values.map((v, i) => [v, i]));
  let left = 0;
  (timed ? cog.ids : [cog.ids[0]]).forEach((id) => (raw[keyOf(timed, labelOf(id), band)] = {}));
  rows.forEach((r) => {
    if (!at.has(r.value)) {
      left += r.pixels || 0;
      return;
    }
    const h = raw[keyOf(timed, labelOf(r.id), band)];
    const k = CLASS_BASE + at.get(r.value);
    h[k] = (h[k] || 0) + r.area_m2;
  });
  const classInfo = { [band]: { classValues: cls.values.map((_, i) => CLASS_BASE + i), classNames: cls.names, classPalette: cls.colors } };
  const entry = { raw, objInfo: { objType: timed ? "ImageCollection" : "Image", bandNames: [band], classInfo }, labels, isHistogram: true, scale: 1 };
  return {
    results: (ctx) => {
      const r = lineResult(layer, params, entry, { ...ctx, nominalScale: nominal });
      if (left) r.meta = `${r.meta}, ${left.toLocaleString("en-US")} ${left === 1 ? "pixel" : "pixels"} matching no class left out`;
      return [r];
    },
  };

  async function sankey() {
    if (!timed || !cls) throw new Error(`${name} is not a thematic time lapse (classes on COG frames), so it has no class transitions to chart.`);
    const periods = cctx.periods || [];
    if (periods.length < 2) throw new Error("A Sankey needs at least two periods.");
    // each period is read from its first frame
    const ids = periods.map((p) => {
      const [a, b] = Array.isArray(p) ? [p[0], p[p.length - 1]] : [p, p];
      const i = cog.labels.findIndex((l) => {
        const y = yearOf(l);
        return y !== null && y >= a && y <= b;
      });
      if (i < 0) throw new Error(`${name} has no frame for ${formatPeriod(p)}.`);
      return cog.ids[i];
    });
    const out = await post(`${cog.base}/cog/transitions`, sized({ ids, geometry }), f);
    const names = transitionBandNames(periods);
    const raw = {};
    names.forEach((n) => (raw[n] = {}));
    const at = new Map(cls.values.map((v, i) => [v, i]));
    (out.rows || []).forEach((r) => {
      const step = ids.findIndex((id, i) => id === r.from_id && ids[i + 1] === r.to_id);
      if (step < 0 || !at.has(r.from_value) || !at.has(r.to_value)) return;
      const k = (CLASS_BASE + at.get(r.from_value)) * 10000 + 9900 + (CLASS_BASE + at.get(r.to_value));
      raw[names[step]][k] = (raw[names[step]][k] || 0) + r.area_m2;
    });
    if (!names.some((n) => Object.keys(raw[n]).length)) throw new Error(`${name} has no classed pixels in this area.`);
    const classInfo = { value: { classValues: cls.values.map((_, i) => CLASS_BASE + i), classNames: cls.names, classPalette: cls.colors } };
    const entry = { raw, objInfo: { objType: "ImageCollection", bandNames: ["value"], classInfo }, periods, band: "value", scale: 1 };
    return { results: (ctx) => [sankeyResult(layer, cctx.params, entry, { ...ctx, nominalScale: Math.round(out.scale_m || 0) })] };
  }
}

// A color-read result, marked as such.
export function noted(results) {
  return results.map((r) => ({ ...r, meta: r.meta ? `${r.meta}. ${COLOR_NOTE}` : COLOR_NOTE }));
}
