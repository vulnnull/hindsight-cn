/**
 * Pure connection resolution and retain formatting. No `eve` import, so the
 * precedence rules unit-test without the framework.
 */

/** Hindsight Cloud REST base, used when no API URL is configured. */
export const HINDSIGHT_CLOUD_API_URL = "https://api.hindsight.ai";

/** Default broad recall query — surfaces the user's ambient profile/context. */
export const DEFAULT_RECALL_QUERY = "user preferences, identity, and working context";

/** First non-empty string among the candidates, or `null`. */
function firstNonEmpty(...values: Array<string | null | undefined>): string | null {
  for (const value of values) {
    if (typeof value === "string" && value.length > 0) return value;
  }
  return null;
}

/**
 * Whether a URL points at Hindsight Cloud, matched on host (so a trailing slash
 * or regional subdomain still triggers the missing-key guard). The dot boundary
 * avoids matching look-alikes like `nothindsight.ai`. Cloud's old domain
 * (hindsight.vectorize.io) is still served, so URLs on it count too.
 */
const HINDSIGHT_CLOUD_DOMAINS = ["hindsight.ai", "hindsight.vectorize.io"];

export function isHindsightCloudUrl(url: string): boolean {
  try {
    const host = new URL(url).hostname;
    return HINDSIGHT_CLOUD_DOMAINS.some((domain) => host === domain || host.endsWith(`.${domain}`));
  } catch {
    return false;
  }
}

/** How to reach a Hindsight server; shared by every entrypoint in this package. */
export interface ConnectionOptions {
  /** Hindsight REST base URL. Defaults to `HINDSIGHT_API_URL`, then Cloud. */
  apiUrl?: string;
  /**
   * API key sent as `Authorization: Bearer <key>`. Defaults to `HINDSIGHT_API_KEY`.
   * Pass `null` for a no-auth self-hosted server.
   */
  apiKey?: string | null;
}

export interface ResolvedConnection {
  apiUrl: string;
  apiKey: string | null;
}

/** Resolve URL + key against env defaults. Pure; throws on Cloud + no key. */
export function resolveConnection(
  options: ConnectionOptions,
  env: NodeJS.ProcessEnv = process.env
): ResolvedConnection {
  const apiUrl = options.apiUrl ?? firstNonEmpty(env.HINDSIGHT_API_URL) ?? HINDSIGHT_CLOUD_API_URL;

  // `apiKey: null` is an explicit no-auth opt-out; `undefined` falls back to the env var.
  const apiKey =
    options.apiKey === undefined ? firstNonEmpty(env.HINDSIGHT_API_KEY) : options.apiKey;

  if (isHindsightCloudUrl(apiUrl) && !apiKey) {
    throw new Error(
      "Hindsight Cloud requires an API key. Set HINDSIGHT_API_KEY, pass `apiKey`, or point " +
        "`apiUrl`/HINDSIGHT_API_URL at a self-hosted server (use `apiKey: null` for a no-auth server)."
    );
  }
  return { apiUrl, apiKey };
}

/** The user message and assistant reply of one completed turn. */
export interface TurnPair {
  user?: string;
  assistant?: string;
}
/**
 * Build the retain `content` for a turn, or `null` to skip. Skips turns with no
 * user text. By default appends the assistant reply (that is usually where the
 * answer lives); pass `includeAssistant: false` to store only the user's message.
 */
export function buildRetainContent(
  pair: TurnPair | undefined,
  includeAssistant = true
): string | null {
  const user = (pair?.user ?? "").trim();
  if (!user) return null;
  if (!includeAssistant) return `User: ${user}`;
  const assistant = (pair?.assistant ?? "").trim();
  return assistant ? `User: ${user}\n\nAssistant: ${assistant}` : `User: ${user}`;
}
