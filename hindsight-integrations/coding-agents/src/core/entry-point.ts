import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

/**
 * Whether the module at `moduleUrl` (pass `import.meta.url`) is the script node was started with.
 *
 * Node resolves symlinks for the main module's `import.meta.url` but leaves `process.argv[1]` as
 * typed, so a plain comparison fails whenever the path runs through a symlink: an npm `bin` link,
 * or a symlinked `~/.hindsight` / package dir. The entry then silently does nothing — for the MCP
 * server that meant the hindsight_* tools never loaded (#7028). Resolve argv[1] first.
 */
export function isEntryPoint(
  moduleUrl: string,
  argv1: string | undefined = process.argv[1]
): boolean {
  if (!argv1) return false;
  let path = argv1;
  try {
    path = realpathSync(argv1);
  } catch {
    // A path that can't be resolved is compared as typed.
  }
  return path === fileURLToPath(moduleUrl);
}
