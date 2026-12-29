// Escape-helper regression tests for web/script.js (run via test_js_helpers.py).
// The helpers are sliced out of the browser script verbatim — script.js is a
// classic script with top-level DOM code, so it cannot be required directly.
// If a marker disappears the harness fails loudly instead of passing empty.
"use strict";
const fs = require("fs");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "..", "web", "js", "script.js"), "utf8");

function slice(fromMarker, toMarker) {
  const a = src.indexOf(fromMarker);
  const b = src.indexOf(toMarker, a);
  if (a < 0 || b < 0) throw new Error(`slice markers not found: ${fromMarker} .. ${toMarker}`);
  return src.slice(a, b);
}

const code = [
  slice("function escapeHtml", "\nconst TAG_CATEGORIES"),
  slice("const _ROMAN_RE", "\nfunction cleanTagDisplay"),
  slice("function cleanTagDisplay", "\nfunction siteLabel"),
  slice("function escJs", "\n// ponytail: focusing"),
].join("\n");

const { escapeHtml, escJs, cleanTagDisplay, displayTagList } =
  eval(code + "\n({escapeHtml, escJs, cleanTagDisplay, displayTagList})");

let failures = 0;
function eq(actual, expected, label) {
  if (actual !== expected) {
    failures++;
    console.error(`FAIL ${label}\n  expected: ${JSON.stringify(expected)}\n  actual:   ${JSON.stringify(actual)}`);
  }
}
function ok(cond, label) {
  if (!cond) { failures++; console.error(`FAIL ${label}`); }
}

// escapeHtml: every HTML-significant char is entity-encoded
eq(escapeHtml(`<a href="x">'&`), "&lt;a href=&quot;x&quot;&gt;&#39;&amp;", "escapeHtml entities");

// escJs: output must be safe inside a single-quoted JS string in an HTML
// attribute — the historical XSS shape is a tag breaking out of f('…')
for (const evil of ["x');alert(1);//", `a"b\\c\nd<e>`, "';fetch('/api/extensions/install')//"]) {
  const attr = `onclick="f('${escJs(evil)}')"`;
  eq(attr.split("'").length - 1, 2, `escJs leaves only the delimiters: ${JSON.stringify(evil)}`);
  ok(!escJs(evil).includes("<"), `escJs encodes <: ${JSON.stringify(evil)}`);
}

eq(escJs(`a"b&c`), "a&quot;b&amp;c", "escJs does not double-escape quote/amp");

// cleanTagDisplay: pretty-printing rules the UI/tests rely on
eq(cleanTagDisplay("hello_world"), "Hello world", "underscores become spaces, first letter capitalized");
eq(cleanTagDisplay(">_<"), ">_<", "emoticon tags keep their form");
eq(cleanTagDisplay("a\\u003Cb"), "A<b", "\\uXXXX escapes decode before display");
eq(cleanTagDisplay("cyberpunk: edgerunners"), "Cyberpunk: Edgerunners", "capitalize after colon");
eq(displayTagList("red_eyes blue_hair", "gelbooru"), "Red eyes, Blue hair", "displayTagList splits and cleans");

if (failures) { console.error(`${failures} JS helper assertion(s) failed`); process.exit(1); }
console.log("js escape helpers: all assertions passed");
