/**
 * Streaming JSONL reading for the harness transcript readers.
 *
 * Every live-transcript reader used to do `readFileSync(path, "utf8").split("\n")`. Past V8's
 * maximum string length (~537M chars) that throws ERR_STRING_TOO_LONG before a single record is
 * parsed; the readers caught it as "unreadable file" and returned no turns, so the Stop hook exited
 * successfully having retained nothing (#3292).
 *
 * So: stream the file a chunk at a time. Memory is bounded by the largest record plus whatever the
 * reader keeps — and the readers keep only rendered prose and one-line tool calls, dropping tool
 * results and thinking, which are the bulk of a transcript's bytes.
 *
 * The file is always read WHOLE. An earlier version read only the last 32MB, but a sliding tail
 * window shifts every turn's index on each read, which breaks the absolute turn count and prefix
 * fingerprint the append cursor (core/retain-cursor.ts) relies on — any session over the cap fell
 * back to re-sending its entire transcript every turn, forever (#4380).
 */
import { closeSync, openSync, readSync } from "node:fs";
import { log } from "./log";

/** Read granularity. Large enough that a multi-MB transcript is a few hundred syscalls. */
const CHUNK_BYTES = 64 * 1024;
const NEWLINE = 0x0a;
/** A line longer than this is skipped, not decoded. A record that size is a tool's output or an
 *  image, not something said; and one past V8's string limit (~512M chars) would throw
 *  ERR_STRING_TOO_LONG on decode, every time the file is read (#7658). */
const MAX_LINE_BYTES = 64 * 1024 * 1024;

/** One line of a JSONL file, by byte offset. */
export interface JsonlLine {
  /** The line, without its newline. Absent for a line over the cap, which is skipped. */
  text?: string;
  /** Where the line starts. */
  at: number;
  /** Where the next line starts. */
  end: number;
}

/**
 * The lines of a JSONL file from byte `from` on, oldest first.
 *
 * Fail-open like the readers it serves: a missing or unopenable file yields no lines rather than
 * throwing. The fd is opened lazily (on first iteration) and closed even if the consumer abandons
 * the generator early — for..of calls return() for us.
 *
 * Lines are split on the newline BYTE and each one is decoded once, when it is complete. An
 * earlier version appended every decoded chunk to a string and searched it again from the start,
 * which is quadratic in the line length: a transcript with multi-MB lines took longer than the 60s
 * Stop-hook timeout, so the host killed the hook and nothing was retained (#7189). Splitting on the
 * byte is also UTF-8 safe: 0x0A never appears inside a multi-byte sequence, so a character split
 * across two chunks is rejoined by the concat before it is decoded. A line over `maxLineBytes` is
 * not kept while it is read: it comes out without `text`.
 *
 * `partial`: also yield a last line with no newline yet. Off, it is left for the next read, which
 * resumes at the last line's `end`.
 */
export function* jsonlLines(
  path: string,
  opts: { from?: number; partial?: boolean; maxLineBytes?: number } = {}
): Generator<JsonlLine> {
  const max = opts.maxLineBytes ?? MAX_LINE_BYTES;
  let fd: number;
  try {
    fd = openSync(path, "r");
  } catch {
    return;
  }
  try {
    // The pieces of the line not finished yet; joined only once its newline arrives, and dropped
    // once there are more than `max` bytes of them.
    let pending: Buffer[] = [];
    let pendingBytes = 0;
    let position = opts.from ?? 0;
    let at = position;
    const line = (end: number): JsonlLine =>
      pendingBytes > max ? { at, end } : { text: Buffer.concat(pending).toString("utf8"), at, end };

    for (;;) {
      // A fresh buffer per read: the pieces kept in `pending` are views into it.
      const buffer = Buffer.allocUnsafe(CHUNK_BYTES);
      const bytesRead = readSync(fd, buffer, 0, buffer.length, position);
      if (bytesRead <= 0) break;
      const chunk = buffer.subarray(0, bytesRead);

      let start = 0;
      let newline: number;
      while ((newline = chunk.indexOf(NEWLINE, start)) !== -1) {
        pendingBytes += newline - start;
        if (pendingBytes <= max) pending.push(chunk.subarray(start, newline));
        yield line(position + newline + 1);
        pending = [];
        pendingBytes = 0;
        start = newline + 1;
        at = position + start;
      }
      pendingBytes += bytesRead - start;
      if (pendingBytes > max) pending = [];
      else if (start < bytesRead) pending.push(chunk.subarray(start));
      position += bytesRead;
    }

    if (opts.partial && pendingBytes > 0) yield line(position);
  } finally {
    closeSync(fd);
  }
}

/**
 * Every record of a JSONL file, oldest first, one complete line at a time; a final record with no
 * trailing newline still counts. A record over MAX_LINE_BYTES is skipped.
 */
export function* readJsonl(path: string): Generator<string> {
  for (const l of jsonlLines(path, { partial: true })) {
    if (l.text !== undefined) yield l.text;
    // Debug: a write-back reader reads the whole file again every turn, so this repeats.
    else log.debug("jsonl", "skipped a line over the size cap", { path, at: l.at, end: l.end });
  }
}
