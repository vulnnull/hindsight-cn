/**
 * Amp live-transcript normalizer.
 *
 * Amp hands a plugin the thread as an in-memory list (`ctx.thread.messages(...)`, the same shape
 * the `agent.end` event carries), not a file, so this is a pure function over that list, like
 * transcript-pi.ts. It produces the shared `TransportTurn[]` shape: prose turns plus compact
 * `role:"action"` turns for tool calls, with the injected memory block stripped so a retain never
 * feeds recall back into the bank.
 */
import type { TransportTurn } from "./chat";
import { stripInjectedMemory, toolTurn } from "./transcript-util";

/** Structural subset of an Amp message content block (`@ampcode/plugin` ThreadMessage). */
export interface AmpBlock {
  type?: string;
  text?: string; // text block
  name?: string; // tool_use block
  id?: string; // tool_use block
  input?: unknown; // tool_use block
  toolUseID?: string; // tool_result block
  status?: string; // tool_result block: done | error | cancelled | running | pending
}

/** Structural subset of an Amp thread message. `info` messages carry no conversation. */
export interface AmpMessage {
  role?: string;
  id?: string | number;
  content?: unknown;
}

const blocksOf = (m: AmpMessage): AmpBlock[] =>
  Array.isArray(m?.content)
    ? (m.content as unknown[]).filter((b): b is AmpBlock => !!b && typeof b === "object")
    : [];

/**
 * Normalize Amp thread messages into transcript turns. A tool call whose result came back as an
 * error stays a bare action line: it delivered nothing, so a `keepToolInputs` tool that failed is
 * not recorded as something the assistant told the user (see `toolTurn`). Thinking blocks, tool
 * outputs and `info` messages are dropped. Never throws on malformed entries.
 */
export function readAmpMessages(messages: readonly AmpMessage[]): TransportTurn[] {
  const failed = new Set<string>();
  for (const m of messages || []) {
    for (const b of blocksOf(m)) {
      if (b.type === "tool_result" && b.status === "error" && b.toolUseID) failed.add(b.toolUseID);
    }
  }

  const out: TransportTurn[] = [];
  for (const m of messages || []) {
    const role = m?.role;
    if (role !== "user" && role !== "assistant") continue;
    const texts: string[] = [];
    const actions: TransportTurn[] = [];
    for (const b of blocksOf(m)) {
      if (b.type === "text" && typeof b.text === "string") {
        const t = stripInjectedMemory(b.text).trim();
        if (t) texts.push(t);
      } else if (b.type === "tool_use" && typeof b.name === "string") {
        actions.push(toolTurn(b.name, b.input, !!b.id && failed.has(b.id)));
      }
    }
    const joined = texts.join("\n").trim();
    if (joined) out.push({ role, content: joined });
    out.push(...actions);
  }
  return out;
}
