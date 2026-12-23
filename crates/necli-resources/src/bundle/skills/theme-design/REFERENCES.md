# Design references for Necli themes

## Visual field guide

Pick the case closest to the brief and a contrasting case. The first column describes the source. The second proposes an experiment for this terminal, not an official port. Look at the linked author's examples when available. Borrow a relationship, not a row of hex values

| Source and observable signature | What to try, and where it should show up |
|---|---|
| **Acme** — Russ Cox describes his screen as yellow windows and blue bars. His tour shows an editor recognizable by large areas of color, without depending on syntax. https://research.swtch.com/acme | For a sunlit workbench, put straw in `bg_output` and pale blue in `bg_input`, with dark ink on both. Check a submitted prompt above plain output: the change of hue should separate work areas without adding a bar or border |
| **Solarized** — dark teal `#002b36` and pale cream `#fdf6e3` anchor opposite modes. The author discusses the lightness relationship between ordinary and highlighted text, not just hue choices. https://ethanschoonover.com/solarized/ | Try a cool dark canvas and a warm light canvas rather than a tint and its inverse. In each, compare a selected row to the line below: focus should move without the selected text losing clarity |
| **Gruvbox** — the author pairs bright retro hues with adjustable background contrast and shows both dark and light code samples. https://github.com/morhetz/gruvbox | For an earthy brief, warm the *body text* as well as the background: try parchment on soot with ochre for focus and moss for strings. Compare plain shell listings, not just colorful code. If ordinary text reads as cold white, the effect disappears between commands |
| **Kanagawa** — the source role table puts warm `fujiWhite` text on `sumiInk1`, but moves selection into `waveBlue` and uses quieter winter colors behind diffs. https://github.com/rebelot/kanagawa.nvim | For an ink or print reference, let prose carry the warm paper color in dark mode. Shift the selection toward pooled blue ink rather than simply making the canvas brighter. Inspect syntax on an added line: the tint should mark the edit without obscuring it |
| **Alabaster** — the author's before-and-after code examples make the amount of highlighted text the variable. Colors are memorable partly because so much is left as ordinary ink. https://tonsky.me/blog/syntax-highlighting/ | For editorial or technical briefs, bring `syntax_keyword` closer to `fg_primary` and make `info` distinct so function names punctuate long listings. Check `edits`: can you find a definition at a glance? Borrow the scarcity of color, not the editor's token styles |
| **1bit Monitor Glow** — Polyducks makes a two-color image feel luminous by pairing a cyan-leaning black with a green-leaning white. The page shows the same pair across different artworks. https://lospec.com/palette-list/1bit-monitor-glow | For a phosphor brief, start with the temperature of the canvas and the ink. Use related intermediate values for secondary text and code surfaces rather than making all text bright green. Inspect a full report for fatigue, and keep warnings and failures distinguishable |

**A useful comparison:** Acme and Alabaster can both suggest a light workbench. In Acme the first thing you see is the boundary between two colored areas. In Alabaster it is an isolated mark inside a mostly quiet page. A different accent hex alone will not move a theme from one direction to the other

## Readability and color systems

Use these sources to check legibility and semantics after choosing a visual direction, not as instructions to make every canvas neutral. Meeting a contrast target is not a claim of application-wide WCAG conformance

| Source | What to do with it |
|---|---|
| Atlassian Design System, Color — https://atlassian.design/foundations/color | Keep most surfaces and typography neutral. Assign roles by intent, not hue. Give focus and persistent selection independent cues and adapt each token to light/dark. |
| GOV.UK Design System, Colour — https://design-system.service.gov.uk/styles/colour/ | Use functional roles only in their intended context. Reserve state colors for a clear purpose and distinguish inverse text from ordinary text. |
| W3C, WCAG 2.2 Understanding 1.4.3: Contrast (Minimum) — https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html | Target at least 4.5:1 for terminal text, including placeholders and focused labels. Do not round a failing ratio up to the threshold; terminal bold is not large text. |
| W3C, WCAG 2.2 Understanding 1.4.11: Non-text Contrast — https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html | Target 3:1 against adjacent surfaces for essential indicators. Decorative frames need not compete with the input cursor or progress marker. |
| W3C, WCAG 2.2 Understanding 1.4.1: Use of Color — https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html | Retain text, symbols, underlines, positional markers or shape where state otherwise relies on a hue. Review in grayscale as well as normal color. |
| Cameron Chapman, Color Theory for Designers, Part 2 — https://www.smashingmagazine.com/2010/02/color-theory-for-designers-part-2-understanding-concepts-and-terminology/ | Separate hue from lightness and chroma. Build shades, tints and quieter tones to get hierarchy without adding hue families. |
| Cameron Chapman, Color Theory for Designers, Part 3 — https://www.smashingmagazine.com/2010/02/color-theory-for-designer-part-3-creating-your-own-color-palettes/ | Start with monochromatic/analogous families or neutral-plus-accent, then add hues only for real jobs. Color-wheel harmony is a creative tool, not a contrast test. |
| Björn Ottosson, A perceptual color space for image processing — https://bottosson.github.io/posts/oklab/ | Use perceptual lightness and chroma when stepping a ramp; constant HSV value is not constant perceived lightness. Convert to sRGB for the deliverable and measure the result. |
| Catppuccin, Style guide — https://raw.githubusercontent.com/catppuccin/catppuccin/main/docs/style-guide.md | Distinguish pane, surface, text and overlay tiers; reuse semantic colors across syntax, terminal chrome and diff, with variant-specific tone adjustments. |
| Nord, Colors and Palettes — https://www.nordtheme.com/docs/colors-and-palettes/ | Separate quiet foundations from focus and special semantic colors. Reserve the most vivid colors for a small number of signals and keep syntax easy to scan. |
