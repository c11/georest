// A chart's table in every download format (engine/tables.js), and the area
// charts' table (areachart.js chartTable) that feeds them.
import { test } from "node:test";
import assert from "node:assert/strict";
import zlib from "node:zlib";
import { TABLE_FORMATS, toDelimited, toJson, toXlsx, sheetNames } from "../../../src/georest/view/static/js/engine/tables.js";
import { unzipEntries } from "./_unzip.mjs";

const one = [{ title: "", rows: [["Year", "Trees", "Grass|Forb"], ["2015", "41.25", "12.5"], ["2016", "", "13"]] }];
const two = [
  { title: "2016-2018 → 2020-2022", rows: [["", "Trees 2020-2022 ", "Grass 2020-2022 "], ["Trees 2016-2018", 10, 2], ["Grass 2016-2018", 1, 30]] },
  { title: "2020-2022 → 2023-2024", rows: [["", "Trees 2023-2024 "], ["Trees 2020-2022", 9]] },
];

test("the formats offered: CSV, Excel, Markdown and JSON", () => {
  assert.deepEqual(TABLE_FORMATS.map((f) => [f.key, f.label, f.ext]), [
    ["csv", "CSV", ".csv"],
    ["xlsx", "Excel", ".xlsx"],
    ["md", "Markdown", ".md"],
    ["json", "JSON", ".json"],
  ]);
});

test("CSV: quoted where needed, a blank line between tables", () => {
  assert.equal(toDelimited(one, ","), 'Year,Trees,Grass|Forb\n2015,41.25,12.5\n2016,,13\n');
  assert.equal(toDelimited([{ rows: [["a,b", 'say "hi"', "x\ty"]] }], "\t"), 'a,b\tsay "hi"\t"x\ty"\n');
  assert.equal(toDelimited(two, ","), ",Trees 2020-2022 ,Grass 2020-2022 \nTrees 2016-2018,10,2\nGrass 2016-2018,1,30\n\n,Trees 2023-2024 \nTrees 2020-2022,9\n");
});

test("JSON: one table is a list of rows; several are titled; numbers are numbers", () => {
  assert.deepEqual(JSON.parse(toJson(one)), [
    { Year: 2015, Trees: 41.25, "Grass|Forb": 12.5 },
    { Year: 2016, Trees: null, "Grass|Forb": 13 },
  ]);
  const j = JSON.parse(toJson(two));
  assert.equal(j.length, 2);
  assert.equal(j[0].title, "2016-2018 → 2020-2022");
  assert.deepEqual(j[0].rows[0], { Class: "Trees 2016-2018", "Trees 2020-2022": 10, "Grass 2020-2022": 2 });
});

test("Excel: sheet names are legal, unique and at most 31 characters", () => {
  assert.deepEqual(sheetNames(["LCMS: Land/Cover [v2]*?", "", "x".repeat(40), "x".repeat(40)]), [
    "LCMS- Land-Cover -v2---",
    "Sheet2",
    "x".repeat(31),
    "x".repeat(27) + " (4)",
  ]);
});

test("Excel: a valid zip of an xlsx workbook, one sheet per table, numbers as numbers", () => {
  const bytes = toXlsx(two, "LCMS transitions");
  assert.ok(bytes instanceof Uint8Array);
  const files = unzipEntries(bytes);
  assert.deepEqual(Object.keys(files).sort(), [
    "[Content_Types].xml",
    "_rels/.rels",
    "xl/_rels/workbook.xml.rels",
    "xl/workbook.xml",
    "xl/worksheets/sheet1.xml",
    "xl/worksheets/sheet2.xml",
  ]);
  // every entry's checksum is right
  Object.values(files).forEach((f) => assert.equal(f.crc, zlib.crc32(Buffer.from(f.data)) >>> 0));
  const text = (n) => new TextDecoder().decode(files[n].data);
  assert.match(text("xl/workbook.xml"), /<sheet name="2016-2018 → 2020-2022" sheetId="1" r:id="rId1"\/>/);
  const s1 = text("xl/worksheets/sheet1.xml");
  assert.match(s1, /<c r="B2"><v>10<\/v><\/c>/);
  assert.match(s1, /<c r="A2" t="inlineStr"><is><t xml:space="preserve">Trees 2016-2018<\/t><\/is><\/c>/);
  // one table: the sheet is named for the chart
  assert.match(new TextDecoder().decode(unzipEntries(toXlsx(one, "NLCD <2021>"))["xl/workbook.xml"].data), /<sheet name="NLCD &lt;2021&gt;"/);
  // a blank cell is left out
  assert.doesNotMatch(new TextDecoder().decode(unzipEntries(toXlsx(one, "t"))["xl/worksheets/sheet1.xml"].data), /r="B3"/);
});

// ---- readable Markdown ----
import { toMarkdownReadable } from "../../../src/georest/view/static/js/engine/tables.js";

test("readable Markdown: a heading, the note, and columns that line up", () => {
  const md = toMarkdownReadable({
    title: "LCMS over time", note: "Boulder County, 2015-2016, % of area, 30 m grid",
    tables: [{ title: "", rows: [["Year", "Trees", "Grass/Forb/Herb"], ["2015", "57.93", "1234.5"], ["2016", "57.2", ""]] }],
  });
  const lines = md.split("\n");
  assert.equal(lines[0], "### LCMS over time");
  assert.equal(lines[2], "Boulder County, 2015-2016, % of area, 30 m grid");
  const table = lines.filter((l) => l.startsWith("|"));
  assert.deepEqual(table, [
    "| Year | Trees | Grass/Forb/Herb |",
    "| ---- | ----: | --------------: |",
    "| 2015 | 57.93 |         1,234.5 |",
    "| 2016 | 57.20 |                 |",
  ]);
});

test("readable Markdown: a matrix's diagonal is bold, its totals bold, its sense explained", () => {
  const md = toMarkdownReadable({
    title: "LCMS transitions", note: "",
    tables: [{ title: "2016-2018 to 2020-2022", matrix: { from: "2016-2018", to: "2020-2022" },
      rows: [["From", "Trees", "Grass", "Total"], ["Trees", 50.5, 2, 52.5], ["Grass", 0, 47.5, 47.5], ["Total", 50.5, 49.5, 100]] }],
  });
  assert.match(md, /\*\*2016-2018 to 2020-2022\*\*\. Rows: the 2016-2018 class\. Columns: the 2020-2022 class\. In bold: the area that stayed in its class\./);
  const table = md.split("\n").filter((l) => l.startsWith("|"));
  assert.deepEqual(table, [
    "| From      |    Trees |    Grass |     Total |",
    "| --------- | -------: | -------: | --------: |",
    "| Trees     | **50.5** |      2.0 |      52.5 |",
    "| Grass     |        0 | **47.5** |      47.5 |",
    "| **Total** |     50.5 |     49.5 | **100.0** |",
  ]);
  // how much stayed: the diagonal over the whole
  assert.match(md, /\nStayed in its class: 98\.0% of the area\.\n/);
});
