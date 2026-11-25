# Native DOCX engine (Rust)

Standalone, native Rust implementation of the Python DOCX engine's JSON-lines CLI. It lives in its own directory and does **not** replace, import, modify, or execute the Python implementation at runtime. Optional comparison tests invoke the original CLI solely to verify compatibility.

## Build

Requires the Rust toolchain and Cargo.

```sh
cd docx-engine-rs
cargo test
cargo build --release
```

Each input line is one JSON object. Each output line is one JSON object.

```sh
printf '%s\n' '{"cmd":"new","out":"/tmp/example.docx"}' '{"cmd":"parse","path":"/tmp/example.docx"}' '{"cmd":"quit"}' \
  | target/release/docx-engine
```

## Current implementation

- Native ZIP/OOXML archive reading and writing, preserving unmodified package parts, including unknown parts
- CLI commands: `new`, `parse`, `blockXml`, `save`, `latex2omml`, `toc`, `caption`, `table`, `textbox`, `wordart`, `patchChart`, `hashPassword`, `quit`
- Parsing paragraphs, runs, headings, numbering, tables, style attributes, embedded images, basic charts, headers/footers, comments with thread metadata, footnotes, endnotes, bibliography sources, protection and theme metadata
- Editing original/raw/generated blocks, tables (custom column widths, merged cells, rich cell runs), images (side wrapping, top/bottom, behind/front, PNG/JPEG/GIF/BMP/TIFF/EMF/WMF/SVG/WebP), charts with linked XLSX workbooks, paragraph/runs formatting, links and revisions, section basics, comments, notes, numbering, headers/footers (including linked runs), watermarks, style upserts, theme fonts/colors, bibliography sources, document protection, page color, and direct overrides for existing XML/binary parts
- Native LaTeX-to-OMML parser and OMML-to-MathML renderer, with matrices, integrals, sums, roots, scripts, limits, accents, semantic math operators and all 136 original mapped symbols; includes independent static symbol/style tables with no Python runtime dependency
- Basic drawing-ink insertion/removal, preservation of ordinary drawings, and limited Symbol/Wingdings decoding
- Preserves unchanged DOCX files byte-for-byte in the no-op save case; preserves unknown run/paragraph property elements during targeted edits
- Saves timestamps and increments document revision metadata in existing `docProps/necli.core.xml`; reads and edits basic Word content controls (SDT)

## Parity limitations

The standalone Rust engine covers every public JSON-lines CLI command and most documented save and parse features, but complete fidelity across arbitrary DOCX files has not been established.

Remaining fidelity risks: unusual OMML/MathML structures, complex chart styling or linked workbook updates, multi-section edge cases, revision-tracking corner cases, deeply nested content controls, specialized Symbol/Wingdings fonts, advanced ink semantics, nonstandard watermarks, and lossless editing of every arbitrary OOXML extension. Word's native desktop application has not been used for direct validation. Unchanged DOCX documents retain their original bytes; edited known parts may be reserialized.

Unknown ZIP parts are preserved, but reading/editing and reserializing *known* OOXML elements can still differ from the Python engine. Do not switch the production caller to Rust until differential testing on real DOCX fixtures is complete.

## Test status

Verified using the connected remote shell with Cargo 1.96.0 on 2026-10-17:

- `cargo fmt --check`: passed after formatting.
- `cargo test --all-targets --quiet`: **35 passed**, 0 failed, 12 Python-dependent tests intentionally ignored in the standard run.
- `cargo test --test python_parity -- --ignored --nocapture`: **12 passed**, 0 failed. The suite covers command parity, six synthetic DOCX save/parse scenarios, eight paragraph-formatting cases, exact table-model XML, a corpus of six external `python-docx` fixtures (including nested tables and sections), exact standalone/inline formula parsing in DOCX, and over 200 LaTeX/OMML/MathML cases (all original symbol mappings, functions, and representative structured expressions).
- A reproducible, deterministic random differential run compared **200 mixed paragraph and run-formatting cases**, saving and parsing via both engines: **0 semantic mismatches** (excluding raw XML serialization differences).
- The ink cleanup tests additionally verify shared media preservation, non-ink drawings in a mixed run, and invalid anchor indexes.
- `cargo build --release --quiet`: passed; executable: `target/release/docx-engine` (~4.2 MB).
- Release CLI smoke test (`new` followed by `parse`): passed.
- External format checks: generated a complex DOCX with headers, tables, charts, image and notes, verified ZIP and XML part integrity with Python/lxml, successfully loaded with `python-docx` and converted to ODT using headless LibreOffice. Also converted an anchored image with a valid PNG; LibreOffice reported no errors in that run.

The engine has not yet been validated against a large corpus of user/Word-produced DOCX files or desktop Microsoft Word itself. Keep the production caller on Python until the intended document formats and edge cases have been validated.

## Rust agent skill and Python comparison

The Rust-specific agent skill is stored **only in this engine directory**:

- `skills/docx-rust-mastery/SKILL.md`: practical Rust-only JSON-lines workflows and real `save.blocks` / `docxIndex` semantics.
- `skills/docx-rust-mastery/COMPARISON.md`: side-by-side comparison with the original Python-backed `docx-mastery` skill, including capabilities and protocol differences.
- `tests/skill-smoke.sh`: runs the release/debug Rust binary through creation, parsing, editing, preserving original blocks, native OMML, table, image, chart, footer, and ZIP/XML validation.

Run the smoke test with:

```sh
bash tests/skill-smoke.sh target/release/docx-engine
```

The skill is intentionally **not installed or copied to `.data`**. It must not be confused with the production Necli `docx` tool, which uses another API. The CLI does not implement the Python tool's `create/edit/inspect` actions: Rust `new` creates a blank package, and Rust `save` takes a complete ordered list of block wrappers. Editing requires reusing `{ "kind": "original", "docxIndex": N }` for *every* untouched visible block. Images are passed as MIME+base64+dimensions, font sizes as half-points, and inline mathematics as precompiled OMML.

The binary has no page rendering command. For design-critical documents, use LibreOffice or another page renderer and actually inspect the exported pages. Rust `save` currently writes directly to the chosen destination, so use a different output filename and preserve the source when editing existing documents.

## Source isolation

No files in `src/necli/infrastructure/documents/docx/` or `src/necli/infrastructure/tools/files/docx_tool.py` were changed.

The Rust copy is tracked separately from the Python implementation. `target/` build output is ignored; `Cargo.lock` is tracked for reproducible builds.
