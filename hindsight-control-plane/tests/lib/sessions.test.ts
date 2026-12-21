import { describe, expect, it } from "vitest";
import type { SessionDetail, SessionThoughtLog, SessionTurn } from "@/lib/api";
import {
  buildTrace,
  busiestColumn,
  checkSummary,
  cycleOf,
  workflowTotals,
  firstRange,
  highlightParts,
  isActive,
  mergeTurns,
  momentContext,
  pipelineCounts,
  reachedStart,
  parseRetentionDays,
  relativeTime,
  sessionConfigSlice,
  sessionFlow,
  thoughtSummary,
  toolChip,
} from "@/lib/sessions";

// A turn at 19:<minute>:00, its seq the minute.
const turn = (content: string, minute: number, role: "user" | "tool" = "user"): SessionTurn => ({
  seq: minute,
  id: `m${minute}`,
  at: `2026-10-19T19:${String(minute).padStart(2, "0")}:00Z`,
  content,
  role,
});

const agent = (
  minute: number,
  calls: Array<[string, string, string | Record<string, unknown>]>
): SessionTurn => ({
  ...turn("", minute),
  role: "assistant",
  tool_calls: calls.map(([id, name, args]) => ({
    id,
    type: "function",
    function: { name, arguments: args },
  })),
});

const note = (minute: number, verdict?: "used" | "outdated"): SessionThoughtLog => ({
  seq: minute,
  number: 100 + minute,
  text: "note",
  trigger: "work",
  memory_ids: [],
  source: null,
  created_at: `2026-10-19T19:${String(minute).padStart(2, "0")}:40Z`,
  delivered_at: null,
  feedback: verdict ? { verdict, reason: "" } : null,
});

describe("sessions", () => {
  it("is live only when recently written, otherwise idle", () => {
    const now = Date.parse("2026-10-19T19:10:00Z");
    expect(isActive({ last_event_at: "2026-10-19T19:09:00Z" }, now)).toBe(true);
    expect(isActive({ last_event_at: "2026-10-19T19:00:00Z" }, now)).toBe(false);
    expect(isActive({ last_event_at: null }, now)).toBe(false);
  });

  it("says how long ago in the page's language", () => {
    const now = Date.parse("2026-10-19T19:10:00Z");
    expect(relativeTime("2026-10-19T19:07:00Z", "en", now)).toBe("3 minutes ago");
    expect(relativeTime("2026-10-17T19:10:00Z", "en", now)).toBe("2 days ago");
  });

  it("merges a poll and an older page newest first, one turn per seq", () => {
    let turns = mergeTurns([], [turn("d", 4), turn("e", 5)]);
    turns = mergeTurns(turns, [turn("e", 5), turn("f", 6)]);
    turns = mergeTurns(turns, [turn("b", 2), turn("c", 3)]);
    expect(turns.map((t) => t.content)).toEqual(["f", "e", "d", "c", "b"]);
  });

  it("reads the newest page first, or a page with the hit in the middle", () => {
    expect(firstRange(250, 100, null)).toEqual({ from: 151, to: 250 });
    expect(firstRange(30, 100, null)).toEqual({ from: 1, to: 30 });
    expect(firstRange(0, 100, null)).toEqual({ from: 1, to: 0 });
    expect(firstRange(1000, 100, 400)).toEqual({ from: 350, to: 449 });
    expect(firstRange(1000, 100, 990)).toEqual({ from: 940, to: 1000 });
    expect(firstRange(1000, 100, 10)).toEqual({ from: 1, to: 100 });
    // A hit past the session's turns (it changed since) reads the newest page.
    expect(firstRange(50, 100, 80)).toEqual({ from: 1, to: 50 });
  });

  it("knows nothing older is left when saves dropped the turns below", () => {
    expect(reachedStart(1, [turn("a", 1)])).toBe(true);
    expect(reachedStart(3, [turn("c", 3)])).toBe(false);
    // Saves delete the oldest turns: a page that starts late or is empty is the start.
    expect(reachedStart(3, [turn("e", 5)])).toBe(true);
    expect(reachedStart(3, [])).toBe(true);
  });

  it("counts each stage of the pipeline from the detail", () => {
    const counts = pipelineCounts({
      message_count: 40,
      checked_count: 12,
      thought_count: 2,
      verdicts: { used: 1, outdated: 1 },
      outcomes: {
        thought: 2,
        repeat: 1,
        silent: 8,
        "skipped: host busy": 3,
        "skipped: note limit reached": 5,
        "not checked: replaced by a newer edit": 4,
      },
      thoughts: [note(1, "used")],
    } as unknown as SessionDetail);
    expect(counts.skippedTotal).toBe(8);
    expect(counts.notChecked).toBe(4);
    expect(counts.skipped[0]).toEqual({ reason: "note limit reached", count: 5 });
    // Verdicts come from the server's counts, not the thoughts list (retention drops old ones).
    expect(counts).toMatchObject({ sent: 2, used: 1, outdated: 1, allClear: 0 });
  });

  const counts = {
    messages: 40,
    checked: 12,
    silent: 8,
    errors: 0,
    skipped: [],
    skippedTotal: 8,
    notChecked: 0,
    repeat: 1,
    sent: 2,
    used: 1,
    known: 0,
    allClear: 0,
    outdated: 0,
  };
  const edges = (c: typeof counts) => {
    const flow = sessionFlow(c);
    return flow.links.map(
      (l) => `${flow.nodes[l.source].key}>${flow.nodes[l.target].key}=${l.value}`
    );
  };

  it("builds the flow from the counts, leaving out what is zero", () => {
    expect(edges(counts)).toEqual([
      "messages>checked=20",
      "messages>notMoment=20",
      "checked>looked=12",
      "checked>skipped=8",
      "looked>wrote=3",
      "looked>silent=8",
      "wrote>sent=2",
      "wrote>repeat=1",
      "sent>used=1",
      "sent>noAnswer=1",
    ]);
    // One column per decision: messages | checked, notMoment | looked, skipped | wrote, silent |
    // sent, repeat | used, noAnswer.
    expect(busiestColumn(sessionFlow(counts).nodes)).toBe(2);
    // Moments set aside before a check count as seen, not as checked.
    expect(edges({ ...counts, notChecked: 3 })).toEqual(
      expect.arrayContaining(["messages>checked=23", "checked>notChecked=3"])
    );
    // A thought the agent already had is its own answer, out of what is still waiting.
    expect(edges({ ...counts, used: 0, known: 1 })).toEqual(
      expect.arrayContaining(["sent>known=1", "sent>noAnswer=1"])
    );
    // No node without a link ("failed", "outdated", "allClear" had nothing).
    expect(sessionFlow(counts).nodes.map((n) => n.key)).not.toContain("failed");
  });

  it("never draws a negative band when the counters disagree", () => {
    // More moments than messages, more answers than thoughts sent: history mixed in.
    const flow = sessionFlow({ ...counts, messages: 5, used: 9, sent: 2, checked: -3 });
    expect(flow.links.every((l) => l.value > 0)).toBe(true);
    expect(edges({ ...counts, messages: 5, used: 9 })).not.toContain("messages>notMoment");
    expect(edges({ ...counts, messages: 5, used: 9 })).not.toContainEqual(
      expect.stringContaining("noAnswer")
    );
    expect(
      sessionFlow({
        ...counts,
        messages: 0,
        checked: 0,
        skippedTotal: 0,
        silent: 0,
        repeat: 0,
        sent: 0,
        used: 0,
      })
    ).toEqual({ nodes: [], links: [] });
  });
});

describe("the moment", () => {
  const turns = [
    turn("round the totals to cents", 1),
    { ...turn("I'll change the rounding helper.", 2), role: "assistant" as const },
    turn("pay/rounding.py edited", 3, "tool"),
    { ...turn("Tests pass.", 5), role: "assistant" as const },
    { ...turn("Used thought #7.", 6), role: "assistant" as const },
  ];

  it("is the turn the thought judged, by its seq", () => {
    expect(momentContext(turns, 2).moment?.content).toBe("I'll change the rounding helper.");
    expect(momentContext(turns, 9).moment).toBeNull();
    // A thought from before turn_seq was kept has no moment turn.
    expect(momentContext(turns, null).moment).toBeNull();
  });

  it("says where the thought arrived and what the agent said after it", () => {
    const ctx = momentContext(turns, 1, "2026-10-19T19:04:00Z");
    expect(ctx.arrives).toBe(5);
    expect(ctx.agentAfter.map((t) => t.seq)).toEqual([5, 6]);
    // Never handed over: nothing arrived.
    expect(momentContext(turns, 1, null)).toMatchObject({ arrives: null, agentAfter: [] });
  });
});

describe("tool calls", () => {
  it("names the tool and what it acts on", () => {
    const [read, bash, odd, empty] = (
      agent(1, [
        ["a", "Read", JSON.stringify({ file_path: "src/app.ts", limit: 20 })],
        ["b", "Bash", { command: "npm test", description: "run tests" }],
        ["c", "lookup", "not json"],
        ["d", "TodoWrite", { todos: [] }],
      ]) as Extract<SessionTurn, { role: "assistant" }>
    ).tool_calls!;
    expect(toolChip(read)).toEqual({ tool: "Read", target: "src/app.ts" });
    expect(toolChip(bash)).toEqual({ tool: "Bash", target: "npm test" });
    expect(toolChip(odd)).toEqual({ tool: "lookup", target: "not json" });
    expect(toolChip(empty)).toEqual({ tool: "TodoWrite", target: null });
  });
});

describe("search", () => {
  it("marks the matched words, and words that start with them", () => {
    expect(highlightParts("The runner runs; rerun it", "run")).toEqual([
      { text: "The ", hit: false },
      { text: "runner", hit: true },
      { text: " ", hit: false },
      { text: "runs", hit: true },
      { text: "; rerun it", hit: false },
    ]);
    expect(highlightParts("Rounding to cents", "ROUNDING cents")).toEqual([
      { text: "Rounding", hit: true },
      { text: " to ", hit: false },
      { text: "cents", hit: true },
    ]);
    // Regex characters in the query are not a pattern; one-letter words are not marked.
    expect(highlightParts("a (bb) c.*", "(bb) a .*")).toEqual([
      { text: "a (", hit: false },
      { text: "bb", hit: true },
      { text: ") c.*", hit: false },
    ]);
  });
});

describe("bank session defaults", () => {
  it("reads only the bank's own on/off overrides", () => {
    expect(sessionConfigSlice({ session_thoughts: true, session_document: "yes" })).toEqual({
      session_document: null,
      session_thoughts: true,
      session_drop_saved_turns: null,
      session_index_tool_output: null,
      session_retention_days: null,
    });
  });

  it("keeps the bank's retention only as a whole number of days, 0 meaning forever", () => {
    expect(sessionConfigSlice({ session_retention_days: 45 }).session_retention_days).toBe(45);
    expect(sessionConfigSlice({ session_retention_days: 0 }).session_retention_days).toBe(0);
    for (const bad of [-1, 2.5, "30", null]) {
      expect(sessionConfigSlice({ session_retention_days: bad }).session_retention_days).toBeNull();
    }
  });

  it("reads the retention input as whole days, anything else as inherit", () => {
    expect(parseRetentionDays("30")).toBe(30);
    expect(parseRetentionDays(" 0 ")).toBe(0);
    for (const bad of ["", "-1", "2.5", "abc", "1e3"]) expect(parseRetentionDays(bad)).toBeNull();
  });
});

describe("summary sentences", () => {
  it("says what the moment was and what the agent made of the thought", () => {
    expect(
      thoughtSummary(
        {
          trigger: "request",
          moment: "",
          feedback: { verdict: "all_clear", reason: "  already done " },
        },
        "Don't care if you break my codex"
      )
    ).toEqual({
      kind: "request",
      text: "Don't care if you break my codex",
      verdict: "all_clear",
      reason: "already done",
    });
    const s = thoughtSummary({ trigger: "odd", moment: "x".repeat(200), feedback: null }, null);
    expect(s.kind).toBe("other");
    expect(s.verdict).toBe("none");
    expect(s.reason).toBeNull();
    expect(s.text).toHaveLength(90);
    expect(thoughtSummary({ trigger: "work", moment: "", feedback: null }, null).text).toBeNull();
  });

  it("says how a check ended, with its reason", () => {
    expect(checkSummary({ trigger: "work", moment: "rm -rf build", outcome: "silent" })).toEqual(
      { kind: "work", text: "rm -rf build", result: "silent", reason: null }
    );
    expect(
      checkSummary({
        trigger: "work",
        moment: "ls",
        outcome: "not checked: replaced by a newer command",
      })
    ).toMatchObject({ result: "notChecked", reason: "replaced by a newer command" });
    expect(
      checkSummary({ trigger: "work", moment: "a.py", outcome: "skipped: host busy" })
    ).toMatchObject({ result: "skipped", reason: "host busy" });
  });
});

describe("buildTrace", () => {
  const at = (s: number) => new Date(Date.UTC(2026, 0, 1, 10, 0, s)).toISOString();
  const usage = {
    input_tokens: 4,
    output_tokens: 100,
    cache_read_tokens: 900,
    cache_write_tokens: 6,
  };
  it("groups turns from one user message to the next: model calls, then tools with their output", () => {
    const turns: SessionTurn[] = [
      { seq: 1, id: "1", at: at(0), role: "user", content: "list files" },
      // One model call written as two turns (its text, then its tool call): one step.
      {
        seq: 2,
        id: "2",
        at: at(2),
        role: "assistant",
        content: "Looking.",
        model_call: { id: "m1", ...usage },
      },
      {
        seq: 3,
        id: "3",
        at: at(3),
        role: "assistant",
        content: "",
        model_call: { id: "m1", ...usage },
        tool_calls: [
          { id: "c1", type: "function", function: { name: "Bash", arguments: '{"command":"ls"}' } },
        ],
      },
      {
        seq: 4,
        id: "4",
        at: at(6),
        role: "tool",
        tool_call_id: "c1",
        content: "a.txt",
        is_error: true,
      },
      {
        seq: 5,
        id: "5",
        at: at(8),
        role: "assistant",
        content: "One file.",
        model_call: { id: "m2", ...usage },
      },
      { seq: 6, id: "6", at: at(9), role: "user", content: " " },
      { seq: 7, id: "7", at: at(10), role: "user", content: "thanks" },
    ];
    const [first, last] = buildTrace(turns);
    expect(first.prompt?.text).toBe("list files");
    expect(last.prompt?.text).toBe("thanks");
    expect(first.steps.map((s) => s.kind)).toEqual(["assistant", "tool", "assistant"]);
    const [call, tool, answer] = first.steps;
    // The model took from the prompt to its last turn; counted once though written twice.
    expect([(call.end - call.start) / 1000, call.tokens?.output]).toEqual([3, 100]);
    expect(tool).toMatchObject({
      tool: "Bash",
      args: { command: "ls" },
      output: "a.txt",
      error: true,
    });
    expect((tool.end - tool.start) / 1000).toBe(3);
    // The next call starts when the tool's output came.
    expect((answer.end - answer.start) / 1000).toBe(2);
    expect(first.tokens?.output).toBe(200);
    expect((first.end - first.start) / 1000).toBe(8);
  });
});

describe("one check on the workflow", () => {
  const at = (outcome: string) => ({ trigger: "work", moment: "pay.py", outcome });
  it("stops where the check left the workflow, and says how", () => {
    expect(cycleOf(at("not checked: the turn ended"), undefined)).toEqual({
      stage: "checked",
      exit: "notChecked",
      tone: "muted",
    });
    expect(cycleOf(at("error: timeout"), undefined)).toMatchObject({
      stage: "wrote",
      exit: "failed",
    });
    expect(cycleOf(at("silent"), undefined)).toMatchObject({ stage: "wrote", exit: "silent" });
    expect(cycleOf(at("repeat"), undefined)).toMatchObject({ stage: "sent", exit: "repeat" });
  });
  it("follows a sent thought to the agent's answer", () => {
    const sent = at("thought");
    expect(cycleOf(sent, { feedback: { verdict: "used", reason: "" } })).toEqual({
      stage: "verdict",
      exit: "used",
      tone: "good",
    });
    expect(cycleOf(sent, { feedback: { verdict: "outdated", reason: "" } })).toMatchObject({
      exit: "outdated",
      tone: "bad",
    });
    // Not answered yet: past "sent", waiting on the agent.
    expect(cycleOf(sent, { feedback: null })).toEqual({ stage: "sent", exit: null, tone: "done" });
  });
});

describe("the workflow for the whole session", () => {
  it("counts what got through each stage and what left it, never below zero", () => {
    const totalsInput = {
      messages: 50,
      checked: 10,
      skippedTotal: 3,
      skipped: [],
      notChecked: 2,
      silent: 4,
      errors: 1,
      sent: 3,
      repeat: 1,
      used: 1,
      known: 0,
      allClear: 1,
      outdated: 2,
    } as Parameters<typeof workflowTotals>[0];
    const totals = workflowTotals(totalsInput);
    // One stage per decision, each with all its outcomes.
    expect(totals.map((x) => [x.stage, x.count])).toEqual([
      ["seen", 15],
      ["checked", 10],
      ["wrote", 4],
      ["sent", 3],
      ["verdict", 4],
    ]);
    expect(totals[1].exits).toEqual([
      { key: "notChecked", count: 2 },
      { key: "skipped", count: 3 },
    ]);
    expect(totals[2].exits).toEqual([
      { key: "silent", count: 4 },
      { key: "failed", count: 1 },
    ]);
    expect(totals[4].exits.map((x) => x.key)).toEqual(["used", "known", "allClear", "outdated", "noAnswer"]);
    expect(totals[4].exits.find((x) => x.key === "noAnswer")?.count).toBe(0);
    expect(totals[3].exits.map((x) => x.key)).toEqual(["repeat"]);
  });
});
