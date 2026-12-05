// GeoJSON given as data (Map.addLayer with a GeoJSON dict): drawn on canvas
// tiles in the browser (engine/vectortiles.js), and queried by hit test on
// what is drawn (engine/hittest.js).
import { hitTest } from "../engine/hittest.js";
import { seriesResult, tableResults } from "../engine/query.js";
import { featureChart } from "../engine/featurechart.js";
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
// over the frames of chartField, or of the property the map colors by when
// chartField has no numbers (classes). A frame with nothing there is a gap;
// no numbers, or a click that hits nothing in any frame, gives no line.
const isNumber = (v) => typeof v === "number" && isFinite(v);
function overFrames(target, layer, point, zoom, precision) {
  const viz = layer.viz || {};
  const frames = target.frames();
  const hits = frames.map((f) => hitTest(f.parts, point, zoom).filter((p) => p.props));
  const field = [viz.chartField, viz.colorProperty].find((k) => k && hits.some((h) => h.some((p) => isNumber(p.props[k]))));
  if (!field) return null;
  const values = {};
  frames.forEach((f, i) => {
    const hit = hits[i].find((p) => isNumber(p.props[field]));
    if (hit) values[f.label + "_" + field] = hit.props[field];
  });
  const labels = frames.map((f) => f.label);
  const r = seriesResult(layer, viz, { ids: labels, labels, bands: [field], values, hasTime: true }, point, precision, null, null);
  // frames are labels (years, evaluations), not dates
  r.data.xLabel = labels.every((x) => /^\d{4}$/.test(x)) ? "Year" : "Frame";
  return r;
}
