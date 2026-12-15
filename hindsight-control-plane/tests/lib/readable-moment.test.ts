import { describe, expect, it } from "vitest";
import { readableMoment } from "@/lib/sessions";

describe("readableMoment", () => {
  it("reads a tool call as its tool and target", () => {
    expect(readableMoment('agent called Read: {"file_path": "/repo/film.png"}')).toEqual({
      tool: "Read",
      text: "/repo/film.png",
    });
  });

  it("reads the target from a line cut mid-JSON", () => {
    const line = 'agent called Bash: {"command": "cd ~/.ciak/projects/5bf15cd6 && ciak project r';
    expect(readableMoment(line)).toEqual({ tool: "Bash", text: "cd ~/.ciak/projects/5bf15cd6 && ciak project r" });
  });

  it("drops the prefix of what the agent said and of a failure", () => {
    expect(readableMoment("agent said: All tests pass.")).toEqual({ tool: null, text: "All tests pass." });
    expect(readableMoment("Bash failed: exit 1")).toEqual({ tool: "Bash", text: "exit 1" });
  });
});
