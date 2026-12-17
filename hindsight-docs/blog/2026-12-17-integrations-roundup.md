---
title: "What's new in the Hindsight integrations for Pydantic AI, OpenClaw and Obsidian"
description: "Pydantic AI agents get memory from one object and run on Pydantic AI 2.x. OpenClaw stops saving tool lookups and plugin messages as memory, cleans the recall query, and can show the source behind a memory. Obsidian keeps tagged notes out of the bank and lets each note pick a retain strategy."
authors: [nicoloboschi]
date: 2026-12-17
hide_table_of_contents: true
tags: [release, integrations, python]
---

Three of our most used integrations shipped new versions in the last few weeks. Pydantic AI agents now get memory from one object, on Pydantic AI 1.x or 2.x. The OpenClaw plugin went through a long round of fixes for OpenClaw 2026.11, most of them about things that were saved as memory but shouldn't have been, and it can now show the agent the text a memory came from. The Obsidian plugin can keep a private note out of agent memory without moving it out of its folder.

<!-- truncate -->

<div style={{position: "relative", paddingBottom: "56.25%", height: 0, margin: "1rem 0 2rem", borderRadius: "8px", overflow: "hidden"}}>
  <iframe
    style={{position: "absolute", top: 0, left: 0, width: "100%", height: "100%"}}
    src="https://www.youtube.com/embed/H-tj4LGzbZk"
    title="What's new in the Hindsight integrations for Pydantic AI, OpenClaw and Obsidian"
    frameBorder="0"
    allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
    allowFullScreen
  ></iframe>
</div>

- [**Pydantic AI 0.5.0**](#pydantic-ai-050): tools and auto-recall from one `HindsightMemory`, configured once, and Pydantic AI 2.x tested in CI.
- [**OpenClaw 1.2.1 to 1.3.0**](#openclaw-121-to-130): less noise saved and recalled, source text on recall, fewer lost turns, and setup and backfill that work on OpenClaw 2026.11.
- [**Obsidian 0.4.1**](#obsidian-041): keep a note out of the bank with a tag, and pick a retain strategy per vault or per note.
- [**Updating**](#updating)

## Pydantic AI 0.5.0

Giving a Pydantic AI agent memory used to take two pieces: the memory tools from `create_hindsight_tools(...)` and the recalled memories from `memory_instructions(...)`. Each took its own bank, client, tags and budget, and nothing kept them in sync. Change the bank in one and forget the other, and the agent saved to one bank while it recalled from another.

The new `HindsightMemory` is a Pydantic AI [capability](https://ai.pydantic.dev/capabilities/), one object that does both:

```python
from hindsight_client import Hindsight
from hindsight_pydantic_ai import HindsightMemory
from pydantic_ai import Agent

client = Hindsight(base_url="https://api.hindsight.ai", api_key="hsk_...")

agent = Agent(
    "openai:gpt-6-luna",
    capabilities=[HindsightMemory(client=client, bank_id="user-123")],
)

result = await agent.run("What do you remember about my preferences?")
```

The agent can save and search memories with `hindsight_retain` and `hindsight_recall`, and before every run the memories relevant to it are put in its instructions, so it doesn't have to decide to search first. Bank, tags and budget are set once and apply to the tools and to auto-recall alike:

```python
memory = HindsightMemory(
    client=client,
    bank_id="user-123",
    reflect=True,                  # also add hindsight_reflect
    auto_recall=True,              # recall into the instructions on every run
    tags=["env:prod"],             # tags for stored memories
    recall_tags=["scope:global"],  # filter for recall and auto-recall
    budget="mid",
    max_tokens=4096,
)
```

`create_hindsight_tools` and `memory_instructions` still work on their own, so existing agents keep working.

The integration already worked on Pydantic AI 2.x, but nothing in the docs or CI said so, so you had to try it to find out. It's now tested on 1.x, on the lowest supported version and on 2.x. The lowest supported version moves to `pydantic-ai-slim` 1.71.0, the first one with capabilities.

See the [Pydantic AI integration docs](/sdks/integrations/pydantic-ai).

## OpenClaw 1.2.1 to 1.3.0

Four releases, most of them in response to issues users opened.

### What gets saved

Three kinds of noise were getting into the bank:

- Tool lookups. On OpenClaw 2026.11 the agent looks tools up before it uses them. Every lookup was saved, and turned into memories like "The tool 'hindsight_reflect' synthesizes…" that crowded real facts out of recall. Tool lookups and Hindsight's own tool results are no longer saved.
- Messages from other plugins. A plugin like Advisor can push a correction into a running turn. It has the user role, but no user wrote it, and it was saved as something you said. These messages are now skipped, and they no longer count as turns.
- Conversations across a reset. `/new` and `/reset` start a new conversation but keep the OpenClaw session, so every conversation of a session piled into one document. After a reset the plugin now starts a new document, and a saved window never reaches back past the reset.

### What recall searches for

OpenClaw adds its own markers to the user's message: `[media attached: /home/…/abc.jpg]`, inter-session wrappers, external-content frames. They went into the recall query, so a photo sent without a caption searched memory for a file path. The markers are now removed. A turn with only an image skips recall, and a turn with a caption recalls on the caption.

### The text behind a memory

Turn on `recallIncludeChunks`, and `hindsight_recall` returns each memory followed by the original text it came from, with its document id. The agent can then check a memory against what was said instead of trusting the summary. It's off by default, and auto-recall doesn't change.

### Lost turns and skipped recalls

- **A turn finished while the API is down is queued, not dropped.** Saving catches up on its own once the API is back, with no restart.
- **A slow start no longer switches saving into the wrong mode.** The plugin asks the API for its version once at start. If that one call failed, it saved every turn as its own document until the next restart. It now retries, and a call with no answer changes nothing.
- **Recall keeps working after OpenClaw reloads its plugins.** A reloaded copy of the plugin took the connection away from the running one, and auto-recall was silently skipped.
- **A `recallTimeoutMs` above 15 seconds now takes effect.** OpenClaw gave up waiting first, and the turn went on with no memories.
- **Each turn saves only itself.** Every save sent fresh metadata, which rewrote every earlier memory of the session. On long sessions that slowed the server until saves timed out.

### Installing on OpenClaw 2026.11

On OpenClaw 2026.11, a bare plugin name is looked up on ClawHub, where the official plugin is not listed (the `hindsight` packages there are third-party). Install from npm:

```bash
openclaw plugins install npm:@vectorize-io/hindsight-openclaw --force
```

The setup wizard also left OpenClaw's memory slot on `memory-core`. OpenClaw then kept Hindsight disabled, and nothing was recalled or saved; the only sign was a line in the logs. The wizard now gives Hindsight the slot. If you configure the plugin by hand, set it yourself:

```bash
openclaw config set plugins.slots.memory hindsight-openclaw
```

### Backfilling past sessions

The backfill CLI imports past OpenClaw sessions, but on OpenClaw 2026.10+ it found none: sessions moved from files into a database. It now reads them through the Gateway, and puts each session in the same bank live saving uses. Before, imported history landed in banks recall never read.

```bash
npx --package @vectorize-io/hindsight-openclaw hindsight-openclaw-backfill \
  --openclaw-root ~/.openclaw --dry-run
```

Also fixed: all Control UI tabs share one bank (each tab used to get its own, so one tab never recalled what you said in another), and the memory tools work in Control UI sessions.

See the [OpenClaw integration docs](/sdks/integrations/openclaw), including the new section on [backfilling existing history](/sdks/integrations/openclaw#backfilling-existing-history).

## Obsidian 0.4.1

### Keep a note out of memory with a tag

A vault holds notes you'd never want in an agent's memory: something told to you in confidence, a health matter. Until now the only way to keep one out was to move it into an excluded folder, away from the notes it belongs with. With the new **Exclude tags** setting set to `private`, any note tagged `private` is never synced:

```markdown
---
tags: [private]
---
```

Tag a note that was already synced, and the next sync removes it from the bank. Remove the tag and it syncs again. Notes that link to it still sync, so the agent can know something personal happened without knowing what. The headless sync takes the same thing as `--exclude-tag private`.

### A retain strategy per vault or per note

A journal entry and a long report shouldn't be stored the same way: from a report you want the evidence, dates and open questions kept. The new **Retain strategy** setting picks one of the bank's named [retain strategies](/developer/configuration#customizing-retain-when-to-use-what) for the whole vault, and a note can pick its own in frontmatter:

```markdown
---
hindsight_retain_strategy: report-notes
---
```

Reports and journals can live in one vault and one bank, and one recall searches them all. With neither set, the bank's default applies. The headless sync takes `--retain-strategy <name>`.

See the [Obsidian integration docs](/sdks/integrations/obsidian).

## Updating

**Pydantic AI:**

```bash
pip install -U hindsight-pydantic-ai
```

**OpenClaw:** install again from npm, then restart the gateway.

```bash
openclaw plugins install npm:@vectorize-io/hindsight-openclaw --force
```

**Obsidian:** in BRAT, check for updates on `hindsightai/hindsight-obsidian`. For the headless sync, run `npm install -g @vectorize-io/hindsight-obsidian`.

Thanks to everyone who opened the issues behind these releases. Most of the OpenClaw fixes started from detailed reports by people running the plugin, linked below.

<details>
<summary>Every change in these releases</summary>

| Change | Pull request | Issues |
| --- | --- | --- |
| **Pydantic AI** `HindsightMemory`, Pydantic AI 2.x | [#7202](https://github.com/hindsightai/hindsight/pull/7202) | [#7161](https://github.com/hindsightai/hindsight/issues/7161) |
| **OpenClaw** Tool lookups and Hindsight's own tool results not saved | [#7482](https://github.com/hindsightai/hindsight/pull/7482) | [#6893](https://github.com/hindsightai/hindsight/issues/6893) |
| **OpenClaw** Plugin steering messages not saved as user turns | [#7483](https://github.com/hindsightai/hindsight/pull/7483) | [#6918](https://github.com/hindsightai/hindsight/issues/6918) |
| **OpenClaw** New document after `/new` or `/reset` | [#7489](https://github.com/hindsightai/hindsight/pull/7489) | [#4622](https://github.com/hindsightai/hindsight/issues/4622) |
| **OpenClaw** Host markers removed from the recall query | [#7481](https://github.com/hindsightai/hindsight/pull/7481) | [#7022](https://github.com/hindsightai/hindsight/issues/7022) |
| **OpenClaw** `/version` retried, append mode recovers without a restart | [#7486](https://github.com/hindsightai/hindsight/pull/7486) | [#7066](https://github.com/hindsightai/hindsight/issues/7066) |
| **OpenClaw** Hooks keep a client on reloaded plugin copies | [#7487](https://github.com/hindsightai/hindsight/pull/7487) | [#7023](https://github.com/hindsightai/hindsight/issues/7023), [#7392](https://github.com/hindsightai/hindsight/issues/7392) |
| **OpenClaw** `recallTimeoutMs` above 15 s | [#7485](https://github.com/hindsightai/hindsight/pull/7485) | [#7024](https://github.com/hindsightai/hindsight/issues/7024) |
| **OpenClaw** Backfill uses the bank live saving uses | [#7488](https://github.com/hindsightai/hindsight/pull/7488) | [#6892](https://github.com/hindsightai/hindsight/issues/6892) |
| **OpenClaw** Setup wizard takes the memory slot, `npm:` install, ClawHub compat | [#6896](https://github.com/hindsightai/hindsight/pull/6896) | |
| **OpenClaw** One bank for Control UI tabs, backfill through the Gateway, `recallIncludeChunks` | [#6885](https://github.com/hindsightai/hindsight/pull/6885) | [#6876](https://github.com/hindsightai/hindsight/issues/6876), [#5569](https://github.com/hindsightai/hindsight/issues/5569), [#6879](https://github.com/hindsightai/hindsight/issues/6879) |
| **OpenClaw** Fixes for OpenClaw 2026.11: saves no longer rewrite earlier memories, turns queued while the API is down, recall on the current question, tools in Control UI | [#6874](https://github.com/hindsightai/hindsight/pull/6874) | [#6241](https://github.com/hindsightai/hindsight/issues/6241), [#6196](https://github.com/hindsightai/hindsight/issues/6196), [#6515](https://github.com/hindsightai/hindsight/issues/6515), [#6572](https://github.com/hindsightai/hindsight/issues/6572), [#6303](https://github.com/hindsightai/hindsight/issues/6303), [#6201](https://github.com/hindsightai/hindsight/issues/6201), [#6073](https://github.com/hindsightai/hindsight/issues/6073) |
| **Obsidian** Exclude tags, retain strategy per vault or note | [#6867](https://github.com/hindsightai/hindsight/pull/6867) | [#6759](https://github.com/hindsightai/hindsight/issues/6759), [#6661](https://github.com/hindsightai/hindsight/issues/6661) |

</details>
