/**
 * Config `apiHeadersCommand`: request headers whose values come from running a command, for a
 * credential that expires while the process is still running — an SSO-issued Cloudflare Access
 * token from `cloudflared access token -app=<url>` lives ~20 minutes (#7286). `apiHeaders` holds
 * fixed values and cannot carry one.
 *
 * Each command runs once, on the first request, and again only when the client asks for a refresh
 * (a 401/403, or a redirect to another host: Cloudflare answers an expired token with a 302 to its
 * login page). A failing command never breaks a request: it is logged, and the header keeps its
 * last good value (or is left out), so the request fails at the server the same way it would have
 * without this setting. The IdP session itself expires roughly daily, and then `cloudflared` fails
 * until the user runs `cloudflared access login` — nothing here can fix that, only say so.
 */
import { exec } from "node:child_process";
import { promisify } from "node:util";
import { log } from "./log";

const run = promisify(exec);
// Short: the first run sits in front of a hook's request, and hooks answer to their host's deadline.
const COMMAND_TIMEOUT_MS = 10_000;

/** The client's `headersProvider` for a map of header name -> shell command, or undefined when
 *  the map is empty (the default: no command ever runs). */
export function commandHeaders(
  commands: Record<string, string> | undefined
): ((refresh: boolean) => Promise<Record<string, string>>) | undefined {
  const entries = Object.entries(commands ?? {});
  if (!entries.length) return undefined;
  let last: Record<string, string> = {};
  let current: Promise<Record<string, string>> | undefined;
  let refreshing: Promise<Record<string, string>> | undefined;
  const runAll = async (): Promise<Record<string, string>> => {
    const out = { ...last };
    await Promise.all(
      entries.map(async ([name, command]) => {
        try {
          const { stdout } = await run(command, { timeout: COMMAND_TIMEOUT_MS });
          const value = stdout.trim();
          if (value) out[name] = value;
          else log.warn("config", `apiHeadersCommand.${name}: the command printed nothing`);
        } catch (e) {
          // stderr, not stdout: stdout is the credential. cloudflared's stderr says what to do
          // ("run cloudflared access login").
          const err = e as { stderr?: string; killed?: boolean; code?: unknown };
          const why = err.killed
            ? `timed out after ${COMMAND_TIMEOUT_MS / 1000}s`
            : `failed (exit ${String(err.code)}): ${(err.stderr ?? "").trim().slice(0, 300)}`;
          log.warn("config", `apiHeadersCommand.${name}: the command ${why}`);
        }
      })
    );
    last = out;
    return out;
  };
  return (refresh) => {
    // Concurrent requests that all hit an expired token (the drain poll runs several at once)
    // share one refresh rather than each running the command.
    if (refresh && !refreshing)
      current = refreshing = runAll().finally(() => (refreshing = undefined));
    else if (!current) current = runAll();
    return refreshing ?? current;
  };
}
