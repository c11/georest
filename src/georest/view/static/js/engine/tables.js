// A chart's table in the common download formats. A table set is a list of
// tables, each {title, rows}: rows[0] is the header, cells are strings or
// numbers ("" or null for a gap). A line chart is one table; a Sankey chart
// is one per transition, titled with it. No libraries: Excel's .xlsx is
// written here (a zip of a few XML files, stored without compression).

export const TABLE_FORMATS = [
  { key: "csv", label: "CSV", ext: ".csv", type: "text/csv;charset=utf-8" },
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

// CSV (sep ","); tables separated by a blank line.
export function toDelimited(tables, sep) {
  const cell = (v) => {
    const s = blank(v) ? "" : String(v);
    const quote = s.includes(sep) || /[\r\n]/.test(s) || (sep === "," && s.includes('"'));
    return quote ? '"' + s.replace(/"/g, '""') + '"' : s;
  };
  return tables.map((t) => t.rows.map((r) => r.map(cell).join(sep)).join("\n") + "\n").join("\n");
}

// Digits after the point.
const decimals = (v) => {
  const m = /\.(\d+)/.exec(String(v));
  return m ? m[1].length : 0;
};

// A chart's tables as Markdown to read, raw or rendered: the chart's title
// and a line with what the numbers are (area, years, unit, grid); each table
// under its title; columns padded to line up, numbers right-aligned with the
// same decimals down a column and thousands separators. A transition matrix
// (table.matrix: {from, to}) says which way it reads, and its diagonal (the
// area that stayed in its class) and Total row are in bold.
export function toMarkdownReadable({ title = "", note = "", tables = [] } = {}) {
  const esc = (v) => String(v).trim().replace(/\|/g, "\\|").replace(/\r?\n/g, " ");
  const out = [];
  if (title) out.push(`### ${esc(title)}`, "");
  if (note) out.push(esc(note), "");
  tables.forEach((t) => {
    if (t.matrix) {
      out.push(`**${esc(t.title)}**. Rows: the ${esc(t.matrix.from)} class. Columns: the ${esc(t.matrix.to)} class. In bold: the area that stayed in its class.`, "");
    } else if (tables.length > 1 && t.title) {
      out.push(`**${esc(t.title)}**`, "");
    }
    const [head = [], ...body] = t.rows;
    const width = Math.max(head.length, ...body.map((r) => r.length));
    const cols = Array.from({ length: width }, (_, i) => i);
    const numeric = cols.map((i) => i > 0 && body.some((r) => !blank(r[i])) && body.every((r) => blank(r[i]) || asNumber(r[i]) !== null));
    const places = cols.map((i) => (numeric[i] ? Math.max(0, ...body.map((r) => (blank(r[i]) ? 0 : decimals(r[i])))) : 0));
    const total = (r) => String(r[0]).trim() === "Total";
    const text = (r, ri, i) => {
      const v = r[i];
      if (blank(v)) return "";
      let s;
      if (numeric[i]) {
        const n = asNumber(v);
        s = n === 0 ? "0" : n.toLocaleString("en-US", { minimumFractionDigits: places[i], maximumFractionDigits: places[i] });
      } else {
        s = esc(v);
      }
      const bold = t.matrix && ((i > 0 && i === ri + 1) || (i === 0 && total(r)) || (total(r) && i === width - 1 && String(head[i]).trim() === "Total"));
      return bold ? `**${s}**` : s;
    };
    const cells = [head.map((h) => esc(blank(h) ? "" : h))].concat(body.map((r, ri) => cols.map((i) => text(r, ri, i))));
    const w = cols.map((i) => Math.max(3, ...cells.map((r) => (r[i] || "").length)));
    const line = (r) => "| " + cols.map((i) => (numeric[i] ? (r[i] || "").padStart(w[i]) : (r[i] || "").padEnd(w[i]))).join(" | ") + " |";
    const rule = "| " + cols.map((i) => (numeric[i] ? "-".repeat(w[i] - 1) + ":" : "-".repeat(w[i]))).join(" | ") + " |";
    out.push(line(cells[0]), rule, ...cells.slice(1).map(line), "");
    // a matrix with totals: how much of the area stayed in its class
    const last = body[body.length - 1];
    if (t.matrix && last && total(last) && String(head[width - 1]).trim() === "Total") {
      const whole = asNumber(last[width - 1]);
      const stayed = body.slice(0, -1).reduce((a, r, ri) => a + (asNumber(r[ri + 1]) || 0), 0);
      if (whole) out.push(`Stayed in its class: ${((100 * stayed) / whole).toFixed(1)}% of the area.`, "");
    }
  });
  return out.join("\n");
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

// A chart's table in one format: {data (string or bytes), ext, type}.
// source: {csv() -> tables (the original's CSV table), readable(opts) ->
// {title, note, tables} (real names, matrices with totals unless
// opts.totals is false)}. CSV keeps the original's; Markdown and Excel are
// for reading; JSON is the data, without totals.
export function tableDownload(source, key, name) {
  const f = TABLE_FORMATS.find((x) => x.key === key) || TABLE_FORMATS[0];
  const data =
    f.key === "xlsx"
      ? toXlsx(source.readable().tables, name)
      : f.key === "md"
        ? toMarkdownReadable(source.readable())
        : f.key === "json"
          ? toJson(source.readable({ totals: false }).tables)
          : toDelimited(source.csv(), ",");
  return { data, ext: f.ext, type: f.type };
}
