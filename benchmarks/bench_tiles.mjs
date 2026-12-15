// Tile chart and tile time lapse request benchmark: the viewer's own modules,
// old (a git ref, main by default) and new (this tree), run interleaved in a
// real headless browser (Edge or Chrome, through the DevTools protocol)
// against live tile services, each run in a fresh browser profile context
// (empty HTTP cache). Counts every request the page makes to a service, the
// failures, and wall time; checks that old and new give the same chart
// results and the same frames.
//
//   python benchmarks/find_services.py        (finds the services by search)
//   node benchmarks/bench_tiles.mjs [--reps 5] [--only name,name] [--old-ref main] [--out file.json]
//
// Be gentle with public services: the default is 5 runs of each side, one at
// a time.
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "..");
const JS = "src/georest/view/static/js";

const args = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = args.indexOf("--" + name);
  return i > -1 ? args[i + 1] : dflt;
};
const REPS = Number(opt("reps", 5));
const OLD_REF = opt("old-ref", "main");
const ONLY = opt("only", null);
const OUT = opt("out", null);

// ---- the old tree: the ref's static js, as committed ----
function oldTree(ref) {
  const sha = execFileSync("git", ["-C", REPO, "rev-parse", ref], { encoding: "utf8" }).trim();
  const dir = path.join(os.tmpdir(), `georest-bench-${sha.slice(0, 12)}`);
  if (!fs.existsSync(path.join(dir, JS, "engine", "tilechart.js"))) {
    fs.mkdirSync(dir, { recursive: true });
    const tar = path.join(dir, "js.tar");
    execFileSync("git", ["-C", REPO, "archive", "--format=tar", "-o", tar, sha, JS]);
    // relative names: GNU tar reads "C:..." as a remote host
    execFileSync("tar", ["-xf", "js.tar"], { cwd: dir });
    fs.rmSync(tar);
  }
  return { sha, dir: path.join(dir, JS) };
}

// ---- static server: /old/..., /new/..., /bench/... ----
const TYPES = { ".js": "text/javascript", ".mjs": "text/javascript", ".html": "text/html", ".json": "application/json", ".css": "text/css" };
function serve(roots) {
  const server = http.createServer((req, res) => {
    const u = new URL(req.url, "http://x");
    if (u.pathname === "/" || u.pathname === "/index.html") {
      res.writeHead(200, { "content-type": "text/html" });
      return res.end("<!doctype html><meta charset=utf-8><title>bench</title><body></body>");
    }
    const [, top, ...rest] = u.pathname.split("/");
    const root = roots[top];
    if (!root) {
      res.writeHead(404);
      return res.end();
    }
    const file = path.join(root, ...rest.map(decodeURIComponent));
    if (!file.startsWith(root) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404);
      return res.end();
    }
    res.writeHead(200, { "content-type": TYPES[path.extname(file)] || "application/octet-stream", "cache-control": "no-store" });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

// ---- the browser ----
function browserPath() {
  const cands = [
    process.env.BENCH_BROWSER,
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ].filter(Boolean);
  const p = cands.find((c) => fs.existsSync(c));
  if (!p) throw new Error("No Edge or Chrome found; set BENCH_BROWSER.");
  return p;
}

async function launch() {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "georest-bench-profile-"));
  const proc = spawn(browserPath(), ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run",
    "--no-default-browser-check", "--disable-extensions", "--disable-background-timer-throttling", "about:blank"], { stdio: "ignore" });
  const portFile = path.join(profile, "DevToolsActivePort");
  for (let i = 0; i < 200 && !fs.existsSync(portFile); i++) await new Promise((r) => setTimeout(r, 100));
  let txt = "";
  for (let i = 0; i < 50 && txt.split("\n").length < 2; i++) {
    txt = fs.readFileSync(portFile, "utf8");
    await new Promise((r) => setTimeout(r, 50));
  }
  const [port, wsPath] = txt.trim().split("\n");
  const ws = new WebSocket(`ws://127.0.0.1:${port}${wsPath}`);
  await new Promise((res, rej) => ((ws.onopen = res), (ws.onerror = rej)));
  let id = 0;
  const pending = new Map();
  const listeners = new Set();
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
    } else listeners.forEach((fn) => fn(msg));
  };
  const send = (method, params = {}, sessionId) =>
    new Promise((resolve, reject) => {
      const i = ++id;
      pending.set(i, { resolve, reject });
      ws.send(JSON.stringify({ id: i, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
  const close = async () => {
    try {
      await send("Browser.close");
    } catch (e) {
      /* already gone */
    }
    ws.close();
    proc.kill();
    await new Promise((r) => setTimeout(r, 500));
    try {
      fs.rmSync(profile, { recursive: true, force: true });
    } catch (e) {
      /* the browser still holds a file */
    }
  };
  return { send, listeners, close };
}

// one run: a fresh context (empty cache), the page, the scenario; requests
// counted from the network events
async function runOnce(browser, origin, side, fn, spec) {
  const { send, listeners } = browser;
  const { browserContextId } = await send("Target.createBrowserContext", { disposeOnDetach: true });
  const { targetId } = await send("Target.createTarget", { url: "about:blank", browserContextId });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const net = { requests: 0, failed: 0, aborted: 0, status: {}, hosts: {}, protocols: {} };
  const reqs = new Map();
  const on = (msg) => {
    if (msg.sessionId !== sessionId) return;
    const p = msg.params || {};
    if (msg.method === "Network.requestWillBeSent") {
      if (p.request.url.startsWith(origin) || !/^https?:/.test(p.request.url)) return;
      if (p.redirectResponse) return;
      reqs.set(p.requestId, p.request.url);
      net.requests++;
      const h = new URL(p.request.url).host;
      net.hosts[h] = (net.hosts[h] || 0) + 1;
    } else if (msg.method === "Network.responseReceived" && reqs.has(p.requestId)) {
      const s = p.response.status;
      net.status[s] = (net.status[s] || 0) + 1;
      const pr = p.response.protocol || "?";
      net.protocols[pr] = (net.protocols[pr] || 0) + 1;
      if (s >= 400) net.failed++;
    } else if (msg.method === "Network.loadingFailed" && reqs.has(p.requestId)) {
      if (p.canceled || /ABORTED/.test(p.errorText)) net.aborted++;
      else net.failed++;
    }
  };
  listeners.add(on);
  try {
    await send("Network.enable", {}, sessionId);
    await send("Page.enable", {}, sessionId);
    await send("Page.navigate", { url: origin + "/" }, sessionId);
    await new Promise((r) => setTimeout(r, 300));
    const expr = `import(${JSON.stringify(origin + "/bench/bench_page.mjs")}).then((m) => m.${fn}(${JSON.stringify("/" + side)}, ${JSON.stringify(spec)}))`;
    const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true, timeout: 600000 }, sessionId);
    if (r.exceptionDetails) throw new Error((r.exceptionDetails.exception && r.exceptionDetails.exception.description) || r.exceptionDetails.text);
    await new Promise((r) => setTimeout(r, 300));
    return { ...r.result.value, net };
  } finally {
    listeners.delete(on);
    await send("Target.disposeBrowserContext", { browserContextId }).catch(() => {});
  }
}

// ---- scenarios, from the services find_services.py found ----
function scenarios(svc) {
  const out = [];
  const yearOf = (t) => t.slice(0, 4);
  const box = (w, s, e, n) => ({ type: "Polygon", coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] });
  // a polygon that is not a box, so the mask matters
  const pent = (cx, cy, r) => ({ type: "Polygon", coordinates: [[0, 1, 2, 3, 4, 0].map((k) => [cx + r * 1.3 * Math.cos((k * 2 * Math.PI) / 5), cy + r * Math.sin((k * 2 * Math.PI) / 5)])] });
  if (svc.gibs_landcover) {
    const s = svc.gibs_landcover;
    const frames = s.times.map((t) => ({ label: yearOf(t), url: s.template.split("{time}").join(t) }));
    const ys = frames.map((f) => Number(f.label));
    const lo = Math.min(...ys), hi = Math.max(...ys);
    out.push({
      name: "chart: GIBS land cover time lapse, line + Sankey", fn: "runChart",
      check: "chart",
      spec: { name: s.name, kind: "tile.timelapse", frames, viz: { ...s.viz, areaChartParams: { line: true, sankey: true } },
        kinds: ["line", "sankey"], periods: [[lo, lo + 3], [lo + 10, lo + 13], [hi - 3, hi]],
        area: { geojson: pent(-105.5, 39.5, 1.6) }, zoom: 8 },
    });
    // the time lapse: the last 8 frames, a 5 x 4 tile view at zoom 7, then a pan by a view's width
    const last = frames.slice(-8);
    const view = (x0) => ({ z: 7, tiles: [0, 1, 2, 3].flatMap((dy) => [0, 1, 2, 3, 4].map((dx) => ({ x: x0 + dx, y: 47 + dy }))) });
    out.push({
      name: "time lapse: GIBS land cover, 8 frames", fn: "runTimelapse",
      check: "timelapse",
      spec: { name: s.name, frames: last, viz: s.viz, view: view(22), pan: view(27) },
    });
  }
  if (svc.nlcd_wms) {
    const s = svc.nlcd_wms;
    out.push({
      name: "chart: NLCD WMS, line", fn: "runChart", check: "chart",
      spec: { name: s.name, kind: "tile", template: s.template, viz: s.viz, kinds: ["line"], area: { geojson: pent(-104.95, 39.75, 0.16) }, zoom: 12 },
    });
  }
  if (svc.usgs_hydro) {
    const s = svc.usgs_hydro;
    out.push({
      name: "chart: USGS hydro tile cache (XYZ), line", fn: "runChart", check: "chart",
      spec: { name: s.name, kind: "tile", template: s.template, viz: { ...s.viz, maxZoom: 16 }, kinds: ["line"], area: { geojson: box(-105.1, 39.6, -104.8, 39.8) }, zoom: 11 },
    });
  }
  return ONLY ? out.filter((s) => ONLY.split(",").some((k) => s.name.toLowerCase().includes(k.toLowerCase()))) : out;
}

// ---- comparing old and new ----
// numbers to 9 significant digits: the tiles' areas add up in the order the
// tiles arrive, which varies from run to run in the last bits
const round = (v) =>
  typeof v === "number" ? Number(v.toPrecision(9)) : Array.isArray(v) ? v.map(round) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, round(x)])) : v;
function fingerprint(check, r) {
  if (check === "chart") return JSON.stringify(round(r.jobs.map((j) => (j.ok ? { kind: j.kind, results: j.results } : { kind: j.kind, error: j.error }))));
  return JSON.stringify({ frames: r.frames, pan: r.panFrame0 });
}
const exactPrint = (check, r) => (check === "chart" ? JSON.stringify(r.jobs.map((j) => j.results || j.error)) : fingerprint(check, r));

const stats = (xs) => {
  const s = xs.slice().sort((a, b) => a - b);
  const med = s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2;
  return { median: med, min: s[0], max: s[s.length - 1] };
};
const fmt = (st, unit = "") => `${Math.round(st.median)}${unit} (${Math.round(st.min)}-${Math.round(st.max)})`;

function metrics(check, r) {
  if (check === "chart") {
    const m = { "wall ms": r.ms, requests: r.net.requests, failures: r.net.failed, "errors (jobs)": r.jobs.filter((j) => !j.ok).length };
    r.jobs.forEach((j) => (m[`${j.kind} ms`] = j.ms));
    return m;
  }
  const p = r.phases;
  return {
    "first frame ms": p.on.firstFrameMs, "window ms": p.on.windowMs, "on: requests": p.on.requests,
    "all frames ms": p.step.allFramesMs, "step: requests": p.step.requests,
    "revisit: requests": p.revisit.requests,
    "pan first frame ms": p.pan.firstFrameMs, "pan all ms": p.pan.allMs, "pan: requests": p.pan.requests,
    requests: r.net.requests, failures: r.net.failed + r.failed,
  };
}

async function main() {
  const svcFile = path.join(HERE, "services.json");
  if (!fs.existsSync(svcFile)) throw new Error("Run python benchmarks/find_services.py first.");
  const svc = JSON.parse(fs.readFileSync(svcFile, "utf8"));
  const old = oldTree(OLD_REF);
  const server = await serve({ old: old.dir, new: path.join(REPO, JS), bench: HERE });
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await launch();
  const report = { oldRef: OLD_REF, oldSha: old.sha, reps: REPS, scenarios: [] };
  try {
    for (const sc of scenarios(svc)) {
      console.log(`\n== ${sc.name}`);
      const runs = { old: [], new: [] };
      for (let i = 0; i < REPS; i++) {
        // interleaved, alternating which goes first
        const order = i % 2 ? ["new", "old"] : ["old", "new"];
        for (const side of order) {
          const r = await runOnce(browser, origin, side, sc.fn, sc.spec);
          runs[side].push(r);
          const m = metrics(sc.check, r);
          console.log(`  ${side} #${i + 1}: ` + Object.entries(m).map(([k, v]) => `${k}=${Math.round(v)}`).join(" "));
        }
      }
      const prints = { old: runs.old.map((r) => fingerprint(sc.check, r)), new: runs.new.map((r) => fingerprint(sc.check, r)) };
      const same = new Set([...prints.old, ...prints.new]).size === 1;
      const exact = new Set([...runs.old, ...runs.new].map((r) => exactPrint(sc.check, r))).size === 1;
      const table = {};
      Object.keys(metrics(sc.check, runs.old[0])).forEach((k) => {
        table[k] = { old: stats(runs.old.map((r) => metrics(sc.check, r)[k])), new: stats(runs.new.map((r) => metrics(sc.check, r)[k])) };
      });
      console.log(`  protocols: ${JSON.stringify(runs.old[0].net.protocols)}, hosts: ${JSON.stringify(runs.old[0].net.hosts)}`);
      console.log(`  results identical old vs new (9 significant digits): ${same}; bit for bit: ${exact}`);
      if (!same) {
        const distinct = [...new Set([...prints.old, ...prints.new])];
        console.log(`  ${distinct.length} distinct results; old runs: ${prints.old.map((p) => distinct.indexOf(p)).join(",")}; new runs: ${prints.new.map((p) => distinct.indexOf(p)).join(",")}`);
      }
      console.log("  metric | old median (min-max) | new median (min-max)");
      Object.entries(table).forEach(([k, v]) => console.log(`  ${k} | ${fmt(v.old)} | ${fmt(v.new)}`));
      report.scenarios.push({ name: sc.name, same, exact, table, runs });
    }
  } finally {
    await browser.close();
    server.close();
  }
  if (OUT) fs.writeFileSync(OUT, JSON.stringify(report, null, 1));
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
