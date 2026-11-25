# Python `docx-mastery` vs. Rust `docx-rust-mastery`

Compared against:

- `src/necli/resources/bundle/skills/default/docx-mastery/SKILL.md` (original Python-backed tool instructions)
- `docx-engine-rs/src/commands.rs`, `src/edit.rs`, `src/generate.rs`, `src/parse.rs` (actual Rust API)
- `docx-engine-rs/tests` and `README.md` (native and differential test coverage)

| Area | Python-backed Necli skill | Current Rust engine | Practical consequence |
|---|---|---|---|
| Integration | Necli `read` + `docx` tools, `create/edit/inspect` actions | Standalone JSON-lines binary (`new/parse/save/...`) | Do not reuse Python tool request JSON |
| New documents | Create and populate in one call | `new` blank file then `save` with generated block wrappers | Two commands |
| Changes to long existing documents | Targeted `set`, `replace`, `insert`, `delete`, IDs `bN` | `save` requires **all** final visible blocks and numeric `docxIndex`; preserve unchanged blocks as originals | Assemble the final list programmatically from `parse`, never omit unrelated content |
| Reading | Compact paginated `read`, targeted `inspect` | `parse` returns full JSON metadata/blocks, `blockXml` exposes one XML | Redirect large parse output to a temporary file; minimize context |
| Paragraphs / headings / lists | DSL `p`, `h1`, `li` | Generated `paragraph`, `heading`, `listItem` with `kind:"generated"` | Different block types |
| Typography | `size` in points | `sizeHalfPoints` (14pt = 28) | Must convert |
| Tables | Semantic `table` block and string/object cells | `type:"table"` with `table.rows`, **object cells only** | Model and validation differ |
| Math | Direct `latex` in runs and display `math` block | `latex2omml` utility then `run.math.omml` | Precompile equations |
| Images | `image.path`, auto dimensions | `kind:"image"`, `mime/base64/widthPx/heightPx` | Read media and calculate/provide dimensions |
| Charts | Native DSL chart block | `kind:"chart"`, chart kind line/bar/area/pie, embedded workbook | Native chart available with different wrapper |
| Global settings | `options` including notes, headers/footers, sections, styles, themes | `save.options` supports most analogous keys | Validate each used option contract |
| Comments, revisions, notes | Tool-level semantic model | Rust run metadata + parts/options; partly tested | Inspect and round-trip carefully |
| Preservation | Native tool-level targeted changes | `kind:"original"` retains untouched OOXML, unknown ZIP parts | Strong when used correctly, but regenerated known blocks may lose uncommon features |
| Rendering | No built-in Word screenshot | No DOCX renderer command | Use LibreOffice or another page renderer and inspect result |
| Save robustness | Higher-level managed tool | `save` writes directly using `fs::write`; no `overwrite:false` or transactional output rename | Always save to a new path first |
| Validation | Managed tool and reparse logic | No dedicated validation command | Reparse, run ZIP/XML checks, open in LibreOffice as needed |
| Full parity | Python is reference | Rust has broad and well-tested parity, but not guaranteed on arbitrary OOXML | Keep limitations honest |

**Differences that matter most:** the Rust CLI isn't a drop-in replacement for Necli's Python `docx` tool; its final-sequence save model, half-point font sizes, image byte format, and precompiled math are the dangerous mismatches. The Rust skill explicitly addresses all four.

This skill is intentionally stored **only inside `docx-engine-rs/skills/docx-rust-mastery/`**. It is not copied or installed into `.data` and does not change the production Necli caller.
