/**
 * Bold that ends in punctuation right before CJK text (#6483).
 *
 * Plain CommonMark can't close `**` between `。` and `下`, so the page showed
 * literal asterisks. The CJK-friendly parser closes it.
 */
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { CompactMarkdown } from "@/components/compact-markdown";

describe("CompactMarkdown CJK emphasis", () => {
  it("bolds a sentence ending in 。 followed directly by more Chinese", () => {
    const html = renderToStaticMarkup(<CompactMarkdown>{"**结论。**下一句"}</CompactMarkdown>);
    expect(html).toMatch(/<strong[^>]*>结论。<\/strong>下一句/);
    expect(html).not.toContain("**");
  });

  it("leaves code spans alone", () => {
    const html = renderToStaticMarkup(<CompactMarkdown>{"`**a。**b`"}</CompactMarkdown>);
    expect(html).toContain("**a。**b");
    expect(html).not.toContain("<strong>");
  });
});
