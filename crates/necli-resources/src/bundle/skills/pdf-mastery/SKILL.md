---
name: pdf-mastery
description: Read, search, measure, lay out, annotate, fill, assemble, redact and verify PDF documents with the native PDF tool
---

# PDF

Use `read` for a quick text view and `pdf` for the actions below. Numbers for pages, images and annotations start at **1**. Use a separate output. Existing files require `overwrite:true`, including an edit without `out`, which replaces the input. Never overwrite an original unless asked. Reinspect after edits that change numbering or object IDs

Coordinates are **points** (72 per inch) from the top left of the visible page after cropping, rotation and UserUnit scaling. A `region` uses `{x,y,width,height}`. Returned `bbox` arrays are `[left,top,right,bottom]`. Image cropping uses source pixels, not points

## Read and search

```json
{"action":"inspect","path":"report.pdf","pages":[1,3],"details":true}
```

Inspect metadata, forms, bookmarks, named destination count, attachments, tags, signatures, page labels, annotations, size, rotation, fonts and visible raster images in painting order. `details` adds XMP values, user units and image positions, transforms and PDF object IDs. Omit `pages` for all pages. Prefer short selections on long documents

```json
{"action":"extract","path":"report.pdf","pages":[3,1],"details":true,"query":"invoice"}
```

Extract adds visible text and detected tables. `details` adds blocks, lines, spans and glyphs, plus `tableLayout` with cell bounds, spans, inferred headers and possible continuation pages. Use `order:"physical"` for top-to-bottom instead of logical column order. `includeHidden:true` requests invisible text separately. Clipped content is excluded based on bounding boxes. Reading order, visibility and unruled tables are estimates, not the original authoring structure. `strict:true` fails on extraction warnings

```json
{"action":"search","path":"report.pdf","query":"invoice","pages":[1,2]}
```

Search is case-insensitive within lines. Each match returns the matched text and its box. Pages with more than 4096 matches return the first 4096 and a warning. On scans request `ocr:"eng"` or `ocr:"rus+eng"` in extract or search. OCR phrase matches cover the matching words, including partial words. This requires local Tesseract and the selected languages. Check `warnings`, `likelyScan` and OCR word confidence. OCR is opt-in and does not change the PDF

```json
{"action":"extract","path":"report.pdf","page":1,"image":1,"out":"photo.png"}
```

This decodes the original image with its mask, not a screenshot. For embedded files use `{"action":"extract","path":"report.pdf","attachment":"notes.txt","out":"copy.txt"}`. Choose a safe output name and treat embedded files as untrusted

## Create and measure

```json
{"action":"create","path":"brief.pdf","metadata":{"title":"Weekly review","author":"Operations"},"sheets":[{"width":595,"height":842,"items":[{"type":"rect","x":0,"y":0,"width":595,"height":120,"color":"143454"},{"type":"text","text":"Weekly review","x":46,"y":75,"size":28,"bold":true,"color":"FFFFFF"},{"type":"line","x":46,"y":155,"x2":549,"y2":155,"color":"88ACCC","thickness":1},{"type":"text","text":"First paragraph.\nSecond paragraph.","x":46,"y":190,"width":503,"size":14}]},{"items":[{"type":"text","text":"Appendix","x":46,"y":75,"size":24}]}]}
```

Use `sheets` for exact positioning, `blocks` for automatic pagination or neither for one blank page. Sizes: A3, A4 (default 595 × 842), A5, Letter and Legal, optional `orientation` portrait or landscape, or explicit `width` and `height`. Items paint in order

```json
{"action":"measure","textBox":{"width":230,"size":14,"runs":[{"text":"Total: ","bold":true},{"text":"125 ₽","color":"135E41"}]}}
```

Use the returned line positions, baselines, width and height before drawing. For `type:"text"`, supply `x,y` and either `text` or `runs`. By default y is the first baseline. Use `top:true` or set `height` for top positioning. Set `width` to wrap, `align` left/center/right/justify, `valign` top/middle/bottom, `lineSpacing` (factor), `paragraphSpacing`, `indent` and `tabWidth`. `overflow` defaults to error. Use `warn` or `clip` intentionally and check warnings. Manual boxes do not paginate

Text and individual runs accept `font` (installed family) or `fontPath`, `size` (default 12), `bold`, `italic`, `underline`, `strike`, `script` super/sub, `color` (six hex digits), `opacity` (0–1) and `link` (HTTP, HTTPS, mailto or tel) or `target` (page). Use newlines for explicit breaks, `{page}` and `{pages}` for numbering, `{{page}}` and `{{pages}}` for literal placeholders. Check fallback warnings and complex scripts visually

- `rect`, `ellipse`, `circle`: x, y, width, height. Optional rectangle `radius`. `line`: x, y, x2, y2, thickness and color. `polygon`: `points` as coordinate pairs. `path`: `d` in SVG path syntax. Optional `stroke`, `fill:false`, `dash` lengths and `gradient` array of colors for shapes
- `image`: path, x, y, width, height. Use `fit:"contain"` to preserve proportions, `cover` to trim or `stretch` to fill. PNG, JPEG, GIF, WebP or rasterized SVG. For raster input use `crop`, `maxPixels` or JPEG `quality` (1–100, no alpha)
- `group`: nested `items`, optional x/y translation and `scaleX`, `scaleY`. Items support clockwise `angle`, `opacity` and rectangular `clip`

## Flow layout

```json
{"action":"create","path":"report.pdf","language":"en","pageSetup":{"size":"A4","margin":48,"pageNumbers":true},"styles":{"body":{"size":12,"spaceAfter":10}},"blocks":[{"type":"toc"},{"type":"heading","text":"Results","level":1},{"type":"paragraph","text":"Quarterly results","style":"body"},{"type":"table","headerRows":1,"rows":[["Team","Score"],["Blue","42"],[{"text":"Final","colSpan":2}]]},{"type":"chart","kind":"bar","labels":["Q1","Q2"],"values":[24,42],"alt":"Scores by quarter"},{"type":"formula","latex":"x=\\frac{a}{b}"}]}
```

`pageSetup` also accepts `margins` with individual sides, background `items` and `header`/`footer` item arrays. Reserve enough margin. Heading levels 1–6 create bookmarks and populate a linked `toc`. Use `paragraph`, `heading` or `list` (string `items`, optional `ordered`) with named `style`, `spaceBefore`, `spaceAfter`, `keepTogether` and `keepWithNext`. Use `page_break` for explicit breaks. Flow images require height. Charts use nonnegative `values` and `kind` bar or line. Formula support covers a subset of LaTeX including fractions, roots and scripts

Table rows contain strings or objects with text/runs, `background`, `rowSpan` and `colSpan`. Omit cells occupied by a span. Use `columns` for explicit point widths, `headerRows` (default 1, repeats), `cellStyle`, `headerStyle`, `padding` and `border`. A spanning group must fit on a page. Flow creates structure tags by default. Supply `language` and image/chart `alt`. `tagged` can be set explicitly. Tags do not guarantee PDF/UA compliance

## JSON files

```json
{"action":"export_json","path":"report.pdf","out":"report-data.json"}
```

Default export writes extraction data, not a recipe. Supports extract options and defaults to the sibling `.json` file. `mode:"archive"` embeds the complete original bytes as base64, including hidden data. Restore it with `{"action":"create","path":"copy.pdf","jsonPath":"archive.json"}`. `jsonPath` also accepts a creation recipe containing the creation properties only, without action, destination or overwrite. Keep images and fonts inside the JSON directory, with paths relative to that directory

## Assemble, edit and fill

```json
{"action":"merge","path":"cover.pdf","inputs":["report.pdf","appendix.pdf"],"out":"combined.pdf"}
```

```json
{"action":"split","path":"combined.pdf","pages":[3,1],"out":"selection.pdf"}
```

Merge appends in order. Split writes one ordered subset with unique page numbers. Review warnings for removed destinations, renamed attachments and structure tags. Use `flatten:true` to convert widgets to fixed page content before removing form pages or merging interactive inputs. Rewriting signed PDFs is refused

```json
{"action":"edit","path":"report.pdf","out":"review.pdf","pages":[2,1],"ops":[{"op":"rotate","pages":[1],"degrees":90},{"op":"overlay","items":[{"type":"text","x":100,"y":300,"text":"DRAFT","angle":-30,"size":54,"opacity":0.18}]},{"op":"highlight","page":1,"region":{"x":44,"y":82,"width":110,"height":14},"text":"Verify"},{"op":"bookmark","page":1,"title":"Review"}]}
```

Filling and optional flattening run first. Top-level `pages` then selects and reorders. Operations run in order on the resulting numbers

- `rotate` relative quarter turns, `overlay` with drawing items, `crop` with a region, `resize` with width and height, `replace_text` with `find` and `text`: optional `pages`, default all. Text replacement needs a match in a single direct text string and the original encoding. No reflow or font extension. Verify the result
- `insert` before `page` or `replace` one page with all pages from `path`. Use page count + 1 to append. `replace_image` takes `object` from detailed inspection and `path` to a raster file. Shared image replacements affect every use
- `link` with `page`, `region` and either `uri` or `target`. `bookmark` with page, title and optional level. `comment`, `highlight` and `underline` with page and region, plus text for comments. `remove_annotation` with page and annotation number
- `attach` with `name` and `path` (up to 32 MiB per file), `detach` with `name`

```json
{"action":"edit","path":"form.pdf","out":"filled.pdf","fields":{"Applicant":"Ada","Confirmed":true},"metadata":{"subject":"Application"}}
```

Inspect field names, options and limits first. Text and radio values are strings, checkboxes are booleans. Choice fields accept strings, multi-select lists also accept arrays. Text appearances are written into the PDF. Inspect saved values and preview the copy. XFA is unsupported. Writable metadata: `title`, `author`, `subject`, `keywords`, `creator`

## Redact in a separate copy

```json
{"action":"edit","path":"report.pdf","out":"public.pdf","ops":[{"op":"redact","dpi":144,"regions":[{"page":1,"x":40,"y":120,"width":240,"height":36}]}]}
```

An overlay, crop, page split or text replacement is **not redaction**. `redact` blacks out the specified regions in pixels. `sanitize` takes only optional `dpi` and removes no visible pixels. Both must be last, require a different output path and rebuild **all pages as images** without original text, metadata, attachments, links, forms or tags. Include a safety margin around each region. Check for repeated sensitive information and inspect the resulting images before sharing

## Verify

```json
{"action":"validate","path":"brief.pdf"}
```

Check `ok`, `errors` and `warnings` for page tree, references, bounds, operators, resources, destinations, field appearances and extraction issues. Not a signature, PDF/A or visual conformance test

```json
{"action":"render","path":"brief.pdf","pages":[1,2],"columns":2,"width":640,"out":"preview.png"}
```

Use `page` (default 1) or ordered `pages` for a contact sheet. Optional `region` zooms into the same box on each page. `width` is pixels per tile, default 1280, maximum 4096. Check the PNG with `read`, especially clipping, page breaks, tables, links and edited areas
