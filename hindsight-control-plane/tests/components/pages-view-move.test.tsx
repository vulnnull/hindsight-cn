// @vitest-environment jsdom
/**
 * #7220: the Edit dialog moves an existing page into another folder. It sends `parent_id`
 * only when the folder changed, so a plain rename never moves the page.
 */
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { PageNode } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/banks/bank-a",
}));
vi.mock("next-intl", () => ({ useTranslations: () => (key: string) => key }));
vi.mock("@/lib/bank-context", () => ({ useBank: () => ({ currentBank: "bank-a" }) }));

function node(id: string, kind: "page" | "folder", name: string): PageNode {
  return {
    id,
    kind,
    name,
    parent_id: null,
    mental_model_id: kind === "page" ? `mm-${id}` : null,
    managed: false,
    description: kind === "page" ? "what to cook" : null,
    tags: [],
    timestamp: null,
    is_stale: null,
    trigger: null,
    children: [],
  };
}

const updatePageNode = vi.fn(async () => ({}));
vi.mock("@/lib/api", () => ({
  client: {
    getPageTree: vi.fn(async () => ({
      roots: [node("kp-page", "page", "Pasta"), node("kp-folder", "folder", "Recipes")],
    })),
    getPage: vi.fn(async (_bank: string, id: string) => ({
      id,
      name: "Pasta",
      type: "page",
      description: "what to cook",
      tags: [],
      timestamp: null,
      body: "body",
      markdown: "markdown",
    })),
    getMentalModel: vi.fn(async () => ({
      reflect_response: { based_on: { world: [], experience: [], observation: [] } },
    })),
    updatePageNode: (...args: unknown[]) => updatePageNode(...(args as [])),
    searchPages: vi.fn(),
  },
}));
vi.mock("@/components/page-markdown", () => ({
  PageMarkdown: ({ children }: { children?: string }) => <div>{children}</div>,
}));
vi.mock("@/lib/theme-context", () => ({ useTheme: () => ({ theme: "light" }) }));
vi.mock("@/components/mental-model-detail-modal", () => ({ MentalModelDetailModal: () => null }));

const { PagesView } = await import("@/components/pages-view");

beforeAll(() => {
  // Radix Select needs these, which jsdom lacks.
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => {};
  Element.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  cleanup();
  updatePageNode.mockClear();
});

async function openEdit() {
  render(<PagesView />);
  fireEvent.click(await screen.findByRole("button", { name: "editButton" }, { timeout: 5000 }));
  return screen.getByRole("dialog");
}

describe("PagesView move page", () => {
  it("sends the new parent when the folder changes", async () => {
    const dialog = await openEdit();
    fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "Enter" });
    fireEvent.click(await screen.findByRole("option", { name: "Recipes" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "saveChanges" })
    );

    await waitFor(() =>
      expect(updatePageNode).toHaveBeenCalledWith("bank-a", "kp-page", {
        name: "Pasta",
        source_query: "what to cook",
        parent_id: "kp-folder",
      })
    );
  });

  it("leaves the parent out on a plain save", async () => {
    const dialog = await openEdit();
    fireEvent.click(within(dialog).getByRole("button", { name: "saveChanges" }));

    await waitFor(() =>
      expect(updatePageNode).toHaveBeenCalledWith("bank-a", "kp-page", {
        name: "Pasta",
        source_query: "what to cook",
      })
    );
  });
});
