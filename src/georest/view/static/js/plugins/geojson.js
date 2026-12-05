// GeoJSON given as data (Map.addLayer with a GeoJSON dict): drawn on canvas
// tiles in the browser (engine/vectortiles.js), and queried by hit test on
// what is drawn (engine/hittest.js).
import { hitTest } from "../engine/hittest.js";
import { tableResults } from "../engine/query.js";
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
    return Promise.resolve(tableResults(layer, { features }, point, qctx.query && qctx.query.precision));
  },
  // Chart area: the layer's features in the area, by viz.chartField
  // (engine/featurechart.js); a time lapse's every frame, over time
  chart(layer, area, cctx) {
    return featureChart(layer, area, cctx);
  },
};
