import { describe, expect, it } from "vitest";
import {
  HINDSIGHT_CLOUD_API_URL,
  isHindsightCloudUrl,
  buildRetainContent,
  resolveConnection,
} from "./config";

const EMPTY_ENV = {} as NodeJS.ProcessEnv;

describe("resolveConnection", () => {
  it("defaults to Hindsight Cloud", () => {
    const r = resolveConnection({ apiKey: "hsk_k" }, EMPTY_ENV);
    expect(r.apiUrl).toBe(HINDSIGHT_CLOUD_API_URL);
  });

  it("reads url/key from the environment", () => {
    const r = resolveConnection({}, {
      HINDSIGHT_API_URL: "http://localhost:8000",
      HINDSIGHT_API_KEY: "env_key",
    } as NodeJS.ProcessEnv);
    expect(r.apiUrl).toBe("http://localhost:8000");
    expect(r.apiKey).toBe("env_key");
  });

  it("prefers explicit options over the environment", () => {
    const r = resolveConnection({ apiUrl: "http://opt", apiKey: "opt_key" }, {
      HINDSIGHT_API_URL: "http://env",
      HINDSIGHT_API_KEY: "env_key",
    } as NodeJS.ProcessEnv);
    expect(r.apiUrl).toBe("http://opt");
    expect(r.apiKey).toBe("opt_key");
  });

  it("treats apiKey: null as a no-auth opt-out", () => {
    const r = resolveConnection({ apiUrl: "http://localhost:8000", apiKey: null }, EMPTY_ENV);
    expect(r.apiKey).toBeNull();
  });

  it("throws when targeting Hindsight Cloud without a key", () => {
    expect(() => resolveConnection({}, EMPTY_ENV)).toThrow(/API key/);
  });

  it("allows a self-hosted url with no auth", () => {
    const r = resolveConnection({ apiUrl: "http://localhost:8000", apiKey: null }, EMPTY_ENV);
    expect(r.apiUrl).toBe("http://localhost:8000");
  });
});

describe("isHindsightCloudUrl", () => {
  it("matches Cloud on its domain and on the old one, which is still served", () => {
    expect(HINDSIGHT_CLOUD_API_URL).toBe("https://api.hindsight.ai");
    for (const url of [
      "https://api.hindsight.ai",
      "https://api.hindsight.ai/",
      "https://hindsight.ai",
      "https://api.hindsight.vectorize.io",
      "https://api.london.hindsight.vectorize.io/v1",
    ]) {
      expect(isHindsightCloudUrl(url), url).toBe(true);
    }
  });

  it("does not match look-alikes or self-hosted servers", () => {
    for (const url of [
      "https://nothindsight.ai",
      "https://hindsight.ai.example.com",
      "http://localhost:8000",
      "not a url",
    ]) {
      expect(isHindsightCloudUrl(url), url).toBe(false);
    }
  });

  it("requires a key for Cloud on either domain", () => {
    expect(() =>
      resolveConnection({ apiUrl: "https://api.hindsight.vectorize.io" }, EMPTY_ENV)
    ).toThrow(/API key/);
    expect(() => resolveConnection({ apiUrl: "https://api.hindsight.ai" }, EMPTY_ENV)).toThrow(
      /API key/
    );
  });
});

describe("buildRetainContent", () => {
  it("stores both the user message and assistant reply by default", () => {
    expect(buildRetainContent({ user: "I prefer tabs", assistant: "Noted." })).toBe(
      "User: I prefer tabs\n\nAssistant: Noted."
    );
  });

  it("drops the assistant reply when includeAssistant is false", () => {
    expect(buildRetainContent({ user: "I prefer tabs", assistant: "Noted." }, false)).toBe(
      "User: I prefer tabs"
    );
  });

  it("skips a turn with no user text", () => {
    expect(buildRetainContent({ assistant: "hello" })).toBeNull();
    expect(buildRetainContent(undefined)).toBeNull();
  });

  it("keeps just the user text when there is no assistant answer", () => {
    expect(buildRetainContent({ user: "remember this" })).toBe("User: remember this");
  });
});
