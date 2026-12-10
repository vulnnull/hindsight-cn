import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DATAPLANE_URL } from "@/lib/hindsight-client";
import { GET } from "@/app/api/documents/transfer/route";

const KEY = "tenants/public/banks/b/exports/x/transfer.zip";

describe("GET /api/documents/transfer (export)", () => {
  afterEach(() => vi.unstubAllGlobals());

  // With S3/GCS/Azure file storage the operation's download_url is a presigned
  // object-store URL, not a dataplane path (#7400).
  it("downloads through the dataplane by storage key on object storage", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("/transfer/export")) return Response.json({ operation_id: "op1" });
      if (url.includes("/operations/op1"))
        return Response.json({
          status: "completed",
          result_metadata: {
            storage_key: KEY,
            download_url: "https://bucket.s3.amazonaws.com/" + KEY + "?X-Amz-Signature=abc",
          },
        });
      return new Response("zip-bytes", { headers: { "content-type": "application/zip" } });
    });
    vi.stubGlobal("fetch", fetchMock);

    const res = await GET(new NextRequest("http://localhost/api/documents/transfer?bank_id=b"));

    expect(res.status).toBe(200);
    expect(await res.text()).toBe("zip-bytes");
    expect(fetchMock.mock.calls.at(-1)?.[0]).toBe(`${DATAPLANE_URL}/v1/default/files/download/${KEY}`);
  });
});
