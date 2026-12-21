# Diagram style

How blog and docs diagrams should look. Draw them in [Giotto](https://github.com/nicoloboschi/giotto) with
its **flat** style (`styles/flat.json` in the Giotto repo). The reference diagrams are the two in the
Sessions launch post: `figures/blog/sessions-layers.json` and `figures/blog/sessions-flow.json`. Copy one
to start a new one.

## The look

- **Flat and sharp.** 1px lines on whole pixels, square corners, no shadows, no gradients, no 3D.
- **Grays plus one accent.** Everything is zinc gray. The site's blue marks the one path the reader
  should follow (one message, one save, one new fact). If everything is blue, nothing is.
- **Show the data, not boxes about the data.** Turns are cells in a grid (`cells` block), a document
  is a block of text lines (`lines` block), a fact is a row with its text (`rows` block). Content that
  needs no frame takes `"tone": "bare"`; the one path to follow takes `"tone": "accent"`. Use a real example ("Half cents round the wrong way.")
  instead of placeholder labels.
- **Few words, small type.** Sections are groups whose `label` has a `title` and a quieter `note`
  (`"position": "bottom"` puts it under the row when arrows come in from above). They draw as `MONO CAPS` (JetBrains Mono 600, 11px, muted) with a
  quiet note after them (Inter 400, 12px, faint). Content is Inter 400 at 12–13px; headings Inter 600
  at 13–14px. Labels on arrows are mono 11px in the accent color.
- **Lines are elbows.** Horizontal and vertical segments, a small open arrowhead, the label on a clear
  gap in the line or just above it (`"labelPosition": "above"`). A `bracket` under a run of cells says
  "these, together".

- **Numbers are charts, not tables.** Put measurements in a Giotto `chart` block (`hbar` to compare
  setups, `bar` for a few sizes or versions), with `lit` on the one the text is about. The reference
  charts are `figures/blog/session-search-speed.json` and `figures/blog/session-search-amb.json`.

- **Architecture diagrams show the architecture.** The reference is `figures/blog/sessions-layers.json`:
  agents on top, an API row with each card straight above the store it touches, the stores with
  their real content (turns, the knowledge graph, observations, mental models), documents as the
  foundation at the bottom. Write arrows blue, read arrows green, background work dashed, LLM work
  purple. Export it with `figures/blog/flat-poster-style.json` (the flat style with larger type).

## Colors

| Role | Light | Dark |
|---|---|---|
| Panel | `#ffffff` | `#111113` |
| Border | `#e4e4e7` | `#27272a` |
| Text | `#18181b` | `#e4e4e7` |
| Muted / faint text | `#71717a` / `#a1a1aa` | `#a1a1aa` / `#71717a` |
| Lines | `#d4d4d8` | `#3f3f46` |
| Cells (3 grays) | `#e4e4e7` `#d4d4d8` `#c4c4c8` | `#27272a` `#3a3a40` `#4a4a52` |
| Card fill | `#f4f4f5` | `#1a1a1d` |
| Accent / accent fill | `#0074d9` / `#e6f3ff` | `#3396e8` / `#0b2338` |

The accent is the site's `--ifm-color-primary` in each theme.

## Files

- Static SVG, a light and a dark file: `<name>.svg` and `<name>-dark.svg` in `static/img/blog/`.
- Export with Giotto in the flat style. The style loads Inter and JetBrains Mono from Google Fonts,
  and the export puts them inside the file (only the characters used), because an image cannot use
  the page's web fonts:

  ```bash
  # from hindsight-docs/; needs Giotto with the flat style (nicoloboschi/giotto#4)
  G=../node_modules/giotto
  npx giotto export figures/blog/<name>.json static/img/blog/<name>.svg --static --theme light --style $G/styles/flat.json
  npx giotto export figures/blog/<name>.json static/img/blog/<name>-dark.svg --static --theme dark --style $G/styles/flat.json
  ```

- About 1000px wide, so it fits the blog column at full size.
- In MDX, show both with `ThemedImage`:

  ```mdx
  import ThemedImage from '@theme/ThemedImage';
  import useBaseUrl from '@docusaurus/useBaseUrl';

  <ThemedImage
    alt="What the diagram says, in one or two sentences."
    sources={{ light: useBaseUrl("/img/blog/<name>.svg"), dark: useBaseUrl("/img/blog/<name>-dark.svg") }}
  />
  ```

## Not yet in this style

The interactive figures in `figures/*.json` (played by `src/components/Figure`) still use Giotto's
default look. Move them to the flat style when they are next touched: the player takes a style
through its `fig-style` attribute.
