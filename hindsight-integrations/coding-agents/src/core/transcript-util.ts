/** Shared transcript-rendering helpers used by both the Claude (transcript.ts) and Codex
 *  (transcript-codex.ts) session readers. */

/** Cap on any single rendered tool input or tool result (mirrors v1's 2000-char cap): small
 *  edits/commands are captured verbatim while a giant Write/output is bounded. */
export const TOOL_TEXT_CAP = 2000;

/** Injected context — stripped from retained text so a write-back never re-ingests its own
 *  injected memory (a retain→reflect feedback loop). Covers every block the hooks inject, PLUS
 *  the host's own hook-transport wrappers, which arrive as ordinary USER messages and would
 *  otherwise be extracted as things the user said (#3023):
 *    <hook_prompt>        codex surfaces hook stdout/errors this way
 *    <task-notification>  Claude Code reports a background task's outcome — task id, tool-use id,
 *                         status; measured at 39 of these across 400 local transcripts, each one
 *                         the entire message
 *    <system-reminder>    same class; today it only rides inside `tool_result` blocks, which the
 *                         Claude reader already drops, so this is insurance against it moving
 *    <side-sessions-event>, <ci-monitor-event>  Claude Code desktop reports a finished side
 *                         session / CI check this way; retained as the user's words they became
 *                         dozens of copies of one fake preference in a bank (#7262)
 *    <hindsight_knowledge>, <hindsight_knowledge_refresh>  the pre-rename names of the page
 *                         preamble tags, still in transcripts recorded before it. Remove in 2.x.
 *    <t3_code_instructions>, <runtime_info>, <assistant_citations>  T3 Code wraps the user's turn
 *                         in these; left in, they became the head of the recall query (#7063)
 *  Tag-structural, not content-guessing. The block is removed and any surrounding text KEPT — a
 *  message that is nothing but a wrapper then renders empty and is dropped as a no-content turn. */
const MEMORY_TAG_RE =
  /<(hook_prompt|task-notification|system-reminder|side-sessions-event|ci-monitor-event|hindsight_memory|hindsight_memories|hindsight_bank|relevant_memories|user_feedback|hindsight_pages|hindsight_page_refresh|hindsight_knowledge|hindsight_knowledge_refresh|t3_code_instructions|runtime_info|assistant_citations)\b[\s\S]*?<\/\1>/g;

export function stripInjectedMemory(s: string): string {
  return s.replace(MEMORY_TAG_RE, "");
}

/** A host's own context line ahead of the user's words, e.g. `[T3 Code: …]` or `[Orca: your other
 *  chats …]`, with the `<<<` … `>>>` quoted block Orca puts under it. Not tag-shaped, so it is not
 *  in MEMORY_TAG_RE; and it is only dropped from the search query, not from retained text. */
const HOST_LINE_RE = /^\[(?:T3 Code|Orca):[^\n]*(?:\n<<<\n[\s\S]*?\n>>>[^\n]*)?$/gm;

/**
 * What a prompt searches memory with: the prompt without injected memory, host wrappers and host
 * context lines, and without anything the user's `injectQueryStrip` regexes match (each applied
 * with the `g` and `m` flags; config has already dropped invalid ones). Hosts
 * such as T3 Code and Orca put thousands of characters ahead of the user's words, so the
 * length-capped query never reached the request (#7063). When nothing is left — the whole prompt
 * was wrapper — it falls back to the prompt as given, so a search still runs.
 */
export function promptQuery(prompt: string, strip: readonly string[] = []): string {
  let q = stripInjectedMemory(prompt).replace(HOST_LINE_RE, "");
  for (const re of strip) q = q.replace(new RegExp(re, "gm"), "");
  return q.trim() || prompt.trim();
}

/**
 * A Claude Code transcript's lines without the history it copied in from another session, which is
 * already in that session's document: saving it again stored and extracted every turn twice.
 * Both the Stop hook's write-back and the session append read through this one rule.
 *
 * - A fork (`/fork`, `--fork-session`, the Agent SDK's `forkSession`) starts with a copy of its
 *   parent's history under the fork's own sessionId. Claude Code stamps each copied assistant line
 *   with the parent's id as `requestSessionId` (#6642); `forkSession` stamps every copied line with
 *   `forkedFrom.sessionId`, and older SDKs wrote only that (#7605). Not every copied line is stamped
 *   (a `/fork` copy's user lines are not), so everything up to the LAST line naming another session
 *   is inherited. Known gap: unstamped lines a `/fork` copy ends with (a prompt the parent never
 *   answered) still read as the fork's own; `forkSession` copies have no such gap.
 * - A session Claude Code continues under a new id starts with a copy of the old file, its lines
 *   keeping the OLD sessionId (#6960): a line whose sessionId is not `own` was copied in.
 *
 * `own` is the session being read: the file's last sessionId when not given (the write-back reads
 * the whole file). Other harnesses' lines carry none of these fields and pass through unchanged.
 */
export function ownSessionLines<
  T extends { sessionId?: unknown; requestSessionId?: unknown; forkedFrom?: unknown },
>(lines: T[], own?: string): T[] {
  const sid = (v: unknown): string | undefined => (typeof v === "string" && v ? v : undefined);
  own ??= lines.reduce<string | undefined>((last, l) => sid(l.sessionId) ?? last, undefined);
  let start = 0;
  lines.forEach((l, i) => {
    const self = sid(l.sessionId) ?? own;
    const parent = (l.forkedFrom as { sessionId?: unknown } | null | undefined)?.sessionId;
    if ([l.requestSessionId, parent].some((s) => sid(s) && s !== self)) start = i + 1;
  });
  return lines.slice(start).filter((l) => !sid(l.sessionId) || l.sessionId === own);
}

export function truncate(s: string, max = TOOL_TEXT_CAP): string {
  return s.length > max ? `${s.slice(0, max)}… (truncated)` : s;
}

/** Keys tried, in order, to find a tool call's primary target for the compact action line. */
const TARGET_KEYS = [
  "file_path",
  "path",
  "notebook_path",
  "command",
  "pattern",
  "query",
  "url",
  "name",
  "id",
] as const;

const ACTION_TARGET_CAP = 100;

/**
 * Compact one tool call into an action line: the tool name plus its primary target — a file path,
 * command, pattern, … — with NO full arguments and NO output (e.g. `Edit boltons/strutils.py`).
 * Retaining raw args/outputs buries the session's decisions in mechanical noise; the extractor only
 * needs WHAT was touched. The one exception is a memory note, whose text is kept (memoryNoteText).
 */
function actionLine(tool: string, input: unknown): string {
  let target = "";
  if (input && typeof input === "object") {
    const rec = input as Record<string, unknown>;
    for (const k of TARGET_KEYS) {
      const v = rec[k];
      if (typeof v === "string" && v.trim()) {
        target = v.trim().split("\n")[0];
        break;
      }
    }
  } else if (typeof input === "string") {
    target = input.trim().split("\n")[0];
  }
  if (target.length > ACTION_TARGET_CAP) target = `${target.slice(0, ACTION_TARGET_CAP)}…`;
  const line = target ? `${tool} ${target}` : tool;
  const note = memoryNoteText(input);
  return note ? `${line}\n${truncate(note, MEMORY_NOTE_CAP)}` : line;
}

/** A tool whose input field is what the assistant SAID to the user — a chat bridge's reply tool, or
 *  a command-line tool that delivers the reply (#6481, #6633). `match`, when set, is a regex the
 *  field must match, so a shell tool keeps only the commands that send a reply. */
export type KeptToolInput = string | { field: string; match?: string };

// ponytail: module-level, set once per process by loadConfig — every reader builds its tool turns
// through toolTurn, so none needs the config passed in. Thread it through if readers ever need
// different rules in one process.
let keptToolInputs = new Map<string, { field: string; match?: RegExp }>();

// ponytail: module-level like keptToolInputs, set once per process by loadConfig — every save path
// (core/chat.ts) filters through sendable(), so none needs the config passed in.
let retainActions = true;

export function setRetainActions(on: boolean): void {
  retainActions = on;
}

/** The turns a save sends: all of them, or without the `role:"action"` tool lines when
 *  `retainActions` is off (#7588). Only what is SENT is filtered — the cursor and the usage report
 *  still count the transcript's own turns. */
export function sendable<T extends { role: string }>(turns: T[]): T[] {
  return retainActions ? turns : turns.filter((t) => t.role !== "action");
}

/** Rules are already validated by config normalization; the regex is compiled once here. */
export function setKeptToolInputs(rules: Record<string, KeptToolInput>): void {
  keptToolInputs = new Map(
    Object.entries(rules).map(([tool, rule]) => [
      tool,
      typeof rule === "string"
        ? { field: rule }
        : { field: rule.field, match: rule.match ? new RegExp(rule.match) : undefined },
    ])
  );
}

/** The text a kept tool call delivered to the user, or "" when the call is not one the user named. */
function keptToolText(tool: string, input: unknown): string {
  const rule = keptToolInputs.get(tool);
  if (!rule || !input || typeof input !== "object") return "";
  const value = (input as Record<string, unknown>)[rule.field];
  if (typeof value !== "string") return "";
  const m = rule.match ? rule.match.exec(value) : null;
  if (rule.match && !m) return "";
  // A named group `text` keeps only the message: `^send-reply "(?<text>[\s\S]*)"$` drops the
  // command and its quoting (#6633). Without one, the whole field is kept.
  const said = m?.groups?.text ?? value;
  return truncate(stripInjectedMemory(said).trim(), MEMORY_NOTE_CAP);
}

/**
 * The turn one tool call becomes: an assistant turn holding the text it delivered, when it is a
 * tool the user named in `keepToolInputs`, otherwise the compact action line. A reply sent through
 * a tool IS what the assistant told the human; as a bare tool name the session kept none of it,
 * and the human's next message ("yes, do that") lost what it answered. A call the host reports as
 * FAILED delivered nothing, so it stays an action line: pass `failed` where the reader knows it.
 *
 * Every reader builds its tool turns here, so "each tool call becomes a compact action line" in the
 * readers' own docs always means: unless `keepToolInputs` names the tool.
 */
export function toolTurn(
  tool: string,
  input: unknown,
  failed = false
): { role: string; content: string } {
  const said = failed ? "" : keptToolText(tool, input);
  return said
    ? { role: "assistant", content: said }
    : { role: "action", content: actionLine(tool, input) };
}

/** Larger than TOOL_TEXT_CAP: an agent's progress note grows to ~5KB over a run (CL-Bench, 15
 *  questions), and cutting it at 2KB drops the newest lessons, which it appends at the end. */
const MEMORY_NOTE_CAP = 8000;

/** A file under a `memory/` or `memories/` folder, or a `MEMORY.md`: where an agent keeps the
 *  notes it writes for its future self (Claude Code's auto memory, Anthropic's memory protocol). */
const MEMORY_NOTE_PATH_RE = /(^|[\\/])(memory|memories)[\\/]|(^|[\\/])MEMORY\.md$/i;
/** The notes folder named anywhere in a shell command, as a path segment or a `cd` target. */
const MEMORY_SHELL_WRITE_RE = /[\\/](memory|memories)([\\/\s"']|$)|MEMORY\.md/i;
/** Output redirected to a file (`>`, `>>`, not `2>` or `&>`) or `tee`: the command writes. */
const SHELL_WRITE_RE = /(^|[^0-9&>])>>?(?!&)|\btee\b/;

/**
 * The text an agent wrote into one of its memory notes, so the write-back keeps the lesson in the
 * agent's own words. Every other file write stays a bare action line, but a note IS the decision:
 * reduced to `Write memories/prices.md`, extraction had to rebuild "prc is cents, prc_usd is NULL
 * for most rows" from the session's queries, and on CL-Bench it kept the unit and dropped the
 * caveat that the agent itself had written down. `content` is a Write, `new_string` an Edit.
 */
function memoryNoteText(input: unknown): string {
  if (!input || typeof input !== "object") return "";
  const rec = input as Record<string, unknown>;
  // A shell write into the notes folder (`echo "lesson" >> memory/notes.md`, a heredoc after
  // `cd memory`) IS a note too: on CL-Bench 8 of the agent's 30 note writes went through Bash,
  // and the 100-char action cap cut the Q5 lesson off before its point.
  const cmd = rec.command;
  if (typeof cmd === "string")
    return MEMORY_SHELL_WRITE_RE.test(cmd) && SHELL_WRITE_RE.test(cmd) ? cmd.trim() : "";
  const path = rec.file_path ?? rec.path;
  if (typeof path !== "string" || !MEMORY_NOTE_PATH_RE.test(path)) return "";
  const text = rec.content ?? rec.new_string;
  return typeof text === "string" ? text.trim() : "";
}
