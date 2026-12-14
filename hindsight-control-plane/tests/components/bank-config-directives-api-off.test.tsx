// @vitest-environment jsdom
/**
 * With the bank config API off, the Configuration tab still manages directives
 * (#7427): their endpoints don't depend on that flag.
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

vi.mock("next-intl", () => {
  const t = (key: string) => key;
  return { useTranslations: () => Object.assign(t, { rich: t }) };
});
vi.mock("sonner", () => ({ toast: { warning: vi.fn(), error: vi.fn(), success: vi.fn() } }));
vi.mock("@/lib/bank-context", () => ({ useBank: () => ({ currentBank: "agents" }) }));
vi.mock("@/lib/features-context", () => ({
  useFeatures: () => ({ features: { bank_config_api: false } }),
}));

const api = vi.hoisted(() => ({
  getBankConfig: vi.fn(() => new Promise(() => {})),
  listBankAliases: vi.fn(() => new Promise(() => {})),
  listAllDirectives: vi.fn(() =>
    Promise.resolve([{ id: "d1", name: "Be brief", content: "Answer briefly.", tags: [] }])
  ),
  previewConsolidationStrategies: vi.fn(() => new Promise(() => {})),
  listTags: vi.fn(() => Promise.resolve({ items: [] })),
}));
vi.mock("@/lib/api", () => ({ client: api }));

const { BankConfigView } = await import("@/components/bank-config-view");

afterEach(cleanup);

describe("BankConfigView with the bank config API off", () => {
  it("shows the disabled note and still lists the bank's directives", async () => {
    render(<BankConfigView />);
    expect(screen.getByText("apiDisabledTitle")).toBeTruthy();
    expect(await screen.findByText("Be brief")).toBeTruthy();
    expect(api.listAllDirectives).toHaveBeenCalledWith("agents");
  });
});
