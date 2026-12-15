/**
 * Unit tests for the deleteDocuments wrapper (#6979): the camelCase options must reach the
 * POST body under their API names, or a filter is silently dropped and selects more.
 */

import { HindsightClient } from "../src";
import * as sdk from "../generated/sdk.gen";

jest.mock("../generated/sdk.gen");

const mockedDelete = sdk.deleteDocuments as jest.MockedFunction<typeof sdk.deleteDocuments>;

describe("deleteDocuments mapping", () => {
  let client: HindsightClient;

  beforeEach(() => {
    client = new HindsightClient({ baseUrl: "http://localhost:8888" });
    mockedDelete.mockReset();
    mockedDelete.mockResolvedValue({ data: { dry_run: true } } as any);
  });

  test("forwards every selector field and dry_run", async () => {
    await client.deleteDocuments("bank-1", {
      documentIds: ["a"],
      idPrefix: "git:",
      tags: ["repo"],
      tagsMatch: "all",
      metadata: { source: "git-diff" },
      dryRun: true,
    });

    expect(mockedDelete).toHaveBeenCalledWith(
      expect.objectContaining({
        path: { bank_id: "bank-1" },
        body: {
          document_ids: ["a"],
          id_prefix: "git:",
          tags: ["repo"],
          tags_match: "all",
          metadata: { source: "git-diff" },
          dry_run: true,
        },
      })
    );
  });
});
