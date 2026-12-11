import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DATAPLANE_URL } from "@/lib/hindsight-client";
import { GET } from "@/app/api/files/download/route";

// A real storage key: bank segment percent-encoded by key_segment(), dot included.
const KEY = "tenants/public/banks/my%2Ebank/exports/x/a.zip";

async function download(headers: Record<string, string>, key = KEY) {
  const fetchMock = vi.fn().mockResolvedValue(new Response("bytes", { headers }));
  vi.stubGlobal("fetch", fetchMock);
  const res = await GET(
    new NextRequest(`http://localhost/api/files/download?key=${encodeURIComponent(key)}`)
  );
  return { res, fetchMock };
}

describe("GET /api/files/download", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("proxies the storage key to the dataplane, keeping the key's own escapes", async () => {
    const { res, fetchMock } = await download({ "content-type": "application/zip" });
    expect(res.status).toBe(200);
    expect(fetchMock.mock.calls[0][0]).toBe(
      `${DATAPLANE_URL}/v1/default/files/download/tenants/public/banks/my%252Ebank/exports/x/a.zip`
    );
    expect(await res.text()).toBe("bytes");
  });

  it.each(["", "banks/../../v1/default/banks", "banks/./x", "/banks/x"])(
    "refuses a key that could leave the download endpoint: %j",
    async (key) => {
      const { res, fetchMock } = await download({}, key);
      expect(res.status).toBe(400);
      expect(fetchMock).not.toHaveBeenCalled();
    }
  );

  it("keeps the dataplane's filename on a download", async () => {
    const { res } = await download({ "content-type": "application/zip", "content-disposition": 'attachment; filename="b.zip"' });
    expect(res.headers.get("content-disposition")).toBe('attachment; filename="b.zip"');
    expect(res.headers.get("content-security-policy")).toContain("sandbox");
  });

  it("turns an inline file into a download", async () => {
    const { res } = await download({ "content-type": "text/html", "content-disposition": 'inline; filename="x.html"' });
    expect(res.headers.get("content-disposition")).toBe('attachment; filename="x.html"');
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
  });

  it("names the download after the key when the dataplane gives no disposition", async () => {
    const { res } = await download({ "content-type": "image/svg+xml" });
    expect(res.headers.get("content-disposition")).toBe('attachment; filename="a.zip"');
  });
});
