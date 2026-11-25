---
name: pptx-rust-mastery
description: Create, inspect, edit, validate and preview PowerPoint (.pptx) files through Necli's standalone native Rust PPTX engine using shell commands. Use when Rust PPTX support is requested; do not confuse it with the Python-backed pptx tool.
---

# PPTX Rust Mastery

This skill is for the standalone native **`pptx-engine` Rust executable**, not the older Python-based Necli `pptx` tool. Use the actual Rust binary through the shell. No Python package is needed to **run** this engine. The existing `pptx-mastery` skill and Python engine remain independent until an explicit integration is approved.

## Mandatory rules

1. **Inspect before editing.** Call `summary`, then `inspect` for the affected slides. Use fresh element IDs. Slides are indexed from **zero**.
2. **Do not manipulate PPTX as text.** It is an OOXML ZIP package. Never patch `.pptx` bytes with text tools or hand-edit XML to bypass semantic operations.
3. **Keep existing slides and assets intact.** Prefer editing an existing deck, not recreating its contents. Save to a new filename unless the user specifically wants in-place changes.
4. **Batch related edits** into one `apply` command. `atomic` is `true` by default. The executable writes files via a temporary file and an atomic rename.
5. **Validate and preview.** After editing, call `validate` and confirm `valid:true` and `errors:0`. Render every changed slide and actually inspect the preview if an image viewer is available. Rendering success alone does not prove visual quality.
6. **Stay within slide boundaries.** Coordinates are **EMU** (`914400` per inch, `9525` per pixel at 96 DPI). Check bounds, spacing, aspect ratios and legibility.
7. **Do not silently fall back** to the old Python engine if Rust reports an unsupported feature. Report the limitation or implement/test it in Rust when authorized.
8. **Do not claim complete PowerPoint fidelity.** Rust handles the named operations below; advanced SmartArt, effects, charts, animations and PowerPoint's own text metrics may differ. Preserve unsupported OOXML objects without rewriting them.

## Locate and build the executable

Set `RUST_PPTX` to the **absolute path** of the Rust binary. In the Necli source checkout:

```bash
cd /path/to/necli/pptx-engine-rs
cargo build --release
RUST_PPTX="$PWD/target/release/pptx-engine"
test -x "$RUST_PPTX"
```

Reuse `RUST_PPTX` for all subsequent examples. The project is `necli/pptx-engine-rs`; do not mistake Necli's Python `pptx` tool for this executable. The Rust binary processes one JSON object per input line and emits one JSON object per line. Execute one command per shell invocation or send multiple JSON lines in a single invocation. Quoted JSON is **data**, not a shell command.

```bash
printf '%s\n' '{"cmd":"summary","path":"/path/to/deck.pptx"}' | "$RUST_PPTX"
```

Check response `ok:true` before using the next command. For `validate`, also check **`valid:true`**; `ok:true` alone means the validation command ran, not that the package passed.

## Workflow: existing presentation

1. Get a compact view. It shows slide indices, element IDs, geometry and short text, without dumping every XML anchor:

```json
{"cmd":"summary","path":"/path/to/deck.pptx"}
```

2. Inspect only the slide you will change, to see actual editable formatting, child group elements and table cells:

```json
{"cmd":"inspect","path":"/path/to/deck.pptx","slideIndex":2}
```

3. Apply several coordinated changes. Specify a distinct `out` for safety:

```json
{
  "cmd":"apply","path":"/path/to/deck.pptx","out":"/path/to/deck-edited.pptx",
  "atomic":true,
  "operations":[
    {"op":"set_text","slide_index":2,"element_id":"4","text":"Updated quarterly review"},
    {"op":"set_font","slide_index":2,"element_id":"4","patch":{"font_size":27,"bold":true,"color":"#172B4D"}}
  ]
}
```

4. Validate the **output**; render the changed slides; inspect for overlap, broken images, overflow and alignment.

Use the exact operation names below. After reordering slides, grouping or adding elements, call `summary` again before addressing IDs or indices in a new batch.

## Workflow: new presentation

**Important:** Unlike the Python Necli `pptx(action="create")` tool, native Rust `new` creates a blank deck **but does not apply operations**. Always follow it with `apply`.

```json
{"cmd":"new","out":"/path/to/new.pptx","widthEmu":12192000,"heightEmu":6858000,"overwrite":false}
```

Then populate the deck, optionally in-place with `out` equal to `path` (writes are atomic):

```json
{
  "cmd":"apply","path":"/path/to/new.pptx","out":"/path/to/new.pptx",
  "operations":[
    {"op":"insert_blank_slide","slide_index":1},
    {"op":"insert_blank_slide","slide_index":2},
    {"op":"add_text","slide_index":0,"text":"Quarterly Review",
     "transform":{"x":750000,"y":650000,"cx":10300000,"cy":900000},
     "style":{"font_size":34,"bold":true,"color":"#172B4D"}},
    {"op":"add_text","slide_index":1,"text":"Results",
     "transform":{"x":750000,"y":650000,"cx":10300000,"cy":900000},
     "style":{"font_size":32,"bold":true}},
    {"op":"add_text","slide_index":2,"text":"Next steps",
     "transform":{"x":750000,"y":650000,"cx":10300000,"cy":900000},
     "style":{"font_size":32,"bold":true}}
  ]
}
```

A `new` deck has **one** slide at index `0`. `insert_blank_slide.slide_index` is an **insertion position** in `0..slide_count` inclusive, so use the current slide count to append. Other slide operations require an **existing** slide in `0..slide_count-1`. Put insertions first and content edits afterward whenever possible.

## Supported semantic edits

Every existing-element operation needs `slide_index` and string `element_id`. Element IDs are unique on a slide, but they may change when you add or regroup content.

### Text and shapes

```json
{"op":"add_text","slide_index":0,"text":"Key finding","name":"Headline",
 "transform":{"x":800000,"y":1500000,"cx":4900000,"cy":650000},
 "style":{"font_size":24,"bold":true,"font_family":"Aptos","color":"#16263A","align":"left"}}
```

```json
{"op":"add_shape","slide_index":0,"shape":"roundRect","text":"42% growth",
 "transform":{"x":6500000,"y":1700000,"cx":3300000,"cy":1500000},
 "fill":{"type":"solid","color":"#EAF2FF"},
 "stroke":{"width":12700,"fill":{"type":"solid","color":"#4472C4"}}}
```

Common presets: `rect`, `roundRect`, `ellipse`, `triangle`, `diamond`. The `shape` preset is an OOXML geometry name, not an arbitrary SVG path. An unsupported preset may produce unexpected Office geometry.

```json
{"op":"set_text","slide_index":0,"element_id":"2","text":"Corrected headline"}
{"op":"set_font","slide_index":0,"element_id":"2","patch":{"font_size":28,"italic":false,"bold":true,"color":"#152A46"}}
{"op":"set_paragraph_format","slide_index":0,"element_id":"2","paragraph_indices":[0],"patch":{"align":"center","space_after":8}}
{"op":"replace_all","search":"2025","replacement":"2026","case_sensitive":true}
```

`replace_all` treats `search` as literal text, but replacement backslashes follow Python-style regex replacement semantics. Use ordinary strings unless escapes are intentional.

### Images and tables

```json
{"op":"add_picture","slide_index":0,"image_path":"/path/to/assets/diagram.png",
 "transform":{"x":6600000,"y":2800000,"cx":4100000,"cy":3100000},"name":"Diagram"}
```

Use `image_path` when possible. `data_base64` plus `extension` is also accepted, but sending large base64 objects wastes context. Images are embedded, not linked to the source path afterward. The file extension determines its OOXML content type; an arbitrary image extension does not guarantee the file can be decoded by PowerPoint or by the SVG renderer. Avoid stretching an image outside its natural aspect ratio without deliberate crop.

```json
{"op":"set_picture_crop","slide_index":0,"element_id":"5","src_rect":{"l":0.1,"r":0.1,"t":0.0,"b":0.0}}
{"op":"set_picture_opacity","slide_index":0,"element_id":"5","opacity":0.75}
```

```json
{"op":"add_table","slide_index":0,"rows":[["Metric","Value"],["Revenue","$4.2M"],["Growth","18%"]],
 "transform":{"x":800000,"y":2200000,"cx":5400000,"cy":2100000},
 "col_widths":[3000000,2400000],"row_heights":[700000,700000,700000]}
{"op":"edit_table_cell","slide_index":0,"element_id":"6","row":1,"column":1,"text":"$4.5M"}
```

Table `row` and `column` are zero-based; table dimensions must match widths/heights for predictable results. The engine preserves existing charts but does not yet offer a native `add_chart` operation. Use an image for newly generated charts if a native chart editor is unnecessary.

### Geometry, fills and grouping

```json
{"op":"transform","slide_index":0,"element_id":"4","patch":{"x":900000,"y":1250000,"cx":5100000,"cy":1200000,"rot":0}}
{"op":"set_fill","slide_index":0,"element_id":"4","fill":{"type":"solid","color":"#FFFFFF"}}
{"op":"set_stroke","slide_index":0,"element_id":"4","stroke":{"width":12700,"fill":{"type":"solid","color":"#94A3B8"}}}
{"op":"group","slide_index":0,"element_ids":["4","5"],"name":"KPI group"}
{"op":"ungroup","slide_index":0,"element_id":"8"}
{"op":"delete_element","slide_index":0,"element_id":"9"}
```

`set_transform` is an alias for `transform`. Coordinates `x,y,cx,cy` are EMU; rotation `rot` is in units of 1/60000 degree; `flip_h` and `flip_v` are booleans. Prefer shapes or pictures to text boxes with highly complex gradient/outline combinations; the preview renderer deliberately approximates some OOXML effects.

### Slide operations

```json
{"op":"duplicate_slide","slide_index":0,"clear_text":false}
{"op":"insert_blank_slide","slide_index":1}
{"op":"move_slide","from_index":2,"to_index":0}
{"op":"delete_slide","slide_index":3}
{"op":"set_slide_background","slide_index":0,"color":"#F8FAFC"}
{"op":"set_slide_hidden","slide_index":0,"hidden":true}
{"op":"set_slide_size","cx":12192000,"cy":6858000}
```

`delete_slide` cannot delete the last slide. In a batch, each insertion, deletion and move changes the indices relevant to later commands. Duplicate has no global chart-resource rewrite guarantee for exotic vendor packages: validate the relationships and inspect the exported deck.

## Validate and preview

Run the package checker after saving:

```json
{"cmd":"validate","path":"/path/to/deck-edited.pptx"}
```

The answer has `ok`, `valid`, `errors`, `warnings`, `issues`, `part_count`. **`valid`** is the integrity verdict. It catches malformed XML, broken package relations, missing required parts, duplicate relation IDs and unresolved picture/chart references. Some legacy documents contain pre-existing broken, unused references. `apply` rejects **new** integrity errors by default but tolerates old ones; the explicit checker still reports them. Never claim the deck is fully valid if `valid` is `false`, even when the edit succeeded. `validateOutput:false` exists for compatibility investigation, not a default workflow.

Render a slide to PNG (or SVG), then open the generated image and inspect it:

```json
{"cmd":"renderPng","path":"/path/to/deck-edited.pptx","slideIndex":0,"fitWidthPx":1280,"out":"/path/to/slide0.png"}
{"cmd":"renderSvg","path":"/path/to/deck-edited.pptx","slideIndex":0,"fitWidthPx":1280,"out":"/path/to/slide0.svg"}
```

For debugging, `renderTree` returns a JSON preview layout and `slideXml` returns raw XML **for reading only**. `inspect` omits low-level XML anchors by default; use `fullModel:true` or `includeXml:true` **only** to debug an engine or preservation problem. Do not use an XML dump as the input to a destructive file edit.

## Presentation design rules

- One unambiguous idea per slide. Keep headings short and place them consistently.
- Use a restrained typographic hierarchy: title 30–40 pt, body 18–24 pt, caption 12–16 pt as appropriate to the deck.
- Use a coherent palette (2–3 primary colors); verify real contrast on the rendered image, not only hexadecimal values.
- Keep at least ~0.5 inches (457200 EMU) of outer margin when possible. Use a consistent grid and generous whitespace.
- Avoid dense tables, unnecessary text blocks and content that touches slide edges.
- Use proportional image dimensions unless cropping is explicit. Charts should explain a comparison, not decorate empty space.
- Verify elements do not overlap or clip; don't assume the preview reflects every advanced PowerPoint animation or effect.
- When editing a template, preserve its theme, inherited placeholders, and unrelated pages.

## Failure handling

1. If a response has `ok:false`, read its error. With atomic edits, the original is unchanged.
2. Reinspect if a slide index or element ID is stale. Check that files referred to by `image_path` exist.
3. If `validate` returns problems, inspect each `issue.part`, `issue.code`, and `issue.detail`; compare against the source. Do not mask new errors with `validateOutput:false`.
4. If `overwrite:false` rejects an existing destination, choose a new filename. Do not delete existing files automatically.
5. If rendering fails, check image decoding, bounds and nonsensical dimensions. A successful SVG preview is not a promise of pixel-identical rendering by Microsoft PowerPoint.
6. If an operation is unavailable, do not invent an API or invoke the Python-backed tool while claiming Rust-only execution.

## Completion checklist

- [ ] Used the Rust executable, not the Python-backed `pptx` tool.
- [ ] Created or edited the intended `.pptx` path, preserving requested content.
- [ ] Checked operation responses and refreshed indices/element IDs as needed.
- [ ] Called `validate`; recorded actual `valid` and issue counts.
- [ ] Rendered and visually inspected materially changed slides when the task involves design.
- [ ] Confirmed the output file exists and is readable; did not claim unsupported Office features are perfect.

**Core method: read narrowly, modify semantically, validate integrity, preview visually.**
