---
title: "OpenBot Agents Can Keep Their Memory in Hindsight"
authors: [benfrank241]
slug: "2026/12/16/openbot-memory"
date: 2026-12-16T12:00
tags: [hindsight, openbot, agent-memory, multi-agent, mcp, integrations]
description: "OpenBot 0.87.0 lets you set Hindsight as an agent's memory, not just an extra tool. Here is what changes, what turns off, and how to set it up."
image: /img/blog/openbot-memory.png
hide_table_of_contents: true
---

![OpenBot agents keeping their long-term memory in Hindsight](/img/blog/openbot-memory.png)

[OpenBot](https://openbot.run) is a local-first desktop app that runs a team of persistent agents on your own machine. The agents persist; what they learned often does not.

OpenBot 0.87.0 adds a direct way to close that gap. You can now set Hindsight as an agent's memory, so its own `remember` and `search_memories` go to Hindsight instead of OpenBot's built-in store.

<!-- truncate -->

## TL;DR

- **OpenBot 0.87.0 (Dec 8) adds a per-agent Memory setting:** OpenBot, Off, Hindsight, or Mem0. Pick Hindsight and the agent keeps its memory in your Hindsight Cloud account instead of OpenBot's built-in store.
- **It replaces the built-in memory, it does not add a tool.** The agent's own `openbot.remember` and `openbot.search_memories` map to Hindsight's `retain` and `recall`, in a per-agent bank named `memory-<agentId>`. Each agent signs in to Hindsight for itself.
- **So some built-in memory features turn off.** OpenBot's background memory review stops saving memories for that agent, and OpenBot no longer puts memories into the prompt on its own. The agent recalls on demand. Memories OpenBot already saved stay where they are.
- **Want one bank shared across agents, or `reflect`, or a self-hosted server or a bank you name?** That is still the [Apps-marketplace connection](/blog/2026/11/12/hindsight-openbot-app) from before, and it runs alongside this setting.

## Two earlier posts, and what is new

We have written about OpenBot twice. [*Your OpenBot Agents Forget Between Threads*](/blog/2026/10/29/openbot-persistent-memory) connected a Hindsight bank over MCP by hand, and [*Hindsight Is Now an App in OpenBot*](/blog/2026/11/12/hindsight-openbot-app) turned that into a one-click App in the marketplace. Both add Hindsight's memory tools *alongside* OpenBot's own, which is powerful and also leaves an agent with two places to write.

The 0.87.0 setting is the other half: instead of giving the agent a second memory, you tell it that Hindsight *is* its memory.

## Make Hindsight the agent's memory

Each agent in OpenBot now has a **Memory** choice in its settings with four options: **OpenBot** (the built-in store, still the default), **Off**, **Hindsight**, and **Mem0**. Choose **Hindsight** and sign in for that agent, and from then on the agent saves and finds its memories in your Hindsight Cloud account.

The part worth understanding is that nothing about how the agent works changes. It still calls its normal memory tools. Under the hood:

| The agent calls | Hindsight runs | In bank |
|---|---|---|
| `openbot.remember` | `retain` | `memory-<agentId>` |
| `openbot.search_memories` | `recall` | `memory-<agentId>` |

The bank id is derived from the agent's id, so each agent gets its own bank, and each agent signs in to Hindsight separately. What an agent retains goes to your own Hindsight Cloud account.

### Setup

1. Update OpenBot to **0.87.0 or later** (if you work on a joined server, it needs the same version).
2. Open an agent's settings and set **Memory** to **Hindsight**. On a joined server, an admin sets this; a member gets a 403.
3. **Sign in** for that agent when prompted. OpenBot runs the browser OAuth flow against Hindsight Cloud; there is no URL or API key to paste.
4. Repeat for each agent that should keep its memory in Hindsight. The choice is per agent.

## What changes, and what turns off

Because this *replaces* the built-in memory rather than adding to it, be clear-eyed about what you trade:

- **The built-in store goes quiet, but your old memories stay.** OpenBot keeps no new saved memories for an agent whose memory is Hindsight, and the memories it saved before the switch are left in place, neither migrated nor deleted.
- **Only two tools map through.** `openbot.remember` and `openbot.search_memories` work. `openbot.list_memories`, `openbot.set_memory_inclusion` and `openbot.forget_memory` do not, and correcting a memory by its id does not either. To change or remove a single memory, do it in Hindsight; to fix a fact, the agent saves the corrected version fresh.
- **Background memory saving and automatic recall stop.** With the built-in memory, OpenBot reviews a conversation in the background to distill what is worth keeping, and injects the memories it marks essential into the prompt on its own. While Hindsight holds the memory, the review no longer saves memories for that agent, and essential memories are no longer injected. The agent recalls when it decides a past fact would help, rather than having context pushed in for it.
- **This setting is Hindsight Cloud, with a bank you do not pick.** It points at the hosted MCP endpoint and the per-agent `memory-<agentId>` bank. If you want a bank you name, one bank shared across several agents, `reflect`, or a self-hosted server, that is what the [Apps-marketplace connection](/blog/2026/11/12/hindsight-openbot-app) gives you, and it works at the same time as this setting.

That last point is the honest framing for the whole story: the Memory setting is the simplest way to move one agent's memory into your Hindsight account, and the App is the way to give a team of agents one shared bank. They are different jobs.

The Apps-marketplace connection lives on OpenBot's Apps page, and each connection has its own agent access and role settings:

![OpenBot's Apps page filtered by "memory", with Hindsight shown as Connected next to Cobrain, Honcho, Mem0, Littlebird and Supermemory](/img/blog/openbot-memory-apps-connected.png)

![The Hindsight connection in OpenBot: signed in, "All agents" can use it, and the Everyone role set to "Can use" with the options No access, Can use and Can manage](/img/blog/openbot-memory-agent-access.png)

## Learn more

- [OpenBot integration guide](/blog/2026/10/29/openbot-persistent-memory) and [the Apps-marketplace App](/blog/2026/11/12/hindsight-openbot-app): the connection that gives a shared bank, `reflect`, and self-hosting.
- [OpenBot integration docs](/sdks/integrations/openbot) and the [MCP server reference](/developer/mcp-server) for the full tool list and bank-selection rules.
- [Hindsight](https://hindsight.ai/oss) is open source, with a hosted Hindsight Cloud. [Sign up free](https://ui.hindsight.ai/signup).
