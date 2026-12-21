/**
 * The repository's `origin`, for the `{gitOwner}`, `{gitRepoFullName}` and `{repoUrl}` template
 * placeholders (#7597). `{gitProject}` is the checkout's directory name, so `acme/tools` and
 * `example/tools` both tag as `project:tools`; the remote tells them apart.
 *
 * A remote URL can carry a credential (`https://user:token@host/...`). Only the parsed pieces leave
 * this file, and none of them contains the user info, the query or the fragment, so a token can
 * never reach a tag, metadata value or bank id.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

export interface RepoRemote {
  /** Owner or namespace, e.g. `acme` (GitLab subgroups included: `group/sub`). */
  owner: string;
  /** `<owner>/<name>`, e.g. `acme/tools`, without a trailing `.git`. */
  fullName: string;
  /** The remote URL without user info, query or fragment. */
  url: string;
}

/** Parse a remote URL; null for one that names no owner (a local path, a bare host). Values are
 *  kept as the remote is written — case and a trailing `.git` in the URL included — so two clones
 *  stamp alike only when their remotes are spelled alike. */
export function parseRemoteUrl(raw: string): RepoRemote | null {
  const trimmed = raw.trim().replace(/[?#].*$/, "");
  // A local remote names a folder, not an owner: `file://`, and a Windows drive the scp-like
  // pattern below would otherwise read as host `C`.
  if (/^file:/i.test(trimmed) || /^[a-z]:[\\/]/i.test(trimmed)) return null;
  let url: string;
  let path: string;
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed)) {
    let u: URL;
    try {
      u = new URL(trimmed);
    } catch {
      return null;
    }
    url = `${u.protocol}//${u.host}${u.pathname}`;
    path = u.pathname;
  } else {
    // scp-like `[user@]host:path`. A colon after a slash is a local path, not a host.
    const scp = /^(?:[^@/]+@)?([^:/]+):(.+)$/.exec(trimmed);
    if (!scp) return null;
    url = `${scp[1]}:${scp[2]}`;
    path = scp[2];
  }
  const parts = path
    .replace(/\.git\/?$/, "")
    .split("/")
    .filter(Boolean);
  if (parts.length < 2) return null;
  return { owner: parts.slice(0, -1).join("/"), fullName: parts.join("/"), url };
}

/**
 * `origin`'s URL from the repository's own config file (`<commonDir>/config`), or null when there
 * is no such remote.
 *
 * Read off disk rather than asked of `git remote get-url`: bank naming must not spawn git, since a
 * spawn that fails under load is how a bank id went wrong before (#3950, see core/git-layout.ts).
 * The cost is that `insteadOf` rewrites and `include`d config files are not applied: the URL is
 * the one written in the repository's config. A config that cannot be read for any reason but
 * "not there" throws, so bank naming can refuse to guess.
 */
export function gitOrigin(commonDir: string): RepoRemote | null {
  let config: string;
  try {
    config = readFileSync(join(commonDir, "config"), "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
  let inOrigin = false;
  for (const line of config.split(/\r?\n/)) {
    const section = /^\s*\[([^\]]*)\]/.exec(line);
    if (section) {
      // The section name is case-insensitive, the subsection (the remote's name) is not.
      inOrigin = /^[Rr][Ee][Mm][Oo][Tt][Ee]\s+"origin"$/.test(section[1].trim());
      continue;
    }
    const url = inOrigin && /^\s*url\s*=\s*(.*)$/i.exec(line);
    // The first `url` is the one git fetches from. A quoted value keeps everything inside the
    // quotes; an unquoted one ends at a comment.
    if (url) {
      const quoted = /^"(.*)"/.exec(url[1]);
      return parseRemoteUrl(quoted ? quoted[1] : url[1].replace(/\s[#;].*$/, ""));
    }
  }
  return null;
}
