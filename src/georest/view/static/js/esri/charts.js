// Chart area on ArcGIS services, as geoView charts Earth Engine layers: an
// image service's class areas from computeHistograms (over time for a
// time-enabled service, and class transitions between periods for a
// Sankey), and a feature layer's features counted (or summed) by a field
// with outStatistics. Answers are shaped as Earth Engine's reductions, so
// geoView's own chart builders (engine/areachart.js) format them: units,
// percentages, class names and colors.
import { esriRequest, serviceInfo, normalizeUrl, toEsriPolygon, timeSteps, catalogYears, catalogItems, isWebMercator } from "./rest.js";
import { classInfoOf } from "./identify.js";
import { layerChoice } from "./legend.js";
import { glyphFor } from "./symbols.js";
import { oidField } from "./features.js";
import { lineResult, sankeyResult } from "../engine/areachart.js";
import { SPLIT_STR } from "../engine/charts.js";
import { formatPeriod, transitionBandNames } from "../engine/sankey.js";

const BAND = "value";
// Web Mercator meters per map pixel at zoom 0
const MPP0 = 156543.03392804097;

// fn over items, at most n at a time, in order.
export async function mapLimit(items, n, fn) {
  const out = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i], i);
    }
  };
  await Promise.all(Array.from({ length: Math.min(n, items.length) }, worker));
  return out;
}

// limiter(n) -> run(fn): fn() started when fewer than n are running, in order.
export function limiter(n) {
  let running = 0;
  const queue = [];
  const next = () => {
    if (running >= n || !queue.length) return;
    running++;
    const { fn, resolve, reject } = queue.shift();
    Promise.resolve()
      .then(fn)
      .then(resolve, reject)
      .finally(() => {
        running--;
        next();
      });
  };
  return (fn) =>
    new Promise((resolve, reject) => {
      queue.push({ fn, resolve, reject });
      next();
    });
}

// The indices 0..n-1 in consecutive groups of at most `size`, as even as can be.
function chunks(n, size) {
  const k = Math.ceil(n / Math.max(1, size));
  const out = [];
  for (let g = 0, i = 0; g < k; g++) {
    const len = Math.floor(n / k) + (g < n % k ? 1 : 0);
    out.push(Array.from({ length: len }, (_, j) => i + j));
    i += len;
  }
  return out;
}

// Years per computeHistograms request for a time-enabled image service: a
// CompositeBand of that many catalog images, 4 requests at a time. On LCMS
// (41 yearly images, a county-sized area at zoom 11; benchmarks/bench_esri.mjs)
// one image per request took 8.1 s in 43 requests and all 41 in one request
// 15 s; 4 per request took 2.8 s (13 requests), 7 took 3.1 s (8), 10 took
// 3.7 s (7). 7 is near the fastest in a third fewer requests.
export const COMPOSITE_YEARS = 7;

// A time-enabled image service's whole catalog by year (catalogItems), when
// its steps are its catalog years (no interval); else, or when the service
// cut the answer short, null.
async function wholeCatalog(url, info, req) {
  if (Number(info.timeInfo && info.timeInfo.defaultTimeInterval) > 0 || !/\/ImageServer$/i.test(url)) return null;
  try {
    const cat = await catalogItems(url, info, req);
    return cat && cat.complete ? cat : null;
  } catch (e) {
    return null;
  }
}

// Each time step's one catalog image (its object id), when every step's
// year has exactly one image; else null.
function stepImages(cat, steps) {
  const ids = steps.map((st) => {
    const o = cat.byYear.get(Number(st.label));
    return o && o.length === 1 ? o[0] : null;
  });
  return ids.length && ids.every((i) => i !== null) ? ids : null;
}

// A request asked once more after a short wait when it fails (a service
// refuses a burst of requests now and then).
async function again(fn, delay) {
  try {
    return await fn();
  } catch (e) {
    await new Promise((r) => setTimeout(r, delay));
    return fn();
  }
}

// A histogram's counts by value: {value: count}, empty bins left out. A
// class map's bins are whole values; others are named by their centers.
export function histogramCounts(h, integer) {
  const out = {};
  if (!h || !Array.isArray(h.counts)) return out;
  const width = (h.max - h.min) / h.size;
  h.counts.forEach((n, i) => {
    if (!n) return;
    const center = h.min + (i + 0.5) * width;
    const key = integer ? String(Math.round(center)) : String(Number(center.toPrecision(4)));
    out[key] = (out[key] || 0) + n;
  });
  return out;
}

function areaOf(area) {
  const poly = toEsriPolygon(area && area.geojson);
  if (!poly.rings.length) throw new Error("This area has no outline to chart ArcGIS layers over.");
  let s = Infinity, n = -Infinity;
  poly.rings.forEach((r) => r.forEach(([, y]) => ((s = Math.min(s, y)), (n = Math.max(n, y)))));
  return { poly, lat: (s + n) / 2 };
}

// The pixel size to ask for (the service's, or one map pixel when coarser)
// and the ground size of a pixel in meters, for areas.
function pixelSizes(info, zoom, lat) {
  const native = Number(info.pixelSizeX) || 30;
  const wm = isWebMercator(info.spatialReference);
  const mapPx = wm ? MPP0 / Math.pow(2, zoom) : (MPP0 / Math.pow(2, zoom)) * Math.cos((lat * Math.PI) / 180);
  const s = Math.max(native, mapPx);
  return { s, ground: wm ? s * Math.cos((lat * Math.PI) / 180) : s };
}

const classInfoFor = (ci) => (ci ? { [BAND]: { classValues: ci.values, classNames: ci.names, ...(ci.colors.some(Boolean) ? { classPalette: ci.colors } : {}) } } : {});

async function catalogItem(url, info, year, opts) {
  const yf = (info.fields || []).find((f) => String(f.name).toLowerCase() === "year");
  const where = yf ? `${yf.name} = ${Number(year)}` : null;
  if (!where) return null;
  const out = await esriRequest(url + "/query", { where, outFields: oidField(info) + (yf ? "," + yf.name : ""), returnGeometry: false }, opts);
  const f = (out.features || [])[0];
  return f ? f.attributes[out.objectIdFieldName || oidField(info)] : null;
}

// imageChart(layer, area, {fetch, zoom, kind, params, periods}) ->
// {results(ctx)}: a class (or value) chart, or for kind "sankey" the class
// transitions between periods.
export async function imageChart(layer, area, cctx) {
  const url = normalizeUrl(layer.item);
  const req = { fetch: cctx.fetch };
  const info = await serviceInfo(url, req);
  const opts = (layer.viz && layer.viz.esri) || {};
  const { poly, lat } = areaOf(area);
  const { s, ground } = pixelSizes(info, cctx.zoom === undefined ? 10 : cctx.zoom, lat);
  const ci = classInfoOf(layer.legend);
  const base = { geometry: poly, geometryType: "esriGeometryPolygon", pixelSize: { x: s, y: s, spatialReference: info.spatialReference } };
  const delay = cctx.retryDelay === undefined ? 1500 : cctx.retryDelay;
  const ask = (extra) => esriRequest(url + "/computeHistograms", { ...base, ...extra }, req).then((o) => o.histograms || []);
  const histogram = (extra) => again(() => ask(extra), delay).then((hs) => hs[0] || null);

  if (cctx.kind === "sankey") {
    if (!ci) throw new Error(`${layer.name} is not a class map, so it has no class transitions to chart.`);
    const periods = cctx.periods || [];
    // one image per period: a range's most common class needs a raster
    // function this code does not have yet
    const range = periods.find((p) => Array.isArray(p) && p[0] !== p[p.length - 1]);
    if (range) throw new Error(`${layer.name} is an ArcGIS image service: its transition periods must be single years, not a range such as ${formatPeriod(range)}.`);
    const K = Number(info.maxValues && info.maxValues[0]) + 1;
    if (!(K > 1)) throw new Error(`${layer.name} does not say its largest class value.`);
    const raw = {};
    const names = transitionBandNames(periods);
    // each period's catalog image, from the catalog asked once (a year it
    // cut short at its record limit is looked up on its own)
    let cat = null;
    try {
      cat = await catalogItems(url, info, req);
    } catch (e) {
      cat = null;
    }
    const imageOf = (year) => {
      const o = cat && cat.byYear.get(Number(year));
      if (o && o.length) return o[0];
      return cat && cat.complete ? null : catalogItem(url, info, year, req);
    };
    const ids = await Promise.all(periods.map((p) => imageOf(p[0])));
    const gap = ids.indexOf(null);
    if (gap > -1) throw new Error(`${layer.name} has no image for ${periods[gap][0]}.`);
    // the period pairs together, a few at a time
    const hs = await mapLimit(periods.slice(1), 4, (_, i) => {
      const rule = {
        rasterFunction: "Arithmetic",
        rasterFunctionArguments: { Raster: { rasterFunction: "Arithmetic", rasterFunctionArguments: { Raster: `$${ids[i]}`, Raster2: K, Operation: 3 } }, Raster2: `$${ids[i + 1]}`, Operation: 1 },
        outputPixelType: "U16",
      };
      return histogram({ renderingRule: rule });
    });
    for (let i = 0; i + 1 < periods.length; i++) {
      const h = hs[i];
      const enc = {};
      Object.entries(histogramCounts(h, true)).forEach(([v, n]) => {
        const from = Math.floor(Number(v) / K);
        const to = Number(v) % K;
        // the encoding engine/sankey.js decodes: from * 10000 + 9900 + to
        enc[String(from * 10000 + 9900 + to)] = n;
      });
      raw[names[i]] = enc;
    }
    const entry = { raw, objInfo: { objType: "ImageCollection", bandNames: [BAND], classInfo: classInfoFor(ci) }, periods, band: BAND, scale: ground };
    return { results: (ctx) => [sankeyResult(layer, cctx.params, entry, { ...ctx, nominalScale: Math.round(ground) })] };
  }

  const timed = !!info.timeInfo && (layer.kind === "esri.timelapse" || (layer.viz && layer.viz.timelapse) || opts.time === "all");
  const common = {};
  if (opts.renderingRule) common.renderingRule = opts.renderingRule;
  if (opts.mosaicRule) common.mosaicRule = opts.mosaicRule;
  let raw;
  let labels = null;
  if (timed) {
    // the catalog's years and their images in one query (a layer drawn with
    // its own rule is charted a year at a time, and needs only the years)
    const cat = Object.keys(common).length ? null : await wholeCatalog(url, info, req);
    const steps = timeSteps(info, cat ? [...cat.byYear.keys()] : await catalogYears(url, info, req));
    const ids = cat ? stepImages(cat, steps) : null;
    // a few at a time: dozens at once and the service refuses some
    const limit = limiter(4);
    const perStep = (i) => limit(() => histogram({ ...common, time: steps[i].time.join(",") }));
    let refused = false;
    const parts = await Promise.all(
      chunks(steps.length, ids ? cctx.compositeYears || COMPOSITE_YEARS : 1).map(async (ix) => {
        if (ids && !refused) {
          // several years at once: one band per catalog image, one histogram per band
          const rule = { rasterFunction: "CompositeBand", rasterFunctionArguments: { Rasters: ix.map((i) => `$${ids[i]}`) } };
          try {
            const got = await limit(() => ask({ renderingRule: rule }));
            if (got.length === ix.length) return got;
          } catch (e) {
            // asked again below, a year at a time
          }
          refused = true;
        }
        return Promise.all(ix.map(perStep));
      })
    );
    const hs = parts.flat();
    raw = {};
    labels = steps.map((st) => st.label);
    steps.forEach((st, i) => (raw[`${st.label}${SPLIT_STR}${BAND}`] = histogramCounts(hs[i], !!ci)));
  } else {
    if (Array.isArray(opts.time) && opts.time.length === 2) common.time = opts.time.join(",");
    raw = { [BAND]: histogramCounts(await histogram(common), !!ci) };
  }
  const entry = {
    raw,
    objInfo: { objType: timed ? "ImageCollection" : "Image", bandNames: [BAND], classInfo: classInfoFor(ci) },
    labels,
    isHistogram: true,
    scale: ground,
  };
  return { results: (ctx) => [lineResult(layer, cctx.params, entry, { ...ctx, nominalScale: Math.round(ground) })] };
}

const sqlValue = (v) => (typeof v === "number" ? String(v) : `'${String(v).replace(/'/g, "''")}'`);

// One feature layer's counts (or sums) by its renderer's classes within
// the area: {columns, values, colors}.
async function featureCounts(url, info, viz, area, req) {
  const opts = (viz && viz.esri) || {};
  const renderer = (info.drawingInfo && info.drawingInfo.renderer) || {};
  const sum = viz && viz.chartStatistic === "sum" && viz.chartValueField;
  const stat = { statisticType: sum ? "sum" : "count", onStatisticField: sum ? viz.chartValueField : oidField(info), outStatisticFieldName: "v" };
  const params = {
    geometry: areaOf(area).poly,
    geometryType: "esriGeometryPolygon",
    inSR: 4326,
    spatialRel: "esriSpatialRelIntersects",
    where: opts.where || "1=1",
    outStatistics: [stat],
    returnGeometry: false,
  };
  if (Array.isArray(opts.time) && opts.time.length === 2) params.time = opts.time.join(",");
  const field = (viz && viz.chartField) || (renderer.type === "uniqueValue" ? renderer.field1 : null);
  const colorOf = (symbol) => {
    const g = glyphFor(symbol, null);
    return g.fill || g.stroke || null;
  };
  if (field) {
    const out = await esriRequest(url + "/query", { ...params, groupByFieldsForStatistics: field }, req);
    const rows = (out.features || []).map((f) => [f.attributes[field], Number(f.attributes.v) || 0]);
    const infos = new Map(((renderer.type === "uniqueValue" && renderer.field1 === field && renderer.uniqueValueInfos) || []).map((i) => [String(i.value), i]));
    return {
      columns: rows.map(([k]) => (infos.has(String(k)) && infos.get(String(k)).label ? infos.get(String(k)).label : String(k))),
      values: rows.map(([, v]) => v),
      colors: rows.map(([k]) => (infos.has(String(k)) ? colorOf(infos.get(String(k)).symbol) : null)),
    };
  }
  if (renderer.type === "classBreaks" && renderer.field) {
    const infos = (renderer.classBreakInfos || []).slice().sort((a, b) => a.classMaxValue - b.classMaxValue);
    const f = renderer.field;
    let lo = renderer.minValue;
    const conds = infos.map((i, k) => {
      const c = `${f} ${lo === undefined || lo === null ? ">=" : k === 0 ? ">=" : ">"} ${sqlValue(lo === undefined || lo === null ? -1e308 : lo)} AND ${f} <= ${sqlValue(i.classMaxValue)}`;
      lo = i.classMaxValue;
      return c;
    });
    let values = null;
    // every break in one request: a sum per break of CASE WHEN in that break
    // THEN 1 (or the summed field) ELSE 0, where the layer takes SQL expressions
    if (conds.length > 1 && (info.advancedQueryCapabilities || {}).supportsSqlExpression) {
      const outStatistics = conds.map((c, k) => ({ statisticType: "sum", onStatisticField: `CASE WHEN ${c} THEN ${sum ? viz.chartValueField : 1} ELSE 0 END`, outStatisticFieldName: `v${k}` }));
      try {
        const out = await esriRequest(url + "/query", { ...params, outStatistics }, req);
        const a = ((out.features || [])[0] || {}).attributes;
        if (a) {
          const lower = Object.fromEntries(Object.entries(a).map(([k, v]) => [k.toLowerCase(), v]));
          values = conds.map((_, k) => Number(lower[`v${k}`]) || 0);
        }
      } catch (e) {
        values = null;
      }
    }
    if (!values) {
      // a break per request, a few at a time
      const limit = limiter(4);
      const outs = await Promise.all(conds.map((c) => limit(() => esriRequest(url + "/query", { ...params, where: `(${params.where}) AND ${c}` }, req))));
      values = outs.map((o) => Number(((o.features || [])[0] || { attributes: {} }).attributes.v) || 0);
    }
    return {
      columns: infos.map((i) => String(i.label || i.classMaxValue)),
      values,
      colors: infos.map((i) => colorOf(i.symbol)),
    };
  }
  const out = await esriRequest(url + "/query", params, req);
  return { columns: ["Features"], values: [Number(((out.features || [])[0] || { attributes: {} }).attributes.v) || 0], colors: [null] };
}

// Show as: counts (or sums), or "% of area": a percent of the features (or of the sum)
function barResult(layer, params, counts, label, sum, viz) {
  const whole = counts.values.reduce((a, b) => a + b, 0);
  const palette = counts.colors.every(Boolean) ? counts.colors : params.palette;
  return (ctx = {}) => {
    const pct = ctx.showAs === "pct";
    const raw = {};
    counts.columns.forEach((c, i) => (raw[c] = pct ? (whole ? (100 * counts.values[i]) / whole : 0) : counts.values[i]));
    const reducerLabel = pct ? (sum ? `% of the sum of ${viz.chartValueField}` : "% of features") : sum ? `Sum of ${viz.chartValueField}` : "Features";
    const entry = { raw, objInfo: { objType: "Image", bandNames: counts.columns }, labels: null, isHistogram: false, reducerLabel };
    return lineResult({ ...layer, name: label }, { ...params, palette }, entry, { ...ctx, nominalScale: 0 });
  };
}

// featureChart(layer, area, {fetch, params}) -> {results(ctx)}: a feature
// layer, or each charted sublayer of a map service.
export async function featureChart(layer, area, cctx) {
  const url = normalizeUrl(layer.item);
  const req = { fetch: cctx.fetch };
  const info = await serviceInfo(url, req);
  const viz = layer.viz || {};
  const sum = viz.chartStatistic === "sum" && viz.chartValueField;
  if (/\/(FeatureServer|MapServer)\/\d+$/i.test(url)) {
    const counts = await featureCounts(url, info, viz, area, req);
    const build = barResult(layer, cctx.params, counts, layer.name, sum, viz);
    return { results: (ctx) => [build(ctx)] };
  }
  // a map service: each sublayer it draws that has classes by a field
  const ids = [...layerChoice(info.layers || [], (viz.esri || {}).layers)];
  const subs = await Promise.all(ids.map((id) => serviceInfo(`${url}/${id}`, req).then((i) => [id, i], () => [id, null])));
  const charted = subs.filter(([, i]) => i && i.type === "Feature Layer" && i.drawingInfo && ["uniqueValue", "classBreaks"].includes((i.drawingInfo.renderer || {}).type));
  const builds = await Promise.all(
    charted.map(async ([id, i]) => {
      const counts = await featureCounts(`${url}/${id}`, i, { esri: viz.esri }, area, req);
      const build = barResult({ ...layer, id: `${layer.id}-${id}` }, cctx.params, counts, `${layer.name}: ${i.name}`, false, viz);
      return build;
    })
  );
  return { results: (ctx) => builds.map((b) => b(ctx)) };
}

// The first and last years a time-enabled image service has, for the
// Sankey period editor.
export async function serviceYears(layer, cctx) {
  const url = normalizeUrl(layer.item);
  const info = await serviceInfo(url, { fetch: cctx.fetch });
  const years = await catalogYears(url, info, { fetch: cctx.fetch });
  if (years && years.length) return years;
  const steps = timeSteps(info, null);
  return steps.length ? steps.map((s) => Number(s.label.slice(0, 4))) : null;
}
