# Hindsight for OpenMausBot

Long-term memory for [OpenMausBot](https://github.com/milind-soni/OpenMausBot), shared
across your Bots and your other AI tools.

Each OpenMausBot Bot keeps its own conversation and learned context, so one Bot cannot
see what another worked out, and a scheduled routine starts every run from zero.
Hindsight gives each Bot its own memory bank plus one shared bank for the whole team, and
lets Bots read the banks your other agents (Claude Code, ChatGPT, Hermes, OpenClaw)
already write to.

## Install

Hindsight's OpenMausBot marketplace listing is still in review (its PR is open). Until it
lands, use the manual path below.

### Marketplace (recommended, once the listing lands)

Open OpenMausBot's **Apps / Connect** panel, search for **Hindsight**, and click
**Connect**. A browser opens Hindsight's OAuth sign-in — approve it. There is no API key
to copy. Then grant the connection to each Bot that should share memory with the card's
**Bot access** toggle: the connection adds the memory tools, but a Bot only reaches them
once it is enabled under Bot access.

### Manual / self-host

Add Hindsight as a custom MCP server with OpenMausBot's **"Connect to a URL"** option,
scoped to a single bank:

- **URL**: `https://api.hindsight.ai/mcp/<bank>/`
- **Header**: `Authorization: Bearer hsk_…` (a key from the
  [Connect page](https://ui.hindsight.ai/connect))

You can also drive setup from a prompt. Paste [`connect-prompt.md`](connect-prompt.md) to
any Bot. It tells the Bot to add Hindsight as a custom connector, walks it through the
OAuth sign-in, and then carries the same rules the skills carry: which bank to write to,
when to recall, how to hand work to another Bot, and which tools never to call.

Name the Bot first. Its name becomes its bank id, so a Bot still called "OpenMausBot" is
asked for a name before setup continues.

### After the marketplace listing lands

Installing from the marketplace will replace the manual path above: search for
**Hindsight** in OpenMausBot's **Apps / Connect** panel, connect over OAuth, and enable
it under **Bot access** for each Bot. This README will be updated when that happens.

## Configuration

There is nothing to configure in the plugin. It connects to Hindsight Cloud's MCP server
at `https://api.hindsight.ai/mcp`, and OpenMausBot runs the OAuth flow against it
(discovery, dynamic client registration and PKCE). The connection reaches every bank in
the organization you authorize.

Memory is organized into banks:

| Bank | Holds | Written by |
|---|---|---|
| `openmausbot::<bot-name>` | What one Bot learns in its own work. A Bot named "Sales Researcher" uses `openmausbot::sales-researcher`. | That Bot |
| `openmausbot::shared` | What every Bot should know, handoffs between Bots, and the "About the user" profile. | Any Bot |
| Your other banks | Memory from your other AI tools. | Those tools only; Bots read them |

## How it works

Connecting Hindsight gives a Bot the memory tools, but a Bot only *uses* them when it
decides to. So memory here is driven by skills, and each skill's description says when the
Bot should use it.

| Skill | Use |
|---|---|
| `memory-setup` | Connect, verify with `list_banks`, create the banks and the profile |
| `memory-context` | Recall relevant memory before starting any task |
| `memory-retain` | Save outcomes, decisions and preferences when a task finishes |
| `memory-reflect` | Answer questions about history and past decisions with `reflect` |
| `routine-memory` | Writes recall and retain steps into each routine it creates; reads the last run before a routine starts and records this run when it ends |
| `bot-handoff` | Keep a durable record of work passed between Bots, which Bots that were never messaged can also pick up |

The skills never call `delete_bank`, `clear_memories`, `invalidate_memory`,
`delete_document` or `delete_mental_model`. If something should be deleted, the Bot tells
you and you do it from the Hindsight dashboard.

## Self-hosted Hindsight

OpenMausBot needs a public HTTPS MCP endpoint with OAuth 2.1 discovery and dynamic client
registration. Put the [`cloudflare-oauth-proxy`](../cloudflare-oauth-proxy/) in front of
your instance, check it with `hindsight-muse-preflight` from the
[`meta-muse`](../meta-muse/) integration (OpenMausBot connects the same way), then change
the `url` in `mcp.json`.

## Development

```bash
python -m pytest tests -v
```

The tests pin the manual setup prompt to Hindsight's MCP tool registry: every tool and
parameter the prompt relies on, and the prohibitions it must keep.
