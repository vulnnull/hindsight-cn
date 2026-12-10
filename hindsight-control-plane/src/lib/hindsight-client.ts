/**
 * Shared Hindsight API client instance for the control plane.
 * Configured to connect to the dataplane API server.
 */

import {
  HindsightClient,
  HindsightError,
  createClient,
  createConfig,
  sdk,
} from "@vectorize-io/hindsight-client";
import { version } from "../../package.json";

export const DATAPLANE_URL = process.env.HINDSIGHT_CP_DATAPLANE_API_URL || "http://localhost:8888";
const DATAPLANE_API_KEY = process.env.HINDSIGHT_CP_DATAPLANE_API_KEY || "";

/** Sent on every dataplane request so the API can tell control-plane traffic apart. */
export const USER_AGENT = `hindsight-control-plane/${version}`;

/**
 * Auth headers for direct fetch calls to the dataplane API.
 */
export function getDataplaneHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { "User-Agent": USER_AGENT, ...extra };
  if (DATAPLANE_API_KEY) {
    headers["Authorization"] = `Bearer ${DATAPLANE_API_KEY}`;
  }
  return headers;
}

/**
 * Build a dataplane URL for a bank-scoped endpoint with the bank id properly encoded.
 * Bank ids may contain `:`, `/`, `%`, etc. (e.g. openclaw `agent::channel::user`),
 * which must be percent-encoded before being interpolated into a URL path.
 */
export function dataplaneBankUrl(bankId: string, suffix = ""): string {
  return `${DATAPLANE_URL}/v1/default/banks/${encodeURIComponent(bankId)}${suffix}`;
}

/**
 * Dataplane URL that streams a stored file (an export archive) by its storage key.
 *
 * Built from the operation's `result_metadata.storage_key`, never its `download_url`:
 * that one is a dataplane path only on native storage, and a presigned object-store
 * URL on S3/GCS/Azure. Each segment is encoded so the key's own `%` escapes survive
 * the dataplane decoding the path once. Returns null for a key with `.`/`..` segments,
 * which URL parsing would resolve out of the download endpoint.
 */
export function dataplaneFileDownloadUrl(storageKey: string): string | null {
  const segments = storageKey.split("/");
  if (!storageKey || segments.some((s) => s === "" || s === "." || s === "..")) return null;
  return `${DATAPLANE_URL}/v1/default/files/download/${segments.map(encodeURIComponent).join("/")}`;
}

/**
 * High-level client with convenience methods
 */
export const hindsightClient = new HindsightClient({
  baseUrl: DATAPLANE_URL,
  apiKey: DATAPLANE_API_KEY || undefined,
  userAgent: USER_AGENT,
});

/**
 * Low-level client for direct SDK access
 */
export const lowLevelClient = createClient(
  createConfig({
    baseUrl: DATAPLANE_URL,
    headers: getDataplaneHeaders(),
  })
);

/**
 * Export SDK functions for direct API access
 */
export { sdk };

/**
 * Export HindsightError for error handling
 */
export { HindsightError };
