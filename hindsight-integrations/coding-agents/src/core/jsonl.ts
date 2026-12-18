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

/** Read granularity. Large enough that a multi-MB transcript is a few hundred syscalls. */
const CHUNK_BYTES = 64 * 1024;
const NEWLINE = 0x0a;

/**
 * Every record of a JSONL file, oldest first, one complete line at a time.
 *
 * Fail-open like the readers it serves: a missing or unopenable file yields no records rather than
 * throwing. The fd is opened lazily (on first iteration) and closed even if the consumer abandons
 * the generator early — for..of calls return() for us.
 *
 * Lines are split on the newline BYTE and each record is decoded once, when it is complete. An
 * earlier version appended every decoded chunk to a string and searched it again from the start,
 * which is quadratic in the line length: a transcript with multi-MB lines took longer than the 60s
 * Stop-hook timeout, so the host killed the hook and nothing was retained (#7189). Splitting on the
 * byte is also UTF-8 safe: 0x0A never appears inside a multi-byte sequence, so a character split
 * across two chunks is rejoined by the concat before it is decoded.
 */
export function* readJsonl(path: string): Generator<string> {
  let fd: number;
  try {
    fd = openSync(path, "r");
  } catch {
    return;
  }
  try {
    // The pieces of the record not finished yet; joined only once its newline arrives.
    let pending: Buffer[] = [];
    let position = 0;

    for (;;) {
      // A fresh buffer per read: the pieces kept in `pending` are views into it.
      const buffer = Buffer.allocUnsafe(CHUNK_BYTES);
      const bytesRead = readSync(fd, buffer, 0, buffer.length, position);
      if (bytesRead <= 0) break;
      position += bytesRead;
      const chunk = buffer.subarray(0, bytesRead);

      let start = 0;
      let newline: number;
      while ((newline = chunk.indexOf(NEWLINE, start)) !== -1) {
        pending.push(chunk.subarray(start, newline));
        yield Buffer.concat(pending).toString("utf8");
        pending = [];
        start = newline + 1;
      }
      if (start < bytesRead) pending.push(chunk.subarray(start));
    }

    // A final record with no trailing newline still counts.
    if (pending.length > 0) yield Buffer.concat(pending).toString("utf8");
  } finally {
    closeSync(fd);
  }
}
