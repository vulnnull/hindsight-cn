// @vitest-environment jsdom
/**
 * The bank's directives, as rows in the Reflect config section. Each create,
 * edit and delete is its own request, applied at once — the section's Save
 * button never covers them.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

vi.mock("next-intl", () => ({
  useTranslations: () => (key: string) => key,
}));

const api = vi.hoisted(() => ({
  listAllDirectives: vi.fn(),
  createDirective: vi.fn(),
  updateDirective: vi.fn(),
  deleteDirective: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ client: api }));

const { DirectivesRows } = await import("@/components/directives-rows");

const POLICY = {
  id: "d1",
  name: "Competitor policy",
  content: "Never name rivals.",
  tags: ["sales"],
};

beforeEach(() => {
  api.listAllDirectives.mockResolvedValue([POLICY]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("DirectivesRows", () => {
  it("lists the bank's directives with their rule and tags", async () => {
    render(<DirectivesRows bankId="agents" />);

    expect(await screen.findByText("Competitor policy")).toBeTruthy();
    expect(screen.getByText("Never name rivals.")).toBeTruthy();
    expect(screen.getByText(/sales/)).toBeTruthy();
    expect(api.listAllDirectives).toHaveBeenCalledWith("agents");
  });

  it("creates a directive and shows it without a reload", async () => {
    api.createDirective.mockResolvedValue({
      id: "d2",
      name: "Cite",
      content: "Say the source.",
      tags: [],
    });
    render(<DirectivesRows bankId="agents" />);
    await screen.findByText("Competitor policy");

    fireEvent.click(screen.getByText("addDirective"));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("directiveNamePlaceholder"), {
      target: { value: "Cite" },
    });
    fireEvent.change(within(dialog).getByPlaceholderText("directiveRulePlaceholder"), {
      target: { value: "Say the source." },
    });
    fireEvent.click(within(dialog).getByText("create"));

    await waitFor(() =>
      expect(api.createDirective).toHaveBeenCalledWith("agents", {
        name: "Cite",
        content: "Say the source.",
        tags: undefined,
      })
    );
    expect(await screen.findByText("Cite")).toBeTruthy();
    expect(api.listAllDirectives).toHaveBeenCalledTimes(1);
  });

  it("edits a directive in place", async () => {
    api.updateDirective.mockResolvedValue({ ...POLICY, content: "Never name rivals, ever." });
    render(<DirectivesRows bankId="agents" />);
    await screen.findByText("Competitor policy");

    fireEvent.click(screen.getByLabelText("edit"));
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByPlaceholderText("directiveRulePlaceholder"), {
      target: { value: "Never name rivals, ever." },
    });
    fireEvent.click(within(dialog).getByText("save"));

    await waitFor(() =>
      expect(api.updateDirective).toHaveBeenCalledWith("agents", "d1", {
        name: "Competitor policy",
        content: "Never name rivals, ever.",
        tags: ["sales"],
      })
    );
    expect(await screen.findByText("Never name rivals, ever.")).toBeTruthy();
  });

  it("deletes only after confirming", async () => {
    api.deleteDirective.mockResolvedValue(undefined);
    render(<DirectivesRows bankId="agents" />);
    await screen.findByText("Competitor policy");

    fireEvent.click(screen.getByLabelText("delete"));
    expect(api.deleteDirective).not.toHaveBeenCalled();
    const confirm = await screen.findByRole("alertdialog");
    fireEvent.click(within(confirm).getByText("delete"));

    await waitFor(() => expect(api.deleteDirective).toHaveBeenCalledWith("agents", "d1"));
    await waitFor(() => expect(screen.queryByText("Competitor policy")).toBeNull());
  });
});
