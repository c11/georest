// The Query tool's mark (its pin and the box it reads) is in the store, so a
// view other than the 2D map (lidar's 3D) can draw the same mark.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createQueryTool } from "../../../src/georest/view/static/js/engine/query.js";
import { createStore } from "../../../src/georest/view/static/js/state.js";

function fakeGoogle() {
  const made = [];
  class Thing {
    constructor(o) { this.o = o; made.push(this); }
    setMap(m) { this.map = m; }
    setStyle() {}
    addGeoJson() {}
    forEach() {}
    remove() {}
    close() {}
    getMap() { return null; }
  }
  return { made, g: { Marker: Thing, Rectangle: Thing, Data: Thing, InfoWindow: Thing, SymbolPath: { CIRCLE: 0 } } };
}

test("a query's pin and box are in the store as queryMark, and cleared with them", async () => {
  const { g } = fakeGoogle();
  const listeners = {};
  const gmap = { addListener: (k, fn) => (listeners[k] = fn), getZoom: () => 18, getBounds: () => null, getDiv: () => null };
  const store = createStore();
  store.set({ tool: "query", layers: [], order: [] });
  createQueryTool({ gmap, layers: { queryTarget: async () => null } }, store, { google: g, colors: () => ({ pin: "#ff834c", pinEdge: "#fff", selection: "#ff834c" }) });
  await listeners.click({ latLng: { lat: () => 40.002, lng: () => -105.296 } });
  const m = store.get().queryMark;
  assert.equal(m.lat, 40.002);
  assert.equal(m.lng, -105.296);
  assert.ok(m.radius > 0);
  assert.equal(m.pin, "#ff834c");
  assert.ok(m.boxColor);
  store.set({ tool: null });
  assert.equal(store.get().queryMark, null);
});
