---
name: docx-rust-mastery
description: Create, parse, edit and verify Word DOCX using Necli's standalone native Rust docx-engine JSON-lines CLI. Use for DOCX work explicitly routed to the Rust engine, including paragraphs, headings, tables, charts, images, formulas, styles, notes and tracked changes. Do not confuse its block protocol with the older Python-backed docx tool.
---

# DOCX Rust Mastery

Use the standalone Rust binary **`docx-engine`**. This is **not** Necli's older `docx(action="...")` tool. The Python `docx-mastery` skill is a useful design reference, **not** an API specification for this binary. The Rust engine runs without the Python DOCX implementation.

## Non-negotiable rules

1. **Read before editing.** Use Rust `parse` and current `docxIndex` values. `bN` labels are display IDs; `save` uses numerical `docxIndex`, not `target:"bN"`.
2. **Never patch a `.docx` as plain text** or rewrite raw OOXML to implement an ordinary semantic change. A DOCX is an OOXML ZIP package. Leave existing unknown parts and untouched blocks alone.
3. **Preserve templates.** For an existing document, emit `{ "kind":"original", "docxIndex": N }` for each unchanged visible block, in order. This preserves its source XML. The engine carries original section properties separately; do **not** copy hidden `sectPr` blocks into `save`.
4. **A save is a complete block sequence, not a targeted edit.** Unlike the Python tool's `edit` operations, Rust `save` expects the final ordered `blocks` list. Omitting a visible block deletes it. Do not send a partial block list while thinking you are changing only a paragraph.
5. **Save to a distinct `out` path** for edits and check `ok:true`; this engine currently uses a normal file write, not the PPTX Rust engine's atomic rename. Keep the original until the new DOCX is verified. `overwrite:false` is **not implemented** by the Rust CLI.
6. **Use the exact Rust model.** `kind:"generated"` wraps `block.type:"paragraph"|"heading"|"listItem"|"table"`. Plain Python skill types `p`, `h1`, `li`, or bare string blocks do **not** work here.
7. **Preserve rich formatting.** Editing a paragraph with multiple runs, hyperlinks, formulas, notes, revisions or content controls requires retaining the relevant parsed properties; replacing it with a plain `{text:...}` can lose formatting.
8. **For images, pass actual media bytes in `image.base64`.** There is currently no native `image_path` field in `save`. Encode a local image in the shell or tooling without pasting large base64 blobs into chat. Supply `mime`, `widthPx` and `heightPx`.
9. **Render and visually inspect finished pages** using an available LibreOffice/PDF renderer if layout matters. `docx-engine` itself has no `renderPng`, `renderPdf`, `validate` or screenshot command. ZIP/XML checks alone cannot detect clipping and page-layout failures.
10. **Do not claim perfect parity.** This Rust implementation covers the original JSON-lines CLI surface and many rich features; arbitrary OOXML, unusual math, chart details, multi-section layouts and Microsoft Word rendering are not guaranteed identical.

## Locate and build

In the Necli source tree:

```bash
cd /path/to/necli/docx-engine-rs
cargo build --release
DOCX_ENGINE="$PWD/target/release/docx-engine"
test -x "$DOCX_ENGINE"
```

The executable reads **one JSON request per stdin line** and emits **one JSON response per line**. Use a persistent JSONL stream for many commands or the simple examples below. For large JSON, write a temporary request file and pipe it to the binary instead of embedding enormous escaped strings in the shell.

```bash
printf '%s\n' '{"cmd":"parse","path":"/path/to/report.docx"}' | "$DOCX_ENGINE" > /tmp/report-model.json
```

Check `ok:true` on every response. A successful `save` means the file was written, **not** that pagination or every external Word feature has been validated.

## Workflow: create a document

**`new` creates a blank DOCX only. It does not accept paragraph content.** Populate with a subsequent `save` call. Use a new output path for each stage:

```json
{"cmd":"new","out":"/path/to/blank.docx"}
```

```json
{
  "cmd":"save", "path":"/path/to/blank.docx", "out":"/path/to/report.docx",
  "blocks":[
    {"kind":"generated","block":{"type":"heading","level":1,"text":"Quarterly report"}},
    {"kind":"generated","block":{"type":"paragraph","runs":[
      {"text":"Revenue increased by "},{"text":"18%","bold":true,"color":"1765A6"}
    ],"format":{"align":"justify","spaceAfter":120}}},
    {"kind":"generated","block":{"type":"paragraph","text":"Further analysis follows."}}
  ]
}
```

The first `save` **replaces** the blank source paragraph with those three generated blocks, while keeping package-level assets, styles and section settings. A semantic `heading` uses `level` 1–9 (or an existing `styleId`). Do not use `type:"h1"`.

## Workflow: inspect and edit an existing document

Read and **summarize locally**; for long documents, avoid printing the entire JSON model into the agent's context:

```json
{"cmd":"parse","path":"/path/to/template.docx"}
```

The response includes `blocks` with `id` (e.g. `b7`), `docxIndex`, `type`, `text`, `runs`, `format`, `hidden`, and often `originalXml`. It also includes metadata for styles, numbering, section properties, header/footer, comments, notes, protection and themes. The `hidden:true` section-properties block must not be included in the visible `save` sequence.

To update a three-block document while retaining two unaffected blocks:

```json
{
  "cmd":"save", "path":"/path/to/template.docx", "out":"/path/to/template-edited.docx",
  "blocks":[
    {"kind":"original","docxIndex":0},
    {"kind":"generated","block":{"type":"paragraph","runs":[
      {"text":"New text, "},{"text":"still emphasized","bold":true}
    ]}},
    {"kind":"original","docxIndex":2}
  ]
}
```

**Important:** These indices are examples, not guaranteed indices in another file. Use the **actual** `docxIndex` from the latest parse. To insert a block, put a new generated entry between existing entries. To delete, omit that visible entry. To reorder, reorder the entries deliberately. To edit one paragraph, replace only its one `{kind:"original"}` wrapper with an appropriate `{kind:"generated"}` wrapper and retain every other visible block.

**For a 100-page document**, assemble the final block list from the local `parse` output using a file-based JSON transformation, without copying all paragraphs into the prompt. A standard-library JSON script may be used to construct the request; the document parser and serializer must remain the Rust binary. Never reconstruct unrelated rich blocks from plain `text` if `original` can preserve them.

To read exact original XML of a *single* block for debugging only:

```json
{"cmd":"blockXml","path":"/path/to/template.docx","index":7}
```

Do not use `blockXml` as permission to hand-edit raw XML. It is a diagnostic operation.

## Supported block contracts

### Paragraph, rich runs and links

```json
{"kind":"generated","block":{"type":"paragraph","runs":[
  {"text":"Normal text, "},
  {"text":"bold text","bold":true,"sizeHalfPoints":28,"font":"Arial"},
  {"text":" and a website","link":"https://example.com","underline":true}
],"format":{"align":"left","lineSpacing":1.2,"spaceAfter":120}}}
```

`sizeHalfPoints` is in **half-points** (28 = 14 pt), unlike the Python skill's run `size` in points. Useful run fields include `bold`, `italic`, `underline`, `strike`, `color` (hex **without** `#`), `font`, `sizeHalfPoints`, `highlight`, `vertAlign`, `link`, `charSpacingTwips`, `charScalePct`, `styleId`, `noteRef`, `commentIds`, `ins`/`del`, `ruby` and `math.omml`. Do not invent raw Python aliases such as `size:14` or `latex:"..."` inside a Rust `save` run. Use `run.math.omml` for equations.

Paragraph `format` uses `align`, `lineSpacing` (ratio; 1.5 = 150%), `lineRawTwips`, `lineRule`, `spaceBefore`, `spaceAfter`, `indentLeft`, `indentRight`, `indentFirstLine`, `keepNext`, `keepLines`, `pageBreakBefore`, `widowControl`, `shadingFill`, `tabStops`. Spacing and indents are normally in twips (1 pt = 20 twips). Use direct formatting only when needed; rely on styles where possible.

### Headings, lists and page breaks

```json
{"kind":"generated","block":{"type":"heading","level":2,"text":"Findings"}}
{"kind":"generated","block":{"type":"listItem","list":{"numId":"1","ilvl":0},"text":"First item"}}
{"kind":"generated","block":{"type":"listItem","list":{"numId":"2","ilvl":0},"text":"First numbered step"}}
{"kind":"generated","block":{"type":"paragraph","runs":[{"text":"\f"}]}}
```

For numbered/bulleted lists, inspect `parse.numbering` and reuse a valid `numId`. The default blank template typically provides bullet `1` and ordered `2`, but other files may not. A page break uses a form-feed character (`\f`) within a run; `type:"pageBreak"` is not a Rust `save` block type. For a new section/page layout use the `options.section` fields when appropriate.

### Tables

```json
{"kind":"generated","block":{"type":"table","table":{
  "colWidthsTwips":[2400,3600],
  "rows":[
    [{"text":"Metric","bold":true,"fill":"DAE8F6"},{"text":"Value","bold":true}],
    [{"text":"Revenue"},{"text":"$4.2M"}],
    [{"text":"Details"},{"paras":[{"runs":[{"text":"12","bold":true},{"text":" items"}]}]}]
  ]
}}}
```

Every table cell must be an **object** (`{"text":"..."}`, `{"paras":[...]}`, etc.), not a bare string. A table with unrecognized cell keys or malformed run lists may fail. For horizontal merges use a cell `colSpan` and ensure the remaining cells fit the intended column count. `colWidthsTwips` or `colWidthsPct` are optional; keep the number of columns manageable. The separate `cmd:"table"` helper only returns **XML for an empty table**, it does **not** insert a table into the DOCX.

### Equations and LaTeX → Word OMML

Compile LaTeX before saving:

```json
{"cmd":"latex2omml","latex":"\\frac{a}{b}=c"}
```

The result contains `omml` and `mathml`. Place the exact returned `omml` string in a generated run:

```json
{"kind":"generated","block":{"type":"paragraph","runs":[
  {"text":"Ratio: "},{"math":{"omml":"<m:f>...actual returned OMML...</m:f>"}}
]}}
```

The ellipsis is a placeholder in this illustration: **never literally save it**. Transfer the complete `omml` returned by `latex2omml`. Native OMML remains editable in Word. Supported commands cover fractions, roots, scripts, Greek letters, operators, matrices, accents and many symbols, but not arbitrary LaTeX packages or user-defined macros. Verify complicated formulas in a rendered document and reduce unsupported LaTeX to the supported subset rather than silently changing mathematical meaning.

### Images and editable charts

```json
{"kind":"image","image":{"mime":"image/png","base64":"...real image bytes...",
 "widthPx":640,"heightPx":360,"align":"center","wrap":"inline"}}
```

Use image bytes obtained from a local file; do not invent base64. Supported MIME types are PNG, JPEG, GIF, BMP, TIFF, EMF, WMF, SVG and WebP. `wrap` supports `inline`, `square`, `tight`, `topBottom`, `behind`, `front` and specified left/right variants. Avoid distorting aspect ratios and check layout for anchored floating images.

```json
{"kind":"chart","chart":{"kind":"bar","title":"Quarterly revenue",
 "categories":["Q1","Q2","Q3"],
 "series":[{"name":"Revenue","values":[10,15,22]}]}}
```

Native chart kinds: `line`, `bar`, `area`, `pie`. The engine generates a Word chart and its linked XLSX workbook. `cmd:"patchChart"` edits **chart XML supplied as a string**; it does not search the document for a chart or save its changes automatically. For complex visualizations, create a high-resolution picture and embed it.

## Document-wide options

For `save`, a top-level `options` object can change document properties. Examples:

```json
{
  "cmd":"save","path":"/path/to/source.docx","out":"/path/to/out.docx",
  "blocks":[{"kind":"original","docxIndex":0}],
  "options":{
    "header":{"text":"Internal report"},
    "footer":{"pageNumber":true},
    "section":{"orientation":"landscape"},
    "titlePg":true
  }
}
```

That one-block example is **only** valid for a document whose only visible block has `docxIndex:0`. For any other document, retain **all** unchanged visible blocks. Common supported keys include `header`, `footer`, `headerFirst`, `footerFirst`, `headerEven`, `footerEven`, `section`, `titlePg`, `evenAndOddHeaders`, `watermark`, `pageColor`, `comments`, `footnotes`, `endnotes`, `numbering`, `sources`, `styleUpserts`, `themeFonts`, `themeColors`, `protection`, `pgNumType`, `savedAt`. Inspect existing metadata before changing global state. Unsupported option names produce an error rather than being ignored.

For comment or footnote anchors, use run fields such as `commentIds:["1"]` or `noteRef:{"kind":"footnote","id":"1"}` and ensure matching `options.comments` / `options.footnotes` exist. Preserve all existing comment or note metadata if editing around it. Tracked changes use `ins` and `del` run metadata. Protection hashes can be produced with `cmd:"hashPassword"`; treat passwords and resulting hashes as sensitive.

## Verify, render and recover

1. `parse` the **saved output**. Check `ok:true`, block count/order, text, runs, table models, references, comment/note counts and document options. Do not trust a successful `save` without a round-trip check for structural edits.
2. Check ZIP integrity and XML parseability (e.g. ZIP `testzip()` plus XML parser on `.xml`/`.rels`). On rich image/chart/note edits, check that referenced `word/media`, `word/charts`, `word/footnotes.xml`, etc. exist.
3. For real page layout, use an external renderer such as LibreOffice headless to export PDF, then inspect rendered pages. If rendering cannot be performed, say the visual layout was **not** verified. The engine does not render DOCX pages itself.
4. Confirm the original source file is unchanged when editing a copy; keep the copy until it passes checks. If a save reports an error, do not assume a partially written destination is usable.
5. For an existing document that must be edited in place, first save to a sibling `.docx`, verify it and then move into place only with user authorization and a backup.

Useful diagnostic commands:

```json
{"cmd":"toc","entries":[{"level":1,"text":"Introduction","pageNo":"1"}]}
{"cmd":"caption","label":"Figure","number":1,"text":"Architecture"}
{"cmd":"table","rows":3,"cols":2,"headerRow":true}
{"cmd":"textbox"}
{"cmd":"wordart","text":"Project name"}
{"cmd":"hashPassword","password":"...","spinCount":100000}
```

These are generators/utilities that return XML or hashes; they are **not** direct DOCX mutation commands. Do not mistake output XML for a semantic `save` block. `blockXml` also returns XML and should be used only for inspection.

## Authoring quality

- Respect supplied templates, headings, terminology and original wording. Do not "correct" content without permission.
- Use real Word heading styles and consistent hierarchy; avoid fake headings made only from bold text.
- Keep body text black unless another palette is requested. Use clear typography and sensible margins, not formatting on every run.
- Tables should be truly tabular, with legible column widths, headers and non-overlapping text.
- Never replace editable equations with an image unless unavoidable or requested. Use the Rust LaTeX-to-OMML pipeline.
- For reports with contents, use actual TOC fields/structures rather than manually typed dots and invented page numbers. After opening in Word, fields may need an update (`Ctrl+A`, `F9`).
- When the user asks for citations, sources, notes or revisions, use the appropriate semantic fields and verify their OOXML parts after saving.

## Rust / Python differences that must not be missed

| Concept | Older Python `docx` tool | Native Rust CLI |
|---|---|---|
| Create with content | `action:"create", blocks:[...]` | `cmd:"new"` then `cmd:"save"` |
| Targeted edit | `action:"edit", ops:[set/replace/insert/delete]` | `cmd:"save", blocks:[...]` final document sequence |
| Read/inspect | Compact `read`, targeted `inspect` | Full `cmd:"parse"`, single-block `blockXml` |
| Preserve unchanged | Python edits by `bN` | `{kind:"original",docxIndex:N}` for each unchanged visible block |
| Heading/list | `h1`, `li` | `type:"heading"`, `type:"listItem"` wrapped in `kind:"generated"` |
| Text size | `size` (points) | `sizeHalfPoints` (half-points) |
| Math | Run `latex`, `type:"math"` | `latex2omml` then run `math.omml` |
| Image | `path`, engine reads file | `mime`, `base64`, `widthPx`, `heightPx` |
| Chart | `type:"chart"` | `{kind:"chart",chart:{...}}` |
| Visual QA | External renderer needed | External renderer needed |

**Do not route requests to the Python-backed `docx` tool while claiming that Rust did the work.** The reference Python skill is not a substitute for the Rust command protocol.

## Completion checklist

- [ ] Ran the actual Rust binary and checked response fields.
- [ ] Based edits on parsed `docxIndex` values, not guessed `bN` targets.
- [ ] Included every unchanged visible block as `kind:"original"` in the final sequence.
- [ ] Did not include hidden section-property blocks explicitly.
- [ ] Preserved complex runs, notes, links, revisions and tables when present.
- [ ] Confirmed image MIME, dimensions and actual media bytes.
- [ ] Reparsed the saved document; verified contents and metadata.
- [ ] Verified package integrity and, for visual work, rendered and inspected pages.
- [ ] Kept the original document safe and provided only the requested output.

**Core method: parse → compose a complete block sequence → save a new file → reparse → render/verify.**
