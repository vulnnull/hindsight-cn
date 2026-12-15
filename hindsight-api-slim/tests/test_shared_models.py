"""Shared local models: one model server per machine, found or started on demand.

These drive the real thing: a model server process loading the default local models.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from hindsight_api.engine.cross_encoder import LocalSTCrossEncoder
from hindsight_api.engine.embeddings import LocalSTEmbeddings
from hindsight_api.engine.shared_models import (
    IDLE_EXIT_ENV,
    STATE_DIR_ENV,
    SharedLocalCrossEncoder,
    SharedLocalEmbeddings,
    SharedModelSpec,
    _ServerState,
)

pytest.importorskip("sentence_transformers")


def _spec(**overrides: object) -> SharedModelSpec:
    fields: dict[str, object] = {
        "kind": "embeddings",
        "model_name": "BAAI/bge-small-en-v1.5",
        "force_cpu": False,
        "trust_remote_code": False,
        "max_concurrent": 4,
    }
    fields.update(overrides)
    return SharedModelSpec.model_validate(fields)


def _servers(directory: Path) -> list[_ServerState]:
    return [_ServerState.model_validate_json(p.read_bytes()) for p in directory.glob("*.json")]


def _wait_until_gone(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        # A server this process started stays a zombie (still "alive" to kill(0)) until reaped.
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.5)
    return False


@pytest.fixture
def models_dir(tmp_path, monkeypatch):
    # The env var reaches the spawned server too (it inherits os.environ).
    directory = tmp_path / "shared-models"
    monkeypatch.setenv(STATE_DIR_ENV, str(directory))
    yield directory
    for state in _servers(directory) if directory.exists() else []:
        try:
            os.kill(state.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_key_changes_with_anything_that_changes_the_output():
    base = _spec()
    assert base.key() == _spec().key()
    assert base.key() != _spec(model_name="other/model").key()
    assert base.key() != _spec(force_cpu=True).key()
    assert base.key() != _spec(kind="reranker").key()


@pytest.mark.skipif(sys.platform == "win32", reason="sharing is POSIX-only")
async def test_two_users_share_one_server_with_in_process_results(models_dir):
    first = SharedLocalEmbeddings(LocalSTEmbeddings())
    second = SharedLocalEmbeddings(LocalSTEmbeddings())
    await first.initialize()
    await second.initialize()

    assert len(_servers(models_dir)) == 1
    assert first._handle.connection is not None and second._handle.connection is not None
    assert first._handle.connection.base_url == second._handle.connection.base_url

    in_process = LocalSTEmbeddings()
    await in_process.initialize()
    texts = ["Alice moved to Berlin in 2024.", "She prefers tea."]
    assert first.dimension == in_process.dimension
    for shared_call, local_call in (
        (first.encode, in_process.encode),
        (first.encode_query, in_process.encode_query),
        (first.encode_documents, in_process.encode_documents),
    ):
        np.testing.assert_allclose(await shared_call(texts), await local_call(texts), atol=1e-5)


@pytest.mark.skipif(sys.platform == "win32", reason="sharing is POSIX-only")
async def test_reranker_scores_match_in_process(models_dir):
    shared = SharedLocalCrossEncoder(LocalSTCrossEncoder())
    await shared.initialize()
    assert shared._handle.connection is not None

    in_process = LocalSTCrossEncoder()
    await in_process.initialize()
    pairs = [("where does Alice live?", "Alice moved to Berlin."), ("where does Alice live?", "Bob likes tea.")]
    np.testing.assert_allclose(await shared.predict(pairs), await in_process.predict(pairs), atol=1e-4)


@pytest.mark.skipif(sys.platform == "win32", reason="sharing is POSIX-only")
async def test_a_killed_server_is_restarted_on_the_next_call(models_dir):
    embeddings = SharedLocalEmbeddings(LocalSTEmbeddings())
    await embeddings.initialize()
    [old] = _servers(models_dir)

    os.kill(old.pid, signal.SIGKILL)
    assert _wait_until_gone(old.pid, 10)

    vectors = await embeddings.encode(["still works"])
    assert len(vectors[0]) == embeddings.dimension
    [new] = _servers(models_dir)
    assert new.pid != old.pid
    assert embeddings._handle.connection is not None


async def test_falls_back_to_in_process_when_no_server_can_start(tmp_path, monkeypatch):
    # A file where the state directory should be: nothing can be written there.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv(STATE_DIR_ENV, str(blocker / "shared-models"))

    embeddings = SharedLocalEmbeddings(LocalSTEmbeddings())
    await embeddings.initialize()

    assert embeddings._handle.connection is None
    assert len((await embeddings.encode(["hello"]))[0]) == embeddings.dimension


@pytest.mark.skipif(sys.platform == "win32", reason="sharing is POSIX-only")
def test_server_exits_once_every_user_is_gone(models_dir, monkeypatch):
    monkeypatch.setenv(IDLE_EXIT_ENV, "1")
    # A separate process uses the model and exits; this test process never registers.
    script = (
        "import asyncio\n"
        "from hindsight_api.engine.embeddings import LocalSTEmbeddings\n"
        "from hindsight_api.engine.shared_models import SharedLocalEmbeddings\n"
        "e = SharedLocalEmbeddings(LocalSTEmbeddings())\n"
        "asyncio.run(e.initialize())\n"
        "assert e._handle.connection is not None\n"
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=600)
    [server] = _servers(models_dir)

    # Idle 1s, checked every 5s.
    assert _wait_until_gone(server.pid, 30)
    assert _servers(models_dir) == []


def test_sharing_can_be_switched_off(monkeypatch):
    from hindsight_api.config import clear_config_cache
    from hindsight_api.engine.embeddings import create_embeddings_from_env

    monkeypatch.setenv("HINDSIGHT_API_EMBEDDINGS_PROVIDER", "local")
    monkeypatch.setenv("HINDSIGHT_API_LOCAL_MODELS_SHARED", "false")
    clear_config_cache()
    try:
        assert isinstance(create_embeddings_from_env(), LocalSTEmbeddings)
        monkeypatch.setenv("HINDSIGHT_API_LOCAL_MODELS_SHARED", "true")
        clear_config_cache()
        assert isinstance(create_embeddings_from_env(), SharedLocalEmbeddings)
    finally:
        clear_config_cache()
