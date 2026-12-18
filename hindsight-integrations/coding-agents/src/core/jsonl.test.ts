import { appendFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { jsonlLines, readJsonl } from "./jsonl";
import { fingerprintTurns, planRetain } from "./retain-cursor";
import { readClaudeTranscript } from "./transcript";

// Spy on the REAL readFileSync (not a stub that throws): the point is to prove nothing in this path
// calls it, which is what #3292 came down to — past V8's maximum string length it throws
// ERR_STRING_TOO_LONG, and the readers turned that into "no turns" with no error anywhere.
vi.mock("node:fs", async (importOriginal) => {
  const actual = await importOriginal<typeof import("node:fs")>();
  return { ...actual, readFileSync: vi.fn(actual.readFileSync) };
});

let root: string;
let file: string;

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "hs-jsonl-"));
  file = join(root, "transcript.jsonl");
  vi.mocked(readFileSync).mockClear();
});

afterEach(() => {
  rmSync(root, { recursive: true, force: true });
});

const read = () => [...readJsonl(file)];

describe("readJsonl", () => {
  it("yields every record", () => {
    writeFileSync(file, ["a", "b", "c"].join("\n") + "\n");
    expect(read()).toEqual(["a", "b", "c"]);
  });

  it("yields a final record that has no trailing newline", () => {
    writeFileSync(file, "a\nb");
    expect(read()).toEqual(["a", "b"]);
  });

  it("preserves blank and whitespace-only records for the caller to skip", () => {
    // The readers decide what to drop (they trim and skip empties); this must not silently change
    // the record stream they used to get from split("\n").
    writeFileSync(file, "a\n\n b \nc\n");
    expect(read()).toEqual(["a", "", " b ", "c"]);
  });

  it("keeps \\r on CRLF records, exactly as split('\\n') did", () => {
    writeFileSync(file, "a\r\nb\r\n");
    expect(read()).toEqual(["a\r", "b\r"]);
  });

  it("reassembles a multi-byte character split across the read boundary", () => {
    // 'é' is 2 bytes; place it so its first byte ends one 64KB chunk and its second starts the next.
    const pad = "a".repeat(65535);
    writeFileSync(file, `${pad}é-tail\nsecond\n`);
    const lines = read();
    expect(lines[0].endsWith("é-tail")).toBe(true);
    expect(lines[0]).not.toContain("�"); // no replacement char: the sequence survived
    expect(lines[1]).toBe("second");
  });

  it("keeps multi-byte characters whole across many read boundaries in one long record", () => {
    // 2-, 3- and 4-byte characters after a 1-byte prefix (9 bytes per repeat): the 64KB boundaries
    // land inside a character in most chunks, so a split sequence must be rejoined before decoding.
    const record = "x" + "€é😀".repeat(100_000);
    writeFileSync(file, `${record}\nafter\n`);
    expect(read()).toEqual([record, "after"]);
  });

  it("reads multi-MB records in time linear in their length (#7189)", () => {
    // The old reader re-searched the whole unfinished record on every 64KB chunk, so time grew with
    // the square of the record length: a 192MB record took minutes, past the 60s Stop-hook timeout.
    // This 32MB one took 7-27s with the old reader (M-series Mac) and ~20ms with the linear one.
    const record = "y".repeat(32 * 1024 * 1024);
    writeFileSync(file, `short\n${record}\nlast`);
    const started = performance.now();
    const lines = read();
    const elapsed = performance.now() - started;
    expect(lines).toEqual(["short", record, "last"]);
    expect(elapsed).toBeLessThan(2000);
  });

  it("yields nothing for a missing file instead of throwing", () => {
    expect(read()).toEqual([]);
  });

  it("yields nothing for an empty file", () => {
    writeFileSync(file, "");
    expect(read()).toEqual([]);
  });

  it("closes the file even when the consumer stops early", () => {
    writeFileSync(file, ["a", "b", "c"].join("\n") + "\n");
    const lines = readJsonl(file);
    for (const line of lines) {
      expect(line).toBe("a");
      break; // for..of calls the generator's return(), which must run the finally that closes the fd
    }
    expect(lines.next().done).toBe(true);
  });

  it("never reads the whole file into one string", () => {
    writeFileSync(file, "a\nb\n");
    expect(read()).toEqual(["a", "b"]);
    expect(vi.mocked(readFileSync)).not.toHaveBeenCalled();
  });
});

describe("append cursor on a huge transcript (#4380)", () => {
  const record = (type: "user" | "assistant", content: unknown) =>
    JSON.stringify({ type, message: { role: type, content } }) + "\n";

  it("keeps append reachable past the old 32MB read cap", () => {
    // ~40MB of tool output (dropped by the reader) between two prose turns. The old tail read
    // slid its window every turn, so the cursor's prefix fingerprint never matched again.
    const blob = "x".repeat(1024 * 1024);
    writeFileSync(file, record("user", "first question"));
    for (let i = 0; i < 40; i++) {
      appendFileSync(file, record("user", [{ type: "tool_result", content: blob }]));
    }
    appendFileSync(file, record("assistant", "first answer"));

    const before = readClaudeTranscript(file);
    expect(before[0].content).toBe("first question");
    const cursor = {
      turns: before.length,
      fingerprint: fingerprintTurns(before, before.length),
      bank: "b",
    };

    appendFileSync(file, record("user", [{ type: "tool_result", content: blob }]));
    appendFileSync(file, record("user", "second question"));
    const after = readClaudeTranscript(file);
    expect(planRetain(after, cursor, { appendSupported: true, bank: "b" })).toEqual({
      mode: "append",
      fromTurn: before.length,
    });
  });
});

describe("jsonlLines", () => {
  it("gives each line's byte offsets, from a start offset, and leaves an unfinished line", () => {
    writeFileSync(file, "aé\nbb\ncc");
    expect([...jsonlLines(file)]).toEqual([
      { text: "aé", at: 0, end: 4 },
      { text: "bb", at: 4, end: 7 },
    ]);
    expect([...jsonlLines(file, { from: 4, partial: true })]).toEqual([
      { text: "bb", at: 4, end: 7 },
      { text: "cc", at: 7, end: 9 },
    ]);
  });

  it("skips a line over the cap without decoding it, across many reads (#7658)", () => {
    const big = "z".repeat(200_000);
    writeFileSync(file, `a\n${big}\nb\n${big}`);
    expect([...jsonlLines(file, { maxLineBytes: 100_000, partial: true })]).toEqual([
      { text: "a", at: 0, end: 2 },
      { at: 2, end: 200_003 },
      { text: "b", at: 200_003, end: 200_005 },
      { at: 200_005, end: 400_005 },
    ]);
  });
});
