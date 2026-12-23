---
name: pdf-mastery
description: Create, inspect, extract, annotate, fill, merge, split, validate and preview PDF documents with the native PDF tool
---

# PDF

Use `read` for a quick text view. Use `pdf` for the actions below. Page and image numbers start at **1**. Give a separate output path. Existing outputs require `overwrite:true`, including an edit without `out`, which replaces the input. Never overwrite an original unless requested

## Inspect and extract

```json
{"action":"inspect","path":"report.pdf","pages":[1,3]}
```

Returns metadata, field names and values, total page count, each selected page's visible size in points, rotation, fonts and raster images in drawing order. Omit `pages` for all pages. Use a short selection for long files

```json
{"action":"extract","path":"report.pdf","pages":[3,1]}
```

Includes text and detected ruled tables, with rows and cells. For scanned pages use `render` and view the result with `read`. No OCR is performed. Export a raster image at its original resolution using the `image` number from inspection

```json
{"action":"extract","path":"report.pdf","page":1,"image":1,"out":"photo.png"}
```

```json
{"action":"export_json","path":"report.pdf","out":"report-data.json"}
```

This writes structured extraction data, not a reconstruction recipe. `pages` is optional. `out` defaults to the sibling `.json` file

## Create

```json
{"action":"create","path":"brief.pdf","metadata":{"title":"Weekly review","author":"Operations"},"sheets":[{"width":595,"height":842,"items":[{"type":"rect","x":0,"y":0,"width":595,"height":120,"color":"143454"},{"type":"text","text":"Weekly review","x":46,"y":75,"size":28,"bold":true,"color":"FFFFFF"},{"type":"line","x":46,"y":155,"x2":549,"y2":155,"color":"88ACCC","thickness":1},{"type":"text","text":"First paragraph.\nSecond paragraph.","x":46,"y":190,"width":503,"size":14}]},{"items":[{"type":"text","text":"Appendix","x":46,"y":75,"size":24}]}]}
```

Use one sheet per page, default 595 × 842 points. Omit `sheets` for a blank page. Coordinates start at the top left, in points (72 per inch). Items paint in order. Text y is the first baseline. Use optional `width` to wrap on whitespace, `size` (default 12), `font` (installed family), `bold`, `angle` in clockwise degrees, `color` (six hex digits), `opacity` (0–1) and explicit newlines. Text does not flow across pages. Rectangles can use `opacity`. Place images using `{"type":"image","path":"chart.png","x":46,"y":200,"width":480,"height":260}` with PNG, JPEG, WebP or GIF input. Use measured positions and preserve aspect ratios. Check missing glyphs, overlaps and clipping in the rendered output

## Assemble and edit

```json
{"action":"merge","path":"cover.pdf","inputs":["report.pdf","appendix.pdf"],"out":"combined.pdf"}
```

Appends the input PDFs in order. Do not append interactive forms. Merging copies pages and their resources, not additional files' catalog features such as bookmarks

```json
{"action":"split","path":"combined.pdf","pages":[3,1],"out":"selection.pdf"}
```

Writes a single subset in the specified order. Use separate calls for multiple output files. Numbers must be unique. Removing pages drops document-level navigation and structure, and is unsupported on interactive forms

```json
{"action":"edit","path":"report.pdf","out":"review.pdf","pages":[2,1],"ops":[{"op":"rotate","pages":[1],"degrees":90},{"op":"overlay","items":[{"type":"text","x":100,"y":300,"text":"DRAFT","angle":-30,"size":54,"opacity":0.18},{"type":"text","x":44,"y":42,"size":11,"text":"{page} / {pages}"}]}]}
```

Top-level `pages` keeps and reorders pages before operations. Omit it to preserve all pages. Operations run in order on the resulting page numbers, defaulting to all pages. Rotation is relative, in quarter turns. Overlays accept the same items as creation and use the visible page after rotation. `{page}` and `{pages}` expand in text. An overlay does not remove underlying content. Never use overlays for redaction. Arbitrary text replacement and signature preservation are not supported

```json
{"action":"edit","path":"form.pdf","out":"filled.pdf","fields":{"Applicant":"Ada","Confirmed":true},"metadata":{"subject":"Application"}}
```

Inspect field names first. Text fields take strings, checkboxes take booleans. PDF viewers regenerate text appearances on opening. Inspect saved field values to verify. Writable metadata keys are `title`, `author`, `subject`, `keywords`, `creator`

## Verify

```json
{"action":"validate","path":"brief.pdf"}
```

Checks page count, references, page bounds and content streams. Check `ok` and `errors`. This is not a PDF/A or visual conformance test

```json
{"action":"render","path":"brief.pdf","page":1,"width":1280,"out":"preview.png"}
```

`page` defaults to 1 and `width` to 1280 pixels, maximum 4096. Use `read` on the PNG to check the actual appearance before delivery
