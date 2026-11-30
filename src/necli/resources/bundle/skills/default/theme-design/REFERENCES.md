# Design references for Necli themes

These ten sources informed the workflow. Apply the principles to the terminal's constraints rather than transplanting a web palette or claiming WCAG conformance for the application.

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
