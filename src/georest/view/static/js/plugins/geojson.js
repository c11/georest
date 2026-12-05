// GeoJSON given as data (Map.addLayer with a GeoJSON dict): drawn on canvas
// tiles in the browser (engine/vectortiles.js), and queried by hit test on
// what is drawn (engine/hittest.js).
import { hitTest } from "../engine/hittest.js";
import { seriesResult, tableResults } from "../engine/query.js";
import { classColorsOf, classOrder, featureChart, isThematic } from "../engine/featurechart.js";
import { vectorFrameLoader } from "../engine/vectorframes.js";

export const geojsonPlugin = {
  kinds: ["geojson", "geojson.timelapse"],
  needsEE: false,
  // a vector time lapse plays frame by frame (engine/vectorframes.js)
  start(layer, ctx) {
    if (layer.kind !== "geojson.timelapse") return false;
    ctx.addTimelapse(layer, vectorFrameLoader);
    return true;
  },
  draw(r, item, ctx) {
    ctx.addGeoJson(r, item);
  },
  query(target, layer, point, qctx) {
    const ov = target.overlay && target.overlay();
    const hits = ov ? hitTest(ov.loadedParts(), point, qctx.zoom) : [];
    const features = hits.map((p) => ({ type: "Feature", properties: p.props, geometry: p.geom }));
    if (features.length && qctx.onVectors) qctx.onVectors({ type: "FeatureCollection", features });
    const precision = qctx.query && qctx.query.precision;
    const tables = tableResults(layer, { features }, point, precision);
    const series = target.frames ? overFrames(target, layer, point, qctx.zoom, precision) : null;
    return Promise.resolve(series ? tables.concat([series]) : tables);
  },
  // Chart area: the layer's features in the area, by viz.chartField
  // (engine/featurechart.js); a time lapse's every frame, over time
  chart(layer, area, cctx) {
    return featureChart(layer, area, cctx);
  },
};

// A vector time lapse queried: what was clicked in each frame, as a line
// over the frames of the field Chart area charts (chartField, else
// classProperty, else colorProperty). Numbers are a line; classes step between the classes,
// named on the axis, in Chart area's order and the map's colors. A frame
// with nothing there is a gap; a click that hits nothing in any frame, or a
// layer with no field to chart, gives no line.
const given = (v) => v !== undefined && v !== null && v !== "";
function overFrames(target, layer, point, zoom, precision) {
  const viz = layer.viz || {};
  const field = viz.chartField || viz.classProperty || viz.colorProperty;
  if (!field) return null;
  const frames = target.frames();
  const hits = frames.map((f) => hitTest(f.parts, point, zoom).find((p) => p.props && given(p.props[field])) || null);
  if (!hits.some(Boolean)) return null;
  const labels = frames.map((f) => f.label);
  const xLabel = labels.every((x) => /^\d{4}$/.test(x)) ? "Year" : "Frame";
  const values = {};
  let qviz = viz;
  // classes or numbers, as Chart area decides, over every frame's features
  const all = frames.flatMap((f) => f.parts.map((p) => p.props || {}));
  if (isThematic(viz, all.map((p) => p[field]))) {
    const totals = new Map();
    all.forEach((p) => {
      const k = given(p[field]) ? String(p[field]) : "(none)";
      totals.set(k, (totals.get(k) || 0) + 1);
    });
    // one feature per part: a multipart feature counts once
    const seen = new Set();
    const features = [];
    frames.forEach((f, i) => f.parts.forEach((p) => {
      const key = i + ":" + p.fid;
      if (!seen.has(key)) {
        seen.add(key);
        features.push({ properties: p.props || {} });
      }
    }));
    const order = classOrder(viz, field, features, totals);
    const colors = classColorsOf(viz, field, features);
    frames.forEach((f, i) => {
      if (hits[i]) values[f.label + "_" + field] = order.indexOf(String(hits[i].props[field]));
    });
    const codes = order.map((_, i) => i);
    qviz = {
      ...viz,
      bands: field,
      queryDict: Object.fromEntries(order.map((k, i) => [i, k])),
      class_values: colors.size ? { [field]: codes } : undefined,
      class_palette: colors.size ? { [field]: order.map((k) => colors.get(k) || null) } : undefined,
      reducer: null,
    };
  } else {
    frames.forEach((f, i) => {
      const v = hits[i] ? Number(hits[i].props[field]) : NaN;
      if (Number.isFinite(v)) values[f.label + "_" + field] = v;
    });
    if (!Object.keys(values).length) return null;
  }
  const r = seriesResult(layer, qviz, { ids: labels, labels, bands: [field], values, hasTime: true }, point, precision, null, null);
  // frames are labels (years, evaluations), not dates
  r.data.xLabel = xLabel;
  // classes are named on the axis and in the headline, never by their code
  if (qviz !== viz) r.data.classAxis = true;
  return r;
}
