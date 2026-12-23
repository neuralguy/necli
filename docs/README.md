# Documentation site

The site lives at https://neuralguy.github.io/necli/ after deployment. The repository entry point is [DOCS.md](../DOCS.md). The image folder is for the project README and is not included in the site artifact.

## Preview from the repository root

Use Python 3.10+ and the packages in `docs/requirements.in`. For example, in a virtual environment:

```sh
python -m pip install -r docs/requirements.in
preview=$(mktemp -d)
python -B docs/build.py "$preview/necli"
python -m http.server 8000 --bind 127.0.0.1 --directory "$preview"
```

Open http://127.0.0.1:8000/necli/ over HTTP, not `file:`. Use an empty output directory for each build. The generated site needs no server-side scripts or third-party search services. Clipboard access requires HTTPS or localhost. When the browser denies access, select the Markdown in the dialog.

## Content ownership

- `guides/en.md` and `guides/ru.md` contain the full user guides. `guides/internal.*.md` cover the architecture and development. Start a page with `# slug | Title` and a section with `## anchor | Subtitle`. Keep IDs stable across languages. Use `###` for subsections. A page needs an introduction before the first section.
- `guides/*.guide` contain concise Spanish, French and Simplified Chinese guides. Their first two lines contain sample prompts and interface labels. Subsequent lines contain the title, introduction and sections separated by `|` in `short.py` order. Write each section as `Heading: body`. `guides/reference.tsv` supplies localized descriptions keyed by command, action and label. The additional English reference is marked EN.
- `examples.md` owns shared command blocks. A standalone link such as `[Launch](../examples.md#launch)` expands to the actual snippet in the page, search index and Markdown export.
- `catalog.py` derives the command guide and keyboard shortcuts from the terminal registry and bundled translations. It also reads the built-in configuration, UI defaults and workspace source map directly from versioned sources, never from a user profile. Update the source definitions first. If their syntax changes, update the extractor and check the rendered output.
- `reference.md` preserves the extended English installation, migration and operations reference. `DOCS.md` keeps existing repository links working without duplicating this material.
- `page.html`, `index.html` and `assets/` provide navigation, locale selection, theme, local search and copying. The Markdown export comes from the same source as the rendered article, not from its HTML.

## Publication

Set **Settings → Pages → Build and deployment → Source → GitHub Actions** once. Include `.github/workflows/pages.yml`, `docs/` and `DOCS.md` in releases. Pull requests to `main` build the site without publishing. On `main`, changes to the site, Rust sources or package manifests trigger deployment. You can also run **Documentation** manually from `main`. The release workflow is separate. Check the `github-pages` deployment URL after it finishes.
