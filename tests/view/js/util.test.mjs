import { test } from "node:test";
import assert from "node:assert/strict";
import { escapeText, formatLength, formatArea, requestToken } from "../../../src/georest/view/static/js/util.js";

test("formatLength", () => {
  assert.equal(formatLength(4820, "metric"), "4.82 km");
  assert.equal(formatLength(4820, "imperial"), "3.00 mi");
});

test("formatArea", () => {
  assert.equal(formatArea(4120000, "metric", "area"), "412 ha");
  assert.equal(formatArea(4120000, "imperial", "area"), "1,018 acres");
  assert.equal(formatArea(1030000, "metric", "pct", 4120000), "25.0%");
});

test("escapeText removes angle brackets and quotes", () => {
  const out = escapeText('<b>"x"</b>');
  assert.ok(!out.includes("<"));
  assert.ok(!out.includes(">"));
  assert.ok(!out.includes('"'));
});

test("requestToken: newer token invalidates older", () => {
  const a = requestToken();
  assert.equal(a.isCurrent(), true);
  const b = requestToken();
  assert.equal(a.isCurrent(), false);
  assert.equal(b.isCurrent(), true);
  assert.notEqual(a.id, b.id);
});

// Download file names: safe on Windows, macOS and Linux, and still readable.
test("safeFileName keeps a plain name and its extension", async () => {
  const { safeFileName } = await import("../../../src/georest/view/static/js/util.js");
  assert.equal(safeFileName("NLCD 2021 (WMS) Larimer (30m).csv"), "NLCD 2021 (WMS) Larimer (30m).csv");
});

test("safeFileName turns a list of areas into a name with no commas", async () => {
  const { safeFileName } = await import("../../../src/georest/view/static/js/util.js");
  assert.equal(safeFileName("NLCD 2021 (WMS) Larimer, Jackson, Routt (30m).png"), "NLCD 2021 (WMS) Larimer - Jackson - Routt (30m).png");
});

test("safeFileName drops characters no operating system allows", async () => {
  const { safeFileName } = await import("../../../src/georest/view/static/js/util.js");
  const out = safeFileName('a/b\c:d*e?f"g<h>i|j\tk\u0000l.csv');
  assert.ok(!/[,/\:*?"<>|\u0000-\u001f]/.test(out), out);
  assert.ok(out.endsWith(".csv"), out);
  assert.match(out, /^a.*l\.csv$/);
});

test("safeFileName trims trailing dots and spaces, and names a reserved or empty name", async () => {
  const { safeFileName } = await import("../../../src/georest/view/static/js/util.js");
  assert.equal(safeFileName("Elevation .. "), "Elevation");
  assert.equal(safeFileName("Elevation. .png"), "Elevation.png");
  assert.equal(safeFileName(" ,., .csv"), "download.csv");
  assert.equal(safeFileName("CON.csv"), "CON_.csv");
  assert.equal(safeFileName("nul"), "nul_");
});

test("safeFileName shortens a very long name, keeping its start, end and extension", async () => {
  const { safeFileName } = await import("../../../src/georest/view/static/js/util.js");
  const counties = Array.from({ length: 64 }, (_, i) => "County " + i).join(", ");
  const out = safeFileName(`NLCD 2021 (WMS) ${counties} (30m).csv`);
  assert.ok(new TextEncoder().encode(out).length <= 150, String(out.length));
  assert.ok(out.startsWith("NLCD 2021 (WMS) County 0 - County 1"), out);
  assert.ok(out.endsWith("(30m).csv"), out);
  assert.ok(!/[,/\:*?"<>|]/.test(out), out);
  // characters outside ASCII are counted in bytes and never split
  const wide = safeFileName("é".repeat(400) + ".png");
  assert.ok(new TextEncoder().encode(wide).length <= 150);
  assert.ok(!wide.includes("�"));
});

// Every download goes through downloadUrl or the output pane's download: both
// write safe names.
test("downloadUrl saves under a safe file name", async () => {
  const { downloadUrl } = await import("../../../src/georest/view/static/js/charts/theme.js");
  const made = [];
  const prev = globalThis.document;
  globalThis.document = {
    createElement: () => {
      const a = { click() {}, remove() {} };
      made.push(a);
      return a;
    },
    body: { appendChild() {} },
  };
  try {
    downloadUrl("data:,", "NLCD 2021 (WMS) Larimer, Jackson (30m).png");
  } finally {
    globalThis.document = prev;
  }
  assert.equal(made[0].download, "NLCD 2021 (WMS) Larimer - Jackson (30m).png");
});

test("a chart over several selected areas is downloaded under a name with no commas", async () => {
  const { chartFileName } = await import("../../../src/georest/view/static/js/ui/output.js");
  const name = chartFileName({ data: { layerName: "NLCD 2021 (WMS)", areaLabel: "Larimer, Jackson, Arapaho and Roosevelt National Forests", nominalScale: 30 } });
  assert.equal(name, "NLCD 2021 (WMS) Larimer - Jackson - Arapaho and Roosevelt National Forests (30m)");
});
