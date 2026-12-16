# PPTX

Use `read` to locate slides and objects, then use `pptx` to create, inspect, edit, render, validate, or export. Do not patch ZIP entries or raw OOXML. For an existing presentation, use `out` to edit a copy unless the user asks to change the original. Preserve elements, masters, and package parts outside the requested change

## Tool inputs

| Action | Arguments |
|---|---|
| `create` | `path`, optional `ops`, `size:{cx,cy}` in EMU, `overwrite`. Alternatively, pass `jsonPath` instead of `ops` and `size` |
| `export_json` | `path` to a PPTX, optional `overwrite` (defaults to false). Writes a `.json` file with the same stem next to the presentation |
| `inspect` | `path`, optional `slide` and `includeRaw`; omit `slide` for deck metadata |
| `edit` | `path`, `ops`, optional `out` for a copy and `overwrite` |
| `render` | `path` and `format` (`svg` by default, `png`, `json`, `pdf`). For SVG, PNG and JSON use optional `slide` (defaults to 0) and `width` (pixels, defaults to 1280, max 4096). `out` is required except for inline JSON. PDF exports all visible slides with LibreOffice when installed. Omit `slide` and `width` for PDF |
| `validate` | `path`; returns `ok`, `missingParts` and `slideCount`. Checks required parts, internal relationship targets and minimum theme style lists, not full OOXML conformance |

Use the actual file paths. For new files, use paths relative to the current working directory unless an explicit destination is requested. Writes other than `export_json` replace the destination by default. Use `overwrite:false` when creating a new file, editing to a new `out`, or exporting a preview without replacing an existing file. A failed operation does not replace the destination. Use matching file extensions (`.pptx`, `.svg`, `.png`, `.json`)

## JSON files

Save a UTF-8 recipe to `recipe.json`. Use `size` for a custom canvas. Image paths in recipes are resolved from the JSON file's directory and must stay within that directory

```json
{"ops":[{"op":"add_text","slide_index":0,"text":"Quarterly results"}]}
```

```json
{"action":"create","path":"from-recipe.pptx","jsonPath":"recipe.json"}
```

```json
{"action":"export_json","path":"from-recipe.pptx"}
```

The export writes `from-recipe.json` without changing `from-recipe.pptx`. It stores the full package, including embedded assets, and is distinct from a JSON slide render. Pass `briefing.json` as `jsonPath` to create a restored PPTX. Do not hand-edit the XML in the export. Use a recipe for authoring or `edit` for targeted changes

## Complete example

**`pptx` — create**. The first slide already exists. The example creates two slides with editable text, a shape, and a table

```json
{"action":"create","path":"briefing.pptx","overwrite":false,"ops":[
  {"op":"set_slide_background","slide_index":0,"color":"F4F7FA"},
  {"op":"add_text","slide_index":0,"text":"Quarterly results","name":"Title","transform":{"x":650000,"y":500000,"cx":10000000,"cy":1000000},"style":{"font_size":36,"bold":true,"color":"19334D"}},
  {"op":"add_shape","slide_index":0,"shape":"roundRect","name":"Text panel","text":"Key finding","transform":{"x":650000,"y":2000000,"cx":4800000,"cy":1000000},"fill":{"type":"solid","color":"D9E7F4"}},
  {"op":"insert_blank_slide","slide_index":1},
  {"op":"add_table","slide_index":1,"name":"Results","transform":{"x":650000,"y":650000},"col_widths":[3600000,2000000],"row_heights":[600000,600000],"rows":[["Metric","Value"],["Completion",85]]}
]}
```

**`read` — locate targets**. Page by extracted lines, not slides. Use the `slide` heading and the element ID at the start of each object line, not the printed line number. IDs are strings scoped to one slide. Hidden slides are marked `(hidden)` and still count toward the indices

```json
{"path":"briefing.pptx","offset":0,"limit":20}
```

**`pptx` — inspect details**. Inspect the selected slide for geometry, text runs, table cells, and picture settings. `includeRaw:true` includes original drawing markup for diagnosis only. Layout and master decorations may be visible in the preview without being editable slide objects

```json
{"action":"inspect","path":"briefing.pptx","slide":0}
```

**`pptx` — edit**. Batch changes in order. Slides are zero-based, and insertions, moves, and deletions change the indices seen by later operations. Successful create/edit calls return operation results, including new `element_id` values. The example uses the title ID from `read` and writes a copy

```json
{"action":"edit","path":"briefing.pptx","out":"briefing-review.pptx","overwrite":false,"ops":[
  {"op":"set_text","slide_index":0,"element_id":"2","text":"Quarterly operating results"},
  {"op":"set_font","slide_index":0,"element_id":"2","patch":{"font_size":34,"bold":true,"color":"19334D"}},
  {"op":"set_paragraph_format","slide_index":0,"element_id":"2","patch":{"align":"left","space_after":6}}
]}
```

**Verify** the saved file with `read` or `inspect`. Check order and visibility in the outline, or use `slide.hidden` from `inspect` for one slide. Validate the package and render every new or changed slide before delivery. Export PNG and reopen it with `read` if the model can see images. Export alone does not check contrast, clipping, or overlap. Do not use inline JSON renders as a substitute for visual review. They can contain large embedded images. Native previews are approximate. Open in a compatible editor when exact Office layout matters

```json
{"action":"validate","path":"briefing-review.pptx"}
```

```json
{"action":"render","path":"briefing-review.pptx","slide":0,"format":"png","width":1280,"out":"briefing-preview.png"}
```

## Layout

For a new deck, choose one margin and a consistent title and body grid. Build in batches by slide or section. Use short text blocks, separate editable boxes for separate steps, and explicit widths and heights. On a dark slide, set both `set_font` and `set_fill` on the native table after locating its ID. Choose contrasting text and cell colors. For a flow diagram, use labeled boxes with `rightArrow` shapes between them. For existing slides, keep the canvas and use the inspected positions to find real free space before adding an object. A longer replacement may wrap beyond its original box even when its geometry is unchanged. Check the rendered lines and adjust the smallest necessary region if text spills into nearby content

## Operations

All rows that target an element take `slide_index` and `element_id`. Rows that add an element take `slide_index`, optional `transform` and optional `name`. All positions and dimensions are EMU (914,400 per inch, or 9,525 per pixel at 96 DPI). Pass explicit extents for production layout and to preserve the aspect ratio of images. The default canvas is widescreen (12,192,000 by 6,858,000 EMU)

| Operation | Arguments and behavior |
|---|---|
| `add_text` | `text`, optional `style` with `font_size` in points, `font_family`, `color`, `bold`, `italic`, `underline`, `strike`, `align` (`left`, `center`, `right`, `justify`). Alternatively pass `paragraphs` instead of `text` and `style`. Each paragraph takes `runs` (objects with `text` and optional character styles) and any `set_paragraph_format` patch fields |
| `add_shape` | Optional `shape` (DrawingML preset, defaults to `rect`), `fill`, `stroke`, `text`. Examples: `roundRect`, `ellipse`, `line` |
| `add_connector` | Native straight connector. Pass `transform` with `x`, `y`, `cx`, `cy` in EMU and optional flips. Optional `start` and `end` take `{element_id,site}` for a top-level shape or picture on the same slide. `site` is the zero-based DrawingML connection-site index for that preset. Set `stroke` as for a shape. Previews use the stored frame, not automatic routing |
| `add_picture` | Exactly one of local `image_path` or `data_base64`. Specify `extension` for base64 or a path without a suffix; defaults to `png`. Prefer a local PNG or JPEG |
| `add_chart` | `kind` (`column`, `bar`, `line`, `area`, `pie`, `doughnut`), `categories` (strings), `series` (objects with `name` and `values`), optional `title`, `legend` (default true), and `data_labels` (show values, default false). Values are numbers or null, one per category. Set `color` on each line, column, bar, or area series, or pass `point_colors` with one color per pie or doughnut category. Chart colors use six-digit RGB. Pie and doughnut take one series |
| `set_chart_data` | `categories`, `series`. Replaces values and labels in the chart and its editable workbook. For a single column, bar, line, or area chart, change the length of `series` to add or remove trailing series. Existing series keep their formatting. Pie and doughnut must keep one series |
| `add_table` | `rows`, a rectangular array of strings and numbers. Optional `col_widths` and `row_heights` contain one positive EMU value per column and row |
| `set_text` | `text`, optional `replace_all:false` to change only the first run. By default clear the other runs while preserving the original text frame |
| `replace_all` | Deck-wide literal `search`, optional `replacement` (defaults to empty) and `case_sensitive` (defaults to true). Matches across runs within a paragraph, including table cells; replacement uses the first match run's style |
| `transform` | `patch` with any of `x`, `y`, `cx`, `cy`, `rot`, `flip_h`, `flip_v`. Rotation uses 60,000 units per degree. `set_transform` accepts the same payload |
| `set_fill` | `fill` for a shape or all cells in a native table. Set `{"type":"none"}` to clear the fill |
| `set_stroke` | Optional `stroke`. Omit it to clear the existing stroke |
| `set_font` | `patch` with the character fields listed under `add_text`, excluding `align`. Applies to all runs in the text element or all cells in the table |
| `set_text_frame` | `patch` with any of `anchor` (`top`, `middle`, `bottom`), `wrap` (boolean), `autofit` (`none`, `shrink`, `resize`), and `insets` (`l`, `t`, `r`, `b` in EMU). Applies to text boxes and shapes with text |
| `set_paragraph_format` | `patch` with `align`, `level` (0–8), `mar_l` and `indent` in EMU, `line_height` as percent (`120` is 1.2 lines) or `line_exact` in points, not both, plus `space_before` and `space_after` in points. Set `bullet` to `{type:"none"}`, `{type:"char",char:"•"}`, or `{type:"number",num_type:"arabicPeriod"}`. Numbering also supports `arabicParenR`, `alphaLcPeriod`, `alphaUcPeriod`, `romanLcPeriod`, and `romanUcPeriod`. Optional `paragraph_indices` selects zero-based paragraphs; omit to apply to all |
| `edit_table_cell` | `row`, `column` (zero-based), and any of `text`, `font` (same fields as `set_font`), `fill`. Target the top-left cell of a merged range |
| `insert_table_band` | `axis` (`row` or `column`), zero-based `index` (use the current count to append), `size` (height or width in EMU). Inserts blank cells. Inserting inside a merged range requires unmerging it first |
| `delete_table_band` | `axis` (`row` or `column`) and zero-based `index`. Cannot remove the last band or a band intersecting a merged range |
| `set_table_dimensions` | Pass `col_widths`, `row_heights`, or both. Each list must cover the existing grid axis and contain positive EMU values. Resizes the drawing frame along that axis without changing cells |
| `merge_table_cells` | Top-left `row`, `column`, positive `row_span`, `col_span`. Cannot overlap another merge. Non-anchor values are hidden until split |
| `unmerge_table_cells` | Top-left `row`, `column` of the merge |
| `replace_picture` | Replaces the image in an existing picture without changing its ID, geometry, crop, opacity, or links. Uses `image_path` or `data_base64` and optional `extension`, as in `add_picture` |
| `set_picture_crop` | `src_rect` with fractions `l`, `t`, `r`, `b`. Omitted edges count as zero. Each fraction is 0–1, and each opposing pair must sum to less than 1. `{}` clears the crop |
| `set_picture_opacity` | `opacity` from 0 to 1 |
| `delete_element` | Deletes the target object |
| `align_elements` | `element_ids` for top-level drawings, `mode` (`left`, `center`, `right`, `top`, `middle`, `bottom`), optional `reference` (`selection` by default, or `slide`). Uses unrotated drawing frames in slide coordinates |
| `distribute_elements` | At least three top-level `element_ids`, `mode` (`horizontal` or `vertical`), optional `reference` (`selection` by default, or `slide`). Sets equal gaps between unrotated frames over the chosen span. Frames can overlap if their sizes exceed that span |
| `reorder_element` | `to_index` is the final zero-based stacking position among the target's siblings. The first is backmost and the last is frontmost. This does not move drawings into or out of a group |
| `group` | `slide_index`, `element_ids` (at least two contiguous top-level objects), optional `name` |
| `ungroup` | Target a top-level group by `element_id` |
| `set_slide_background` | `slide_index` with either `color` for a solid background or `fill` for a DrawingML fill. Omit both to restore the inherited background |
| `set_speaker_notes` | `slide_index`, `text`. Inspect `slide.speakerNotes` to verify |
| `set_hyperlink` | Set `target_slide` (zero-based) or `url` (`https`, `http`, `mailto`). Omit both to clear the drawing link |
| `set_alt_text` | `text`. Describe the meaning of a drawing for assistive technology. Pass empty text to clear it |
| `set_slide_layout` | `slide_index`, `layout`. Use a layout ID from the deck-level `inspect` result (`layouts` maps IDs to names). This changes the inherited layout without replacing drawings or adding placeholders |
| `set_slide_name` | `slide_index`, `name`. Sets the name shown in editor navigation, `read`, and slide inspection. Empty text clears it |
| `set_slide_transition` | `slide_index`, `effect` (`fade`, `push`, `wipe`, `cover`, `pull`, `cut`, `dissolve`, `random`, or `none`), optional `speed` (`slow`, `med`, `fast`; default `fast`). Use `direction` (`l`, `r`, `u`, `d`) only with `push`, `wipe`, `cover`, or `pull`. Verify `slide.transition` in inspection. Does not animate objects |
| `set_slide_hidden` | `slide_index`, optional `hidden` (defaults to true) |
| `duplicate_slide` | `slide_index`, optional `clear_text` to empty editable text in the copy. Inserts after the source. Pass `copy_notes:true` to copy speaker notes |
| `insert_blank_slide` | `slide_index` is the insertion position. Use the current slide count to append |
| `delete_slide` | `slide_index`. The last remaining slide cannot be deleted |
| `move_slide` | `from_index`, `to_index`, both zero-based; `to_index` is the final position |
| `set_slide_size` | Positive `cx` and `cy` in EMU. Resizes the canvas, not the existing objects |

Use six-digit RGB or eight-digit RGBA hex colors with an optional leading `#`. A fill can be `none`, `solid` with `color`, `gradient` with `stops:[{pos,color},...]` and optional `angle` in degrees or `path`, or `pattern` with `preset`, `fg`, and `bg`. Gradient `pos` uses 0–1. A stroke can set `width` in EMU, `fill`, `dash`, `cap`, `head_end`, and `tail_end`. Arrow ends accept `type`, `w`, and `len`. Examples of stroke values: `"dash":"dash"`, `"cap":"rnd"`, `"tail_end":{"type":"triangle","w":"med","len":"med"}`

Use `\n` for a soft line break within one text paragraph. Unsupported Office drawings are preserved when other elements are edited. Use a compatible editor for operations not listed here, including animations and SmartArt

## If a call fails

| Error | Next action |
|---|---|
| Invalid arguments | Check the named field and operation. Do not substitute raw XML |
| Slide or element not found | Re-read the current deck and use the exact index and ID. Check the effect of earlier operations in the batch |
| File already exists | Choose a new output path or explicitly allow replacement if intended |
| PNG preview too large | Reduce `width`, especially for tall slides, or request SVG |
| Preview differs from Office | Check the saved file in a compatible editor before adjusting the deck |
