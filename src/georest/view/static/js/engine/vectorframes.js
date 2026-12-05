// Vector time lapses: one GeoJSON per frame (Map.addTimeLapse with
// {label: GeoJSON}), played by engine/timelapse.js through its frame loader
// contract {prepare(), years(), frame(i), queryTarget()}. A frame is drawn
// as a GeoJSON layer is, on canvas tiles (engine/layers.js setFrameUrl with
// {vector}); Query hit-tests the frame on the map (its attributes) and
// every frame (a line of what was clicked, over time), and Chart area charts
// every frame (engine/featurechart.js).
import { legendFor } from "./viz.js";
import { flatten } from "./vectortiles.js";

// A vector time lapse's frames: [{label, geojson}].
export const vectorFramesOf = (layer) => ((layer && layer.item && layer.item.frames) || []).map((f) => ({ label: String(f.label), geojson: f.geojson }));

export function vectorFrameLoader(engine, layer) {
  const frames = vectorFramesOf(layer);
  const viz = { ...(layer.viz || {}), layerType: "geoJSONVector" };
  const parts = new Map();
  // the frame on the map now, for the Query tool
  const shown = () => {
    const s = engine.store && engine.store.get();
    const l = s && (s.layers || []).find((x) => x.id === layer.id);
    const i = l && l.timelapse && Number.isInteger(l.timelapse.frame) ? l.timelapse.frame : 0;
    return Math.min(Math.max(i, 0), frames.length - 1);
  };
  return {
    // vectors are in the page already: every frame goes on the map at once
    async prepare() {
      return { legend: viz.legend || legendFor(viz, layer.name), viz };
    },
    async years() {
      if (!frames.length) throw new Error(`${layer.name} has no frames to play.`);
      return frames.map((f) => f.label);
    },
    async frame(i) {
      return { vector: frames[i].geojson };
    },
    // the frame shown's parts, hit-tested as a GeoJSON layer's, and every
    // frame's, for the series of what was clicked
    async queryTarget() {
      if (!frames.length) return null;
      const partsOf = (i) => {
        if (!parts.has(i)) parts.set(i, flatten(frames[i].geojson));
        return parts.get(i);
      };
      const loaded = partsOf(shown());
      return {
        type: "geoJSONVector",
        viz,
        overlay: () => ({ loadedParts: () => loaded }),
        frames: () => frames.map((f, i) => ({ label: f.label, parts: partsOf(i) })),
      };
    },
  };
}
