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

test("a lidar query is marked by the circle it reads, not the raster box", async () => {
  const { g, made } = fakeGoogle();
  g.Circle = class { constructor(o) { this.o = o; this.circle = true; made.push(this); } setMap(m) { this.map = m; } };
  const listeners = {};
  const gmap = { addListener: (k, fn) => (listeners[k] = fn), getZoom: () => 18, getBounds: () => null, getDiv: () => null };
  const store = createStore();
  const lidar = { id: "l1", kind: "lidar", visible: true, queryable: true };
  store.set({ tool: "query", layers: [lidar], order: ["l1"] });
  createQueryTool({ gmap, layers: { queryTarget: async () => null } }, store, { google: g, colors: () => ({ pin: "#ff834c", pinEdge: "#fff", selection: "#ff834c" }) });
  await listeners.click({ latLng: { lat: () => 40.002, lng: () => -105.296 } });
  const { queryRadius } = await import("../../../src/georest/view/static/js/plugins/lidar.js");
  const m = store.get().queryMark;
  assert.equal(m.shape, "circle");
  assert.equal(m.radius, queryRadius(40.002, 18)); // about 4.6 m, not the 15 m box
  const circle = made.find((x) => x.circle);
  assert.ok(circle && circle.o.radius === m.radius && circle.o.center.lat === 40.002);
  assert.ok(!made.some((x) => x.o && x.o.bounds)); // no box
});

test("a queried vector feature is marked by a cyan halo, a point by a ring, never Google's default pin", async () => {
  const { g } = fakeGoogle();
  const styles = [];
  const Data = class { constructor() {} setStyle(s) { styles.push(s); } setMap() {} addGeoJson() {} forEach() {} remove() {} };
  g.Data = Data;
  const listeners = {};
  const gmap = { addListener: (k, fn) => (listeners[k] = fn), getZoom: () => 18, getBounds: () => null, getDiv: () => null };
  const store = createStore();
  store.set({ tool: "query", layers: [], order: [] });
  createQueryTool({ gmap, layers: { queryTarget: async () => null } }, store, { google: g, colors: () => ({ pin: "#ff834c", pinEdge: "#fff", selection: "#ff834c" }) });
  const st = styles.find((s) => s.zIndex === 3000); // the queried features' overlay
  assert.equal(st.strokeColor.toLowerCase(), "#00ffff");
  assert.ok(st.strokeWeight >= 3);
  assert.equal(st.fillOpacity, 0);
  assert.ok(st.icon && st.icon.path === g.SymbolPath.CIRCLE, "points get a ring, not the default pin");
  assert.equal(st.icon.strokeColor.toLowerCase(), "#00ffff");
  assert.equal(st.icon.fillOpacity, 0);
});
