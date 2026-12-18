import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { afterAll, beforeAll, expect, it } from "vitest";

/**
 * The BUILT mcp-server.js, launched through a symlinked package dir (a symlinked ~/.hindsight, a
 * linked checkout), must still start and list the hindsight_* tools (#7028). Node resolves the
 * symlink in import.meta.url but not in argv[1], and the old entry check compared the two: the
 * server exited silently and the host showed "Connection closed".
 *
 * Needs `npm run build` first (CI runs it after the build step).
 */
const dist = join(dirname(fileURLToPath(import.meta.url)), "..", "dist");
let dir: string;

beforeAll(() => {
  dir = realpathSync(mkdtempSync(join(tmpdir(), "entry-symlink-")));
  symlinkSync(dist, join(dir, "linked-dist"), "dir");
  mkdirSync(join(dir, "repo"));
  execFileSync("git", ["init", "-q"], { cwd: join(dir, "repo") });
  // Any non-cloud URL: listing tools makes no request, and the cloud URL without a token is off.
  writeFileSync(join(dir, "config.json"), JSON.stringify({ apiUrl: "http://127.0.0.1:9" }));
});
afterAll(() => rmSync(dir, { recursive: true, force: true }));

it("mcp-server.js started through a symlinked dir lists the hindsight_* tools", async () => {
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [join(dir, "linked-dist", "mcp-server.js")],
    env: {
      ...process.env,
      HINDSIGHT_MCP_HARNESS: "claude-code",
      HINDSIGHT_MCP_PROJECT_CWD: join(dir, "repo"),
      HINDSIGHT_CONFIG: join(dir, "config.json"),
    } as Record<string, string>,
    stderr: "ignore",
  });
  const client = new Client({ name: "entry-symlink-e2e", version: "0" });
  try {
    await client.connect(transport);
    const { tools } = await client.listTools();
    expect(tools.map((t) => t.name)).toContain("hindsight_reflect");
  } finally {
    await client.close();
  }
});
