/**
 * Page bodies read like a document, and ```mermaid blocks become diagrams (#7429).
 *
 * mermaid needs a real DOM, so it is mocked: these tests cover which blocks go to
 * it, and that a diagram it cannot draw falls back to its source.
 */
import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

const render = vi.fn();
vi.mock("mermaid", () => ({ default: { initialize: vi.fn(), render } }));

import { PageMarkdown, prerenderMermaid, renderMermaid } from "@/components/page-markdown";

const FLOW = "flowchart LR\n  A --> B";
const BODY = `# Title\n\n\`\`\`mermaid\n${FLOW}\n\`\`\`\n\n\`\`\`python\nprint(1)\n\`\`\`\n`;


describe("PageMarkdown", () => {
  it("renders real headings, not the compact uppercase labels", () => {
    const html = renderToStaticMarkup(<PageMarkdown>{"# Title\n\n## Section"}</PageMarkdown>);
    expect(html).toContain("<h1>Title</h1>");
    expect(html).toContain("<h2>Section</h2>");
    expect(html).toContain('class="prose');
  });

  it("shows a mermaid block's source until it is drawn, and other code as code", () => {
    const html = renderToStaticMarkup(<PageMarkdown>{BODY}</PageMarkdown>);
    expect(html).toContain('<code class="language-mermaid">flowchart LR\n  A --&gt; B</code>');
    expect(html).toContain('<pre><code class="language-python">print(1)\n</code></pre>');
    expect(html).not.toContain("<svg");
  });

  it("prints a pre-rendered diagram as SVG", async () => {
    render.mockResolvedValue({ svg: "<svg>drawn</svg>" });
    await prerenderMermaid(BODY.replace("A --> B", "A --> C"), "default");
    expect(render).toHaveBeenCalledWith(expect.any(String), "flowchart LR\n  A --> C");

    const html = renderToStaticMarkup(
      <PageMarkdown>{BODY.replace("A --> B", "A --> C")}</PageMarkdown>
    );
    expect(html).toContain("<svg>drawn</svg>");
    expect(html).not.toContain("language-mermaid");
    expect(html).toContain("language-python");
  });
});

describe("renderMermaid", () => {
  it("returns null when mermaid cannot parse the diagram, so the source stays", async () => {
    render.mockImplementation(async () => {
      throw new Error("Parse error on line 1");
    });
    expect(await renderMermaid("not a diagram", "default")).toBeNull();
    expect(
      renderToStaticMarkup(<PageMarkdown>{"```mermaid\nnot a diagram\n```"}</PageMarkdown>)
    ).toContain('<code class="language-mermaid">not a diagram</code>');
  });

  it("draws each theme separately", async () => {
    render.mockClear();
    render.mockResolvedValue({ svg: "<svg/>" });
    await renderMermaid("graph TD; X-->Y", "default");
    await renderMermaid("graph TD; X-->Y", "dark");
    await renderMermaid("graph TD; X-->Y", "dark");
    expect(render).toHaveBeenCalledTimes(2);
  });
});
