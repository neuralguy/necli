# PPTX Engine (Rust)

A standalone Rust rewrite of Necli's Python PowerPoint engine. The original Python implementation remains unchanged and is not used at runtime.

## Capabilities

- Reads, validates and writes PPTX ZIP/OOXML packages; unchanged presentations are byte-for-byte preserved. Modified presentations use Python-compatible compression (DEFLATE for XML and .rels, STORED for images and other binary parts).
- Parses presentations into JSON: slides, theme colours, inherited layout placeholders, nested groups, rich text, shapes, fills, pictures, crops, tables, chart series, backgrounds and transforms, including missing slide-size defaults.
- Supports all original named operations: add_shape, add_text, add_picture, add_table, set_text, replace_all, transform, set_transform, set_fill, set_stroke, set_font, set_paragraph_format, edit_table_cell, delete_element, group, ungroup, set_picture_crop, set_picture_opacity, set_slide_background, set_slide_hidden, duplicate_slide, insert_blank_slide, delete_slide, move_slide and set_slide_size.
- Executes batches with atomic rollback on failure.
- Returns JSON preview trees; renders SVG and native PNG with resvg (no Python or Pillow required).
- Preserves existing slide content, media, unknown ZIP parts and existing charts unless modified. Accepts Python-compatible image extensions and determines media MIME types without decoding images.
- Provides compact slide summaries and focused inspection; validates OOXML parts, OPC relationships, slide references and basic package structure. Rejects new integrity errors on save while preserving any pre-existing source-package issues.
- Saves PPTX and PNG/SVG previews via a temporary file and atomic rename, with optional `overwrite:false`. Rejects duplicate ZIP part names, unbounded ZIP extraction and overly large PNG canvases; preparation/serialization failures roll back all changes in atomic mode.

The assets/blank.pptx file is a static one-slide baseline package created once from the original Python engine. It is only data: the Rust engine does not launch Python.

## Building

Requires the Rust toolchain and Cargo.

    cd pptx-engine-rs
    cargo fmt --check
    cargo test --all-targets
    cargo clippy --all-targets -- -D warnings
    cargo build --release
    bash tests/skill-smoke.sh target/release/pptx-engine

Optional differential suite requiring local Python original source, python-pptx and Pillow:

    cargo test --test python_parity -- --ignored

To run a longer randomized-but-reproducible parity check (120 x 9 operations):

    PYTHONPATH=../src PPTX_RUST_BINARY=target/debug/pptx-engine PPTX_STRESS_CASES=120 python3 tests/stress-parity.py

The differential suite compares parsed JSON, preview-tree parity, and byte-for-byte identical SVG previews on twenty-one independently generated PowerPoint fixtures: blank, text/shapes, tables, pictures, charts, themes, nested groups, hyperlinks, and multi-slide decks. Python normalizes the original XML of nested group children when parsing, whereas Rust retains source bytes; tests intentionally ignore only this lexical anchor difference, not the parsed group content. It also compares 42 multi-step editing scenarios and 36 complex editing batches against Python after saving and reopening both outputs; complex cases verify every slide relationship, including images, charts and layouts. In-memory bookkeeping and lexical XML differences are excluded from these semantic comparisons.

## CLI

A persistent JSON-lines protocol: one JSON command per stdin line, one JSON object per stdout line.

    printf '%s\n' '{"cmd":"new","out":"/tmp/sample.pptx"}' '{"cmd":"parse","path":"/tmp/sample.pptx"}' '{"cmd":"quit"}' | target/release/pptx-engine

Supported commands:

- new: create a blank presentation (optional widthEmu, heightEmu, out)
- summary / overview: compact deck overview, slide indices, IDs, short text and geometry
- inspect: inspect one slide with formatting, without internal XML anchors; optional fullModel and includeXml
- validate: inspect package integrity (`valid`, `errors`, `warnings`, `issues`); does not modify the source
- parse / model: return the complete parsed deck
- slideXml: read a slide XML part
- apply / save: read path, apply operations, write out; optional atomic
- renderTree / renderSlide: return the preview tree for slideIndex
- renderSvg / svg: return SVG and optionally save to out
- renderPng / png: save native PNG and return dimensions
- quit / exit: stop processing

Creation and editing check package integrity before saving (unless `validateOutput:false`). On an existing presentation, pre-existing issues are tolerated but new integrity errors are rejected; validation still reports the original issues. `overwrite:false` prevents accidental destination replacement. Files are written beside the destination first, then atomically renamed so failed writes do not truncate an existing deck.

The Rust-specific agent skill is kept only at `skills/pptx-rust-mastery/SKILL.md` inside this Rust engine project. It is not installed to or auto-discovered from `.data/skills/user`. It references the standalone Rust binary via the shell. `tests/skill-smoke.sh` exercises its actual new → apply → summary → inspect → validate → render workflow.

Batch example:

    {
      "cmd": "apply",
      "path": "/tmp/sample.pptx",
      "out": "/tmp/edited.pptx",
      "operations": [
        {"op":"add_text","slide_index":0,"text":"Hello PowerPoint",
         "transform":{"x":500000,"y":800000,"cx":6000000,"cy":1200000},
         "style":{"bold":true,"font_size":32,"color":"#4472C4"}},
        {"op":"duplicate_slide","slide_index":0}
      ]
    }

Transforms and slide dimensions use English Metric Units (EMU).

## Fidelity and limitations

This is a native Rust implementation covering the major operation surface, **not a guarantee of lossless parity on arbitrary PowerPoint presentations**. Untouched elements are preserved as original XML. Regenerating a modified element may drop unsupported advanced effects or vendor-specific OOXML metadata. Some PowerPoint layout, animation, SmartArt, connector, chart style and text metrics features remain incomplete. SVG previews are byte-identical to Python on the covered fixtures and operation batches; PNG previews use native resvg rather than Python Pillow and are not expected to be pixel-identical. Neither preview renderer guarantees pixel-identical Microsoft PowerPoint rendering.

Validation: 21 native Rust tests, 6 Python-dependent differential tests covering 21 independently generated presentations, 42 operation batches, 36 complex editing batches, and 80 deterministic 9-operation stress chains, plus 25 chains on each of five real-world-style PPTX fixtures (1,845 operations across the automated stress suites), and 11 differential tests for image MIME types, file extensions, and ZIP compression. Generated PPTX packages have been opened with the original Python engine, validated as ZIP archives, and a multi-slide example was successfully converted to ODP using headless LibreOffice. Microsoft PowerPoint itself has not been directly tested.

The original Python files and production caller were not changed. The Rust skill stays alongside the engine rather than being installed into Necli user data. Integration should be a separate decision after testing real-world documents.
