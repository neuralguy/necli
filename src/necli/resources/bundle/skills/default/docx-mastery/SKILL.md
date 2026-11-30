---
name: docx-mastery
description: Create, edit, and verify Word documents with native semantic blocks
---

# DOCX

Use `read` to find blocks and `docx` to create, inspect, or edit. Do not use text patches or raw XML. For an existing template, edit the original only if requested; otherwise copy it and edit the copy. Keep content and formatting outside the requested changes.

## Tool inputs

| Action | Arguments |
|---|---|
| `create` | `path`, `blocks` (strings or block objects), optional `options`, `overwrite`, `eastAsiaFont` |
| `inspect` | `path`, optional `target` (one block ID or an array), `includeMeta`, `includeRaw`, `includeMedia` |
| `edit` | `path`, `ops` (use `[]` for a document-options-only edit), optional `options` |

Use the actual file path. The examples below cover blocks, runs, edits, document settings, and error recovery.

## Complete example

**`docx` — create**. Strings are ordinary paragraphs. Creation overwrites by default; use `overwrite:false` for a new output.

```json
{"action":"create","path":"report.docx","overwrite":false,"blocks":[
  {"type":"h1","text":"Results"},
  {"type":"p","runs":[{"text":"Efficiency: ","bold":true},{"latex":"\\eta"}]},
  {"type":"li","list":"ordered","level":0,"text":"Measure the flow"},
  {"type":"caption","label":"Table","number":1,"text":"Measurements","keepNext":true},
  {"type":"table","header":true,"colWidthsPct":[60,40],"rows":[["Parameter","Value"],[{"paras":[{"runs":[{"latex":"\\eta"}]}]},"80%"]]},
  {"type":"math","latex":"P(A\\mid B)=\\frac{P(A\\cap B)}{P(B)}"},
  {"type":"pageBreak"},
  {"type":"h2","text":"Appendix"}
],"options":{"footer":{"pageNumber":true}}}
```

**`read` — locate targets**. Page by extracted lines, not by physical Word pages. `bN` is the current block ID, not the printed line number.

```json
{"path":"report.docx","offset":0,"limit":20}
```

**`docx` — inspect details**. Without `target`, inspect returns document metadata. Use `includeRaw` or `includeMedia` only for diagnosis. `runs` is authoritative for tracked changes; the compact read marks `[del: old][ins: new]`. A standalone break appears as `pageBreak` and an inline one as `[page break]`. Table previews are partial; even structured table inspection does not reconstruct every cell run or style. Use the source when replacing a rich table. Equation previews flatten structure; inspect the formula when notation matters.

```json
{"action":"inspect","path":"report.docx","target":["b1","b4"],"includeMeta":true}
```

**`docx` — edit**. Batch operations on independent targets. Original IDs stay stable within the batch, but deleted/replaced targets no longer exist and new blocks are not addressable until the next read. Combine changes to one block in one `set`.

```json
{"action":"edit","path":"report.docx","ops":[
  {"op":"set","target":"b1","format":{"align":"justify","spaceAfter":0}},
  {"op":"set","target":"b2","text":"Measure the flow twice"},
  {"op":"replace","target":"b4","blocks":[{"type":"table","header":true,"rows":[["Parameter","Value"],[{"paras":[{"runs":[{"latex":"\\eta"}]}]},"82%"]]}]},
  {"op":"insert","where":"after","target":"b5","blocks":["Values are rounded."]},
  {"op":"delete","target":"b7"}
]}
```

`insert` can also use `before`, `start`, or `end` (omit `target` for the last two). Use one ID for `set`, `replace`, or relative `insert`; `delete` can take an array. Plain `set(text)` is for uniform unstructured text, even with `format`. Format alone keeps modeled runs. `set(runs)` replaces the entire run list, so include existing links, math, notes, or revision metadata you want to keep. Use `replace` for structural blocks. In existing files, delete blank paragraphs only if you have verified they are not breaks or deliberate spacing.

**Verify**: read changed blocks and inspect rich content or metadata. Always get fresh IDs before another structural edit. For pagination or visibility, open or render in a compatible editor; package checks alone do not verify layout, field refresh, watermark or revision display.

## Common building blocks

- **Text**: `{"type":"h2","text":"Methods"}` or `{"type":"p","runs":[{"text":"Source","link":"https://example.org"}]}`. Run `size` is in points. Use `font`, `bold`, `italic`, or `color` as needed; default to black. `format.align`, `spaceBefore`, `spaceAfter`, `indentFirstLine`, `keepNext`, `keepLines`, `pageBreakBefore` control a paragraph. Use `0` to clear spacing/indent. Spacing and margins use twips; `{"lineSpacing":360,"lineRule":"auto"}` is 1.5 lines. Use `styleId` to match an existing Word style.
- **Lists, tables, captions**: use one `li` per item, with `list:"bullet"` or `"ordered"` and level `0`–`8`. Cells take strings, `{ "text":"..." }`, or `{ "paras":["text",{"runs":[...]}] }`, not bare `runs`. Set `header:true` to mark the first row as a Word header that repeats across pages. `keepNext:true` attaches a caption to the following block; place it immediately before the object and check pagination. A `caption` keeps an editable `SEQ` field and adds `. ` before its text unless the text starts with punctuation. Use `font`, `size` (points), and `color` to override inherited text formatting
- **Math**: use `latex` in a run, cell paragraph, or `math` block. JSON requires doubled backslashes. The parser supports a LaTeX subset (fractions, roots, scripts, delimiters, matrices, relations like `\mid` and `\vert`, accents and math alphabets), not custom macros or packages.
- **Media**: `{"type":"image","path":"plot.png","align":"center"}` uses a local file, not base64. Supply both `widthPx` and `heightPx` if dimensions cannot be detected. `{"type":"chart","kind":"line","categories":["Q1","Q2"],"series":[{"name":"Value","values":[10,15]}]}` embeds editable data and adds a visible legend. Use `widthPx` and `heightPx` to size the chart. Supported chart kinds are `bar`, `line`, `pie`, `area`
- **Sections**: `{"type":"sectionBreak","section":{"marginTop":1800}}` starts a new section on a new page. Its `section` settings apply to the section ending at the break. `options.section` configures the final section (for example `{"orientation":"landscape"}`). Set `section.titlePg:true` on the break that ends a section to hide its default header and footer on its first page. Generated sections share the default header and footer. Use `pageBreak` when only pagination should change
- **TOC**: `{"type":"toc","entries":[{"level":1,"text":"Results"}]}` caches the initial display. Match real heading text and levels. `{"type":"toc"}` has no cached entries and covers levels 1–9. Check for `Auto TOC`; update the entire field in Word (`Ctrl+A`, `F9`) for page numbers. Opening or exporting in another editor may not refresh it. Do not type a second TOC or guess page numbers.
- **Notes, comments, revisions**: declare `options.footnotes:[{"id":"1","text":"Source note"}]`; anchor with `{"noteRef":{"kind":"footnote","id":"1"}}`. Use `endnotes` with `kind:"endnote"`. LibreOffice may place native endnotes on a dedicated page. Check pagination before delivering and do not silently replace them with footnotes. Declare `options.comments:[{"id":"0","author":"Reviewer","text":"Check"}]`; add `commentIds:["0"]` to the referenced run. For tracked changes, use `{"text":"New text","ins":{"author":"Reviewer"}}` or `del` for removed text.
- **Other options**: `header:{"text":"Project"}`, `footer:{"pageNumber":true}`, `titlePg:true` for a different first page, and `watermark:"DRAFT"`. For rich header/footer content, use `paras:[{"runs":[{"text":"Project","bold":true}]}]`. For example, `{"action":"edit","path":"report.docx","ops":[],"options":{"titlePg":true,"footer":{"pageNumber":true}}}` enables page numbers without showing the default footer on the first page of a new document. Use a digits-only page-number field unless the user requests extra text. For academic work, follow the supplied template; otherwise use portrait A4, Times New Roman 14 pt, and semantic headings and breaks for title, contents and main sections. Do not guess institutional details.

## If a call fails

| Error | Next action |
|---|---|
| Invalid JSON | Double LaTeX backslashes and check quotes/brackets. Split a large payload at logical boundaries |
| Target not found | Re-read the edited region, then use the exact current `bN`. Do not use a line number or target a block already removed in the batch |
| `set(text)` is ambiguous | Inspect runs, then send explicit `runs` or `replace`. Do not add `format` to bypass the error |
| Unsupported command or invalid block | Reduce to supported syntax without changing meaning. Try the smallest failing block separately before retrying a large call |
| Image size cannot be detected or file not found | Check the local path and supply both dimensions, or use a supported raster file |
| File already exists | Use a new path, or overwrite only if replacing that file is intended |

A rejected create/edit does not replace the destination. Fix the reported error and retry the batch rather than rebuilding the document or hand-writing OOXML.
