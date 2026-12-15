import { test } from "node:test";
import assert from "node:assert/strict";
import { breakable } from "../../../src/georest/view/static/js/ui/timelapse.js";

const ZWSP = "\u200b";
const NBH = "\u2011"; // non-breaking hyphen

test("breakable: a date and time wraps only before its T, as the date over the time", () => {
  assert.equal(breakable("2021-12-30T15:00Z"), `2021${NBH}12${NBH}30${ZWSP}T15:00Z`);
  assert.equal(breakable("2024-09-27T10:00:00Z"), `2024${NBH}09${NBH}27${ZWSP}T10:00:00Z`);
});

test("breakable: a date alone does not break at its hyphens", () => {
  assert.equal(breakable("2021-12-30"), `2021${NBH}12${NBH}30`);
});

test("breakable: labels that are not dates stay as they are", () => {
  for (const s of ["2019", "June 2020", "Loading 3/24", "1.5 fps", "a-b"]) assert.equal(breakable(s), s);
});
