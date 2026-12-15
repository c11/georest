// Chart area for a GeoJSON layer (Map.addLayer with GeoJSON data, such as
// FIA plots): the features in the area, by a field.
//
// viz.chartField names the field (default: the property the layer is
// colored by, viz.classProperty or viz.colorProperty). Its values are charted as classes
// (thematic: a bar of features per class, or of chartValueField summed per
// class with chartStatistic "sum") or as numbers (continuous: a histogram
// and summary numbers). viz.thematic (or areaChartParams.thematic) says
// which; by default text is thematic and numbers continuous. Computed in
// the browser from the layer's own features: a point counts when it is in
// the area, a line or polygon when its center is. Chart area's Show as
// chooses counts (or sums) or percents of the features (or of the sum).
import { lineResult } from "./areachart.js";
import { SPLIT_STR } from "./charts.js";
import { vectorFramesOf } from "./vectorframes.js";
import { rampColors } from "./vectorclasses.js";

// ---- which features are in the area ----

// The polygons' rings of an area: a Polygon, MultiPolygon, Feature or
// FeatureCollection (an uploaded file). [[ring, hole, ...], ...]
function polygonsOf(g) {
  if (!g) return [];
  if (g.type === "FeatureCollection") return (g.features || []).flatMap(polygonsOf);
  if (g.type === "Feature") return polygonsOf(g.geometry);
  if (g.type === "Polygon") return [g.coordinates];
  if (g.type === "MultiPolygon") return g.coordinates;
  if (g.type === "GeometryCollection") return (g.geometries || []).flatMap(polygonsOf);
  return [];
}

function inRing(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

// in a polygon's outer ring and none of its holes
const inPolygon = (x, y, rings) => inRing(x, y, rings[0]) && !rings.slice(1).some((h) => inRing(x, y, h));

// A geometry's point: a point's own, else the center of its coordinates'
// box (a line's or polygon's center, near enough to place it in an area)
function centerOf(g) {
  if (!g) return null;
  if (g.type === "Point") return g.coordinates;
  const pts = [];
  const walk = (c) => (typeof c[0] === "number" ? pts.push(c) : c.forEach(walk));
  if (g.type === "GeometryCollection") (g.geometries || []).forEach((x) => { const c = centerOf(x); if (c) pts.push(c); });
  else if (Array.isArray(g.coordinates)) walk(g.coordinates);
  if (!pts.length) return null;
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  for (const [x, y] of pts) {
    if (x < w) w = x;
    if (x > e) e = x;
    if (y < s) s = y;
    if (y > n) n = y;
  }
  return [(w + e) / 2, (s + n) / 2];
}

// The features of a GeoJSON in an area (a GeoJSON polygon or collection).
export function featuresIn(geojson, area) {
  const polys = polygonsOf(area);
  const feats = geojson && geojson.type === "FeatureCollection" ? geojson.features || [] : geojson && geojson.type === "Feature" ? [geojson] : [];
  return feats.filter((f) => {
    const c = centerOf(f && f.geometry);
    return c && polys.some((rings) => inPolygon(c[0], c[1], rings));
  });
}

// ---- thematic or continuous ----

const given = (v) => v !== undefined && v !== null;

// Whether a field is charted as classes: as the viz says (thematic, or
// areaChartParams.thematic), else when its values are not all numbers.
export function isThematic(viz, values) {
  if (given(viz.thematic)) return !!viz.thematic;
  const p = viz.areaChartParams || {};
  if (given(p.thematic)) return !!p.thematic;
  const vals = values.filter((v) => given(v) && v !== "");
  return !vals.length || vals.some((v) => typeof v !== "number");
}

const nice = (v) => String(Number(Number(v).toFixed(2)));

// The map's classes and colors for a field ({class: "#rrggbb"}), when the
// map is classed by it (viz.classProperty with class_values and class_palette).
export function mapClassColors(viz, field) {
  const colors = new Map();
  if (viz.classProperty === field) {
    (viz.class_values || []).forEach((v, i) => given((viz.class_palette || [])[i]) && colors.set(String(v), "#" + String(viz.class_palette[i]).replace(/^#/, "")));
  }
  return colors;
}

// The mean of the number the map colors by (viz.colorProperty), in each
// class of field: Map of class -> mean. Empty when the map colors by none.
function classMeans(viz, field, features) {
  const means = new Map();
  const by = viz.colorProperty && viz.colorProperty !== field ? viz.colorProperty : null;
  if (!by) return means;
  const acc = new Map();
  features.forEach((f) => {
    const p = f.properties || {};
    const v = Number(p[by]);
    if (!given(p[by]) || !Number.isFinite(v)) return;
    const k = given(p[field]) ? String(p[field]) : "(none)";
    const a = acc.get(k) || [0, 0];
    acc.set(k, [a[0] + v, a[1] + 1]);
  });
  acc.forEach(([t, n], k) => means.set(k, t / n));
  return means;
}

// The order classes are charted in, Chart area and Query alike: the map's
// classes first, in their order; then, when the map colors by a number
// (viz.colorProperty), the rest ranked by its mean in each class (so
// "under 10", "10 to 15", ... read in order); the rest by size.
// totals: Map of class -> features (or sum) charted.
export function classOrder(viz, field, features, totals) {
  const mapped = [...mapClassColors(viz, field).keys()].filter((k) => totals.has(k));
  const rest = [...totals.keys()].filter((k) => mapped.indexOf(k) === -1);
  const means = classMeans(viz, field, features);
  rest.sort((a, b) => {
    const ma = means.has(a);
    const mb = means.has(b);
    if (ma && mb && means.get(a) !== means.get(b)) return means.get(a) - means.get(b);
    if (ma !== mb) return ma ? -1 : 1;
    return totals.get(b) - totals.get(a);
  });
  return mapped.concat(rest);
}

// Each class's color, as the map shows it: the map's class colors, else,
// when the map colors by a number, the ramp's color at the class's mean.
export function classColorsOf(viz, field, features) {
  const mapped = mapClassColors(viz, field);
  if (mapped.size) return mapped;
  const means = classMeans(viz, field, features);
  const out = new Map();
  if (!means.size || !given(viz.min) || !given(viz.max)) return out;
  const ramp = rampColors(viz);
  means.forEach((m, k) => {
    const c = ramp(m);
    if (c) out.set(k, c);
  });
  return out;
}

// ---- the charts ----

// featureChart(layer, area, {fetch, params}) -> {results(ctx)}
export async function featureChart(layer, area, cctx = {}) {
  const viz = layer.viz || {};
  const field = viz.chartField || viz.classProperty || viz.colorProperty;
  if (!field) throw new Error(`${layer.name}: set chartField in its viz (the property to chart) to chart it by area.`);
  if (layer.kind === "geojson.timelapse") return overTime(layer, viz, field, area, cctx.params || {});
  let data = layer.item;
  if (data && data.geojsonUrl) {
    const res = await (cctx.fetch || fetch)(data.geojsonUrl);
    if (!res.ok) throw new Error(`${layer.name}: ${await res.text()}`);
    data = await res.json();
  }
  const inside = featuresIn(data, area.geojson);
  const values = inside.map((f) => (f.properties || {})[field]);
  const where = area.label ? ` (${area.label})` : "";
  const meta = `${inside.length.toLocaleString("en-US")} features in the area`;
  if (!inside.length) {
    return { results: () => [{ id: `${layer.id}:chart`, layerId: layer.id, title: `${layer.name}${where}`, meta: `No features in the area${where}`,
      kind: "table", actions: [], data: { rows: [] } }] };
  }
  if (isThematic(viz, values)) return thematic(layer, viz, field, inside, cctx.params || {}, meta);
  return continuous(layer, field, values, where, meta);
}

// A bar per class: features (or chartValueField summed) per value of the field
function thematic(layer, viz, field, inside, params, meta) {
  const sum = viz.chartStatistic === "sum" && viz.chartValueField;
  const totals = new Map();
  for (const f of inside) {
    const p = f.properties || {};
    const k = given(p[field]) ? String(p[field]) : "(none)";
    const add = sum ? Number(p[viz.chartValueField]) || 0 : 1;
    totals.set(k, (totals.get(k) || 0) + add);
  }
  // the map's classes first, in their order and colors (viz.classProperty),
  // then the rest by size
  const classColors = classColorsOf(viz, field, inside);
  const order = classOrder(viz, field, inside, totals);
  const whole = [...totals.values()].reduce((a, b) => a + b, 0);
  const colors = order.map((k) => classColors.get(k) || null);
  const palette = colors.some(Boolean) ? colors.map((c) => c || "#9e9e9e") : params.palette;
  return {
    // Show as: counts (or sums), or "% of area": a percent of the features (or of the sum)
    results: (ctx = {}) => {
      const pct = ctx.showAs === "pct";
      const raw = Object.fromEntries(order.map((k) => [k, pct ? (whole ? (100 * totals.get(k)) / whole : 0) : totals.get(k)]));
      const reducerLabel = pct ? (sum ? `% of the sum of ${viz.chartValueField}` : "% of features")
        : sum ? `Sum of ${viz.chartValueField}` : "Features";
      const entry = { raw, objInfo: { objType: "Image", bandNames: order }, labels: null, isHistogram: false, reducerLabel };
      return [{ ...lineResult(layer, { ...params, palette }, entry, { ...ctx, nominalScale: 0 }), meta }];
    },
  };
}

// A histogram of a numeric field, and its summary numbers
function continuous(layer, field, values, where, meta) {
  const nums = values.map(Number).filter((v) => Number.isFinite(v));
  const sorted = nums.slice().sort((a, b) => a - b);
  const n = sorted.length;
  const total = sorted.reduce((a, b) => a + b, 0);
  const mean = n ? total / n : NaN;
  const median = !n ? NaN : n % 2 ? sorted[(n - 1) / 2] : (sorted[n / 2 - 1] + sorted[n / 2]) / 2;
  const sd = n > 1 ? Math.sqrt(sorted.reduce((a, v) => a + (v - mean) ** 2, 0) / (n - 1)) : NaN;
  const base = { layerId: layer.id, meta, actions: ["csv", "png", "expand"] };
  const histFor = (pct) => ({
    ...base,
    id: `${layer.id}:chart`,
    title: `${layer.name}: ${field}${where}`,
    kind: "figure",
    data: {
      traces: [{ type: "histogram", x: nums, marker: { color: "#41b6c4" }, ...(pct ? { histnorm: "percent" } : {}),
        hovertemplate: pct ? "%{x}: %{y:.1f}% of features<extra></extra>" : "%{x}: %{y} features<extra></extra>" }],
      layout: { bargap: 0.05, xaxis: { title: { text: field } }, yaxis: { title: { text: pct ? "% of features" : "Features" } } },
      csv: [field, ...nums.map(String)].join("\n"),
    },
  });
  const rows = [["Features", String(n)], ["Mean", nice(mean)], ["Median", nice(median)], ["Minimum", nice(sorted[0])],
    ["Maximum", nice(sorted[n - 1])], ["Sum", nice(total)], ["Standard deviation", Number.isFinite(sd) ? nice(sd) : "None"]];
  const table = { ...base, id: `${layer.id}:summary`, title: `${layer.name}: ${field}, summary${where}`, kind: "table", actions: ["copy", "csv"], data: { rows } };
  return { results: (ctx = {}) => [histFor(ctx.showAs === "pct"), table] };
}

// ---- a time lapse of vectors: every frame, over time ----

const median = (sorted) => {
  const n = sorted.length;
  return !n ? NaN : n % 2 ? sorted[(n - 1) / 2] : (sorted[n / 2 - 1] + sorted[n / 2]) / 2;
};

// Classes: a line a class, of each frame's features in the area (or
// chartValueField summed); numbers: a line of each frame's mean, and a table
// of each frame's summary.
function overTime(layer, viz, field, area, params) {
  const frames = vectorFramesOf(layer);
  const where = area.label ? ` (${area.label})` : "";
  const inside = frames.map((f) => featuresIn(f.geojson, area.geojson));
  const n = inside.reduce((a, fs) => a + fs.length, 0);
  const labels = frames.map((f) => f.label);
  const meta = `${labels[0]}-${labels[labels.length - 1]}, ${n.toLocaleString("en-US")} features in the area over ${frames.length} frames`;
  if (!n) {
    return { results: () => [{ id: `${layer.id}:chart`, layerId: layer.id, title: `${layer.name}${where}`, meta: `No features in the area${where}`,
      kind: "table", actions: [], data: { rows: [] } }] };
  }
  const xParams = labels.every((l) => /^\d{4}$/.test(l)) ? params : { xAxisLabel: "Frame", ...params };
  const all = inside.flat().map((f) => (f.properties || {})[field]);
  if (!isThematic(viz, all)) {
    const stats = inside.map((fs) => {
      const nums = fs.map((f) => Number((f.properties || {})[field])).filter((v) => Number.isFinite(v)).sort((a, b) => a - b);
      const sum = nums.reduce((a, b) => a + b, 0);
      return { n: nums.length, sum, mean: nums.length ? sum / nums.length : null, median: median(nums), min: nums[0], max: nums[nums.length - 1] };
    });
    const label = `Mean of ${field}`;
    const raw = Object.fromEntries(labels.map((l, i) => [`${l}${SPLIT_STR}${label}`, stats[i].mean]));
    const entry = { raw, objInfo: { objType: "ImageCollection", bandNames: [label] }, labels, isHistogram: false, reducerLabel: label };
    const rows = [["Frame", "Features", "Mean", "Median", "Minimum", "Maximum", "Sum"],
      ...labels.map((l, i) => {
        const t = stats[i];
        return [l, String(t.n), t.n ? nice(t.mean) : "None", t.n ? nice(t.median) : "None", t.n ? nice(t.min) : "None", t.n ? nice(t.max) : "None", nice(t.sum)];
      })];
    const table = { id: `${layer.id}:summary`, layerId: layer.id, title: `${layer.name}: ${field} by frame${where}`, meta, kind: "table",
      actions: ["copy", "csv"], data: { rows } };
    return { results: (ctx = {}) => [{ ...lineResult(layer, xParams, entry, { ...ctx, nominalScale: 0 }), meta }, table] };
  }
  const sum = viz.chartStatistic === "sum" && viz.chartValueField;
  const tallies = inside.map((fs) => {
    const t = new Map();
    for (const f of fs) {
      const p = f.properties || {};
      const k = given(p[field]) ? String(p[field]) : "(none)";
      t.set(k, (t.get(k) || 0) + (sum ? Number(p[viz.chartValueField]) || 0 : 1));
    }
    return t;
  });
  const totals = new Map();
  tallies.forEach((t) => t.forEach((v, k) => totals.set(k, (totals.get(k) || 0) + v)));
  const classColors = classColorsOf(viz, field, inside.flat());
  const order = classOrder(viz, field, inside.flat(), totals);
  const colors = order.map((k) => classColors.get(k) || null);
  const palette = colors.some(Boolean) ? colors.map((c) => c || "#9e9e9e") : params.palette;
  return {
    results: (ctx = {}) => {
      const pct = ctx.showAs === "pct";
      const raw = {};
      tallies.forEach((t, i) => {
        const whole = [...t.values()].reduce((a, b) => a + b, 0);
        order.forEach((k) => {
          const v = t.get(k) || 0;
          raw[`${labels[i]}${SPLIT_STR}${k}`] = pct ? (whole ? (100 * v) / whole : 0) : v;
        });
      });
      const reducerLabel = pct ? (sum ? `% of the sum of ${viz.chartValueField}` : "% of features")
        : sum ? `Sum of ${viz.chartValueField}` : "Features";
      const entry = { raw, objInfo: { objType: "ImageCollection", bandNames: order }, labels, isHistogram: false, reducerLabel };
      return [{ ...lineResult(layer, { ...xParams, palette }, entry, { ...ctx, nominalScale: 0 }), meta }];
    },
  };
}
