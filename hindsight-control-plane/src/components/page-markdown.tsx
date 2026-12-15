"use client";

import { isValidElement, useEffect, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import { normalizeMarkdown, REMARK_PLUGINS } from "./compact-markdown";

type MermaidTheme = "default" | "dark";

// Rendered SVG per theme and source. A re-mount skips the work, and the PDF export
// (static markup, where no effect runs) prints the diagrams `prerenderMermaid` put here.
const svgCache = new Map<string, string>();
const cacheKey = (theme: MermaidTheme, code: string) => `${theme}\n${code}`;
let renderSeq = 0;

/** The diagram as SVG, or null when mermaid cannot parse it. mermaid is large, so it
 *  is imported on first use, in the browser only. */
export async function renderMermaid(code: string, theme: MermaidTheme): Promise<string | null> {
  const key = cacheKey(theme, code);
  const cached = svgCache.get(key);
  if (cached !== undefined) return cached;
  try {
    const { default: mermaid } = await import("mermaid");
    // strict: page bodies are model-written from bank content, so the SVG gets no
    // scripts or click handlers. suppressErrorRendering: a bad diagram throws
    // (we show its source) instead of drawing mermaid's "syntax error" bomb.
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      theme,
    });
    const { svg } = await mermaid.render(`page-mermaid-${++renderSeq}`, code);
    svgCache.set(key, svg);
    return svg;
  } catch {
    return null;
  }
}

/** Render every ```mermaid block of `body` into the cache, for the PDF export. */
export async function prerenderMermaid(body: string, theme: MermaidTheme): Promise<void> {
  // ponytail: a regex, not a markdown parse; a block it misses just prints as code.
  const blocks = Array.from(body.matchAll(/^```mermaid[^\n]*\n([\s\S]*?)^```/gm), (m) =>
    m[1].trim()
  );
  await Promise.all(blocks.map((code) => renderMermaid(code, theme)));
}

/** The mermaid source when `children` (what react-markdown puts in a <pre>) is a
 *  ```mermaid code block, else null. */
function mermaidSource(children: ReactNode): string | null {
  if (!isValidElement<{ className?: string; children?: ReactNode }>(children)) return null;
  if (children.props.className !== "language-mermaid") return null;
  return String(children.props.children ?? "").trim();
}

function MermaidDiagram({ code, theme }: { code: string; theme: MermaidTheme }) {
  const [svg, setSvg] = useState(() => svgCache.get(cacheKey(theme, code)) ?? null);
  useEffect(() => {
    let live = true;
    renderMermaid(code, theme).then((s) => live && setSvg(s));
    return () => {
      live = false;
    };
  }, [code, theme]);
  if (svg === null) {
    // Still loading, or it does not parse: the source is the honest fallback.
    return (
      <pre>
        <code className="language-mermaid">{code}</code>
      </pre>
    );
  }
  return (
    <div
      className="not-prose my-4 flex justify-center overflow-x-auto [&_svg]:h-auto [&_svg]:max-w-full"
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}

/** A whole page body, read like a document: real headings and spacing, and
 *  ```mermaid blocks drawn as diagrams. Small panels keep CompactMarkdown. */
export function PageMarkdown({
  children,
  mermaidTheme = "default",
}: {
  children: string;
  mermaidTheme?: MermaidTheme;
}) {
  return (
    // prose-sm keeps body text at 14px, like the rest of the app. Headings step down
    // from the page title above (24px): h1 20px, h2 18px, h3 16px. Tables and code
    // blocks get 13px; prose-sm would shrink them to 12px and code inside a block to 10px.
    <div className="prose prose-sm dark:prose-invert max-w-none prose-h1:text-xl prose-h2:text-lg prose-h3:text-base prose-a:text-primary prose-table:my-0 prose-table:text-[13px] prose-pre:text-[13px] [&_pre_code]:[font-size:inherit]">
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        components={{
          // `node` (the syntax tree) is dropped so it is not written out as an attribute.
          // eslint-disable-next-line @typescript-eslint/no-unused-vars
          pre: ({ node, children: preChildren, ...props }) => {
            const source = mermaidSource(preChildren);
            return source === null ? (
              <pre {...props}>{preChildren}</pre>
            ) : (
              <MermaidDiagram code={source} theme={mermaidTheme} />
            );
          },
          // Wide tables scroll inside the page instead of pushing it sideways on a phone.
          // The margin sits on this wrapper: the scroll box would stop the table's own
          // margin from collapsing into the heading's, leaving a double gap.
          // eslint-disable-next-line @typescript-eslint/no-unused-vars
          table: ({ node, ...props }) => (
            <div className="my-5 overflow-x-auto">
              <table {...props} />
            </div>
          ),
        }}
      >
        {normalizeMarkdown(children)}
      </ReactMarkdown>
    </div>
  );
}
