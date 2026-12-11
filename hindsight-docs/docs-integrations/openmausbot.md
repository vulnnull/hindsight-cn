---
sidebar_position: 42
title: "OpenMausBot Shared Agent Memory with Hindsight | Integration"
description: "Give your OpenMausBot Bots persistent long-term memory shared across the team — each Bot keeps its own Hindsight bank plus a shared one, carries state between routine runs, and reads the banks your other AI tools write to."
---

# OpenMausBot

Long-term memory for [OpenMausBot](https://github.com/milind-soni/OpenMausBot), shared across your Bots and your other AI tools, powered by [Hindsight](https://hindsight.ai).

OpenMausBot is an open-source desktop app that runs a team of named Bots, scheduled routines and bot-to-bot handoffs. Each Bot keeps its own conversation and learned context, so one Bot cannot see what another worked out, and a scheduled routine starts every run from zero. Hindsight gives each Bot its own memory bank plus one shared bank for the whole team, and lets Bots read the banks your other agents (Claude Code, ChatGPT, Hermes, OpenClaw) already write to.

:::tip Hindsight Cloud (recommended)
[Sign up free](https://ui.hindsight.ai/signup). OpenMausBot connects with OAuth, so there is no API key to copy and nothing to configure.
:::

## Install

:::info Marketplace listing in review
Hindsight's OpenMausBot marketplace listing is still in review (its PR is open). Use the manual path below until it lands. This page will be updated when it does.
:::

### Via the OpenMausBot marketplace (recommended)

Open OpenMausBot's **Apps / Connect** panel, search for **Hindsight**, and click **Connect**. A browser opens Hindsight's OAuth sign-in — approve it. You are not asked for a URL or an API key: the listing is pinned to Hindsight Cloud's multi-bank address, `https://api.hindsight.ai/mcp`.

Then grant the connection **per Bot** with the card's **Bot access** toggle. Connecting adds the memory tools, but a Bot only reaches them once it is enabled under Bot access — enable it for each Bot that should share the memory.

:::note Banks on this path
Because the listing connects to the **multi-bank** address, Bots also get `list_banks`, `create_bank` and `get_bank_stats`, and every memory tool takes an optional `bank_id`. The skills below tell each Bot which bank to use.
:::

### Add it manually as a custom MCP server

Use this while the listing is in review, when you want one connection scoped to exactly one bank, or when you are self-hosting. In OpenMausBot's **"Connect to a URL"** custom MCP server, add:

- **URL**: `https://api.hindsight.ai/mcp/<bank>/`
- **Header**: `Authorization: Bearer hsk_…` (a key from the [Connect page](https://ui.hindsight.ai/connect))

You can also drive setup from a prompt: paste [`connect-prompt.md`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/connect-prompt.md) to any Bot. It tells the Bot to add Hindsight as a custom connector, walks it through the OAuth sign-in, and then carries the same rules the skills carry. Name the Bot first — its name becomes its bank id, so a Bot still called "OpenMausBot" is asked for a name before setup continues.

## Memory Banks

| Bank | Holds | Written by |
|---|---|---|
| `openmausbot::<bot-name>` | What one Bot learns in its own work. A Bot named "Sales Researcher" uses `openmausbot::sales-researcher`. | That Bot |
| `openmausbot::shared` | What every Bot should know, handoffs between Bots, and the "About the user" profile. | Any Bot |
| Your other banks | Memory from your other AI tools. | Those tools only; Bots read them |

The connection reaches the root [MCP server](/developer/mcp-server), `https://api.hindsight.ai/mcp`, which covers every bank in the organization you authorize.

## How It Works

Connecting Hindsight gives a Bot the memory tools, but a Bot only *uses* them when it decides to. So memory here is driven by skills, and each skill's description tells the Bot when to use it.

| Skill | Use |
|---|---|
| [`memory-setup`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/memory-setup/SKILL.md) | Connect, verify with `list_banks`, create the banks and the profile |
| [`memory-context`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/memory-context/SKILL.md) | Recall relevant memory before starting any task |
| [`memory-retain`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/memory-retain/SKILL.md) | Save outcomes, decisions and preferences when a task finishes |
| [`memory-reflect`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/memory-reflect/SKILL.md) | Answer questions about history and past decisions with `reflect` |
| [`routine-memory`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/routine-memory/SKILL.md) | Writes recall and retain steps into each routine it creates; reads the last run before a routine starts and records this run when it ends |
| [`bot-handoff`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/skills/bot-handoff/SKILL.md) | Keep a durable record of work passed between Bots, which Bots that were never messaged can also pick up |

The skills never call `delete_bank`, `clear_memories`, `invalidate_memory`, `delete_document` or `delete_mental_model`. If something should be deleted, the Bot tells you and you do it from the Hindsight dashboard.

## Make It Automatic

Connecting the app gives Bots the memory _tools_; the skills give them the _habit_ — recall before acting, retain durable facts, carry state between routine runs, and hand work off through shared memory. Without the habit, asking a Bot to "save X" may never reach Hindsight. Pair the connection with the skills above (or the [`connect-prompt.md`](https://github.com/hindsightai/hindsight/blob/main/hindsight-integrations/openmausbot/connect-prompt.md) rules, which say the same thing) so every Bot uses Hindsight consistently rather than leaving it to chance.

## Self-Hosted Hindsight

OpenMausBot needs a public HTTPS MCP endpoint with OAuth 2.1 discovery and dynamic client registration. Put the [`cloudflare-oauth-proxy`](https://github.com/hindsightai/hindsight/tree/main/hindsight-integrations/cloudflare-oauth-proxy) in front of your instance, check it with the [Meta Muse integration's](./meta-muse) preflight tool (OpenMausBot connects the same way), then change the `url` in the plugin's `mcp.json`.

## Verifying Setup

Ask a Bot:

- "Set up Hindsight memory." → `memory-setup` lists your banks and creates the Bot's own
- "What do you remember about our vendor shortlist?" → `memory-context` recalls before answering
- "How do we usually handle renewals?" → `memory-reflect`

Then check the Hindsight dashboard: the Bot's bank and `openmausbot::shared` should appear, with memories tagged `source:openmausbot`.
