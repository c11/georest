// Lidar points (georest Map.addLidarPoints): each view's points come from
// the view server (/cog/lidar/<id>, read from USGS 3DEP's COPC files at a
// level of detail that keeps to a point budget) and are drawn in WebGL by
// deck.gl over the Google map. deck.gl is loaded the first time a lidar
// layer is drawn, so maps without lidar never fetch it.

//: deck.gl's standalone build (it carries GoogleMapsOverlay), pinned.
export const DECK_URL = "https://cdn.jsdelivr.net/npm/deck.gl@9.1.14/dist.min.js";

//: ASPRS LAS point classes, as lidar viewers color them.
export const ASPRS_CLASSES = {
  0: { label: "Never classified", color: "#C8C8C8" },
  1: { label: "Unclassified", color: "#AAAAAA" },
  2: { label: "Ground", color: "#A0522D" },
  3: { label: "Low vegetation", color: "#C5E384" },
  4: { label: "Medium vegetation", color: "#5FB848" },
  5: { label: "High vegetation", color: "#1F7A1F" },
  6: { label: "Building", color: "#E0533B" },
  7: { label: "Low noise", color: "#FF00FF" },
  9: { label: "Water", color: "#2E86DE" },
  10: { label: "Rail", color: "#7F5A3B" },
  11: { label: "Road surface", color: "#555555" },
  13: { label: "Wire guard", color: "#F5D800" },
  14: { label: "Wire conductor", color: "#F5B700" },
  15: { label: "Transmission tower", color: "#B0B0B0" },
  17: { label: "Bridge deck", color: "#8E44AD" },
  18: { label: "High noise", color: "#FF00FF" },
};
const OTHER_CLASS = { label: "Other", color: "#808080" };
const HEIGHT_PALETTE = ["440154", "3B528B", "21918C", "5EC962", "FDE725"];
const INTENSITY_PALETTE = ["000000", "FFFFFF"];

const rgb = (hex) => {
  const h = String(hex).replace(/^#/, "");
  const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
};

// The view server's answer: a uint32 header length, a JSON header, padding to
// 8 bytes, then lon, lat (float64), z (float32), intensity (uint16) and
// classification (uint8). Positions come back interleaved for deck.gl.
export function parsePoints(buffer) {
  const len = new DataView(buffer).getUint32(0, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, len)));
  let off = 4 + len;
  off += (8 - (off % 8)) % 8;
  const n = head.n || 0;
  const lon = new Float64Array(buffer, off, n);
  off += 8 * n;
  const lat = new Float64Array(buffer, off, n);
  off += 8 * n;
  const z = new Float32Array(buffer, off, n);
  off += 4 * n;
  const intensity = new Uint16Array(buffer, off, n);
  off += 2 * n;
  const classification = new Uint8Array(buffer, off, n);
  const positions = new Float64Array(2 * n);
  for (let i = 0; i < n; i++) {
    positions[2 * i] = lon[i];
    positions[2 * i + 1] = lat[i];
  }
  return { n, head, positions, z, intensity, classification };
}

function ramp(values, lo, hi, palette, out) {
  const stops = palette.map(rgb);
  const span = hi - lo || 1;
  const last = stops.length - 1;
  for (let i = 0; i < values.length; i++) {
    let t = (values[i] - lo) / span;
    t = t < 0 ? 0 : t > 1 ? 1 : t;
    const x = t * last;
    const k = Math.min(Math.floor(x), last - 1 < 0 ? 0 : last - 1);
    const f = last ? x - k : 0;
    const a = stops[k];
    const b = stops[Math.min(k + 1, last)];
    out[4 * i] = Math.round(a[0] + (b[0] - a[0]) * f);
    out[4 * i + 1] = Math.round(a[1] + (b[1] - a[1]) * f);
    out[4 * i + 2] = Math.round(a[2] + (b[2] - a[2]) * f);
    out[4 * i + 3] = 255;
  }
  return out;
}

const rangeOf = (viz, head, key) => {
  const r = (head && head[key]) || [0, 1];
  return [viz.min !== undefined && viz.min !== null ? viz.min : r[0], viz.max !== undefined && viz.max !== null ? viz.max : r[1]];
};

// RGBA per point: by height or intensity along a palette (min/max, else the
// view's range), or by ASPRS class.
export function pointColors(p, viz) {
  viz = viz || {};
  const out = new Uint8Array(4 * p.n);
  const how = viz.color || "height";
  if (how === "classification") {
    const lut = {};
    for (let i = 0; i < p.n; i++) {
      const c = p.classification[i];
      const col = lut[c] || (lut[c] = rgb((ASPRS_CLASSES[c] || OTHER_CLASS).color));
      out.set([col[0], col[1], col[2], 255], 4 * i);
    }
    return out;
  }
  const key = how === "intensity" ? "intensity" : "z";
  const [lo, hi] = rangeOf(viz, p.head, how === "intensity" ? "intensity" : "z");
  return ramp(p[key], lo, hi, viz.palette || (how === "intensity" ? INTENSITY_PALETTE : HEIGHT_PALETTE), out);
}

// The legend for what is drawn: a ramp (height, in meters; intensity) or the
// classes present in the view.
export function lidarLegend(viz, name, head) {
  viz = viz || {};
  const how = viz.color || "height";
  if (how === "classification") {
    const classes = (head && head.classes) || [];
    return { type: "classes", title: name, items: classes.map((c) => ({ label: (ASPRS_CLASSES[c] || OTHER_CLASS).label, color: (ASPRS_CLASSES[c] || OTHER_CLASS).color })) };
  }
  const intensity = how === "intensity";
  const [lo, hi] = rangeOf(viz, head, intensity ? "intensity" : "z");
  const fmt = (v) => (intensity ? String(Math.round(v)) : `${Math.round(v)} m`);
  const palette = (viz.palette || (intensity ? INTENSITY_PALETTE : HEIGHT_PALETTE)).map((c) => "#" + String(c).replace(/^#/, ""));
  return { type: "ramp", title: name, min: lo, max: hi, palette, labels: [fmt(lo), fmt(hi)] };
}

// The budgets a view loads in: a quick coarse preview (a sixth of the
// budget, from the files' top levels), then the full budget. Small budgets
// load in one pass.
export function passes(maxPoints) {
  const preview = Math.round(maxPoints / 6);
  return preview >= 10000 ? [preview, maxPoints] : [maxPoints];
}

export function pointsUrl(lidar, view, maxPoints) {
  const base = String(lidar.base || "").replace(/\/$/, "");
  return `${base}/cog/lidar/${encodeURIComponent(lidar.id)}?bbox=${view.join(",")}&max=${maxPoints}`;
}

let deckPromise = null;
function loadDeck() {
  if (globalThis.deck && globalThis.deck.GoogleMapsOverlay) return Promise.resolve(globalThis.deck);
  if (!deckPromise) {
    deckPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = DECK_URL;
      s.onload = () => resolve(globalThis.deck);
      s.onerror = () => {
        deckPromise = null;
        reject(new Error(`deck.gl, which draws lidar points, could not be loaded from ${DECK_URL}`));
      };
      document.head.appendChild(s);
    });
  }
  return deckPromise;
}

export const lidarPlugin = {
  kinds: ["lidar"],
  needsEE: false,
  ownsViz: true,
  async draw(r, item, ctx) {
    const lidar = item && item.lidar;
    if (!lidar || !lidar.base) throw new Error("Lidar points are read from the view server; an exported page cannot draw them.");
    const viz = r.viz || {};
    const gmap = ctx.gmap;
    const deck = await loadDeck();
    const overlay = new deck.GoogleMapsOverlay({ layers: [] });
    let on = !!r.visible;
    let opacity = r.opacity === undefined || r.opacity === null ? 1 : r.opacity;
    let last = null;
    let ctl = null;
    const render = () => {
      if (!last || !last.n) return overlay.setProps({ layers: [] });
      overlay.setProps({
        layers: [
          new deck.ScatterplotLayer({
            id: "lidar-" + r.id,
            data: { length: last.n, attributes: { getPosition: { value: last.positions, size: 2 }, getFillColor: { value: last.colors, size: 4, normalized: true } } },
            radiusUnits: "pixels",
            getRadius: viz.pointSize || 2,
            stroked: false,
            filled: true,
            opacity,
          }),
        ],
      });
    };
    const refresh = async () => {
      if (!on || !r.listener) return;
      const b = gmap.getBounds();
      if (!b) return;
      const ne = b.getNorthEast();
      const sw = b.getSouthWest();
      const view = [sw.lng(), sw.lat(), ne.lng(), ne.lat()];
      if (ctl) ctl.abort();
      const mine = (ctl = new AbortController());
      ctx.setLoading(r, true);
      try {
        const budgets = passes(viz.maxPoints || 300000);
        for (let i = 0; i < budgets.length; i++) {
          const res = await fetch(pointsUrl(lidar, view, budgets[i]), { signal: mine.signal });
          if (!res.ok) throw new Error(await res.text());
          const p = parsePoints(await res.arrayBuffer());
          if (mine.signal.aborted) return;
          p.colors = pointColors(p, viz);
          last = p;
          render();
          const more = i < budgets.length - 1;
          if (p.n) ctx.setLegend(r, lidarLegend(viz, r.name, p.head));
          if (ctx.setNote) ctx.setNote(r, p.n ? `${p.n.toLocaleString("en-US")} points${more ? ", loading more" : p.head.thinned ? " (thinned to fit; zoom in for all)" : ""}` : "No lidar points in this view");
          if (!p.n || !p.head.thinned) break; // the preview already has every point
        }
        ctx.setLoading(r, false);
      } catch (e) {
        if (e && e.name === "AbortError") return;
        ctx.setLoading(r, false);
        ctx.fail(r, e);
      }
    };
    r.listener = gmap.addListener("idle", refresh);
    r.overlay = {
      setMap(m) {
        on = !!m;
        overlay.setMap(m);
        if (on) refresh();
        else if (ctl) ctl.abort();
      },
      setOpacity(a) {
        opacity = a;
        render();
      },
      getOpacity: () => opacity,
    };
    if (on) {
      overlay.setMap(gmap);
      await refresh();
    } else {
      ctx.setLoading(r, false);
    }
  },
};
