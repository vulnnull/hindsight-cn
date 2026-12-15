#!/bin/bash
# Sessions API examples for Hindsight CLI (live sessions)
# Run: bash examples/api/sessions.sh

set -e

# =============================================================================
# Setup (not shown in docs)
# =============================================================================
SESSION_ID="chat-$RANDOM$RANDOM"
MESSAGES_FILE=$(mktemp)
cat > "$MESSAGES_FILE" <<'EOF'
[
  {"id": "2", "role": "assistant", "tool_calls": [{"id": "t1", "type": "function",
    "function": {"name": "edit_file", "arguments": "{\"path\": \"pay/rounding.py\"}"}}]},
  {"id": "3", "role": "tool", "tool_call_id": "t1", "content": "updated"}
]
EOF


# =============================================================================
# Doc Examples
# =============================================================================

# [docs:sessions-append]
# One message from the flags; --id makes a retry store nothing twice. The first append creates the session.
hindsight session append my-bank "$SESSION_ID" --id 1 --role user --text "Half cents round the wrong way." \
  --thoughts true

# Several messages at once (tool calls too), from a JSON array of OpenAI-style messages.
hindsight session append my-bank "$SESSION_ID" --messages-file "$MESSAGES_FILE"
# [/docs:sessions-append]


# [docs:sessions-thoughts]
# With no message, an append just fetches the thoughts after --acked-thought (the seq of the last thought you delivered).
hindsight session append my-bank "$SESSION_ID" --acked-thought 0
# [/docs:sessions-thoughts]


# [docs:sessions-turn-end]
# The end of a turn saves the conversation into the session's document.
hindsight session append my-bank "$SESSION_ID" --id 4 --role assistant --text "Fixed: half cents round down." --turn-end
# [/docs:sessions-turn-end]


# [docs:sessions-get]
# One session: its counts, the request and files the watcher reads, and every thought with its verdict.
hindsight session get my-bank "$SESSION_ID"
# [/docs:sessions-get]

# [docs:sessions-turns]
# The turns in order: what was said, the tools called, and each tool's output.
hindsight session turns my-bank "$SESSION_ID" --from-seq 1 --limit 100

# The latest moments, and each thought's moment; --trace adds the steps behind each thought.
hindsight session get my-bank "$SESSION_ID" --trace
# [/docs:sessions-turns]


# [docs:sessions-search]
# The turns of the bank's sessions whose words match, best first (--session, --from, --to, --role filter).
hindsight session search my-bank "half cents rounding" --role user --limit 25
# [/docs:sessions-search]


# [docs:sessions-update]
# Change a session's flags later: here, stop the thoughts and keep saving the conversation.
hindsight session update my-bank "$SESSION_ID" --thoughts false
# [/docs:sessions-update]


# [docs:sessions-list]
hindsight session list my-bank
# [/docs:sessions-list]


# [docs:sessions-delete]
# Deletes the session. The document it saved stays: that is memory now.
hindsight session delete my-bank "$SESSION_ID" -y
# [/docs:sessions-delete]


# =============================================================================
# Cleanup (not shown in docs)
# =============================================================================
rm -f "$MESSAGES_FILE"
hindsight bank delete my-bank -y 2>/dev/null || true
