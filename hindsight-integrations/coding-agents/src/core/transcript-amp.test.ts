import { describe, expect, it } from "vitest";
import { readAmpMessages } from "./transcript-amp";

describe("readAmpMessages", () => {
  it("keeps user and assistant prose, tool calls as action lines, and drops the rest", () => {
    const turns = readAmpMessages([
      { role: "info", id: 0, content: [{ type: "text", text: "thread created" }] },
      { role: "user", id: 1, content: [{ type: "text", text: "  fix the login bug  " }] },
      {
        role: "assistant",
        id: 2,
        content: [
          { type: "thinking", thinking: "private reasoning" },
          { type: "text", text: "Looking at auth.ts." },
          { type: "tool_use", id: "t1", name: "Read", input: { path: "src/auth.ts" } },
        ],
      },
      {
        role: "user",
        id: 3,
        content: [{ type: "tool_result", toolUseID: "t1", status: "done", output: "file body" }],
      },
      { role: "assistant", id: 4, content: [{ type: "text", text: "Fixed." }] },
    ]);

    expect(turns.map((t) => t.role)).toEqual(["user", "assistant", "action", "assistant"]);
    expect(turns[0].content).toBe("fix the login bug");
    expect(turns[2].content).toContain("Read");
    const all = JSON.stringify(turns);
    expect(all).not.toContain("private reasoning");
    expect(all).not.toContain("file body");
    expect(all).not.toContain("thread created");
  });

  it("strips the injected memory block from the user's turn", () => {
    const turns = readAmpMessages([
      {
        role: "user",
        id: 1,
        content: [
          { type: "text", text: "what did we decide?" },
          { type: "text", text: "<hindsight_memories>old decision</hindsight_memories>" },
        ],
      },
    ]);
    expect(turns).toEqual([{ role: "user", content: "what did we decide?" }]);
  });

  it("never throws on malformed input", () => {
    expect(readAmpMessages([null as never, { role: "user", content: "not an array" }, {}])).toEqual(
      []
    );
  });
});
