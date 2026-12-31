---
name: docx-mastery
description: Create, edit, and verify Word documents with native semantic blocks
---

# DOCX

Use `read` to find blocks and `docx` to create, inspect, edit, or export. Do not use text patches or raw XML. For an existing template, edit the original only if requested; otherwise copy it and edit the copy. Keep content and formatting outside the requested changes.

## Tool inputs

| Action | Arguments |
|---|---|
| `create` | `path`, optional `blocks`, `options`, `eastAsiaFont`, `overwrite`. Alternatively, pass `jsonPath` instead of the inline content |
| `export_json` | `path` to a DOCX, optional `overwrite` (defaults to false). Writes a `.json` file with the same stem next to the document |
| `inspect` | `path`, optional `target` (one block ID or an array), `includeMeta`, `includeRaw`, `includeMedia` |
| `edit` | `path`, `ops` (use `[]` for a document-options-only edit), optional `options` |

Use the actual file path. The examples below cover blocks, runs, edits, document settings, and error recovery.

## JSON files

Save a UTF-8 recipe such as `{"blocks":[{"type":"h1","text":"Results"}],"options":{"footer":{"pageNumber":true}}}` to `recipe.json`. Image paths in recipes are resolved from the JSON file's directory and must stay within that directory

```json
{"action":"create","path":"report.docx","jsonPath":"recipe.json"}
```

```json
{"action":"export_json","path":"report.docx"}
```

The export writes `report.json` without changing `report.docx`. It stores the full package, including embedded assets, not just the visible text. Pass `report.json` as `jsonPath` to create a restored DOCX. Do not hand-edit the XML in the export. Use a recipe for authoring or `edit` for targeted changes

## Complete example

**`docx` — create**. Strings are ordinary paragraphs. Creation refuses an existing path by default. Use `overwrite:true` only for an intentional replacement.

```json
{"action":"create","path":"report.docx","overwrite":false,"blocks":[
  {"type":"h1","text":"Results"},
  {"type":"p","runs":[{"text":"Efficiency: ","bold":true},{"latex":"\\eta"}]},
  {"type":"li","list":"ordered","level":0,"text":"Measure the flow"},
  {"type":"caption","label":"Table","number":1,"text":"Measurements","keepNext":true},
  {"type":"table","header":true,"colWidthsPct":[60,40],"cellMargins":{"top":60,"right":100,"bottom":60,"left":100},"cellSpacing":0,"rows":[["Parameter","Value"],[{"margins":{"left":160},"paras":[{"format":{"spaceAfter":0,"lineSpacing":1.15},"runs":[{"latex":"\\eta"}]}]},"80%"]]},
  {"type":"math","latex":"P(A\\mid B)=\\frac{P(A\\cap B)}{P(B)}"},
  {"type":"pageBreak"},
  {"type":"h2","text":"Appendix"}
],"options":{"footer":{"pageNumber":true}}}
```

**`read` — locate targets**. Page by extracted lines, not by physical Word pages. `bN` is the current block ID, not the printed line number.

```json
{"path":"report.docx","offset":0,"limit":20}
```

**`docx` — inspect details**. Without `target`, inspect returns document metadata. Use `includeRaw` or `includeMedia` only for diagnosis. `runs` is authoritative for tracked changes; the compact read marks `[del: old][ins: new]`. A standalone break appears as `pageBreak` and an inline one as `[page break]`. Table previews are partial; even structured table inspection does not reconstruct every cell run or style. Use the source when replacing a rich table. Equation previews show fractions, scripts and radicals. Inspect the formula when notation matters. Hidden text and moves have separate markers. Mixed drawing paragraphs report their drawing count and text. Only use `wholeParagraph:true` with `delete` or `replace` when all of their content should go.

```json
{"action":"inspect","path":"report.docx","target":["b1","b4"],"includeMeta":true}
```

**`docx` — edit**. Batch operations on independent targets. Original IDs stay stable within the batch, but deleted/replaced targets no longer exist and new blocks are not addressable until the next read. Combine changes to one block in one `set`. `replace` and `insert` require nonempty `blocks`. Use `delete` for removal. A formatting-only `set` preserves the original inline markup. Do not combine `text` and `runs`.

```json
{"action":"edit","path":"report.docx","ops":[
  {"op":"set","target":"b1","format":{"align":"justify","spaceAfter":0}},
  {"op":"set","target":"b2","text":"Measure the flow twice"},
  {"op":"replace","target":"b4","blocks":[{"type":"table","header":true,"rows":[["Parameter","Value"],[{"paras":[{"runs":[{"latex":"\\eta"}]}]},"82%"]]}]},
  {"op":"insert","where":"after","target":"b5","blocks":["Values are rounded."]},
  {"op":"delete","target":"b7"}
]}
```

`insert` can also use `before`, `start`, or `end` (omit `target` for the last two). Use one ID for `set`, `replace`, or relative `insert`; `delete` can take an array. Plain `set(text)` is for uniform unstructured text, even with `format`. Formatting alone preserves the original inline XML. `set(runs)` replaces the entire run list, so include existing links, math, notes, or revision metadata you want to keep. It refuses to discard bookmarks, comment anchors, fields, embedded controls, drawings or tracked moves. Use `set.table` to edit selected cells or reshape a regular table. Use `replace` to rebuild a block. In existing files, delete blank paragraphs only if you have verified they are not breaks or deliberate spacing.

**Verify**: read changed blocks and inspect rich content or metadata once. For headers and footers, `inspect` reports the final section's default text and `meta.sectionReferences` lists effective IDs in section order, including inherited references. An edit changes the final section's shared part wherever its ID occurs, not distinct parts. If the text and coverage match, stop. Do not retry the same edit or inspect binary data. If separate parts need changes, report the limitation. Always get fresh IDs before another structural edit. For pagination or visibility, open or render in a compatible editor; package checks alone do not verify layout, field refresh, watermark or revision display.

## Common building blocks

- **Text**: `{"type":"h2","text":"Methods"}` or `{"type":"p","runs":[{"text":"Source","link":"https://example.org"}]}`. Run `size` is in points. Use `font`, `bold`, `italic`, or `color` as needed; default to black. `format.align`, `spaceBefore`, `spaceAfter`, `indentFirstLine`, `keepNext`, `keepLines`, `pageBreakBefore` control a paragraph. Use `0` to clear spacing/indent. Spacing and margins use twips. `{"lineSpacing":1.5}` gives one-and-a-half lines, as does `{"lineRawTwips":360,"lineRule":"auto"}`. For an exact or minimum line height, use `lineRawTwips` with `lineRule:"exact"` or `"atLeast"`. Use `styleId` to match an existing Word style.
- **Lists, tables, captions**: use one `li` per item, with `list:"bullet"` or `"ordered"` and level `0`–`8`. Cells take strings, `{ "text":"..." }`, or `{ "paras":["text",{"runs":[...]}] }`, not bare `runs`. Set `header:true` to mark the first row as a Word header that repeats across pages. `keepNext:true` attaches a caption to the following block; place it immediately before the object and check pagination. Omit `number` for automatic sequencing. An explicit `number` resets the sequence. A `caption` keeps an editable `SEQ` field and adds `. ` before its text unless the text starts with punctuation. Use `font`, `size` (points), and `color` to override inherited text formatting
- **Table cell layout**: `cellMargins:{top,left,bottom,right}` sets default padding for the table. `margins` on a cell overrides only the specified sides. `cellSpacing` is the gap between cells, not padding. These values are non-negative integer twips (20 twips = 1 point). `0` is explicit, and omitted sides inherit. Use `format` on a cell for all its paragraphs and override individual properties in `paras[].format`. Use `spaceBefore`, `spaceAfter`, `lineSpacing` (line-height multiplier) or `lineRawTwips` with `lineRule`, and `indentLeft`, `indentRight`, `indentFirstLine` (negative for a hanging indent).
- **Edit table layout in place**: `{"op":"set","target":"b4","table":{"cellMargins":{"top":0},"cellSpacing":0,"cells":[{"row":1,"column":0,"margins":{"left":160},"format":{"spaceAfter":0}}]}}`. Omitted properties are unchanged. `row` and `column` count from zero, including any header. Use the cell positions in inspected rows, not grid columns covered by a merged cell. `cells[].format` updates every paragraph in the selected cell without replacing its text or runs. Inspect the table to see directly set fields and paragraph settings.
- **Edit selected cell content**: `{"op":"set","target":"b4","table":{"cells":[{"row":1,"column":0,"text":"Updated"},{"row":1,"column":1,"paras":[{"runs":[{"text":"Total: ","bold":true},{"text":"125"}]}]}]}}`. Use `text` for one unstructured paragraph with uniform character formatting, which is kept. Use `paras` to replace the selected cell's paragraphs explicitly, including their formatting and runs. Use `paras:[]` to leave one empty paragraph. Do not combine `text` and `paras`. The cell properties and neighboring cells remain intact unless explicitly edited. Cells containing nested tables or block-level controls cannot have their paragraphs replaced this way.
- **Math**: use `latex` in a run, cell paragraph, or `math` block. JSON requires doubled backslashes. The parser supports a LaTeX subset (fractions, roots, scripts, delimiters, matrices, relations like `\mid` and `\vert`, accents and math alphabets), not custom macros or packages.
- **Images**: `{"type":"image","path":"plot.png","align":"center"}` uses a local file, not base64. Automatic sizing fits the section's text area and preserves aspect ratio. The MIME type must match the file. Supply both `widthPx` and `heightPx` if dimensions cannot be detected. Use `wrap:"inline"` for in-flow pictures or `tight-left`, `through-right`, `square-left`, `topBottom`, `behind` or `front` for floating pictures
- **Sections**: `{"type":"sectionBreak","section":{"marginTop":1800}}` starts a new section on a new page. Its `section` settings apply to the section ending at the break. `options.section` configures the final section (for example `{"orientation":"landscape"}`). Set `section.titlePg:true` on the break that ends a section to hide its default header and footer on its first page. Generated sections share the default header and footer. Use `pageBreak` when only pagination should change
- **TOC**: Prefer `{"type":"toc"}` to cache headings at levels 1–9. For a selected initial display use `{"type":"toc","entries":[{"level":1,"text":"Results"}]}` matching heading text, order and level. Page references use `PAGEREF` fields, not a local layout engine. Cached numbers may be blank until layout. Refresh the entire field in Word (`Ctrl+A`, `F9`) and verify the rendered pages. Automatic entries are rebuilt from the edited headings. Keep all paragraphs of a TOC together and delete them together. Other editors may not refresh fields. Do not type a second TOC or guess page numbers.
- **Notes, comments, revisions**: edits merge nonempty definition arrays by ID. An empty array clears definitions only if no references remain. IDs must be unique. For example, declare `options.footnotes:[{"id":"1","text":"Source note"}]`; anchor with `{"noteRef":{"kind":"footnote","id":"1"}}`. Use `endnotes` with `kind:"endnote"`. LibreOffice may place native endnotes on a dedicated page. Check pagination before delivering and do not silently replace them with footnotes. Declare `options.comments:[{"id":"0","author":"Reviewer","text":"Check"}]`; add `commentIds:["0"]` to the referenced run. For tracked changes, use `{"text":"New text","ins":{"author":"Reviewer"}}` or `del` for removed text.
- **Other options**: `header:{"text":"Project"}`, `footer:{"pageNumber":true}`, `titlePg:true` for a different first page, and `watermark:"DRAFT"`. With `pageNumber:true` a standalone `#` marks the page number. `#123` is literal. For rich header/footer content, use `paras:[{"runs":[{"text":"Project","bold":true}]}]`. For example, `{"action":"edit","path":"report.docx","ops":[],"options":{"titlePg":true,"footer":{"pageNumber":true}}}` enables page numbers without showing the default footer on the first page of a new document. Use a digits-only page-number field unless the user requests extra text. For academic work, follow the supplied template; otherwise use portrait A4, Times New Roman 14 pt, and semantic headings and breaks for title, contents and main sections. Do not guess institutional details.

## Tables: design and structure

- Use `style` (`grid`, `striped`, `minimal`, `academic`) or a template's `styleId`. `look` switches native conditional regions: `header`, `total`, `firstColumn`, `lastColumn`, `bandRows`, `bandColumns`. `headerRows` repeats the leading rows on new pages. Use `rowProperties:{"2":{"cantSplit":true,"height":360,"heightRule":"atLeast"}}` to keep a row together and set its height. Height is in twips
- `layout:"fixed"` uses the width of the containing section by default. `layout:"autoFit"` fits to content unless a preferred `width` is set. Use `width:{"unit":"percent","value":80}` or `{"unit":"twips","value":7200}`. `colWidthsPct` are positive ratios, one per grid column. `colWidthsTwips` are explicit widths when no overall `width` is set. `align` positions the table in the section
- `borders` accepts `top`, `left`, `bottom`, `right`, `insideH`, `insideV`, each with `style` (`single`, `double`, `dotted`, `dashed`, `thick`, `nil`, `none`), `color` (six-digit RGB or `auto`), and `width` (2–96 eighths of a point). Use `style:"nil"` to suppress an edge. Individual cells can set `fill` (RGB or `none`), `vAlign` (`top`, `center`, `bottom`) and `borders`. `set.table` also accepts `rowFormats` and `columnFormats` keyed by zero-based row or cell position. Individual cell edits take precedence over row settings, which take precedence over column settings
- Use `set.table.structure` with `insertRow`, `deleteRow`, `insertColumn`, or `deleteColumn` and `index`. Insertions may include `cells`, one entry per intersecting grid position. Use `null` for blank or merge-covered positions. `{"op":"merge","row":1,"column":0,"rowSpan":2,"colSpan":2}` joins a rectangle and combines the cells' content in the top-left cell. `{"op":"split","row":1,"column":0}` restores separate cells and leaves the content in the top-left. Structural operations run in order, use zero-based grid coordinates and require a regular grid without wrapped rows/cells or legacy horizontal merges. Cell style and content edits run after the structural operations

## Charts: data and formatting

- `{"type":"chart","kind":"line","categories":["Q1","Q2"],"series":[{"name":"Value","values":[10,15]}]}` creates a native chart and embedded workbook. `kind` also accepts `bar`, `area`, `pie`, `doughnut`, `scatter` and `combo`. Each series must have the same number of `values` as categories, including explicit `null` for gaps. `blanks` selects `gap`, `zero` or `span`
- Use `direction:"horizontal"` for bars and `grouping:"stacked"` or `"percentStacked"` for bar, line or area charts. Pie and doughnut use a single series and accept `firstSliceAngle` in degrees (0–360). Doughnut accepts `holeSize` as a percentage (10–90). Scatter uses per-series numeric `xValues` instead of `categories`, with `scatterStyle` set to `marker`, `line`, `lineMarker`, `smooth` or `smoothMarker`. A combo chart includes both `kind:"bar"` and `kind:"line"` series, each optionally specifying `axis:"secondary"`
- Use `palette` with six-digit RGB colors or override a series using `color` and individual points using `pointColors:{"0":"E45756"}`. `lineWidth` is in points. On line and scatter series use `marker:{"symbol":"circle","size":6,"color":"4472C4"}`. Set `legend:false` or `legend:{"position":"right","overlay":false}`. `labels` includes `value`, `category`, `series` and `percent` booleans, `position` and `numberFormat`. `axes` accepts `x`, `y`, `secondaryY` with `title`, `gridlines` and `numberFormat`. Numeric axes also accept `min`, `max`, `majorUnit`. On horizontal bars `x` is still the category axis and `y` is the value axis. Set drawing `widthPx`, `heightPx` and `align` separately
- `{"op":"set","target":"b4","chart":{"title":"Updated","legend":false,"series":[{"name":"Revenue","values":[12,18],"color":"4C78A8"}]}}` changes the existing chart. `series` patches follow the order shown in `inspect`; `{}` skips a series. `set.chart` also accepts `categories`, `labels`, `axes`, `blanks` and drawing size or alignment. To change the number of categories, provide the new categories and matching values for every series. Data edits update the chart caches and the original embedded XLSX. Linked, unbacked or unsupported workbook references are rejected rather than overwritten. Use `replace` to change the chart kind or series topology

## Complete example: styled table and native charts

Create a section-width-relative table and four chart types. The scatter plot uses real numeric X coordinates. The combo plot uses separate value scales for units and percentages

```json
{"action":"create","path":"inventory.docx","overwrite":false,"blocks":[
  {"type":"table","style":"striped","headerRows":1,"align":"center",
   "width":{"unit":"percent","value":80},"colWidthsPct":[70,30],
   "cellMargins":{"top":60,"bottom":60,"left":120,"right":120},
   "borders":{"insideV":{"style":"nil"}},"rows":[["Material","Units"],["Quartz","10"],["Garnet","20"]]},
  {"type":"chart","kind":"bar","title":"Stock by site","direction":"horizontal","grouping":"stacked",
   "categories":["Quartz","Garnet"],"palette":["4C78A8","F58518"],
   "series":[{"name":"North","values":[4,12]},{"name":"South","values":[6,8]}]},
  {"type":"chart","kind":"doughnut","title":"Stock share","holeSize":65,"firstSliceAngle":30,
   "categories":["Quartz","Garnet"],"series":[{"values":[10,20],"pointColors":{"0":"4C78A8","1":"F58518"}}],
   "labels":{"percent":true,"numberFormat":"0%"},"legend":{"position":"right","overlay":false}},
  {"type":"chart","kind":"scatter","title":"Stock by day","scatterStyle":"lineMarker",
   "series":[{"name":"Units","xValues":[1,4,10],"values":[10,null,20],"lineWidth":2,
              "marker":{"symbol":"circle","size":6,"color":"4C78A8"}}],"blanks":"gap",
   "axes":{"x":{"title":"Day","min":0,"majorUnit":5},"y":{"title":"Units","gridlines":true}}},
  {"type":"chart","kind":"combo","title":"Units and share","categories":["Quartz","Garnet"],
   "series":[{"kind":"bar","name":"Units","values":[10,20]},
             {"kind":"line","name":"Share","axis":"secondary","values":[0.33,0.67]}],
   "axes":{"y":{"title":"Units"},"secondaryY":{"title":"Share","min":0,"max":1,"numberFormat":"0%"}},
   "widthPx":480,"heightPx":270,"align":"center"}
]}
```

After reading the current IDs, insert a row, merge its cells, and format the two header rows. In the same call update the combo chart's secondary series and retain its first series. Changes to chart data do not update a separate Word table

```json
{"action":"edit","path":"inventory.docx","ops":[
  {"op":"set","target":"b0","table":{
    "structure":[{"op":"insertRow","index":0,"cells":["Inventory",null]},
                 {"op":"merge","row":0,"column":0,"rowSpan":1,"colSpan":2}],
    "headerRows":2,"rowProperties":{"0":{"cantSplit":true,"height":360,"heightRule":"atLeast"}},
    "rowFormats":{"0":{"fill":"D9EAF7"}},"columnFormats":{"1":{"format":{"align":"right"}}},
    "cells":[{"row":1,"column":1,"text":"Units in stock","vAlign":"center"}]
  }},
  {"op":"set","target":"b4","chart":{
    "title":"Units and verified share","series":[{},{"name":"Verified share","values":[0.33,0.67],"color":"4C78A8"}],
    "legend":{"position":"bottom"},"axes":{"secondaryY":{"majorUnit":0.25}}
  }}
]}
```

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
