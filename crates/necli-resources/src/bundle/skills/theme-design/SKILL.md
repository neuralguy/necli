---
name: theme-design
description: Design, port, refine or validate Necli terminal themes from a brief, reference, brand or palette. Build expressive dark and light palettes, preserve interface styling unless explicitly requested, then check contrast and preview both
---

# Design a Necli theme

Use this skill for Necli terminal appearance, not for a website, the terminal emulator's own profile, or Word document themes. A new theme is **one TOML file, two deliberately designed palettes, one visual identity**. Deliver a usable file, not just a palette or proposal

**Color only by default.** A request to make a theme from a screenshot, brand, or mood authorizes a palette, not a redesign. Preserve the inherited Markdown table style, headers and borders, panel shapes, prompt and diff glyphs, icons, spacing, layout, fonts, animations, tool labels and behavior. Inherited styles may pick up the new palette through color roles, but their definitions stay untouched. Make non-color or per-element style overrides only when explicitly requested, and only for the elements named in the brief

Open `afterglow.toml` (a complete palette-only example) and `REFERENCES.md` (research) as needed, resolving paths from the skill directory. For the built-in skill, `../../ui/base.toml` is the reference for supported theme keys and types

## 1. Turn the brief into a visual direction

For an original theme, read the visual field guide in `REFERENCES.md` before choosing colors. Pick one relevant example and one counterexample. Decide *where* the identity should be visible: across large colored surfaces, in the temperature of ordinary text against the canvas, or in the distribution of scarce versus frequent highlights. Use the user's reference to choose between these, not the bundled example palette. For a faithful port the named source takes precedence

- Extract the mood, reading conditions, and must-keep requirements. For an image, identify its visual signature: the dominant surface family, the focal color, and how they differ in lightness and intensity. Map that relationship to named roles: what sets the scene (`bg_output` and related surfaces), what draws the eye (`accent` and `bg_select`), and what recedes (`dim_text` and `muted`). Do not copy shapes or typography from the reference unless requested. For a port, respect the source identity and license. If the source has only one variant, design a companion instead of inverting RGB values or calling it an official variant
- Write a one-sentence design intent that names the visible contrast to preserve, not just a list of colors. For example, “near-black petrol surfaces with electric lime drawing the eye to focus, and cool white for long reads.” Use a single vivid focal color only if the reference works that way. A two-tone field or nearly monochrome ink with rare signals can be just as distinctive. Keep a vivid accent vivid where it is meant to lead, tune it for readable light-mode ink, and avoid giving every role the same saturation. Let the surface family carry some of the identity rather than relying on a swapped accent over a generic gray ramp. Reserve success, warning and error for clear states
- Build a deliberate value ramp for canvas, raised surfaces, selection, primary text, secondary text and frames. Check the canvas, submitted prompt, selection and code as adjoining swatches in grayscale. If an important boundary disappears, adjust surface lightness before changing chrome. For monochrome briefs, use tonal steps and rely on the inherited state markers. OKLCH can help tune lightness and chroma. Fit to sRGB and measure the final `#RRGGBB`
- Design dark and light in parallel. Keep the signature hue relationship and emphasis, but tune backgrounds and text independently. Avoid blanket inversion, default ANSI names for semantic roles and terminal `dim` for readable text. Reuse a value for equivalent roles rather than inventing another hue. Keeping `bar_filled` equal to `accent` is a good default. Keep `bg_output` below 0.5 relative luminance in dark mode and at or above it in light mode

## 2. Map the palette to the interface

For a new palette-only theme use `extend = "builtin:themes/necli.toml"` unless the brief names a different parent. Declare every base color role in `[dark.colors]` and `[light.colors]` so neither variant picks up unrelated colors. Leave other sections absent so their definitions inherit. When refining an existing theme, keep its parent and all unrequested settings, and edit only the relevant keys. Shared and variant tables merge recursively and arrays replace. Local `ui.toml` overrides can take precedence

| Area | What to review without changing inherited styles |
|---|---|
| Canvas and input | Distinguish `bg_output`, `bg_input`, `bg_code`, `bg_thinking`, `bg_select` and `bg_code_highlight`. Check typed text, submitted prompts, hints and overlay inputs against their actual backgrounds |
| Focus and status | Check `accent`, `bar_filled`, selected rows, completion text and metadata, poll marks, and keyboard focus versus persistent selection |
| Assistant, Markdown and tables | Verify the new palette keeps body text, headings, links, quotes, inline code, table headers and rules legible without adding separate text backgrounds or changing their styles |
| Source and diff | Check syntax on code, highlighted lines, reasoning and both diff surfaces. Keep function names distinct from strings and keywords. Use `diff_add_fg`, `diff_add_bg`, `diff_del_fg`, `diff_del_bg` and `diff_meta` without replacing the diff markers or repainting all syntax |
| Tools and states | Review shell errors, plan states, delegation, thinking and progress through established roles such as `success`, `warning`, `error`, `info`, `subagent`, `mentor` and `mcp` |

Use explicit `#RRGGBB` values for palette roles. If the brief explicitly calls for style changes, keep the override limited to the requested keys. Reference `{role}` in style values so they resolve against each variant, not inside `[colors]`. Use Rich notation for Markdown and output, prompt-toolkit notation for terminal styles, and Pygments notation for syntax. Preserve readable labels and state distinctions. If glyph changes were requested, test their rendering and ensure any repeated border, cursor, password or progress glyph fits one terminal cell. Do not change global terminal or ANSI settings to install a theme

## 3. Author, measure, preview, iterate

1. Choose a short kebab-case name. For personal use, the final path is `<Necli home>/themes/<name>.toml`. Draft and validate it before placing it in that directory. Use `NECLI_HOME` if set, otherwise use `~/.necli` for an installed binary or the checkout's `.data` when running from its Cargo build tree. Honor the requested destination and check for existing files before writing. Before delivery, inspect the authored TOML for overrides outside the brief. If refining a theme, review the diff to confirm unrequested settings are unchanged
2. Measure contrast against the actual background in both variants using WCAG relative luminance. Aim for at least **4.5:1 for readable terminal text** and **3:1 for essential non-text cues**, with extra headroom for body text. Fix shared role colors together before adding overrides. Passing contrast is a readability check, not a design verdict
3. For a terminal preview, place a copy in the `themes/` directory of an isolated `NECLI_HOME` and open `/ui` → Themes. Highlight the draft and use Space to preview each variant without saving. The sample grid needs enough width next to the list; widen the terminal if only the list is visible. Compare draft and parent at the same size, looking at code, diffs, notices and controls. Check that focus is visible, surfaces remain distinct and the palette does not rely on a single accent. Report what the sample does not cover
4. Leave the chooser with Esc without applying the preview. If a search is active, clear it first. Enter applies the highlighted variant to the profile, so use only the isolated profile if a full interactive check is needed
5. Do not activate a theme unless requested. For explicit activation via `ui.toml`, edit only `extend = "themes/<name>.toml"` and `variant = "dark"` or `"light"`. Preserve other overrides and explain if they change the result. Deliver the file location, design intent, selection instructions, and what you actually checked

Examples of briefs, not defaults: “aged cartridge green, low glare” → charcoal/olive and pale paper counterparts with a phosphor focal color. “Warm ink-on-paper” → warm neutrals, ink blue for focus, ochre for warnings. “Monochrome industrial” → tight neutral value steps with one clearly distinguished focus surface
