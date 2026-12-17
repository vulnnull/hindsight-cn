import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The git LAYOUT probe is the seam, not `child_process`: resolution reads the repository layout
// off disk (see git-layout.ts), so these unit tests state what the layout says and assert the bank
// id derived from it. Real repositories are covered by bank-bare-hub / bank-missing-dir.
vi.mock("./git-layout", () => ({ probeGitLayout: vi.fn() }));

import { bankProjectName, deriveBankId, isOptedIn, isWithin, pathSection } from "./bank";
import { probeGitLayout } from "./git-layout";

const mockProbe = vi.mocked(probeGitLayout);
const inRepo = (commonDir: string, bare = false) =>
  ({ status: "resolved", commonDir, bare }) as const;

describe("deriveBankId", () => {
  beforeEach(() => {
    mockProbe.mockReturnValue({ status: "absent" }); // default: not in a git repo
  });
  afterEach(() => {
    vi.clearAllMocks();
  });

  // The default template is harness-neutral `coding-agent::{gitProject}` (every coding agent shares
  // one bank per repo), so the default cases below carry that prefix.
  it("defaults to coding-agent::<directory basename> outside git", () => {
    expect(deriveBankId({}, "/home/me/scratch")).toBe("coding-agent::scratch");
  });

  it("resolves the MAIN worktree root inside git (worktrees share one bank)", () => {
    mockProbe.mockReturnValue(inRepo("/home/me/dev/myrepo/.git"));
    expect(deriveBankId({}, "/home/me/dev/myrepo-feature-wt")).toBe("coding-agent::myrepo");
  });

  it("uses the bare-repo directory name when common-dir is not .git", () => {
    mockProbe.mockReturnValue(inRepo("/srv/git/myrepo.git", true));
    expect(deriveBankId({}, "/srv/git/myrepo.git")).toBe("coding-agent::myrepo.git");
  });

  it("uses the hub name for a hidden bare repository shared by worktrees", () => {
    mockProbe.mockReturnValue(inRepo("/home/me/myrepo/.bare", true));
    expect(deriveBankId({}, "/home/me/myrepo/main")).toBe("coding-agent::myrepo");
  });

  it("keeps a hidden non-bare common directory unchanged", () => {
    mockProbe.mockReturnValue(inRepo("/home/me/project/.git-bare", false));
    expect(deriveBankId({}, "/home/me/project")).toBe("coding-agent::.git-bare");
  });

  it("resolveWorktrees=false skips git and uses the directory basename", () => {
    mockProbe.mockReturnValue(inRepo("/home/me/dev/myrepo/.git"));
    expect(deriveBankId({ resolveWorktrees: false }, "/home/me/dev/myrepo-wt")).toBe(
      "coding-agent::myrepo-wt"
    );
    expect(mockProbe).not.toHaveBeenCalled();
  });

  it("the default bank is harness-neutral — same id regardless of the harness arg", () => {
    expect(deriveBankId({}, "/home/me/scratch", "claude-code")).toBe("coding-agent::scratch");
    expect(deriveBankId({}, "/home/me/scratch", "codex")).toBe("coding-agent::scratch");
  });

  it("explicit bankId means static", () => {
    expect(deriveBankId({ bankId: "pinned" }, "/any/where")).toBe("pinned");
  });

  it("dynamicBankId=true overrides an explicit bankId", () => {
    expect(deriveBankId({ bankId: "pinned", dynamicBankId: true }, "/home/me/proj")).toBe(
      "coding-agent::proj"
    );
  });

  it("dynamicBankId=false without bankId falls back to the default name", () => {
    expect(deriveBankId({ dynamicBankId: false }, "/home/me/proj")).toBe("coding");
  });

  describe("bankIdTemplate", () => {
    it("supports literal text around placeholders", () => {
      expect(deriveBankId({ bankIdTemplate: "hindsight-{gitProject}" }, "/home/me/proj")).toBe(
        "hindsight-proj"
      );
    });

    it("fills {harness} from the caller", () => {
      expect(
        deriveBankId({ bankIdTemplate: "{harness}-{gitProject}" }, "/home/me/proj", "claude-code")
      ).toBe("claude-code-proj");
    });

    it("{project} is the plain directory basename even inside git", () => {
      mockProbe.mockReturnValue(inRepo("/home/me/dev/myrepo/.git"));
      expect(deriveBankId({ bankIdTemplate: "{project}" }, "/home/me/dev/myrepo-wt")).toBe(
        "myrepo-wt"
      );
    });

    it("warns on unknown placeholders and substitutes 'unknown'", () => {
      const err = vi.spyOn(console, "error").mockImplementation(() => {});
      expect(deriveBankId({ bankIdTemplate: "x-{gitProjectId}" }, "/home/me/proj")).toBe(
        "x-unknown"
      );
      expect(err).toHaveBeenCalledOnce();
      expect(err.mock.calls[0][0]).toContain("{gitProjectId}");
      err.mockRestore();
    });
  });

  describe("mapPathToBank", () => {
    const WT = "/home/me/dev/myrepo";

    it("matches the exact directory", () => {
      expect(deriveBankId({ mapPathToBank: { [WT]: "mapped" } }, WT)).toBe("mapped");
    });

    it("matches any subdirectory by prefix", () => {
      expect(deriveBankId({ mapPathToBank: { [WT]: "mapped" } }, `${WT}/deep/sub`)).toBe("mapped");
    });

    it("does not match sibling directories sharing a name prefix", () => {
      expect(deriveBankId({ mapPathToBank: { [WT]: "mapped" } }, `${WT}-other`)).toBe(
        "coding-agent::myrepo-other"
      );
    });

    it("longest prefix wins", () => {
      const map = { [WT]: "outer", [`${WT}/pkg`]: "inner" };
      expect(deriveBankId({ mapPathToBank: map }, `${WT}/pkg/x`)).toBe("inner");
      expect(deriveBankId({ mapPathToBank: map }, `${WT}/other`)).toBe("outer");
    });

    it("overrides an explicit bankId", () => {
      expect(deriveBankId({ bankId: "static", mapPathToBank: { [WT]: "mapped" } }, WT)).toBe(
        "mapped"
      );
    });

    it("tolerates trailing slashes in map keys", () => {
      expect(deriveBankId({ mapPathToBank: { [`${WT}/`]: "mapped" } }, `${WT}/sub`)).toBe("mapped");
    });
  });
});

describe("mapPathToBank ~ expansion", () => {
  it("expands a leading ~ to the home directory (prefix match included)", () => {
    const cfg = { mapPathToBank: { "~/scratch-zone": "scratch" } } as never;
    expect(deriveBankId(cfg, `${process.env.HOME}/scratch-zone/some/repo`)).toBe("scratch");
    expect(deriveBankId(cfg, "/elsewhere/scratch-zone")).not.toBe("scratch");
  });
});

describe("isWithin", () => {
  it("ignores letter case on Windows only (#6356)", () => {
    expect(isWithin("/Work/App/src", "/work/app", "win32")).toBe(true);
    expect(isWithin("/Work/App", "/work/app", "win32")).toBe(true);
    expect(isWithin("/Work/App-other", "/work/app", "win32")).toBe(false);
    expect(isWithin("/Work/App/src", "/work/app", "linux")).toBe(false);
  });
});

// #7268: macOS hands one folder over in two byte forms. Claude Code sends NFC, Codex the on-disk
// NFD; both must land on the one bank, match the same configured paths, and keep the NFC name.
describe("Unicode normalization (#7268)", () => {
  const NAME_NFC = "\u00c7al\u0131\u015fma"; // Çalışma, precomposed
  const NAME_NFD = NAME_NFC.normalize("NFD"); // C + U+0327, s + U+0327, ...
  const nfcDir = `/Users/me/${NAME_NFC}`;
  const nfdDir = `/Users/me/${NAME_NFD}`;
  beforeEach(() => {
    mockProbe.mockReturnValue({ status: "absent" });
  });
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("is a real difference in bytes", () => {
    expect(NAME_NFD).not.toBe(NAME_NFC);
  });

  it("derives the NFC bank id from either spelling, outside and inside git", () => {
    expect(deriveBankId({}, nfcDir)).toBe(`coding-agent::${NAME_NFC}`);
    expect(deriveBankId({}, nfdDir)).toBe(`coding-agent::${NAME_NFC}`);
    expect(deriveBankId({ bankIdTemplate: "{project}" }, nfdDir)).toBe(NAME_NFC);
    mockProbe.mockReturnValue(inRepo(`${nfdDir}/.git`));
    expect(deriveBankId({}, nfdDir)).toBe(`coding-agent::${NAME_NFC}`);
    expect(bankProjectName({}, nfdDir)).toBe(NAME_NFC);
  });

  it("leaves an ASCII and an already-NFC name byte for byte as before", () => {
    expect(deriveBankId({}, "/Users/me/plain-repo")).toBe("coding-agent::plain-repo");
    expect(Buffer.from(deriveBankId({}, nfcDir))).toEqual(Buffer.from(`coding-agent::${NAME_NFC}`));
  });

  it("matches mapPathToBank, optInPaths and paths entries written in the other form", () => {
    for (const [configured, live] of [
      [nfcDir, nfdDir],
      [nfdDir, nfcDir],
    ]) {
      expect(deriveBankId({ mapPathToBank: { [configured]: "work" } }, `${live}/src`)).toBe("work");
      expect(isOptedIn({ optInOnly: true, optInPaths: [configured] }, live)).toBe(true);
      expect(pathSection({}, { [configured]: "section" }, live)).toBe("section");
      expect(isWithin(live, configured, "linux")).toBe(true);
    }
  });
});
