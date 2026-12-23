# hindsight-agent-framework

Persistent long-term memory for [Microsoft Agent Framework](https://github.com/microsoft/agent-framework) via [Hindsight](https://github.com/vectorize-io/hindsight).

Microsoft Agent Framework is the successor to Semantic Kernel. This integration plugs Hindsight in as a **context provider**, so every agent run automatically **recalls** relevant memories into the agent's context and **retains** the conversation afterward — no MCP, and no tools the model has to remember to call.

## Installation

```bash
pip install hindsight-agent-framework
```

> ✨ **Recommended:** [Hindsight Cloud](https://ui.hindsight.ai) — sign up free, get an API key, and skip self-hosting.

## Usage

```python
from agent_framework.openai import OpenAIChatClient
from hindsight_agent_framework import HindsightProvider

agent = OpenAIChatClient().as_agent(
    name="assistant",
    instructions="You are a helpful assistant.",
    context_providers=[HindsightProvider(bank_id="user-123")],
)

session = agent.create_session()
await agent.run("Remember that I prefer vegetarian food.", session=session)
# ...later, even in a new process:
await agent.run("Suggest a recipe.", session=session)  # recalls the preference
```

Set your API key once via the `HINDSIGHT_API_KEY` environment variable, or pass `api_key=`/`hindsight_api_url=` to `HindsightProvider`. For self-hosting:

```bash
pip install hindsight-all
export HINDSIGHT_API_LLM_API_KEY=your-openai-key
hindsight-api  # http://localhost:8888
```

```python
HindsightProvider(bank_id="user-123", hindsight_api_url="http://localhost:8888")
```

## How It Works

| Hook | Behavior |
| --- | --- |
| `before_run` | Recall memories relevant to the user's message and inject them as a `## Memories` block in the agent's instructions. |
| `after_run` | Retain the user input and agent response so future runs can recall them. |

Memories live in a Hindsight **bank**. You choose whether a bank belongs to an agent, a user or a session. Recall and retain are best-effort: if Hindsight is unreachable the agent still runs. A failed recall is logged at `DEBUG`. A failed retain is logged at `WARNING`, because it means that turn was not saved.

By default, retains are queued on the server (`retain_async=True`), so a run never waits for fact extraction. Each retained turn gets a stable document id, derived from the session id and the turn's text, so replaying the same turn replaces its document instead of adding a duplicate.

**Retain, then recall right away.** With `retain_async=True`, `run()` returns before the server has processed the turn. If code retains something and immediately recalls it, for example two back-to-back runs or a test, the memory may not be there yet. Pass `retain_async=False` to wait for each retain to finish. That adds the server's processing time to every run.

## One bank per user

Pass a function instead of a string to pick the bank on each run. It receives the `AgentSession` (or `None`) and the session state:

```python
HindsightProvider(bank_id=lambda session, state: f"user-{state['user_id']}")
```

The bank's `mission`, if you set one, is applied the first time each bank is used. To keep one bank but separate sessions, add `session_tag=True`: retained memories then carry a `session:<session_id>` tag that you can filter on with `recall_tags`.

## Memory tools

Automatic recall and retain cover most agents. To let the model also save, search and reason over memory by itself, turn on the tools:

```python
HindsightProvider(bank_id="user-123", enable_tools=True)
```

This adds `hindsight_retain`, `hindsight_recall` and `hindsight_reflect` to each run, bound to that run's bank. They work alongside `auto_recall` and `auto_retain`; set those to `False` if you want the tools only. The retain tool uses the same `tags`, `retain_async` and `session_tag` settings as automatic retain.

### Tool errors

The tools don't catch Hindsight errors. If the server is unreachable or a call times out (reflect is the slowest, since it reasons over memory), the exception goes to Agent Framework's function-calling layer. The run does not fail. The model gets a short `Error: Function failed.` result and can carry on or tell the user, and the framework logs the exception. The model only sees the exception text if you set `include_detailed_errors=True` on the function-invocation configuration. Automatic recall and retain are unaffected: they skip the failure and let the run finish.

## Configuration

`HindsightProvider(bank_id, ...)` accepts:

| Argument | Default | Meaning |
| --- | --- | --- |
| `bank_id` | required | Bank name, or `(session, state) -> str` to choose per run. |
| `client` | built from url and key | A ready `Hindsight` client. |
| `hindsight_api_url` | `https://api.hindsight.ai` | Cloud or self-hosted URL. |
| `api_key` | `HINDSIGHT_API_KEY` | API key for Hindsight Cloud. |
| `budget`, `max_tokens` | `mid`, `4096` | Recall budget and the token cap on injected memories. |
| `context` | `agent-framework` | Source label on retained memories. |
| `tags` | none | Tags added to retained memories. |
| `recall_tags`, `recall_tags_match` | none, `any` | Filter recall by tag (`any`, `all`, `any_strict`, `all_strict`). |
| `mission` | none | Creates the bank with this fact-extraction mission on first use. |
| `auto_recall`, `auto_retain` | `True` | Turn automatic recall or retain off. |
| `retain_async` | `True` | Queue retains on the server instead of waiting for them. A memory may not be recallable the moment `run()` returns. |
| `session_tag` | `False` | Also tag retained memories `session:<session_id>`. |
| `enable_tools` | `False` | Give the agent the three memory tools. |
| `source_id` | `hindsight` | Source id attached to injected context. |

You can also set process-wide defaults with `configure(...)`.

## Development

```bash
uv sync
uv run ruff check .
uv run pytest tests -v          # unit tests
uv run pytest tests -v -m requires_real_llm   # e2e (needs a live Hindsight server)
```
