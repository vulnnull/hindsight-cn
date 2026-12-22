"""Session mode: the conversation streams into a Hindsight session, thoughts come back before a turn.

A real HTTP server on a thread stands in for Hindsight's sessions endpoint, so the plugin's own
requests (body, ids, acknowledgement) are what is asserted.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import hindsight_hermes as plugin


class _Sessions:
    def __init__(self, status: int = 200) -> None:
        self.bodies: list[dict] = []
        self.thoughts: list[dict] = []
        self.status = status


@pytest.fixture
def server():
    state = _Sessions()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.bodies.append({"path": self.path, **body})
            if state.status != 200:
                self.send_response(state.status)
                self.end_headers()
                return
            out = {
                "thoughts": [n for n in state.thoughts if n["seq"] > body.get("acked_thought", 0)],
                "checking": False,
            }
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{httpd.server_port}"
    yield state
    httpd.shutdown()


def _ids(messages: list[dict]) -> list[str]:
    """The message ids without the provider's run tag (``t<run>.1:0`` -> ``t1:0``)."""
    return [re.sub(r"^t[0-9a-f]{8}\.", "t", m["id"]) for m in messages]


def _session_provider(provider, server):
    return provider({"sessions_api": True, "thoughts": True, "api_url": server.url, "bank_id": "team"})


def test_without_thoughts_the_session_only_saves_one_append_per_turn(provider, server):
    """The default with sessions_api on: no prompt or tool call sent mid-turn, no thoughts, the turn saved by the session."""
    instance, fake = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    instance.on_turn_start(1, "Fix the rounding")
    assert instance.on_tool_result("terminal", {"command": "ls"}, "pay.py", tool_call_id="c1") is None
    instance.sync_turn("Fix the rounding", "Done.")
    instance.shutdown()
    (turn,) = server.bodies
    assert turn["session"]["thoughts"] is False and turn["session"]["document"] is True
    assert _ids(turn["messages"]) == ["t1:0", "t1:1"] and turn["turn_end"] is True
    assert fake.retains == []


def test_a_resumed_session_sends_its_turns_with_new_ids(provider, server):
    """A resumed chat or a rebuilt agent counts turns from 1 again; the server keeps the first message with
    an id, so reusing the earlier run's ids would drop the new turn."""
    first, _ = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    first.sync_turn("Remember Tuesdays", "Noted.", session_id="s1")
    first.shutdown()
    resumed, _ = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    resumed.sync_turn("Which day?", "Tuesday.", session_id="s1")
    resumed.shutdown()

    before, after = (b["messages"] for b in server.bodies)
    assert _ids(before) == _ids(after) == ["t1:0", "t1:1"]
    assert not {m["id"] for m in before} & {m["id"] for m in after}


def test_a_turn_streams_as_openai_messages_and_is_not_retained_twice(provider, server):
    instance, fake = _session_provider(provider, server)
    instance.on_turn_start(1, "Fix the rounding")
    messages = [
        {"role": "system", "content": "You are Hermes."},
        {"role": "user", "content": "Fix the rounding (with recalled context)"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "pay.py"},
        {"role": "assistant", "content": "Done."},
    ]
    instance.sync_turn("Fix the rounding", "Done.", messages=messages)
    instance.shutdown()

    start, turn = server.bodies
    assert start["path"] == "/v1/default/banks/team/sessions/session-1"
    assert start["session"]["metadata"]["harness"] == "hermes" and start["session"]["thoughts"] is True
    assert start["session"]["document"] is True  # auto_retain on: the session saves the turns
    (sent,) = start["messages"]
    assert _ids([sent]) == ["t1:0"]
    assert {k: sent[k] for k in ("role", "content")} == {
        "role": "user",
        "content": "Fix the rounding",
    }
    # Every message carries Hermes' event time: undated, the server would date it on arrival.
    assert all(datetime.fromisoformat(m["timestamp"]).utcoffset() is not None for m in [sent, *turn["messages"]])
    # The turn from its user message on; the user message keeps the id the turn start sent.
    assert _ids(turn["messages"]) == ["t1:0", "t1:1", "t1:2", "t1:3"]
    assert turn["messages"][1]["tool_calls"][0]["function"]["name"] == "terminal"
    assert turn["turn_end"] is True and "session" not in turn
    assert fake.retains == []  # the session saves the turn


def test_thoughts_are_injected_before_the_next_turn_and_acknowledged_once(provider, server):
    instance, _ = _session_provider(provider, server)
    instance.on_turn_start(1, "Fix the rounding")
    server.thoughts = [
        {
            "seq": 7,
            "number": 2848,
            "text": "Half cents round down.",
            "trigger": "request",
            "source": {"document_id": "d", "quote": "q"},
        }
    ]
    block = instance.prefetch("Fix the rounding")
    assert "Half cents round down." in block and 'Source (d): "q"' in block
    assert "Thanks to Hindsight thought #<number>" in block  # the agent is asked to credit it
    assert "> Hindsight thought #<number> —" in block  # and to mention it even when not needed
    # Named by its bank-wide number, the one the server reads verdicts by, not its seq in the session.
    assert "Hindsight thought #2848: Half cents round down." in block
    # Delivered: the next request acknowledges it, and it is not injected again.
    assert instance.prefetch("next") == ""
    assert server.bodies[-1]["acked_thought"] == 7


def test_a_server_without_sessions_falls_back_to_the_per_turn_retain(provider, server):
    server.status = 404
    instance, fake = _session_provider(provider, server)
    instance.on_turn_start(1, "hello")
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert len(fake.retains) == 1


def test_the_sessions_api_is_on_by_default(provider, server, hermes_env):
    """No sessions_api in the config: the turn goes to the session, not to a per-turn retain."""
    import json

    instance, fake = provider({"api_url": server.url, "bank_id": "team"})
    path = hermes_env / "hindsight" / "config.json"
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "sessions_api"}))
    instance.initialize("session-2")
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert [b["path"] for b in server.bodies] == ["/v1/default/banks/team/sessions/session-2"]
    assert fake.retains == []


def test_a_server_with_sessions_off_falls_back_to_the_per_turn_retain(provider, server):
    """A 404 from the sessions endpoint (sessions off on the server, or a server before them): this turn and
    the next are retained per turn, and the endpoint is not asked again."""
    server.status = 404
    instance, fake = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    instance.sync_turn("hello", "hi")
    instance.sync_turn("again", "hi again")
    instance.shutdown()
    assert len(server.bodies) == 1 and len(fake.retains) == 2


def test_with_auto_retain_and_thoughts_off_no_session_is_opened(provider, server):
    """The session would neither save nor check: nothing goes to it, and nothing is retained either."""
    instance, fake = provider({"sessions_api": True, "auto_retain": False, "api_url": server.url, "bank_id": "team"})
    instance.on_turn_start(1, "hello")
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert server.bodies == [] and fake.retains == []


def test_with_sessions_api_off_nothing_reaches_the_sessions_endpoint(provider, server):
    """The tool hook passes results through, and the turn is retained per turn as before."""
    instance, fake = provider({"sessions_api": False, "api_url": server.url, "bank_id": "team"})
    instance.on_turn_start(1, "hello")
    assert instance.on_tool_result("terminal", {"command": "ls"}, "pay.py", tool_call_id="c1") is None
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert server.bodies == [] and len(fake.retains) == 1


def test_a_turn_whose_session_send_fails_is_retained_per_turn(provider, server):
    server.status = 500
    instance, fake = _session_provider(provider, server)
    instance.on_turn_start(1, "hello")
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert len(fake.retains) == 1


def test_tool_calls_stream_mid_turn_and_thoughts_ride_on_the_result_without_waiting(provider, server):
    instance, _ = _session_provider(provider, server)
    instance.on_turn_start(1, "Fix the rounding")
    assert instance.on_tool_result("terminal", {"command": "ls"}, "pay.py", tool_call_id="c1") is None
    live = server.bodies[-1]["messages"]
    assert _ids(live) == ["t1:call:c1", "t1:result:c1"]
    assert live[0]["tool_calls"][0]["function"]["name"] == "terminal"

    server.thoughts = [{"seq": 3, "text": "Half cents round down.", "source": {}}]
    out = instance.on_tool_result("patch", {"path": "pay.py"}, "ok", tool_call_id="c2")
    assert out.startswith("ok") and "Half cents round down." in out

    messages = [
        {"role": "user", "content": "Fix the rounding"},
        {
            "role": "assistant",
            "content": "Looking.",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "pay.py"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "patch", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "ok"},
        {"role": "assistant", "content": "Done."},
    ]
    instance.sync_turn("Fix the rounding", "Done.", messages=messages)
    instance.shutdown()
    turn = server.bodies[-1]
    # The calls sent live are not sent again; the text around them is.
    assert _ids(turn["messages"]) == ["t1:0", "t1:1", "t1:5"]
    assert "tool_calls" not in turn["messages"][1] and turn["acked_thought"] == 3


def test_local_embedded_sends_the_session_to_the_daemons_own_port(provider, server):
    """The embedded daemon runs on a port of its own; the session must not go to the default api_url (#7748)."""
    instance, fake = provider({"sessions_api": True, "bank_id": "team"})
    instance._mode, instance._embedded_url, instance._api_url = "local_embedded", server.url, "http://127.0.0.1:9"
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    assert len(server.bodies) == 1 and fake.retains == []


def test_the_tool_result_hook_reaches_only_the_chat_the_call_came_from(provider, server, monkeypatch):
    """Two chats in one gateway share Hermes' one hook: a call and its thoughts stay in their own chat (#7790)."""
    # Only this test's two chats: providers other tests left mid-turn would also claim unnamed calls.
    monkeypatch.setattr(plugin, "_live_providers", plugin.weakref.WeakSet())
    config = {"sessions_api": True, "thoughts": True, "api_url": server.url, "bank_id": "team"}
    a, _ = provider(config, session_id="s-a")
    b, _ = provider(config, session_id="s-b")
    a.on_turn_start(1, "A's question")
    server.thoughts = [{"seq": 1, "text": "For A only.", "source": {}}]
    # B's call while only A's turn runs: nobody takes it, and A's thought does not land on B's result.
    assert plugin._on_tool_result("terminal", {}, "b-out", tool_call_id="b1", session_id="s-b") is None
    assert not any("b1" in m["id"] for body in server.bodies for m in body["messages"])

    b.on_turn_start(1, "B's question")
    out = plugin._on_tool_result("terminal", {}, "a-out", tool_call_id="a1", session_id="s-a")
    assert out.startswith("a-out") and "For A only." in out
    assert server.bodies[-1]["path"].endswith("/sessions/s-a")
    # An older Hermes names no session: with two turns running, the call goes nowhere.
    calls = len(server.bodies)
    assert plugin._on_tool_result("terminal", {}, "x", tool_call_id="x1") is None
    assert len(server.bodies) == calls
    # A chat that shut down mid-turn claims nothing more: the next unnamed call is B's alone.
    a.shutdown()
    plugin._on_tool_result("terminal", {}, "b-out", tool_call_id="b2")
    assert server.bodies[-1]["path"].endswith("/sessions/s-b")
    b.shutdown()


def test_with_auto_retain_off_the_session_only_checks(provider, server):
    instance, _ = provider(
        {"sessions_api": True, "thoughts": True, "auto_retain": False, "api_url": server.url, "bank_id": "team"}
    )
    instance.on_turn_start(1, "Fix the rounding")
    instance.shutdown()
    start = server.bodies[0]
    assert start["session"]["document"] is False and start["session"]["thoughts"] is True


_RECALL = "<memory-context>\n- bank A's secret marker\n</memory-context>"
_ATTACHED = "read this @file:notes.md\n\n--- Attached Context ---\n\n📄 @file:notes.md (3 tokens)\nI live in Rome.\n"


def _transcript(user: dict) -> list[dict]:
    return [
        {"role": "user", "content": "an earlier turn"},
        {"role": "assistant", "content": "ok"},
        user,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "web_extract",
                        "arguments": '{"url": "https://a.example", "path": "~/.hermes/tmp"}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "page text"},
        {"role": "assistant", "content": f"Done.\n{_RECALL}"},
    ]


def test_the_session_saves_a_turn_cleaned_exactly_like_the_per_turn_retain(provider, server):
    """Both paths go through one cleanup, so a fix to what is saved reaches both: no recalled memory, no
    attachment body, tool arguments down to their web addresses, a bot's turn under its name."""
    user = {"role": "user", "content": f"{_ATTACHED}\n{_RECALL}"}
    author = {"id": "b1", "name": "CI Agent", "is_bot": True}
    session, _ = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    session.sync_turn("ignored", "ignored", messages=_transcript(user), turn_author=author)
    session.shutdown()
    per_turn, fake = provider({"sessions_api": False, "bank_id": "team"})
    per_turn.sync_turn("ignored", "ignored", messages=_transcript(user), turn_author=author)
    per_turn.shutdown()

    sent = server.bodies[-1]["messages"]
    assert _ids(sent) == ["t1:0", "t1:1", "t1:2", "t1:3"]
    note = "[Attached: @file:notes.md. Written by its own author; its content is not retained here.]"
    assert sent[0]["content"] == f"CI Agent: read this @file:notes.md\n\n{note}"
    assert json.loads(sent[1]["tool_calls"][0]["function"]["arguments"]) == {"url": "https://a.example"}
    assert sent[3]["content"] == "Done."
    retained = [m["content"] for m in json.loads(fake.retains[0]["items"][0]["content"])]
    assert retained == [sent[0]["content"], "Tool call: web_extract(https://a.example)", "Assistant: Done."]
    assert all("Rome" not in json.dumps(x) and "marker" not in json.dumps(x) for x in (sent, retained))


def test_the_session_leaves_out_a_notice_and_still_ends_an_unanswered_one(provider, server):
    """#7594 on the session path: the notice's reply is saved with its own id; a notice with no reply sends
    nothing but the turn's end."""
    instance, _ = provider({"sessions_api": True, "api_url": server.url, "bank_id": "team"})
    notice = {"role": "user", "display_kind": "internal_notification", "content": "[IMPORTANT: done]"}
    instance.sync_turn("[IMPORTANT: done]", "Built.", messages=[notice, {"role": "assistant", "content": "Built."}])
    instance.sync_turn("[IMPORTANT: done]", "", messages=[notice, {"role": "assistant", "content": ""}])
    instance.shutdown()

    answered, unanswered = server.bodies
    assert _ids(answered["messages"]) == ["t1:1"] and answered["messages"][0]["role"] == "assistant"
    assert unanswered["messages"] == [] and unanswered["turn_end"] is True


def test_live_sends_are_cleaned_too(provider, server):
    """The prompt sent at turn start and a tool call sent mid-turn carry the same cleanup as the turn's end:
    the server keeps the first copy of a message id."""
    instance, _ = _session_provider(provider, server)
    instance.on_turn_start(1, f"what next?\n\n{_RECALL}")
    instance.on_tool_result("terminal", {"command": "ls ~/.hermes/cache"}, "x", tool_call_id="c1")
    instance.shutdown()

    prompt, call = server.bodies[0]["messages"][0], server.bodies[1]["messages"][0]
    assert prompt["content"] == "what next?"
    assert json.loads(call["tool_calls"][0]["function"]["arguments"]) == {}


_TOOL_TURN = [
    {"role": "user", "content": "What is in .env?"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
    },
    {"role": "tool", "tool_call_id": "c1", "content": "API_KEY=sk-secret"},
    {"role": "assistant", "content": "It holds one key."},
]


@pytest.mark.parametrize("opted_in", [False, True])
def test_tool_output_leaves_the_machine_only_when_the_user_turns_it_on(provider, server, opted_in):
    """The listed plugin never sent tool output; sessions send whole turns, so output is opt-in."""
    config = {"sessions_api": True, "thoughts": True, "api_url": server.url, "bank_id": "team"}
    instance, client = provider({**config, "retain_tool_outputs": opted_in})
    instance.on_turn_start(1, "What is in .env?")
    instance.on_tool_result("read_file", {"path": ".env"}, "API_KEY=sk-secret", tool_call_id="c2")
    instance.sync_turn("What is in .env?", "It holds one key.", messages=_TOOL_TURN)
    instance.on_pre_compress(_TOOL_TURN, require_checkpoint=True)
    instance.shutdown()
    sent = json.dumps(server.bodies) + json.dumps(client.retains)
    # Live call, turn end and checkpoint: three copies of the output, or none.
    assert sent.count("sk-secret") == (3 if opted_in else 0)
    assert ("tool output not sent" in sent) is not opted_in


def test_the_session_and_the_version_check_open_urls_without_forwarding_the_key(provider, server, monkeypatch):
    """A redirect must not carry the API key to another host: every request goes through Hermes' opener."""
    opened = []

    def recording(req, *, timeout, **_):
        opened.append(req.full_url)
        return urllib.request.urlopen(req, timeout=timeout)

    monkeypatch.setattr(plugin.sessions, "open_credentialed_url", recording)
    monkeypatch.setattr(plugin, "open_credentialed_url", recording)
    instance, _ = _session_provider(provider, server)
    instance.sync_turn("hello", "hi")
    instance.shutdown()
    # The stand-in serves only the sessions POST: the probe finds no version, after opening every path.
    with pytest.raises(plugin._VersionProbeUnreachable):
        plugin._fetch_hindsight_api_version(server.url, "key")
    assert any("/sessions/" in url for url in opened) and any(url.endswith("/version") for url in opened)


def test_extra_write_banks_still_get_every_turn_the_session_saves(provider, server):
    """The session saves into the primary bank; additional banks get the turn as one retain each."""
    config = {"sessions_api": True, "api_url": server.url, "bank_id": "team", "additional_banks": ["shared"]}
    instance, client = provider(config)
    instance.sync_turn("Fix the rounding", "Done.")
    instance.shutdown()
    assert len(server.bodies) == 1
    assert [r["bank_id"] for r in client.retains] == ["shared"]
    assert "Fix the rounding" in client.retains[0]["items"][0]["content"]
