"""Automatic retains are not lost when a write fails: the plugin resends a failed write
(#5218), asks the server to retry an operation it failed (#5591), and stops appending to a
bank that keeps no document text (#5599)."""

import json
import types
from pathlib import Path

import pytest
from hindsight_client_api.exceptions import ApiException

from conftest import FakeClient, plugin


class FlakyClient(FakeClient):
    """Fails the next ``failures`` retains with ``error``; records every attempt."""

    def __init__(self, failures: int = 0, error: Exception | None = None, op_status: str = "completed"):
        super().__init__()
        self.failures, self.error = failures, error or ConnectionError("server unreachable")
        self.attempts: list[dict] = []
        self.op_status = op_status
        self.retried: list[str] = []
        self.operations = types.SimpleNamespace(
            get_operation_status=self._get_operation_status, retry_operation=self._retry_operation
        )

    async def aretain_batch(self, **kwargs):
        self.attempts.append(kwargs)
        if self.failures:
            self.failures -= 1
            raise self.error
        self.retains.append(kwargs)
        return types.SimpleNamespace(operation_id=kwargs.get("operation_id"), operation_ids=None)

    async def _get_operation_status(self, bank_id, operation_id):
        return types.SimpleNamespace(status=self.op_status)

    async def _retry_operation(self, bank_id, operation_id):
        self.retried.append(operation_id)
        self.op_status = "pending"
        return types.SimpleNamespace(success=True)


@pytest.fixture(autouse=True)
def _fresh_failure_streak(monkeypatch):
    """The failure streak is process-wide: give each test its own, so none inherits a count."""
    monkeypatch.setattr(plugin, "_retain_failure_streak", plugin._FailureStreak())


def _contents(calls: list[dict]) -> list[list[str]]:
    return [[m["content"] for m in json.loads(call["items"][0]["content"])] for call in calls]


def test_a_failed_retain_is_resent_with_the_next_one(provider):
    """#5218: the buffer had already moved on, so the failed turn was gone for good."""
    client = FlakyClient(failures=1)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("first", "one")
    instance._retain_queue.join()
    instance.sync_turn("second", "two")
    instance.shutdown()

    assert _contents(client.retains) == [["User: first", "Assistant: one"], ["User: second", "Assistant: two"]]
    # The resend reuses the failed attempt's operation_id: if the server did get it, it is a replay.
    assert client.attempts[0]["operation_id"] == client.retains[0]["operation_id"]
    assert client.retains[0]["operation_id"] != client.retains[1]["operation_id"]


def test_a_failed_retain_is_resent_at_shutdown(provider):
    client = FlakyClient(failures=1)
    instance, _ = provider({}, client=client)
    instance.sync_turn("only turn", "reply")
    instance._retain_queue.join()
    instance.shutdown()

    assert _contents(client.retains) == [["User: only turn", "Assistant: reply"]]


def test_a_retain_that_can_never_succeed_is_not_resent(provider):
    client = FlakyClient(failures=1, error=ApiException(status=422, reason="Unprocessable"))
    instance, _ = provider({}, client=client)
    instance.sync_turn("bad", "turn")
    instance._retain_queue.join()
    instance.sync_turn("good", "turn")
    instance.shutdown()

    assert _contents(client.retains) == [["User: good", "Assistant: turn"]]


def test_a_retain_that_keeps_failing_is_kept_on_disk_for_the_next_session(provider, monkeypatch):
    """#7467: it was dropped after a few attempts, and an hour-long outage lost every turn in it."""
    import hindsight_hermes as plugin

    monkeypatch.setattr(plugin, "_RETAIN_MAX_ATTEMPTS", 2)
    client = FlakyClient(failures=2)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("kept", "turn")
    instance._retain_queue.join()  # attempt 1
    instance.sync_turn("second", "turn")  # attempt 2 of the first fails: parked on disk; the second waits
    instance._retain_queue.join()
    instance.shutdown()
    assert _contents(client.retains) == [["User: second", "Assistant: turn"]]

    up = FlakyClient()
    nxt, _ = provider({"prefetch_waits_for_retain": False}, client=up)
    nxt.shutdown()
    assert _contents(up.retains) == [["User: kept", "Assistant: turn"]]


def test_an_operation_the_server_failed_is_retried_there(provider):
    """#5591: a server-side "failed" counted as done, and the turn was lost."""
    client = FlakyClient(op_status="failed")
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("first", "one")
    instance._retain_queue.join()
    instance.sync_turn("second", "two")  # the writer checks the first op before sending this one
    instance.shutdown()

    assert client.retried == [client.retains[0]["operation_id"]]


def test_a_completed_operation_is_not_retried(provider):
    client = FlakyClient(op_status="completed")
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("first", "one")
    instance._retain_queue.join()
    instance.sync_turn("second", "two")
    instance.shutdown()

    assert client.retried == []
    assert len(instance._unsettled_retain_ops) <= 1  # the first op is settled and forgotten


def test_server_retries_stop_at_the_limit(provider, monkeypatch):
    import hindsight_hermes as plugin

    monkeypatch.setattr(plugin, "_SERVER_RETRY_LIMIT", 1)
    client = FlakyClient(op_status="failed")
    client._retry_operation_orig = client._retry_operation

    async def _retry_and_fail_again(bank_id, operation_id):
        await client._retry_operation_orig(bank_id, operation_id)
        client.op_status = "failed"

    client.operations.retry_operation = _retry_and_fail_again
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    for i in range(4):
        instance.sync_turn(f"turn {i}", "reply")
        instance._retain_queue.join()
    instance.shutdown()

    first_op = client.retains[0]["operation_id"]
    assert client.retried.count(first_op) == 1


def test_a_bank_without_document_text_stops_getting_appends(provider):
    """#5599: every append after the session's first was refused and its turns lost."""
    refused = ApiException(status=400, reason="Bad Request")
    refused.body = json.dumps(
        {"detail": "update_mode='append' is not supported when document text storage (store_document_text) is disabled"}
    )
    client = FlakyClient(failures=1, error=refused)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("refused", "append")
    instance._retain_queue.join()
    instance.sync_turn("later", "turn")
    instance.shutdown()

    rescued, later = client.retains
    assert _contents([rescued]) == [["User: refused", "Assistant: append"]]
    assert "update_mode" not in rescued["items"][0]
    assert rescued["document_id"] != client.attempts[0]["document_id"]  # its own document
    # Later turns use the non-append path: a per-process document, rewritten whole each time.
    assert "update_mode" not in later["items"][0]
    assert later["document_id"] == instance._document_id


def test_ops_are_not_kept_for_a_wait_that_is_turned_off(provider):
    """#6548: with the prefetch wait off nothing ever cleared these, one per turn for the session."""
    client = FlakyClient()
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    instance.sync_turn("first", "one")
    instance._retain_queue.join()

    assert instance._pending_retain_ops == set()
    assert instance._unsettled_retain_ops  # the retry watch (#5591) still holds the op
    instance.shutdown()


def test_the_status_line_says_when_saves_fail(provider, monkeypatch):
    """#6819: the line said "saving to memory…" on every turn while every write failed."""
    import hindsight_hermes as plugin

    monkeypatch.setattr(plugin, "_RETAIN_MAX_ATTEMPTS", 2)
    lines: list[str] = []
    client = FlakyClient(failures=2)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client, status_callback=lines.append)
    instance.sync_turn("first", "one")  # fails once: kept for a resend
    instance._retain_queue.join()
    instance.sync_turn("second", "two")  # the resend fails too: dropped
    instance._retain_queue.join()
    instance.sync_turn("third", "three")
    instance._retain_queue.join()
    instance.sync_turn("fourth", "four")
    instance.shutdown()

    assert [line.split(" — ", 1)[1] for line in lines] == [
        "saving to memory…",
        "couldn't save to memory yet, will retry (1 waiting)",
        "1 save(s) to memory keep failing; kept on disk for the next session (see the Hermes log)",
        "saving to memory…",
    ]


def test_the_status_line_says_when_the_server_refuses_a_save(provider):
    lines: list[str] = []
    client = FlakyClient(failures=1, error=ApiException(status=422, reason="Unprocessable"))
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client, status_callback=lines.append)
    instance.sync_turn("refused", "one")
    instance._retain_queue.join()
    instance.sync_turn("second", "two")
    instance.shutdown()

    assert lines[-1].split(" — ", 1)[1] == "1 earlier save(s) to memory failed and were dropped (see the Hermes log)"


def test_a_required_pre_compress_checkpoint_is_stored_synchronously_before_compaction(provider):
    """#6449: Hermes' strict compression gate needs a v2 provider that saves before it compacts."""
    instance, client = provider()
    messages = [{"role": "user", "content": "my cat is Miso ✓"}, {"role": "assistant", "content": "noted"}]

    assert plugin.HindsightMemoryProvider.pre_compress_checkpoint_api_version == 2
    assert instance.on_pre_compress(messages) == ""  # best effort: turns are already retained
    assert client.retains == []

    assert instance.on_pre_compress(messages, require_checkpoint=True) == ""
    instance.on_pre_compress(messages, require_checkpoint=True)  # a retried compaction
    first, again = client.retains
    assert first["retain_async"] is False
    assert first["document_id"] == again["document_id"]  # same messages, same document
    assert first["document_id"].startswith("session-1-checkpoint-")
    assert json.loads(first["items"][0]["content"]) == messages
    assert "checkpoint:pre-compress" in first["items"][0]["tags"]


def test_a_failed_required_checkpoint_raises_so_hermes_keeps_the_transcript(provider):
    instance, _ = provider(client=FlakyClient(failures=1, error=ApiException(status=400)))
    with pytest.raises(ApiException):
        instance.on_pre_compress([{"role": "user", "content": "x"}], require_checkpoint=True)


def test_a_message_that_is_not_plain_json_still_checkpoints(provider):
    """A raise here would block every compression of the conversation, retries included."""
    instance, client = provider()
    instance.on_pre_compress([{"role": "user", "content": [object()]}], require_checkpoint=True)
    assert len(client.retains) == 1


def test_a_run_that_cannot_write_refuses_a_required_checkpoint(provider):
    instance, client = provider(agent_context="kanban")
    with pytest.raises(RuntimeError):
        instance.on_pre_compress([{"role": "user", "content": "x"}], require_checkpoint=True)
    assert client.retains == []


class HangingClient(FlakyClient):
    """Each retain takes longer than shutdown waits, like a slow LLM extraction (#6915)."""

    def __init__(self, hang: float):
        super().__init__()
        self.hang = hang

    async def aretain_batch(self, **kwargs):
        import asyncio

        await asyncio.sleep(self.hang)
        return await super().aretain_batch(**kwargs)


def test_retains_unsent_at_exit_are_sent_by_the_next_session(provider, monkeypatch):
    """#6915: shutdown waited 10s, then dropped whatever was still queued."""
    import hindsight_hermes as plugin

    warnings: list[str] = []
    slow = HangingClient(hang=0.5)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=slow, warning_callback=warnings.append)
    for n in range(3):
        instance.sync_turn(f"turn {n}", "reply")
    with monkeypatch.context() as patch:
        patch.setattr(plugin.threading.Thread, "join", lambda self, timeout=None: None)  # shutdown gives up at once
        instance.shutdown()

    assert warnings and "will send them next time" in warnings[0]
    nxt = FlakyClient()
    second, _ = provider({"prefetch_waits_for_retain": False}, client=nxt)
    second.shutdown()
    # A set: the retain in flight at exit may land in both sessions, a replay by design.
    sent = {c[0] for c in _contents(slow.retains + nxt.retains)}
    assert sent == {"User: turn 0", "User: turn 1", "User: turn 2"}


def test_a_backlog_left_by_a_down_server_survives_exit(provider):
    """The comment on #6915: an hour of turns failed while the server was down, then Hermes quit."""
    down = FlakyClient(failures=10_000)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=down)
    for n in range(3):
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    instance.shutdown()
    assert down.retains == []

    up = FlakyClient()
    second, _ = provider({"prefetch_waits_for_retain": False}, client=up)
    second.shutdown()
    assert [c[0] for c in _contents(up.retains)] == ["User: turn 0", "User: turn 1", "User: turn 2"]
    # The resend keeps each retain's operation_id, so one the server did get is a replay.
    assert down.attempts[0]["operation_id"] == up.retains[0]["operation_id"]


def _spool_one(provider, hermes_env) -> list[Path]:
    """Leave one unsent retain on disk, as a session that quit with the server down would."""
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000))
    instance.sync_turn("left over", "reply")
    instance._retain_queue.join()
    instance.shutdown()
    return list((hermes_env / "hindsight" / "unsent-retains").glob("*.json"))


@pytest.mark.parametrize("garbage", ["not json", "5", '[{"item": 1}]'])
def test_an_unreadable_spool_file_is_skipped(provider, hermes_env, garbage):
    (spooled,) = _spool_one(provider, hermes_env)
    spooled.write_text(garbage)
    up = FlakyClient()
    second, _ = provider({}, client=up)
    second.shutdown()

    assert up.retains == []  # skipped, and the session still started


def test_a_spool_file_is_sent_by_one_session_only(provider, hermes_env):
    """The gateway starts one provider per chat: only the first to claim a file sends it."""
    _spool_one(provider, hermes_env)
    first, second = FlakyClient(), FlakyClient()
    a, _ = provider({}, client=first)
    b, _ = provider({}, client=second)
    a.shutdown()
    b.shutdown()

    assert [c[0] for c in _contents(first.retains + second.retains)] == ["User: left over"]
    assert not list((hermes_env / "hindsight" / "unsent-retains").iterdir())


def _not_found() -> ApiException:
    error = ApiException(status=404, reason="Not Found")
    error.body = '{"detail":"Not Found"}'
    return error


def test_a_404_retain_is_kept_not_dropped(provider):
    """#7467: a server that 404s every route (the wrong port, #7466) had each save dropped at once."""
    wrong = FlakyClient(failures=10_000, error=_not_found())
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=wrong)
    instance.sync_turn("turn on the wrong port", "reply")
    instance._retain_queue.join()
    instance.shutdown()
    assert instance._retains_dropped == 0

    right = FlakyClient()
    nxt, _ = provider({"prefetch_waits_for_retain": False}, client=right)
    nxt.shutdown()
    assert _contents(right.retains) == [["User: turn on the wrong port", "Assistant: reply"]]


def test_saves_that_keep_failing_log_one_error_with_the_url(provider, monkeypatch, caplog):
    """#7467: 4,916 identical WARNING lines and nothing an operator could page on."""
    import logging

    monkeypatch.setattr(plugin, "_ENDPOINT_RECHECK_AFTER", 10_000)
    monkeypatch.setattr(plugin, "_retain_failure_streak", plugin._FailureStreak())
    wrong = FlakyClient(failures=10_000, error=_not_found())
    instance, _ = provider({"prefetch_waits_for_retain": False, "api_url": "http://wrong:9178"}, client=wrong)
    with caplog.at_level(logging.ERROR):
        for n in range(plugin._RETAIN_ESCALATE_AFTER * 2):
            instance.sync_turn(f"turn {n}", "reply")
            instance._retain_queue.join()
    instance.shutdown()

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1  # once an hour, not once per save
    assert f"failing: {plugin._RETAIN_ESCALATE_AFTER} in a row to http://wrong:9178" in errors[0]


def test_repeated_404s_make_the_plugin_find_the_endpoint_again(provider, hermes_env, monkeypatch, caplog):
    """#7468: the URL was resolved once, so fixing the config did not help a running process."""
    import logging

    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(plugin, "_fetch_hindsight_api_version", lambda url, key=None, timeout=5.0: None)
    wrong, right = FlakyClient(failures=10_000, error=_not_found()), FlakyClient()
    instance, _ = provider({"prefetch_waits_for_retain": False, "api_url": "http://wrong:9178"}, client=wrong)
    monkeypatch.setattr(instance, "_new_cloud_client", lambda: wrong if "wrong" in instance._api_url else right)
    config_path = hermes_env / "hindsight" / "config.json"
    for n in range(plugin._ENDPOINT_RECHECK_AFTER):
        if n == 1:  # the user fixes the config while Hermes keeps running
            config_path.write_text(json.dumps({"mode": "cloud", "apiKey": "k", "api_url": "http://right:9177"}))
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    instance.sync_turn("after the fix", "reply")
    instance._retain_queue.join()
    instance.shutdown()

    assert instance._api_url == "http://right:9177"
    assert wrong.retains == []
    # Each failure names the endpoint it happened on, even the one that triggered the switch.
    assert "retain to http://right:9177 failed" not in caplog.text
    assert "now using http://right:9177" in caplog.text
    assert {c[0] for c in _contents(right.retains)} == {
        *(f"User: turn {n}" for n in range(plugin._ENDPOINT_RECHECK_AFTER)),
        "User: after the fix",
    }


def test_a_wrong_endpoint_is_probed_at_most_once_a_minute(provider, monkeypatch):
    """The probe blocks the writer thread, so a config left wrong is not re-probed every third save."""
    probes: list[str] = []
    monkeypatch.setattr(plugin, "_fetch_hindsight_api_version", lambda url, key=None, timeout=5.0: probes.append(url))
    instance, _ = provider(
        {"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000, error=_not_found())
    )
    for n in range(plugin._ENDPOINT_RECHECK_AFTER * 3):
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    instance.shutdown()
    assert len(probes) == 1


def test_an_unreachable_endpoint_keeps_its_client(provider, monkeypatch):
    """Down, not wrong: the version probe got no answer, so nothing is re-resolved."""

    def unreachable(url, key=None, timeout=5.0):
        raise plugin._VersionProbeUnreachable(url)

    monkeypatch.setattr(plugin, "_fetch_hindsight_api_version", unreachable)
    client = FlakyClient(failures=10_000, error=_not_found())
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    for n in range(plugin._ENDPOINT_RECHECK_AFTER):
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    assert instance._client is client
    instance.shutdown()


def test_local_embedded_finds_the_daemon_url_again(provider, monkeypatch):
    """#7468 in local_embedded: dropping the client makes _get_client resolve the daemon's port again."""
    monkeypatch.setattr(plugin, "_fetch_hindsight_api_version", lambda url, key=None, timeout=5.0: None)
    instance, _ = provider({"prefetch_waits_for_retain": False})
    instance._mode, instance._embedded_url = "local_embedded", "http://127.0.0.1:9178"
    resent: list[bool] = []
    monkeypatch.setattr(instance, "_resend_unsent_retains", lambda: resent.append(True))

    def resolve():
        instance._embedded_url = "http://127.0.0.1:9177"  # what get_url() reads from the fixed profile env
        return FlakyClient()

    monkeypatch.setattr(instance, "_new_embedded_client", resolve)
    instance._recheck_endpoint()
    assert instance._endpoint() == "http://127.0.0.1:9177"
    assert resent == [True]
    instance._mode = "cloud"
    instance.shutdown()


def test_a_full_backlog_parks_its_oldest_saves_on_disk(provider, hermes_env, monkeypatch):
    monkeypatch.setattr(plugin, "_RETAIN_BACKLOG_LIMIT", 1)
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000))
    for n in range(3):
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    assert instance._retains_parked == 2
    assert instance._retains_dropped == 0
    assert len(list((hermes_env / "hindsight" / "unsent-retains").glob("*.json"))) == 2  # before any exit
    instance.shutdown()


def test_a_real_hindsight_api_keeps_its_client_on_404s(provider, monkeypatch):
    monkeypatch.setattr(plugin, "_fetch_hindsight_api_version", lambda url, key=None, timeout=5.0: "1.3.2")
    client = FlakyClient(failures=10_000, error=_not_found())
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=client)
    for n in range(plugin._ENDPOINT_RECHECK_AFTER):
        instance.sync_turn(f"turn {n}", "reply")
        instance._retain_queue.join()
    assert instance._client is client
    instance.shutdown()


class BankFlakyClient(FlakyClient):
    """Fails every retain to the banks in ``down``, until it is emptied."""

    def __init__(self, down: set[str]):
        super().__init__()
        self.down = down

    async def aretain_batch(self, **kwargs):
        self.attempts.append(kwargs)
        if kwargs["bank_id"] in self.down:
            raise ConnectionError(f"{kwargs['bank_id']} unreachable")
        self.retains.append(kwargs)
        return types.SimpleNamespace(operation_id=kwargs.get("operation_id"), operation_ids=None)


def test_a_turn_an_extra_bank_missed_is_sent_to_it_once_it_is_back(provider, monkeypatch, caplog):
    """#7038: an extra bank's failed write was logged and gone, and so was every write in its cooldown."""
    import logging

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(plugin, "_EXTRA_BANK_COOLDOWN", 0.0)
    client = BankFlakyClient(down={"mirror"})
    instance, _ = provider(
        {"prefetch_waits_for_retain": False, "bank_id": "primary", "additional_banks": ["mirror"]}, client=client
    )
    instance.sync_turn("first", "one")
    instance._retain_queue.join()
    instance.sync_turn("second", "two")  # the mirror is still down: the primary is not held back
    instance._retain_queue.join()
    assert [c["bank_id"] for c in client.retains] == ["primary", "primary"]

    client.down.clear()
    instance.sync_turn("third", "three")
    instance.shutdown()

    mirrored = [c for c in client.retains if c["bank_id"] == "mirror"]
    assert sorted(c[0] for c in _contents(mirrored)) == ["User: first", "User: second", "User: third"]
    # Same operation id as the failed attempt: a write the mirror did get is a replay.
    first_try = next(c for c in client.attempts if c["bank_id"] == "mirror")
    assert first_try["operation_id"] in {c["operation_id"] for c in mirrored}
    assert "bank mirror is answering again" in caplog.text  # the resend ends its outage too


def test_a_mirror_resend_leaves_the_primary_failure_streak_alone(provider):
    """The streak and the 404 count are about the primary: a mirror answering must not reset them."""
    instance, _ = provider({"prefetch_waits_for_retain": False, "bank_id": "primary", "additional_banks": ["mirror"]})
    plugin._retain_failure_streak.count, instance._route_misses = 3, 2
    mirror_copy = plugin._PendingRetain(
        item={"content": "[]"}, bank_ids=["mirror"], retain_async=False, operation_ids={"mirror": "op"}, extra_bank=True
    )
    instance._run_retains([mirror_copy])
    assert (plugin._retain_failure_streak.count, instance._route_misses) == (3, 2)
    instance.shutdown()


def test_an_operation_still_running_at_exit_is_retried_by_the_next_session(provider):
    """#7038: a one-shot run exits right after its last retain, and the server failed it afterwards."""
    first = FlakyClient(op_status="pending")
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=first)
    instance.sync_turn("last turn", "reply")
    instance.shutdown()
    (op_id,) = [c["operation_id"] for c in first.retains]

    later = FlakyClient(op_status="failed")
    nxt, _ = provider({"prefetch_waits_for_retain": False}, client=later)
    nxt.sync_turn("next run", "reply")  # the writer checks the left-over op before sending this
    nxt.shutdown()
    assert later.retried == [op_id]


def test_spool_files_are_private_and_bounded(provider, hermes_env, monkeypatch):
    """#7038: spool files followed the umask (0644) and nothing capped how many piled up."""
    monkeypatch.setattr(plugin, "_UNSENT_RETAINS_FILE_LIMIT", 2)
    monkeypatch.setattr(plugin.HindsightMemoryProvider, "_resend_unsent_retains", lambda self: None)
    for _ in range(3):
        instance, _ = provider({"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000))
        instance.sync_turn("left over", "reply")
        instance._retain_queue.join()
        instance.shutdown()
    folder = hermes_env / "hindsight" / "unsent-retains"
    files = list(folder.iterdir())
    assert len(files) == 2
    assert folder.stat().st_mode & 0o777 == 0o700
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in files)


def test_a_file_another_session_just_claimed_is_not_pruned(provider, hermes_env, monkeypatch):
    """The cap prunes leftovers a session could not read, not a file a session is reading right now."""
    monkeypatch.setattr(plugin, "_UNSENT_RETAINS_FILE_LIMIT", 1)
    monkeypatch.setattr(plugin.HindsightMemoryProvider, "_resend_unsent_retains", lambda self: None)
    folder = hermes_env / "hindsight" / "unsent-retains"
    folder.mkdir(parents=True)
    claimed = folder / "1-aaaaaaaa.claimed-123-bbbbbbbb"  # sorts before any file written now
    claimed.write_text("[]")

    def spool_one() -> None:
        instance, _ = provider({"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000))
        instance.sync_turn("left over", "reply")
        instance._retain_queue.join()
        instance.shutdown()

    spool_one()
    assert claimed.exists()
    monkeypatch.setattr(plugin, "_CLAIMED_FILE_MAX_AGE_S", -1.0)  # now it has sat long enough
    spool_one()
    assert not claimed.exists()


def test_a_file_that_vanishes_while_pruning_does_not_fail_the_save(provider, hermes_env, monkeypatch):
    """Another session can claim (rename) a file between listing the folder and reading its age."""
    monkeypatch.setattr(plugin.HindsightMemoryProvider, "_resend_unsent_retains", lambda self: None)
    folder = hermes_env / "hindsight" / "unsent-retains"
    folder.mkdir(parents=True)
    (folder / "1-aaaaaaaa.claimed-123-bbbbbbbb").symlink_to(folder / "gone")  # stat() raises, like a vanished file
    instance, _ = provider({"prefetch_waits_for_retain": False}, client=FlakyClient(failures=10_000))
    instance.sync_turn("left over", "reply")
    instance._retain_queue.join()
    instance.shutdown()

    assert len(list(folder.glob("*.json"))) == 1  # the save is on disk all the same


def test_a_spool_file_from_before_this_version_is_still_sent(provider, hermes_env):
    (spooled,) = _spool_one(provider, hermes_env)
    spooled.write_text(json.dumps(json.loads(spooled.read_text())["retains"]))  # the old list form
    up = FlakyClient()
    second, _ = provider({}, client=up)
    second.shutdown()
    assert _contents(up.retains) == [["User: left over", "Assistant: reply"]]
