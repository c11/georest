// A chart's table in the common download formats. A table set is a list of
// tables, each {title, rows}: rows[0] is the header, cells are strings or
// numbers ("" or null for a gap). A line chart is one table; a Sankey chart
// is one per transition, titled with it. No libraries: Excel's .xlsx is
// written here (a zip of a few XML files, stored without compression).

export const TABLE_FORMATS = [
  { key: "csv", label: "CSV", ext: ".csv", type: "text/csv;charset=utf-8" },
  { key: "tsv", label: "TSV", ext: ".tsv", type: "text/tab-separated-values;charset=utf-8" },
  { key: "xlsx", label: "Excel", ext: ".xlsx", type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" },
  { key: "md", label: "Markdown", ext: ".md", type: "text/markdown;charset=utf-8" },
  { key: "json", label: "JSON", ext: ".json", type: "application/json" },
];

const blank = (v) => v === null || v === undefined || v === "";
const NUMBER = /^-?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i;
// The cell as a number when it reads as one, else null.
function asNumber(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  const s = String(v).trim();
  return NUMBER.test(s) ? Number(s) : null;
}

// CSV (sep ",") or TSV (sep "\t"); tables separated by a blank line.
export function toDelimited(tables, sep) {
  const cell = (v) => {
    const s = blank(v) ? "" : String(v);
    const quote = s.includes(sep) || /[\r\n]/.test(s) || (sep === "," && s.includes('"'));
    return quote ? '"' + s.replace(/"/g, '""') + '"' : s;
  };
  return tables.map((t) => t.rows.map((r) => r.map(cell).join(sep)).join("\n") + "\n").join("\n");
}

// One Markdown table per table, under its title in bold when there are
// several. Columns of numbers are right-aligned; the first column names the
// rows (years, classes) and stays left.
export function toMarkdown(tables) {
  const cell = (v) => (blank(v) ? "" : String(v)).trim().replace(/\|/g, "\\|").replace(/\r?\n/g, " ");
  return tables
    .map((t) => {
      const [head = [], ...body] = t.rows;
      const width = Math.max(head.length, ...body.map((r) => r.length));
      const cols = Array.from({ length: width }, (_, i) => i);
      const numeric = cols.map((i) => i > 0 && body.some((r) => !blank(r[i])) && body.every((r) => blank(r[i]) || asNumber(r[i]) !== null));
      const line = (r) => "| " + cols.map((i) => cell(r[i])).join(" | ") + " |";
      const rule = "| " + cols.map((i) => (numeric[i] ? "---:" : "---")).join(" | ") + " |";
      const table = [line(head), rule].concat(body.map(line)).join("\n") + "\n";
      return tables.length > 1 && t.title ? `**${t.title}**\n\n${table}` : table;
    })
    .join("\n");
}

// One table: a list of rows keyed by the header. Several: [{title, rows}].
// Numbers are numbers, gaps null; an unnamed column is "Class".
export function toJson(tables) {
  const records = (t) => {
    const [head = [], ...body] = t.rows;
    const keys = head.map((h, i) => (blank(h) ? (i === 0 ? "Class" : `Column ${i + 1}`) : String(h).trim()));
    return body.map((r) => {
      const o = {};
      keys.forEach((k, i) => {
        const v = r[i];
        o[k] = blank(v) ? null : asNumber(v) !== null ? asNumber(v) : v;
      });
      return o;
    });
  };
  const out = tables.length === 1 ? records(tables[0]) : tables.map((t) => ({ title: t.title || "", rows: records(t) }));
  return JSON.stringify(out, null, 2) + "\n";
}

// Excel sheet names: no \ / ? * [ ] :, at most 31 characters, unique
// (case aside), never blank.
export function sheetNames(names) {
  const used = new Set();
  return names.map((n, i) => {
    let s = String(n || "").replace(/[\\/?*[\]:]/g, "-").replace(/^'+|'+$/g, "").trim().slice(0, 31);
    if (!s) s = `Sheet${i + 1}`;
    if (used.has(s.toLowerCase())) {
      const tag = ` (${i + 1})`;
      s = s.slice(0, 31 - tag.length) + tag;
    }
    used.add(s.toLowerCase());
    return s;
  });
}

const xml = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "");
function colName(i) {
  let s = "";
  for (let n = i + 1; n > 0; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + ((n - 1) % 26)) + s;
  return s;
}

function sheetXml(rows) {
  const body = rows
    .map((r, ri) => {
      const cells = r
        .map((v, ci) => {
          if (blank(v)) return "";
          const ref = colName(ci) + (ri + 1);
          const n = ri > 0 ? asNumber(v) : null; // the header stays text
          return n !== null ? `<c r="${ref}"><v>${n}</v></c>` : `<c r="${ref}" t="inlineStr"><is><t xml:space="preserve">${xml(v)}</t></is></c>`;
        })
        .join("");
      return `<row r="${ri + 1}">${cells}</row>`;
    })
    .join("");
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>${body}</sheetData></worksheet>`;
}

// The workbook: one sheet per table, named for its title (or, for one
// table, for `name`: the chart).
export function toXlsx(tables, name) {
  const names = sheetNames(tables.length === 1 ? [name] : tables.map((t) => t.title));
  const files = [
    [
      "[Content_Types].xml",
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>` +
        names.map((_, i) => `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`).join("") +
        `</Types>`,
    ],
    [
      "_rels/.rels",
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>`,
    ],
    [
      "xl/workbook.xml",
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>` +
        names.map((n, i) => `<sheet name="${xml(n)}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`).join("") +
        `</sheets></workbook>`,
    ],
    [
      "xl/_rels/workbook.xml.rels",
      `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">` +
        names.map((_, i) => `<Relationship Id="rId${i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`).join("") +
        `</Relationships>`,
    ],
  ].concat(tables.map((t, i) => [`xl/worksheets/sheet${i + 1}.xml`, sheetXml(t.rows)]));
  return zipStored(files.map(([n, s]) => [n, new TextEncoder().encode(s)]));
}

let CRC_TABLE = null;
function crc32(bytes) {
  if (!CRC_TABLE) {
    CRC_TABLE = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      CRC_TABLE[n] = c >>> 0;
    }
  }
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

// A zip of [name, bytes] entries, stored (no compression).
function zipStored(entries) {
  const enc = new TextEncoder();
  const DOS_DATE = (0 << 9) | (1 << 5) | 1; // 1980-01-01
  const locals = [];
  const centrals = [];
  let offset = 0;
  entries.forEach(([name, data]) => {
    const nameBytes = enc.encode(name);
    const crc = crc32(data);
    const local = new Uint8Array(30 + nameBytes.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint16(6, 0x0800, true); // names are UTF-8
    lv.setUint16(8, 0, true);
    lv.setUint16(10, 0, true);
    lv.setUint16(12, DOS_DATE, true);
    lv.setUint32(14, crc, true);
    lv.setUint32(18, data.length, true);
    lv.setUint32(22, data.length, true);
    lv.setUint16(26, nameBytes.length, true);
    local.set(nameBytes, 30);
    const central = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(central.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x0800, true);
    cv.setUint16(14, DOS_DATE, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, data.length, true);
    cv.setUint32(24, data.length, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint32(42, offset, true);
    central.set(nameBytes, 46);
    locals.push(local, data);
    centrals.push(central);
    offset += local.length + data.length;
  });
  const cdSize = centrals.reduce((n, c) => n + c.length, 0);
  const end = new Uint8Array(22);
  const ev = new DataView(end.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(8, entries.length, true);
  ev.setUint16(10, entries.length, true);
  ev.setUint32(12, cdSize, true);
  ev.setUint32(16, offset, true);
  const parts = locals.concat(centrals, [end]);
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let p = 0;
  parts.forEach((part) => {
    out.set(part, p);
    p += part.length;
  });
  return out;
}

// The table set in one format: {data (string or bytes), ext, type}.
export function tableDownload(tables, key, name) {
  const f = TABLE_FORMATS.find((x) => x.key === key) || TABLE_FORMATS[0];
  const data =
    f.key === "tsv" ? toDelimited(tables, "\t") : f.key === "xlsx" ? toXlsx(tables, name) : f.key === "md" ? toMarkdown(tables) : f.key === "json" ? toJson(tables) : toDelimited(tables, ",");
  return { data, ext: f.ext, type: f.type };
}
