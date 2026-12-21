import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deriveBankId } from "./bank";
import * as gitRemote from "./git-remote";
import { gitOrigin, parseRemoteUrl } from "./git-remote";
import { buildRetainStamp, resolveRecallTags } from "./retain-stamp";

// Wrapped, not replaced: the real lookup runs, and the tests count how often it is asked for.
vi.mock("./git-remote", async (importOriginal) => {
  const real = await importOriginal<typeof import("./git-remote")>();
  return { ...real, gitOrigin: vi.fn(real.gitOrigin) };
});

const SECRET_URL = "https://alice:ghp_SECRET@github.com/acme/tools.git?token=x#frag";

describe("parseRemoteUrl (#7597)", () => {
  it.each([
    [SECRET_URL, "acme", "acme/tools", "https://github.com/acme/tools.git"],
    ["git@github.com:acme/tools.git", "acme", "acme/tools", "github.com:acme/tools.git"],
    [
      "ssh://git@gitlab.example.com:2222/group/sub/tools.git",
      "group/sub",
      "group/sub/tools",
      "ssh://gitlab.example.com:2222/group/sub/tools.git",
    ],
    ["https://github.com/acme/tools/", "acme", "acme/tools", "https://github.com/acme/tools/"],
  ])("%s", (raw, owner, fullName, url) => {
    expect(parseRemoteUrl(raw)).toEqual({ owner, fullName, url });
  });

  it("names no owner for a local path or a bare host", () => {
    expect(parseRemoteUrl("/srv/git/tools.git")).toBeNull();
    expect(parseRemoteUrl("file:///srv/git/acme/tools.git")).toBeNull();
    expect(parseRemoteUrl("C:/repos/acme/tools")).toBeNull();
    expect(parseRemoteUrl("C:\\repos\\acme\\tools")).toBeNull();
    expect(parseRemoteUrl("https://github.com/tools")).toBeNull();
  });
});

describe("{gitOwner} / {gitRepoFullName} / {repoUrl}", () => {
  let repo: string;
  const lookups = () => vi.mocked(gitRemote.gitOrigin).mock.calls.length;

  beforeEach(() => {
    repo = mkdtempSync(join(tmpdir(), "hs-remote-"));
    execFileSync("git", ["init", "-q", "-b", "main"], { cwd: repo });
    vi.mocked(gitRemote.gitOrigin).mockClear();
  });
  afterEach(() => rmSync(repo, { recursive: true, force: true }));

  const ctx = () => ({ directory: repo, harness: "codex", bankId: "b", sessionId: "s" });

  it("stamps the origin with its credentials stripped, reading the config once", () => {
    execFileSync("git", ["remote", "add", "origin", SECRET_URL], { cwd: repo });
    vi.mocked(gitRemote.gitOrigin).mockClear();
    const stamp = buildRetainStamp(
      {
        retainTags: ["owner:{gitOwner}", "repo:{gitRepoFullName}"],
        retainMetadata: { repoUrl: "{repoUrl}" },
        retainContext: "from {gitRepoFullName}",
      },
      ctx()
    );
    expect(stamp.tags).toEqual(["owner:acme", "repo:acme/tools"]);
    expect(stamp.metadata.repoUrl).toBe("https://github.com/acme/tools.git");
    expect(stamp.context).toBe("from acme/tools");
    expect(JSON.stringify(stamp)).not.toContain("SECRET");
    // All three placeholders, in tags, metadata and context: one lookup.
    expect(lookups()).toBe(1);
    expect(resolveRecallTags(["repo:{gitRepoFullName}"], ctx())).toEqual(["repo:acme/tools"]);
  });

  it("builds a bank id with every / turned into : and no credential", () => {
    execFileSync("git", ["remote", "add", "origin", SECRET_URL], { cwd: repo });
    const id = deriveBankId({ bankIdTemplate: "ca::{gitRepoFullName}::{repoUrl}" }, repo);
    expect(id).toBe("ca::acme:tools::https:::github.com:acme:tools.git");
    expect(deriveBankId({ bankIdTemplate: "{gitOwner}" }, repo)).toBe("acme");
  });

  it("reads the first url of origin, quoted or followed by a comment, from a linked worktree too", () => {
    const cfg = join(repo, ".git", "config");
    writeFileSync(
      cfg,
      '[core]\n\turl = "nope"\n[remote "upstream"]\n\turl = git@x.com:up/stream.git\n' +
        '[remote "origin"]\n\turl = "git@github.com:acme/tools.git" ; c\n\turl = git@y.com:b/c.git\n'
    );
    expect(gitOrigin(join(repo, ".git"))?.fullName).toBe("acme/tools");
    writeFileSync(cfg, '[remote "origin"]\n\turl = git@github.com:acme/tools.git # note\n');
    expect(gitOrigin(join(repo, ".git"))?.url).toBe("github.com:acme/tools.git");

    execFileSync(
      "git",
      ["-c", "user.email=e@x", "-c", "user.name=e", "commit", "-q", "--allow-empty", "-m", "i"],
      { cwd: repo }
    );
    const wt = `${repo}-wt`;
    execFileSync("git", ["worktree", "add", "-q", wt], { cwd: repo });
    try {
      expect(deriveBankId({ bankIdTemplate: "{gitRepoFullName}" }, wt)).toBe("acme:tools");
    } finally {
      rmSync(wt, { recursive: true, force: true });
    }
    // A remote's name is case-sensitive: "Origin" is another remote.
    writeFileSync(cfg, '[REMOTE "Origin"]\n\turl = git@github.com:x/y.git\n');
    expect(gitOrigin(join(repo, ".git"))).toBeNull();
    writeFileSync(cfg, '[REMOTE "origin"]\n\turl = git@github.com:x/y.git\n');
    expect(gitOrigin(join(repo, ".git"))?.fullName).toBe("x/y");
  });

  it("resolves to unknown without an origin, like other missing placeholders", () => {
    expect(deriveBankId({ bankIdTemplate: "ca::{gitOwner}" }, repo)).toBe("ca::unknown");
    expect(buildRetainStamp({ retainTags: ["repo:{gitRepoFullName}"] }, ctx()).tags).toEqual([
      "repo:unknown",
    ]);
  });

  it("changes nothing when no template names them", () => {
    execFileSync("git", ["remote", "add", "origin", SECRET_URL], { cwd: repo });
    vi.mocked(gitRemote.gitOrigin).mockClear();
    expect(deriveBankId({}, repo)).toBe(`coding-agent::${basename(repo)}`);
    expect(buildRetainStamp({ retainTags: ["project:{gitProject}"] }, ctx()).tags).toEqual([
      `project:${basename(repo)}`,
    ]);
    expect(lookups()).toBe(0);
  });
});
