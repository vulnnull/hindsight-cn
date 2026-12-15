---
sidebar_position: 38
title: "Eve Agent Memory with Hindsight | Integration"
description: "Add long-term memory to Vercel Eve agents with Hindsight's memory provider. Scoped recall before each turn, automatic capture after — no model tool-calling."
---

# Eve

Long-term memory for [Vercel Eve](https://eve.dev) agents using [Hindsight](https://hindsight.ai). The `@vectorize-io/hindsight-eve` package is a provider for Eve's [memory slots](https://eve.dev/docs/memory): relevant memory is recalled on the live user message before every turn, each exchange is captured after, and every scope (user, tenant, channel) gets its own isolated Hindsight bank — **without the model ever choosing to call a tool.**

[View Changelog →](/changelog/integrations/eve)

## How it works

Eve resolves and locks a scope for every turn, then calls the provider at fixed points:

| Phase            | What Hindsight does                                                                                |
| ---------------- | -------------------------------------------------------------------------------------------------- |
| `turn.started`   | Recalls memories relevant to the user's message and places them in context, attributed to the slot |
| `turn.completed` | Retains the user message and the assistant's final reply (idempotent per Eve operation id)         |
| tools            | Exposes `<slot>__reflect`, so the model can ask long-term memory a question when it needs to       |

Every read and write is partitioned by the locked scope key: one Hindsight bank per scope, auto-created on first use. Two tenants can never see each other's memory.

## Install

```bash
eve add memory/hindsight
```

That installs `@vectorize-io/hindsight-eve` and writes the memory slot shown below. To wire it up yourself instead:

```bash
npm install @vectorize-io/hindsight-eve
```

`eve` (>= 1.0.0) is a peer dependency you already have in an Eve project.

## Quick Start

One file, which is what `eve add` writes:

```ts
// agent/memory/hindsight.ts
import { hindsightMemory } from "@vectorize-io/hindsight-eve";
import { defineMemory } from "eve/memory";
import { byPrincipal } from "eve/memory/scope";

export default defineMemory({
  description: "Long-term memory about the current user.",
  provider: hindsightMemory(),
  scope: byPrincipal,
});
```

The provider reads its connection from the environment:

| Env var             | Purpose                                                                  |
| ------------------- | ------------------------------------------------------------------------ |
| `HINDSIGHT_API_KEY` | Bearer token sent as `Authorization: Bearer <key>`                       |
| `HINDSIGHT_API_URL` | Hindsight REST base (defaults to Hindsight Cloud)                        |
| `HINDSIGHT_BANK_ID` | _Optional._ Pin every scope to one shared bank (single-user agents only) |

### Hindsight Cloud

Set `HINDSIGHT_API_KEY` from your [Hindsight Cloud](https://hindsight.ai) dashboard. `HINDSIGHT_API_URL` defaults to `https://api.hindsight.ai`, so no URL is needed.

### Self-hosted

```ts
// A local server with no auth:
provider: hindsightMemory({ apiUrl: "http://localhost:8000", apiKey: null }),
```

## Scope → bank

`scope` is Eve's — `byPrincipal` gives each authenticated caller their own memory; a custom resolver can scope by tenant, channel, or anything else in trusted session metadata (see [Eve's memory docs](https://eve.dev/docs/memory)). Hindsight maps each locked scope to a bank:

- **Default:** the bank is the scope key (`memscope1_…`), an opaque digest Eve derives from the namespace and scope. Isolation is automatic.
- **Custom:** pass a resolver to name banks yourself, e.g. ``bankId: (scope) => `eve-${scope.value}` `` for human-readable bank names in the Hindsight dashboard.
- **Shared:** a string `bankId` (or `HINDSIGHT_BANK_ID`) pins every scope to a single bank. Only do this for single-user agents — it disables per-scope isolation.

## Options

```ts
hindsightMemory({
  apiUrl, // REST base; defaults to HINDSIGHT_API_URL, then Cloud
  apiKey, // bearer token; null = no auth (local dev)
  bankId, // string | (scope) => string — see "Scope → bank"
  budget, // "low" | "mid" | "high" — recall result budget (default "mid")
  maxTokens, // recall token budget (default 1024)
  recallQuery, // query when the turn has no user text (default: a broad profile query)
  context, // `context` tag written on retained items (default "eve")
  includeAssistantReply, // also retain the assistant's reply (default true)
  capture, // retain each turn (default true; false = recall-only)
  tools, // expose the `reflect` tool (default true)
  timeoutMs, // HTTP timeout (default 15000)
  onError, // (err, phase) => void — failures degrade silently (default console.warn)
});
```

## Notes

- Recall never fails a turn: a Hindsight error is reported through `onError` and the turn runs without memory. Captures run asynchronously and never block a reply.
- Each turn's recall is one message with a stable id, so it **supersedes** the previous turn's block instead of piling up in session history. eve keeps recalled memory outside the history, so compaction never summarizes it.
- Captures are keyed by Eve's `operationId`; a replayed capture replaces the earlier document rather than storing it twice.


## Verify

Run your agent. Tell it a durable preference in one session ("whenever you write me code, use Python with full type hints and no comments"). Start a **fresh** session as the same user and ask for something — the agent applies the remembered preference, because the memory was recalled before the model ran, with no tool call.

## Migrating from 0.2

0.2 wired memory through two authored files (`agent/instructions/hindsight.ts` with `hindsightMemory()` and `agent/hooks/hindsight.ts` with `hindsightRetainHook()`), before Eve had a memory provider contract. Replace both with the single `agent/memory/hindsight.ts` above. The old `hindsightAutoRecall()` and `hindsightRetainHook()` entrypoints were removed when the package moved to eve 1.x; `hindsightMemory()` returns the provider.

What changes: recall uses the live user message instead of a fixed broad query, memory is isolated per scope instead of one bank for everyone, and recalled context arrives as a slot-attributed message rather than system instructions.

The registry item moved with it: `eve add extension/hindsight` is now `eve add memory/hindsight`
([vercel/eve#4963](https://github.com/vercel/eve/pull/4963)). The old path still resolves, but if
you installed with it before, delete `agent/instructions/hindsight.ts` and
`agent/hooks/hindsight.ts` first — a leftover 0.2-shaped instructions file fails `eve build` with
`Unknown key "recall"`.

## Links

- [Hindsight docs](https://hindsight.ai/oss)
- [Eve memory](https://eve.dev/docs/memory) · [Build a memory provider](https://github.com/vercel/eve/blob/main/docs/memory/custom-provider.md)
