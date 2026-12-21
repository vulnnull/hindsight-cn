import { readdirSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Agent, getGlobalDispatcher, setGlobalDispatcher } from "undici";
import { afterEach, describe, expect, it, vi } from "vitest";
import { describeError } from "./log";
import {
  DEFAULT_MAX_PARALLEL_RETAINS,
  DEFAULT_OBSERVATION_SCOPES,
  HindsightClient,
  isNoAnswerError,
  localIsoTimestamp,
  REFLECT_SOURCE_MAX_CHARS,
  ReflectError,
  retryAfterMs,
} from "./hindsight";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function jsonResponse(status: number, body: unknown, headers?: Record<string, string>): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...(headers ?? {}) },
  });
}

describe("HindsightClient.maxParallelRetains", () => {
  it("defaults to 10 when not provided", () => {
    const c = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    expect(c.maxParallelRetains).toBe(DEFAULT_MAX_PARALLEL_RETAINS);
  });

  it("honours the configured cap", () => {
    const c = new HindsightClient({ apiUrl: "http://x", bank: "b", maxParallelRetains: 3 });
    expect(c.maxParallelRetains).toBe(3);
  });
});

describe("HindsightClient document-list safety", () => {
  it("uses strict strategy-tag matching on every page", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "shared-bank" });
    const firstPage = Array.from({ length: 500 }, (_, i) => ({ id: `git:${i}` }));
    const fetchMock = vi.fn(async (_url: string | URL | Request) => {
      const offset = String(_url).includes("offset=500") ? 500 : 0;
      return jsonResponse(200, {
        items: offset === 0 ? firstPage : [{ id: "git:500" }],
        total: 501,
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const ids = await client.listDocumentIds("source:git", "all_strict");

    expect(ids.size).toBe(501);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      "http://x/v1/default/banks/shared-bank/documents?tags=source%3Agit&tags_match=all_strict&limit=500&offset=0"
    );
    expect(String(fetchMock.mock.calls[1][0])).toBe(
      "http://x/v1/default/banks/shared-bank/documents?tags=source%3Agit&tags_match=all_strict&limit=500&offset=500"
    );
  });

  it("follows next_cursor instead of stepping offset when the server hands one out", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "shared-bank" });
    const fullPage = (from: number) =>
      Array.from({ length: 500 }, (_, i) => ({ id: `git:${from + i}` }));
    const fetchMock = vi.fn(async (_url: string | URL | Request) => {
      const url = String(_url);
      if (url.includes("cursor=c2"))
        return jsonResponse(200, { items: [{ id: "git:1000" }], total: 1001 });
      if (url.includes("cursor=c1"))
        return jsonResponse(200, { items: fullPage(500), total: 1001, next_cursor: "c2" });
      return jsonResponse(200, { items: fullPage(0), total: 1001, next_cursor: "c1" });
    });
    vi.stubGlobal("fetch", fetchMock);

    const ids = await client.listDocumentIds("source:git", "all_strict");

    expect(ids.size).toBe(1001);
    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls).toHaveLength(3);
    expect(urls[0]).toContain("limit=500&offset=0");
    expect(urls[1]).toContain("limit=500&cursor=c1");
    expect(urls[2]).toContain("limit=500&cursor=c2");
    expect(urls.slice(1).some((u) => u.includes("offset="))).toBe(false);
  });

  it("preserves the inclusive all mode for existing callers that do not opt into strict matching", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "shared-bank" });
    const fetchMock = vi.fn(async (_url: string | URL | Request) =>
      jsonResponse(200, { items: [], total: 0 })
    );
    vi.stubGlobal("fetch", fetchMock);

    await client.listDocumentIds("custom:scope");

    expect(String(fetchMock.mock.calls[0][0])).toContain(
      "tags=custom%3Ascope&tags_match=all&limit=500&offset=0"
    );
  });
});

describe("HindsightClient.documentTags", () => {
  it("reads one document's tags from the tag-narrowed listing, never a text search (#7214)", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "shared-bank" });
    const fetchMock = vi.fn(async (_url: string | URL | Request) =>
      jsonResponse(200, {
        items: [
          { id: "gitlog:repo-fork", tags: ["source:git-log", "gitlog-head:aaa"] },
          { id: "gitlog:repo", tags: ["source:git-log", "gitlog-head:bbb"] },
        ],
        total: 2,
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    expect(await client.documentTags("gitlog:repo", "source:git-log")).toEqual([
      "source:git-log",
      "gitlog-head:bbb",
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toBe(
      "http://x/v1/default/banks/shared-bank/documents?tags=source%3Agit-log&tags_match=all_strict&limit=100&offset=0"
    );
    expect(url).not.toContain("q=");
  });

  it("pages past other documents under the tag, and answers undefined without the id", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "shared-bank" });
    const others = Array.from({ length: 100 }, (_, i) => ({ id: `gitlog:repo-${i}`, tags: [] }));
    const fetchMock = vi.fn(async (url: string | URL | Request) =>
      jsonResponse(200, {
        items: String(url).includes("offset=100") ? [{ id: "gitlog:repo-100", tags: [] }] : others,
        total: 101,
      })
    );
    vi.stubGlobal("fetch", fetchMock);

    expect(await client.documentTags("gitlog:repo", "source:git-log")).toBeUndefined();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[1][0])).toContain(
      "tags=source%3Agit-log&tags_match=all_strict&limit=100&offset=100"
    );
  });
});

describe("HindsightClient.hasDocuments", () => {
  it.each([
    [200, { items: [{ id: "a" }], total: 7 }, true],
    [200, { items: [], total: 0 }, false],
    [404, { detail: "Bank not found" }, false],
  ])("status %s %j -> %s", async (status, body, expected) => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(status, body));
    vi.stubGlobal("fetch", fetchMock);
    expect(await client.hasDocuments()).toBe(expected);
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toBe(
      "http://x/v1/default/banks/b/documents?limit=1"
    );
  });

  it("throws on a server error, so a caller cannot read it as an empty bank", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(500, { detail: "boom" }))
    );
    await expect(client.hasDocuments()).rejects.toThrow();
  });
});

describe("HindsightClient.drain", () => {
  it("polls at most maxParallelRetains ops concurrently", async () => {
    const cap = 2;
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b", maxParallelRetains: cap });
    let inFlight = 0;
    let maxInFlight = 0;
    const fetchMock = vi.fn(async () => {
      inFlight++;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((r) => setTimeout(r, 5));
      inFlight--;
      return jsonResponse(200, { status: "completed" });
    });
    vi.stubGlobal("fetch", fetchMock);

    await client.drain(["1", "2", "3", "4", "5"], "test", 10_000);

    expect(maxInFlight).toBeLessThanOrEqual(cap);
    expect(maxInFlight).toBe(cap); // 5 ids against a 2-wide pool must actually hit the cap
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it("backs off by Retry-After when it exceeds the 10s floor", async () => {
    vi.useFakeTimers();
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(429, {}, { "Retry-After": "30" }));
    vi.stubGlobal("fetch", fetchMock);

    const p = client.drain(["1"], "test", 60_000);
    await vi.advanceTimersByTimeAsync(0); // first cycle completes → sleep 30s
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(10_000); // floor elapsed, but the header says 30s
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(20_000); // 30s elapsed → next cycle
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(60_000); // run out the 60-min cap
    await p;
  });

  it("caps the backoff however long Retry-After asks for", async () => {
    // The header is a hint, not a budget we owe the server: an hour-long value would otherwise
    // park the drain — and the background seed behind it — for that hour.
    vi.useFakeTimers();
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(429, {}, { "Retry-After": "3600" }));
    vi.stubGlobal("fetch", fetchMock);

    const p = client.drain(["1"], "test", 300_000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(60_000); // capped at 60s, not 3600s
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(300_000);
    await p;
  });

  it("uses the 10s floor when Retry-After is shorter than it", async () => {
    vi.useFakeTimers();
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(429, {}, { "Retry-After": "2" }));
    vi.stubGlobal("fetch", fetchMock);

    const p = client.drain(["1"], "test", 60_000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(2_000); // Retry-After=2s would have fired by now
    expect(fetchMock).toHaveBeenCalledTimes(1); // the 10s floor keeps us waiting
    await vi.advanceTimersByTimeAsync(8_000);
    expect(fetchMock).toHaveBeenCalledTimes(2); // floor elapsed → next cycle
    await vi.advanceTimersByTimeAsync(60_000);
    await p;
  });

  it("backs off 10s on a 429 that carries no Retry-After", async () => {
    vi.useFakeTimers();
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(429, {}));
    vi.stubGlobal("fetch", fetchMock);

    const p = client.drain(["1"], "test", 60_000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000); // the old 5s cycle would fire here
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(60_000);
    await p;
  });

  it("keeps the 5s cycle when ops stay pending without a 429", async () => {
    vi.useFakeTimers();
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async () => jsonResponse(200, { status: "running" }));
    vi.stubGlobal("fetch", fetchMock);

    const p = client.drain(["1"], "test", 60_000);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchMock).toHaveBeenCalledTimes(2); // 5s cycle preserved
    await vi.advanceTimersByTimeAsync(60_000);
    await p;
  });

  it("marks non-completed terminal ops as failed and drops them from polling", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const fetchMock = vi.fn(async (url: string | URL | Request) => {
      const id = String(url).split("/").pop();
      return id === "1"
        ? jsonResponse(200, { status: "failed" })
        : jsonResponse(200, { status: "completed" });
    });
    vi.stubGlobal("fetch", fetchMock);
    const log = vi.fn();
    const c = new HindsightClient({ apiUrl: "http://x", bank: "b", log });

    await c.drain(["1", "2"], "test", 10_000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(log).toHaveBeenCalledWith("[wait] test drained — 2 done, 1 failed");
  });

  it("a 403/404 poll fails the op at once instead of polling it until the timeout (#5080)", async () => {
    for (const status of [403, 404]) {
      const fetchMock = vi.fn(async () => jsonResponse(status, { detail: "nope" }));
      vi.stubGlobal("fetch", fetchMock);
      const log = vi.fn();
      const c = new HindsightClient({ apiUrl: "http://x", bank: "b", log });

      await c.drain(["1"], "test", 60_000);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(log).toHaveBeenCalledWith(`  … test op 1 -> HTTP ${status}, counted as failed`);
      expect(log).toHaveBeenCalledWith("[wait] test drained — 1 done, 1 failed");
    }
  });

  it("a 5xx poll is retried a bounded number of times, then fails the op", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => jsonResponse(503, {}));
    vi.stubGlobal("fetch", fetchMock);
    const log = vi.fn();
    const c = new HindsightClient({ apiUrl: "http://x", bank: "b", log });

    const p = c.drain(["1"], "test", 60 * 60 * 1000);
    await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
    await p;
    expect(fetchMock).toHaveBeenCalledTimes(12);
    expect(log).toHaveBeenCalledWith("[wait] test drained — 1 done, 1 failed");
  });
});

describe("retryAfterMs", () => {
  it("parses delta-seconds", () => {
    expect(retryAfterMs("30")).toBe(30_000);
    expect(retryAfterMs(" 2 ")).toBe(2_000);
  });

  it("parses an HTTP-date into a bounded delay", () => {
    const future = new Date(Date.now() + 60_000).toUTCString();
    const ms = retryAfterMs(future);
    expect(ms).toBeGreaterThan(50_000);
    expect(ms).toBeLessThanOrEqual(60_000);
  });

  it("returns 0 for absent or unparseable values", () => {
    expect(retryAfterMs(null)).toBe(0);
    expect(retryAfterMs(undefined)).toBe(0);
    expect(retryAfterMs("")).toBe(0);
    expect(retryAfterMs("soon")).toBe(0);
  });
});

describe("HindsightClient.retain — observation scoping", () => {
  async function retainItem(
    client: HindsightClient,
    tags: string[] = ["source:chat", "harness:claude-code"]
  ): Promise<Record<string, unknown>> {
    let sent: string | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init: RequestInit) => {
        sent = String(init.body);
        return jsonResponse(200, { operation_id: "op-1" });
      })
    );
    await client.retain("c", "ctx", "doc-1", tags, "conversation");
    const body = JSON.parse(String(sent)) as { items: Record<string, unknown>[] };
    return body.items[0];
  }

  it("defaults every retain to the single global scope, so two agents on one repo build ONE set of observations (#3564)", async () => {
    expect(DEFAULT_OBSERVATION_SCOPES).toBe("shared");
    const item = await retainItem(new HindsightClient({ apiUrl: "http://x", bank: "b" }));
    expect(item.observation_scopes).toBe("shared");
    // The harness tag still travels: it is what the documents list filters and draws its logo from.
    expect(item.tags).toEqual(["source:chat", "harness:claude-code"]);
  });

  it("sends a configured scoping instead, including the server's own default", async () => {
    const combined = await retainItem(
      new HindsightClient({ apiUrl: "http://x", bank: "b", observationScopes: "combined" })
    );
    expect(combined.observation_scopes).toBe("combined");
    const explicit = await retainItem(
      new HindsightClient({ apiUrl: "http://x", bank: "b", observationScopes: [["project:demo"]] })
    );
    expect(explicit.observation_scopes).toEqual([["project:demo"]]);
  });
});

/**
 * `per_source` is the one scoping a static config cannot express. The server treats an explicit
 * scope list as UNCONDITIONAL — `_resolve_obs_tags_list` returns it verbatim without filtering
 * against the memory's own tags — so configuring `[[], ["source:git"], ["source:chat"]]` writes
 * every document into all three, and the `source:git` scope fills with beliefs built from chat
 * transcripts. Deriving the scope per document from its own `source:` tag is the only way to get
 * "what the commits say" apart from "what was discussed" while keeping the merged global set.
 *
 * It reads ONLY `source:`, so volatile provenance tags (a session id in `retainTags`) can never
 * become a scope — the failure mode `per_tag` would reintroduce.
 */
describe("HindsightClient.retain — per_source scoping", () => {
  async function retainItem(
    client: HindsightClient,
    tags: string[]
  ): Promise<Record<string, unknown>> {
    let sent: string | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init: RequestInit) => {
        sent = String(init.body);
        return jsonResponse(200, { operation_id: "op-1" });
      })
    );
    await client.retain("c", "ctx", "doc-1", tags, "conversation");
    const body = JSON.parse(String(sent)) as { items: Record<string, unknown>[] };
    return body.items[0];
  }

  const perSource = () =>
    new HindsightClient({ apiUrl: "http://x", bank: "b", observationScopes: "per_source" });

  it("keeps the global scope and adds the document's own source scope", async () => {
    const item = await retainItem(perSource(), ["source:chat", "harness:claude-code"]);
    expect(item.observation_scopes).toEqual([[], ["source:chat"]]);
  });

  it("scopes a git document apart from a chat one", async () => {
    const item = await retainItem(perSource(), ["source:git", "harness:claude-code"]);
    expect(item.observation_scopes).toEqual([[], ["source:git"]]);
  });

  it("falls back to the global scope alone when a document carries no source tag", async () => {
    const item = await retainItem(perSource(), ["knowledge:convention"]);
    expect(item.observation_scopes).toEqual([[]]);
  });

  // The commit-message seed carries `source:git` AND `source:git-log` (git.ts keeps
  // both so the cold-repo check can find it), so it writes to both scopes. That is
  // not duplication: `source:git-log` is fed only by the seed — what the commit
  // MESSAGES say — while `source:git` also collects every per-commit diff under
  // gitIngest: "full". Two questions, two answers, each deduplicated within itself.
  // A fact belonging to more than one axis is the design working, not a leak.
  it("gives a document carrying two source tags a scope for each", async () => {
    const item = await retainItem(perSource(), ["source:git", "source:git-log", "gitlog-head:abc"]);
    expect(item.observation_scopes).toEqual([[], ["source:git"], ["source:git-log"]]);
  });

  it("orders the scopes independently of the order the tags arrive in", async () => {
    const item = await retainItem(perSource(), ["source:git-log", "source:git"]);
    expect(item.observation_scopes).toEqual([[], ["source:git"], ["source:git-log"]]);
  });

  it("never lets a volatile provenance tag become a scope", async () => {
    const item = await retainItem(perSource(), [
      "source:chat",
      "hermes-session:20260829_101500_abc",
    ]);
    expect(item.observation_scopes).toEqual([[], ["source:chat"]]);
  });
});

/**
 * The scoping default lives in the client, so an entrypoint that forgets to forward the config
 * fails SOFTLY — it keeps writing correct memories and just ignores the user's `observationScopes`.
 * Nothing would notice, and the next harness added would copy the site that forgot. So assert it
 * over the whole family instead of per entrypoint, the way daemon.test.ts guards `ensureDaemon`.
 */
/**
 * #3600: the client captured `apiToken` at construction, so a long-lived host (dsh, Cline, Kilo,
 * Prime Agent, the MCP server) kept signing with a credential the operator had already replaced —
 * every call 401'd until the whole host restarted, while `hindsight_diagnose` read the file and
 * called it healthy.
 */
describe("HindsightClient credential refresh", () => {
  /** Stub fetch that only accepts one bearer token, and records what it was asked. */
  function server(accepted: () => string | undefined) {
    const calls: { auth: string | null; body: string | null }[] = [];
    const fetchMock = vi.fn(async (_url: string, init: RequestInit) => {
      const auth = new Headers(init.headers).get("Authorization");
      calls.push({ auth, body: (init.body as string) ?? null });
      const want = accepted();
      if (auth !== (want ? `Bearer ${want}` : null))
        return jsonResponse(401, { detail: "Authentication failed: Invalid API key" });
      return jsonResponse(200, { ok: true });
    });
    vi.stubGlobal("fetch", fetchMock);
    return { calls, fetchMock };
  }

  it("keeps the status and server detail in a capped error despite a long query (#6341)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(400, { detail: "invalid byte sequence for encoding UTF8" }))
    );
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const url = `http://x/v1/default/banks/b/search?q=${encodeURIComponent("知识页面".repeat(20))}`;
    const shown = await client.req("GET", url).then(
      () => "",
      (e) => describeError(e)
    );
    expect(shown).toContain("400");
    expect(shown).toContain("invalid byte sequence");
  });

  it("identifies itself with the integration's User-Agent", async () => {
    const { fetchMock } = server(() => undefined);
    await new HindsightClient({ apiUrl: "http://x", bank: "b" }).req("GET", "http://x/thing");
    const ua = new Headers(fetchMock.mock.calls[0][1].headers).get("User-Agent");
    expect(ua).toMatch(/^hindsight-coding-agents\/\d+\.\d+\.\d+/);
  });

  it("sends the configured extra headers, keeping its own Authorization (#6651)", async () => {
    const { fetchMock } = server(() => "key");
    await new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: "key",
      headers: { "CF-Access-Client-Id": "id.access", authorization: "Bearer other" },
    }).req("GET", "http://x/thing");
    const sent = new Headers(fetchMock.mock.calls[0][1].headers);
    expect(sent.get("CF-Access-Client-Id")).toBe("id.access");
    expect(sent.get("Authorization")).toBe("Bearer key");
  });

  it("recovers from a rotated credential without restarting the host", async () => {
    const { calls } = server(() => "new-key");
    let onDisk = "old-key";
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: onDisk,
      tokenProvider: () => onDisk,
    });

    onDisk = "new-key"; // the operator rotates the key while the host keeps running
    await client.req("GET", "http://x/thing");

    expect(calls.map((c) => c.auth)).toEqual(["Bearer old-key", "Bearer new-key"]);
    expect(client.apiToken).toBe("new-key");
  });

  it("does not retry when the credential is unchanged — a wrong key stays one 401, not two", async () => {
    const { calls } = server(() => "right-key");
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: "wrong-key",
      tokenProvider: () => "wrong-key",
    });

    await expect(client.req("GET", "http://x/thing")).rejects.toThrow(/401/);
    expect(calls).toHaveLength(1);
  });

  it("keeps the last credential that worked when the provider throws", async () => {
    const { calls } = server(() => "any");
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: "good-key",
      // A half-written config file must not leave the client with no credential at all.
      tokenProvider: () => {
        throw new Error("unparseable config");
      },
    });

    await expect(client.req("GET", "http://x/thing")).rejects.toThrow(/401/);
    expect(calls).toHaveLength(1);
    expect(client.apiToken).toBe("good-key");
  });

  it("leaves a provider-less client exactly as it was", async () => {
    const { calls } = server(() => "any");
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b", apiToken: "stale" });

    await expect(client.req("GET", "http://x/thing")).rejects.toThrow(/401/);
    expect(calls).toHaveLength(1);
  });

  it("replays the body of a retried POST", async () => {
    const { calls } = server(() => "new-key");
    let onDisk = "old-key";
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: onDisk,
      tokenProvider: () => onDisk,
    });

    onDisk = "new-key";
    await client.req("POST", "http://x/thing", { hello: "world" });

    expect(calls.map((c) => c.body)).toEqual([
      JSON.stringify({ hello: "world" }),
      JSON.stringify({ hello: "world" }),
    ]);
  });

  // reflect() and the drain poll used to fetch directly, so a recovery wired only into req() would
  // have left them failing forever — which is how the bug read: hooks worked, tools did not.
  it("recovers on the reflect path too, not just the generic request path", async () => {
    const { calls } = server(() => "new-key");
    let onDisk = "old-key";
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      apiToken: onDisk,
      tokenProvider: () => onDisk,
    });

    onDisk = "new-key";
    await client.reflect("why?", { timeoutMs: 5_000 });
    expect(calls.map((c) => c.auth)).toEqual(["Bearer old-key", "Bearer new-key"]);
  });

  it("says whether a credential was even sent, which the server's 401 cannot", async () => {
    server(() => "needed");
    const none = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    await expect(none.req("GET", "http://x/thing")).rejects.toThrow(/no apiToken is configured/);

    const wrong = new HindsightClient({ apiUrl: "http://x", bank: "b", apiToken: "nope" });
    await expect(wrong.req("GET", "http://x/thing")).rejects.toThrow(/was rejected/);
  });
});

/**
 * The other half of the same invariant: forwarding the config is worthless if a write path skips
 * the client method that SENDS it. One bank must consolidate into exactly one observation scope
 * (#3564), and `retain()` is the only place that puts `observation_scopes` on the wire — so a
 * second `/memories` POST anywhere would quietly consolidate under the server's `combined`
 * default, splitting the repo's beliefs per tag combination again. No unit test would fail: the
 * new path writes perfectly good memories. Hence a check over the whole source tree.
 */
describe("every memory write goes through the one call site that scopes it", () => {
  const SRC = fileURLToPath(new URL("..", import.meta.url));

  function sourceFiles(dir: string, prefix = ""): string[] {
    return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory())
        return entry.name === "e2e" ? [] : sourceFiles(join(dir, entry.name), rel);
      return entry.name.endsWith(".ts") && !entry.name.includes(".test.") ? [rel] : [];
    });
  }

  it("has no module addressing the memories endpoint except the client", () => {
    const writers = sourceFiles(SRC).filter((rel) =>
      readFileSync(join(SRC, rel), "utf8").includes('"/memories')
    );
    expect(writers).toEqual(["core/hindsight.ts"]);
  });

  it("keeps that call site inside retain(), with the scoping on the item it posts", () => {
    const src = readFileSync(join(SRC, "core/hindsight.ts"), "utf8");
    expect(src.match(/bankUrl\("\/memories"\)/g)).toHaveLength(1);
    // Everything between retain()'s signature and the POST is the body it builds; the scoping
    // has to be set in there, not left to whatever the server defaults to.
    const body = src.slice(src.indexOf("async retain("), src.indexOf('bankUrl("/memories")'));
    // The scoping may be derived per document (see `per_source`), but it must still be set on the
    // item here and still come from the configured value — not from a server default.
    expect(body).toMatch(/observation_scopes: .*this\.observationScopes/);
  });
});

describe("every client-building entrypoint forwards observationScopes and apiHeaders", () => {
  const SRC = fileURLToPath(new URL("..", import.meta.url));

  function sourceFiles(dir: string, prefix = ""): string[] {
    return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory())
        return entry.name === "e2e" ? [] : sourceFiles(join(dir, entry.name), rel);
      return entry.name.endsWith(".ts") && !entry.name.includes(".test.") ? [rel] : [];
    });
  }

  /** Clients that never retain: the session client only appends, and the session's own scopes
   *  ride in its options (sessionOptions in core/session-sync.ts). */
  const NO_RETAIN = ["core/live-entry.ts"];

  it("has no module that builds a client without passing cfg.observationScopes", () => {
    const dropped = sourceFiles(SRC).filter((rel) => {
      if (NO_RETAIN.includes(rel)) return false;
      const src = readFileSync(join(SRC, rel), "utf8");
      // `makeClient({` is the hook/session-start seam: the ClientOpts are built there even though
      // the constructor call itself is the injected default further up the file.
      const buildsClient = src.includes("new HindsightClient({") || src.includes("makeClient({");
      return buildsClient && !src.includes("observationScopes:");
    });
    expect(dropped).toEqual([]);
  });

  // recallTags is what keeps another repo's memories out of a shared bank's answers (#4226). A
  // site that reads (it forwards recallOptions) but drops it answers from the whole bank.
  it("has no reading client without the configured recallTags", () => {
    const dropped = sourceFiles(SRC).filter((rel) => {
      const src = readFileSync(join(SRC, rel), "utf8");
      return (
        src.includes("recallOptions: cfg.recallOptions") &&
        !src.includes("recallTags: resolveRecallTags(")
      );
    });
    expect(dropped).toEqual([]);
  });

  // A site that drops `headers` fails HARD for its user — behind Cloudflare Access every request
  // from it is refused at the edge — but only on the one path that forgot (#6651).
  it("has no client construction without the configured apiHeaders", () => {
    const dropped = sourceFiles(SRC).filter((rel) => {
      const src = readFileSync(join(SRC, rel), "utf8");
      // A call's options start after whitespace (a newline, or a space on one line); the doc
      // comments that name it write `({...})`. Matching only a newline missed a one-line call.
      const builds = (src.match(/(new HindsightClient|makeClient)\(\{\s/g) ?? []).length;
      return builds > 0 && (src.match(/headers: cfg\.apiHeaders/g) ?? []).length < builds;
    });
    expect(dropped).toEqual([]);
  });
});

describe("HindsightClient.reflect failures", () => {
  it("disables Bun's socket idle timeout when the request has its own deadline (#6431)", async () => {
    vi.stubGlobal("Bun", {});
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { text: "answer" })
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });

    await expect(client.reflect("why?", { timeoutMs: 900_000 })).resolves.toBe("answer");

    expect(fetchMock.mock.calls[0][1]).toMatchObject({ timeout: false });
    expect(fetchMock.mock.calls[0][1]?.signal).toBeInstanceOf(AbortSignal);
  });

  it("leaves fetch's own timeout alone outside Bun (#6431)", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { text: "answer" })
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });

    await expect(client.reflect("why?", { timeoutMs: 900_000 })).resolves.toBe("answer");

    expect(fetchMock.mock.calls[0][1]).not.toHaveProperty("timeout");
  });

  it("keeps the server's error body, not just the status", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(500, { detail: "tool_call ids must be unique" }))
    );
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });

    await expect(client.reflect("why?", { timeoutMs: 5_000 })).rejects.toThrow(
      /^reflect 500 .*tool_call ids must be unique/
    );
  });

  it("names its own deadline instead of a bare 'operation was aborted'", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string | URL | Request, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
          })
      )
    );
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });

    await expect(client.reflect("why?", { timeoutMs: 10 })).rejects.toThrow(
      "reflect timed out after 10ms"
    );
  });

  it("types the failure so the hook can tell a fallback-worthy one apart", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const failWith = async (status: number) => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => jsonResponse(status, { detail: "x" }))
      );
      return client.reflect("why?", { timeoutMs: 5_000 }).catch((e: unknown) => e);
    };

    const e503 = await failWith(503);
    expect(e503).toBeInstanceOf(ReflectError);
    expect((e503 as ReflectError).status).toBe(503);
    expect((e503 as ReflectError).fallbackEligible).toBe(true);
    // A 4xx fails the same way on every endpoint (auth, missing bank): no fallback.
    expect(((await failWith(401)) as ReflectError).fallbackEligible).toBe(false);

    vi.stubGlobal(
      "fetch",
      vi.fn(
        (_url: string | URL | Request, init?: RequestInit) =>
          new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => reject(init.signal?.reason));
          })
      )
    );
    const timeout = (await client
      .reflect("why?", { timeoutMs: 10 })
      .catch((e) => e)) as ReflectError;
    expect(timeout.timedOut).toBe(true);
    expect(timeout.fallbackEligible).toBe(true);
  });

  it("is bounded by its own deadline, not undici's headersTimeout (#5504)", async () => {
    // Node's fetch cuts a request whose headers take longer than 300s, under any signal. Shrink
    // that default to 100ms on a real server that answers after 2s (undici's timers tick at
    // ~0.5-1s, so the gap must be wide): a deadline of 10s must win.
    const server = createServer((_req, res) =>
      setTimeout(() => res.end(JSON.stringify({ text: "late answer" })), 2_000)
    );
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const { port } = server.address() as AddressInfo;
    const original = getGlobalDispatcher();
    const shortHeadersTimeout = new Agent({ headersTimeout: 100 });
    setGlobalDispatcher(shortHeadersTimeout);
    try {
      const client = new HindsightClient({ apiUrl: `http://127.0.0.1:${port}`, bank: "b" });
      expect(await client.reflect("why?", { timeoutMs: 10_000 })).toBe("late answer");
    } finally {
      setGlobalDispatcher(original);
      await shortHeadersTimeout.close();
      server.close();
    }
  });
});

describe("HindsightClient.recallObservations", () => {
  it("merges recallOptions key-by-key over the defaults, leaving untouched keys alone", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [{ text: "only" }] })
    );
    vi.stubGlobal("fetch", fetchMock);

    await new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      recallOptions: { types: ["world", "experience"], max_tokens: 250, tags: ["t"] },
    }).recallObservations("goal", { timeoutMs: 5_000 });

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      query: "goal",
      query_timestamp: expect.any(String),
      types: ["world", "experience"],
      max_tokens: 250,
      // An option the client knows nothing about rides along untouched — the point of the object.
      tags: ["t"],
      // Not overridden, so the defaults stand.
      budget: "low",
      include: { entities: null },
    });
  });

  it("sends recallTags on recall and reflect, over a tags in recallOptions (#4226)", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { text: "a", results: [] })
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      recallOptions: { tags: ["other"] },
      recallTags: ["project:app"],
      recallTagsMatch: "any_strict",
    });
    await client.recallObservations("goal", { timeoutMs: 5_000 });
    await client.reflect("goal", { timeoutMs: 5_000 });
    for (const [, init] of fetchMock.mock.calls)
      expect(JSON.parse(String(init?.body))).toMatchObject({
        tags: ["project:app"],
        tags_match: "any_strict",
      });
  });

  it("sends no tag filter on reflect without recallTags", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { text: "a" })
    );
    vi.stubGlobal("fetch", fetchMock);
    await new HindsightClient({ apiUrl: "http://x", bank: "b" }).reflect("goal", {
      timeoutMs: 5_000,
    });
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      query: "goal",
      budget: "high",
    });
  });

  it("follows an observation with how many facts back it, when the server sends the count (#5078)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(200, {
          results: [
            { text: "Deploys run from the release branch", proof_count: 4 },
            { text: "A raw fact", proof_count: null },
            // A server before #6966 sends no count: the line is exactly what it was.
            { text: "From an older server" },
          ],
        })
      )
    );

    const out = await new HindsightClient({ apiUrl: "http://x", bank: "b" }).recallObservations(
      "goal",
      {
        timeoutMs: 5_000,
      }
    );

    expect(out).toEqual([
      "Deploys run from the release branch (sources: 4)",
      "A raw fact",
      "From an older server",
    ]);
  });

  it("asks for every fact type when recallOptions sets types to null", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [{ text: "only" }] })
    );
    vi.stubGlobal("fetch", fetchMock);

    await new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      recallOptions: { types: null },
    }).recallObservations("goal", { timeoutMs: 5_000 });

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body)).types).toBeNull();
  });

  // #7276: without a timestamp the server anchors "yesterday" to the UTC day.
  it("sends the local time with its UTC offset as query_timestamp", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [] })
    );
    vi.stubGlobal("fetch", fetchMock);
    await new HindsightClient({ apiUrl: "http://x", bank: "b" }).recallObservations("goal", {
      timeoutMs: 5_000,
    });
    const ts = JSON.parse(String(fetchMock.mock.calls[0][1]?.body)).query_timestamp as string;
    expect(ts).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/);
    // Same instant as now, give or take the test's own run time.
    expect(Math.abs(Date.parse(ts) - Date.now())).toBeLessThan(60_000);
  });

  it("lets a query_timestamp pinned in recallOptions win", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [] })
    );
    vi.stubGlobal("fetch", fetchMock);
    await new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      recallOptions: { query_timestamp: "2023-05-30T23:40:00" },
    }).recallObservations("goal", { timeoutMs: 5_000 });
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body)).query_timestamp).toBe(
      "2023-05-30T23:40:00"
    );
  });

  it("never lets recallOptions replace the query — the goal is not configurable", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [{ text: "only" }] })
    );
    vi.stubGlobal("fetch", fetchMock);

    await new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      recallOptions: { query: "a fixed string" },
    }).recallObservations("the real goal", { timeoutMs: 5_000 });

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body)).query).toBe("the real goal");
  });

  it("recalls only observations, low budget, no entities, and returns their texts in order", async () => {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, { results: [{ text: " first " }, { text: "" }, { text: "second" }] })
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });

    const out = await client.recallObservations("goal", { timeoutMs: 5_000 });

    expect(out).toEqual(["first", "second"]);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe("http://x/v1/default/banks/b/memories/recall");
    expect(JSON.parse(String(init?.body))).toEqual({
      query: "goal",
      query_timestamp: expect.any(String),
      types: ["observation"],
      budget: "low",
      max_tokens: 2000,
      include: { entities: null },
    });
  });
});

/**
 * #4868: the server gzips bodies >= 1 KB, and DSH runs plugins on a fetch that returns those bytes
 * undecoded — so every tool died in `.json()` on the gzip magic. Asking for `identity` means the
 * server never compresses, whatever fetch the host provides.
 */
describe("HindsightClient response encoding", () => {
  it("asks the server not to compress responses", async () => {
    const fetchMock = vi.fn(async (_url: string, _init: RequestInit) => jsonResponse(200, {}));
    vi.stubGlobal("fetch", fetchMock);
    await new HindsightClient({ apiUrl: "http://x", bank: "b" }).req("GET", "http://x/thing");
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get("Accept-Encoding")).toBe("identity");
  });
});

/**
 * #4886: every dist file is self-contained (tsup `noExternal`), so a runtime `dependencies` entry
 * only gives hosts something to resolve — and DSH's install check fails on the MCP SDK, whose root
 * export points at files its tarball does not ship.
 */
describe("package.json", () => {
  it("declares no runtime dependencies", () => {
    const pkg = JSON.parse(
      readFileSync(join(fileURLToPath(new URL(".", import.meta.url)), "../../package.json"), "utf8")
    ) as { dependencies?: Record<string, string> };
    expect(pkg.dependencies ?? {}).toEqual({});
  });
});

describe("HindsightClient rate-limit patience", () => {
  const retainOnce = (client: HindsightClient) =>
    client.retain("chat body", "developer chat", "chat:1", [], "conversation");

  it("fails fast on a 429 by default — a hook answers to its host's deadline", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(429, {}, { "Retry-After": "0" }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    await expect(retainOnce(client)).rejects.toMatchObject({ code: "rate_limited" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("waits out 429s and lands the write when given patience", async () => {
    // Cloud answers "Retry-After: 0"; deepen used to log "failed to enqueue" and drop the item.
    vi.useFakeTimers();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(429, {}, { "Retry-After": "0" }))
      .mockResolvedValueOnce(jsonResponse(429, {}, { "Retry-After": "0" }))
      .mockResolvedValueOnce(jsonResponse(200, { operation_id: "op-1" }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      rateLimitPatienceMs: 60_000,
    });
    const p = retainOnce(client);
    await vi.advanceTimersByTimeAsync(10_000);
    await p;
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(client.opIds).toEqual(["op-1"]);
    // the same payload every time — a retry must not change what is written
    const bodies = fetchMock.mock.calls.map((c) => (c[1] as RequestInit).body);
    expect(new Set(bodies).size).toBe(1);
  });

  it("gives up with RateLimitedError once the patience is spent", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => jsonResponse(429, {}, { "Retry-After": "0" }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({
      apiUrl: "http://x",
      bank: "b",
      rateLimitPatienceMs: 5_000,
    });
    const p = retainOnce(client);
    const settled = expect(p).rejects.toMatchObject({ code: "rate_limited" });
    await vi.advanceTimersByTimeAsync(60_000);
    await settled;
    expect(fetchMock.mock.calls.length).toBeGreaterThan(1);
    expect(fetchMock.mock.calls.length).toBeLessThan(6);
  });
});

// #6167/#6553: the page list had no limit of its own, so a server that never answered held the
// prompt hook for the full connect/request timeout.
describe("HindsightClient.listPages timeout", () => {
  it("gives up at its own limit against a server that never answers", async () => {
    const server = createServer(() => {}); // accepts, never responds
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    try {
      const { port } = server.address() as AddressInfo;
      const client = new HindsightClient({ apiUrl: `http://127.0.0.1:${port}`, bank: "b" });
      const t0 = Date.now();
      const err = await client.listPages({ timeoutMs: 200 }).catch((e: unknown) => e);
      expect(Date.now() - t0).toBeLessThan(2000);
      expect(isNoAnswerError(err)).toBe(true);
    } finally {
      server.closeAllConnections();
      await new Promise((r) => server.close(r));
    }
  });

  it("caps the connect wait at the request's own deadline, at most 5s", async () => {
    const server = createServer((_q, res) => res.end("{}"));
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const original = getGlobalDispatcher();
    // Named `Agent`, like Node's own: the client builds connect-capped siblings from its class.
    const connectTimeouts: unknown[] = [];
    class RecordingAgent extends Agent {
      constructor(opts: { connect?: { timeout?: number } } = {}) {
        super(opts);
        connectTimeouts.push(opts.connect?.timeout);
      }
    }
    Object.defineProperty(RecordingAgent, "name", { value: "Agent" });
    setGlobalDispatcher(new RecordingAgent());
    try {
      const { port } = server.address() as AddressInfo;
      const client = new HindsightClient({ apiUrl: `http://127.0.0.1:${port}`, bank: "b" });
      await client.listPages({ timeoutMs: 1200 });
      await client.listPages({ timeoutMs: 60_000 });
      expect(connectTimeouts.slice(1)).toEqual([2000, 5000]);
    } finally {
      setGlobalDispatcher(original);
      server.close();
    }
  });

  it("an error answer is not a missing answer", () => {
    expect(isNoAnswerError(new Error("GET http://h/x -> 500 boom"))).toBe(false);
    expect(
      isNoAnswerError(
        Object.assign(new TypeError("fetch failed"), { cause: { code: "ENOTFOUND" } })
      )
    ).toBe(true);
  });
});

describe("localIsoTimestamp", () => {
  // getTimezoneOffset is stubbed so the test does not depend on the machine's zone.
  const at = (offsetMin: number, y: number, mo: number, d: number, h: number, mi: number): Date => {
    const date = new Date(y, mo - 1, d, h, mi, 0);
    vi.spyOn(date, "getTimezoneOffset").mockReturnValue(offsetMin);
    return date;
  };
  afterEach(() => vi.restoreAllMocks());

  it("keeps the local wall clock and a positive offset (UTC+8 just after midnight)", () => {
    expect(localIsoTimestamp(at(-480, 2026, 12, 6, 0, 30))).toBe("2026-12-06T00:30:00+08:00");
  });

  it("writes negative and half-hour offsets", () => {
    expect(localIsoTimestamp(at(300, 2026, 1, 2, 23, 5))).toBe("2026-01-02T23:05:00-05:00");
    expect(localIsoTimestamp(at(-330, 2026, 1, 2, 3, 4))).toBe("2026-01-02T03:04:00+05:30");
    expect(localIsoTimestamp(at(0, 2026, 1, 2, 3, 4))).toBe("2026-01-02T03:04:00+00:00");
  });
});

// #7286: an auth proxy (Cloudflare Access) answers an expired token with a 302 to its login page on
// ANOTHER host. fetch followed it and got a 200 HTML page, so a retain "succeeded" and the session
// was marked saved. Real servers, because `redirected`/`url` only come from a real redirect.
describe("HindsightClient redirects", () => {
  type Seen = { path: string; token: string | undefined; method?: string; body: string };
  async function stubs(
    api: (seen: Seen, loginUrl: string) => { status: number; location?: string }
  ) {
    const seen: Seen[] = [];
    const loginHits: Record<string, string | string[] | undefined>[] = [];
    const login = createServer((q, res) => {
      loginHits.push(q.headers);
      res.writeHead(200, { "Content-Type": "text/html" });
      res.end("<html>Sign in</html>");
    });
    await new Promise<void>((r) => login.listen(0, r));
    // 127.0.0.1 vs localhost: the same machine, but a different HOST as far as the client knows.
    const loginUrl = `http://localhost:${(login.address() as AddressInfo).port}/cdn-cgi/access/login`;
    const apiServer = createServer(async (q, res) => {
      let body = "";
      for await (const chunk of q) body += chunk;
      const token = q.headers["cf-access-token"] as string | undefined;
      const s = { path: q.url ?? "", token, method: q.method, body };
      seen.push(s);
      const { status, location } = api(s, loginUrl);
      res.writeHead(status, {
        "Content-Type": "application/json",
        ...(location ? { Location: location } : {}),
      });
      res.end(status === 200 ? JSON.stringify({ operation_id: "op-1" }) : "");
    });
    await new Promise<void>((r) => apiServer.listen(0, "127.0.0.1", r));
    const apiUrl = `http://127.0.0.1:${(apiServer.address() as AddressInfo).port}`;
    const close = () => {
      login.close();
      apiServer.close();
    };
    return { apiUrl, seen, loginHits, close };
  }

  it("throws instead of reading another host's login page as a successful retain", async () => {
    const { apiUrl, close } = await stubs((_s, loginUrl) => ({ status: 302, location: loginUrl }));
    try {
      const client = new HindsightClient({ apiUrl, bank: "b" });
      await expect(client.retain("transcript", "ctx", "doc", [], "conversation")).rejects.toThrow(
        /redirected to http:\/\/localhost:\d+ and never reached Hindsight/
      );
      expect(client.opIds).toEqual([]);
    } finally {
      close();
    }
  });

  // #7675: fetch drops only Authorization on a cross-host redirect, so apiHeaders and the header
  // command's output reached the login host. It must get no request at all, retry included.
  it("never sends a request, or its headers, to the other host", async () => {
    const { apiUrl, seen, loginHits, close } = await stubs((_s, loginUrl) => ({
      status: 302,
      location: loginUrl,
    }));
    try {
      let n = 0;
      const client = new HindsightClient({
        apiUrl,
        bank: "b",
        apiToken: "tok",
        headers: { "x-secret": "s3cr3t" },
        headersProvider: async () => ({ "cf-access-token": `t${n++}` }),
      });
      await expect(client.retain("transcript", "ctx", "doc", [], "conversation")).rejects.toThrow(
        /redirected to http:\/\/localhost:\d+ and never reached Hindsight/
      );
      expect(seen).toHaveLength(2); // the refreshed header earned one retry, to the API only
      expect(loginHits).toEqual([]);
    } finally {
      close();
    }
  });

  it("still refuses another host's answer when the host's own fetch followed the redirect", async () => {
    const followed = new Response("<html>Sign in</html>", { status: 200 });
    Object.defineProperties(followed, {
      redirected: { value: true },
      url: { value: "http://login.example/cdn-cgi/access/login" },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => followed)
    );
    const client = new HindsightClient({ apiUrl: "http://api.example", bank: "b" });
    await expect(client.req("GET", "http://api.example/x")).rejects.toThrow(
      /redirected to http:\/\/login\.example and never reached Hindsight/
    );
  });

  it.each([
    [307, "POST", "POST", true],
    [308, "POST", "POST", true],
    [303, "POST", "GET", false],
    [302, "POST", "GET", false],
    [301, "POST", "GET", false],
    [302, "PUT", "PUT", true],
  ])("follows a same-host %i %s as fetch does", async (status, sent, followed, keepsBody) => {
    const { apiUrl, seen, close } = await stubs((s) =>
      s.path.startsWith("/moved") ? { status: 200 } : { status, location: `/moved${s.path}` }
    );
    try {
      const client = new HindsightClient({ apiUrl, bank: "b" });
      await client.req(sent, `${apiUrl}/x`, { a: 1 });
      expect(seen.map((s) => [s.path, s.method, s.body])).toEqual([
        ["/x", sent, '{"a":1}'],
        ["/moved/x", followed, keepsBody ? '{"a":1}' : ""],
      ]);
    } finally {
      close();
    }
  });

  // What fetch did on these hops, kept: another port or scheme on the same hostname loses
  // `Authorization` and `Cookie`, and a redirect that drops the body drops its `Content-*` headers.
  it("follows another port on the same hostname without Authorization, like fetch", async () => {
    const calls: { url: string; headers: Record<string, string> }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        calls.push({ url, headers: init.headers as Record<string, string> });
        return calls.length === 1
          ? new Response(null, { status: 303, headers: { Location: "http://api.example:9000/y" } })
          : jsonResponse(200, {});
      })
    );
    const client = new HindsightClient({
      apiUrl: "http://api.example",
      bank: "b",
      apiToken: "tok",
      headers: { "x-secret": "s", Cookie: "CF_Authorization=c", "Content-Language": "en" },
    });
    await client.req("POST", "http://api.example/x", { a: 1 });
    expect(calls.map((c) => c.url)).toEqual(["http://api.example/x", "http://api.example:9000/y"]);
    expect(calls[0].headers).toMatchObject({ Authorization: "Bearer tok", "x-secret": "s" });
    expect(calls[1].headers["x-secret"]).toBe("s");
    for (const h of ["Authorization", "Cookie", "Content-Type", "Content-Language"])
      expect(calls[1].headers).not.toHaveProperty(h);
  });

  it("refuses an https -> http downgrade on the same hostname", async () => {
    const fetchMock = vi.fn(
      async () => new Response(null, { status: 301, headers: { Location: "http://api.example/x" } })
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new HindsightClient({ apiUrl: "https://api.example", bank: "b" });
    await expect(client.req("GET", "https://api.example/x")).rejects.toThrow(
      /redirected to http:\/\/api\.example and never reached Hindsight — plain http, refused/
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("gives up on a same-host redirect loop", async () => {
    const { apiUrl, seen, close } = await stubs(() => ({ status: 307, location: "/again" }));
    try {
      const client = new HindsightClient({ apiUrl, bank: "b" });
      await expect(client.req("GET", `${apiUrl}/x`)).rejects.toThrow(
        /redirected more than 5 times/
      );
      expect(seen).toHaveLength(6);
    } finally {
      close();
    }
  });

  it("still follows a redirect on the same host", async () => {
    const { apiUrl, seen, close } = await stubs((s) =>
      s.path.startsWith("/moved") ? { status: 200 } : { status: 307, location: `/moved${s.path}` }
    );
    try {
      const client = new HindsightClient({ apiUrl, bank: "b" });
      await client.retain("transcript", "ctx", "doc", [], "conversation");
      expect(client.opIds).toEqual(["op-1"]);
      expect(seen.map((s) => s.path)).toEqual([
        "/v1/default/banks/b/memories",
        "/moved/v1/default/banks/b/memories",
      ]);
    } finally {
      close();
    }
  });

  it("re-runs the header command on a login redirect and retries once with the fresh value", async () => {
    const { apiUrl, seen, close } = await stubs((s, loginUrl) =>
      s.token === "fresh" ? { status: 200 } : { status: 302, location: loginUrl }
    );
    const asked: boolean[] = [];
    try {
      const client = new HindsightClient({
        apiUrl,
        bank: "b",
        headersProvider: async (refresh) => {
          asked.push(refresh);
          return { "cf-access-token": refresh ? "fresh" : "expired" };
        },
      });
      await client.retain("transcript", "ctx", "doc", [], "conversation");
      expect(client.opIds).toEqual(["op-1"]);
      expect(asked).toEqual([false, true]);
      expect(seen.map((s) => s.token)).toEqual(["expired", "fresh"]);
    } finally {
      close();
    }
  });

  it("re-runs the header command on a 403, and does not retry when the value did not change", async () => {
    const { apiUrl, seen, close } = await stubs(() => ({ status: 403 }));
    try {
      const client = new HindsightClient({
        apiUrl,
        bank: "b",
        headersProvider: async () => ({ "cf-access-token": "same" }),
      });
      await expect(client.req("GET", `${apiUrl}/thing`)).rejects.toThrow(/403/);
      expect(seen).toHaveLength(1);
    } finally {
      close();
    }
  });
});

describe("caller-named entities and reflect sources (#7271, #7270)", () => {
  function captureFetch(body: unknown) {
    const fetchMock = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) =>
      jsonResponse(200, body)
    );
    vi.stubGlobal("fetch", fetchMock);
    return () => JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
  }

  it("sends entities on the retain item only when some are given", async () => {
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    let sent = captureFetch({ operation_id: "op" });
    await client.retain("c", "ctx", "doc", [], "document", {
      entities: [{ text: "build-server", type: "HOST" }],
    });
    expect(sent().items[0].entities).toEqual([{ text: "build-server", type: "HOST" }]);

    for (const opts of [{}, { entities: [] }]) {
      sent = captureFetch({ operation_id: "op" });
      await client.retain("c", "ctx", "doc", [], "document", opts);
      expect(sent().items[0]).not.toHaveProperty("entities");
    }
  });

  it("reflectWithSources asks for the facts and returns each source's ids and capped text", async () => {
    const long = "x".repeat(REFLECT_SOURCE_MAX_CHARS + 50);
    const sent = captureFetch({
      text: " the answer ",
      based_on: {
        memories: [
          { id: "m1", text: "short", type: "world", document_id: "notes", context: "c" },
          { id: "m2", text: long, type: "observation", document_id: null },
        ],
      },
    });
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    const out = await client.reflectWithSources("why?", { timeoutMs: 5_000 });
    expect(sent()).toEqual({ query: "why?", budget: "high", include: { facts: {} } });
    expect(out.answer).toBe("the answer");
    expect(out.sources[0]).toEqual({
      id: "m1",
      document_id: "notes",
      type: "world",
      text: "short",
    });
    expect(out.sources[1].document_id).toBeNull();
    expect(out.sources[1].text).toBe(`${"x".repeat(REFLECT_SOURCE_MAX_CHARS)}…`);
  });

  it("reflectWithSources returns no sources when the server sends none", async () => {
    captureFetch({ text: "a", based_on: null });
    const client = new HindsightClient({ apiUrl: "http://x", bank: "b" });
    expect(await client.reflectWithSources("q", { timeoutMs: 5_000 })).toEqual({
      answer: "a",
      sources: [],
    });
  });
});
