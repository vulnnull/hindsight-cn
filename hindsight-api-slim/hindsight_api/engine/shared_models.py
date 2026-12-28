"""One copy of the local embedding and reranker models per machine, shared by every Hindsight process.

Each process that loads the ``local`` (SentenceTransformers) models pays for its own copy:
about 1 GB for the default embedder + reranker, most of it PyTorch's runtime rather than
the weights. Ten local APIs, or a test run with eight xdist workers, hold ten copies.

With sharing on (``HINDSIGHT_API_LOCAL_MODELS_SHARED``, off by default), the first process
that needs a model starts a small model server in the background and every later process
with the *same* model settings uses it over HTTP on 127.0.0.1. Nothing is configured or
started by hand:

* **Find or start.** A process looks for ``<key>.json`` in ``~/.hindsight/shared-models``.
  ``key`` hashes the model settings, the Hindsight version, the ML library versions and
  the source of the files that load and run the models, so a worktree that edits that
  code never borrows a server running the old code. If no live server answers, the
  process takes ``<key>.lock`` (so ten APIs starting at once start one server), starts
  ``python -m hindsight_api.engine.shared_models``, and waits for it.
* **Fall back.** Any failure along the way loads the model in-process, exactly as before
  sharing existed. The same happens if the server disappears mid-run and cannot be
  restarted.
* **Stop when unused.** Every process registers its pid. The server checks those pids
  and exits once none has been alive for ``IDLE_EXIT_SECONDS``. Liveness is "is a
  registered process still running", not "time since the last request": hindsight-embed's
  daemon used request-based idleness and shut down under a slow request still in flight
  (#3903).

The wrappers keep ``provider_name == "local"`` and ``blocking_init``, so callers that
treat a local model specially (initialize off the event loop) keep doing so, and the
in-process fallback still loads off the loop.

POSIX only: on Windows the wrappers always load in-process (``os.kill(pid, 0)``, the
liveness check, is not a no-op there).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import logging
import os
import socket
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, TypeVar

import aiohttp
import filelock
import pydantic_core
from aiohttp import web
from pydantic import BaseModel, ValidationError

from hindsight_api import __version__

from .aiohttp_session import LoopLocalSession, UpstreamHTTPError, per_phase_timeout, raise_for_status
from .cross_encoder import CrossEncoderModel, LocalSTCrossEncoder, RerankTimeoutError
from .embeddings import Embeddings, LocalSTEmbeddings

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Overridable so tests can use a temporary directory instead of the real home.
STATE_DIR_ENV = "HINDSIGHT_SHARED_MODELS_DIR"
# How long a server with no live registered process stays up before exiting. Long enough
# to survive an API restart, short enough that a forgotten server does not linger.
IDLE_EXIT_SECONDS = 60.0
# Read by the server process only; lets tests watch the idle exit without waiting a minute.
IDLE_EXIT_ENV = "HINDSIGHT_SHARED_MODELS_IDLE_SECONDS"
CLIENT_CHECK_INTERVAL_SECONDS = 5.0
# Requests carry whole encode()/predict() calls; a large retain embeds thousands of texts.
MAX_REQUEST_BYTES = 512 * 1024 * 1024

# Files whose source decides what a model server computes. Hashed into the key so two
# checkouts share a server only when that code is identical.
_FINGERPRINT_FILES = ("embeddings.py", "cross_encoder.py", "local_device.py", "shared_models.py")
_FINGERPRINT_PACKAGES = ("torch", "transformers", "sentence-transformers")


def state_dir() -> Path:
    override = os.environ.get(STATE_DIR_ENV)
    return Path(override) if override else Path.home() / ".hindsight" / "shared-models"


class SharedModelSpec(BaseModel):
    """Everything that decides what a local model computes; two processes share a server only when equal."""

    kind: Literal["embeddings", "reranker"]
    model_name: str
    force_cpu: bool
    trust_remote_code: bool
    max_concurrent: int
    # Reranker only; left at these values for embeddings.
    fp16: bool = False
    bucket_batching: bool = False
    batch_size: int = 0
    timeout: float = 0.0

    def key(self) -> str:
        digest = hashlib.sha256(self.model_dump_json().encode())
        digest.update(_code_fingerprint().encode())
        return f"{self.kind}-{digest.hexdigest()[:20]}"


@lru_cache(maxsize=1)
def _code_fingerprint() -> str:
    digest = hashlib.sha256(__version__.encode())
    for package in _FINGERPRINT_PACKAGES:
        try:
            digest.update(f"{package}={importlib.metadata.version(package)}".encode())
        except importlib.metadata.PackageNotFoundError:
            digest.update(f"{package}=none".encode())
    here = Path(__file__).parent
    for name in _FINGERPRINT_FILES:
        digest.update((here / name).read_bytes())
    return digest.hexdigest()


class _ServerState(BaseModel):
    """Contents of ``<key>.json``, written by a server once it is listening."""

    key: str
    pid: int
    port: int


class _InfoResponse(BaseModel):
    key: str
    pid: int
    dimension: int | None


class _RegisterRequest(BaseModel):
    pid: int


class _EmbedRequest(BaseModel):
    texts: list[str]
    input_type: Literal["query", "document"] | None


class _EmbedResponse(BaseModel):
    vectors: list[list[float]]


class _RerankRequest(BaseModel):
    pairs: list[tuple[str, str]]


class _RerankResponse(BaseModel):
    scores: list[float | None]
    # Set when the server's reranker ran out of its wall-clock budget; scores is partial.
    timed_out: bool = False


# ---------------------------------------------------------------------------------------
# Client side
# ---------------------------------------------------------------------------------------


class _ServerConnection:
    """A registered connection to one running model server."""

    def __init__(self, port: int, dimension: int | None, request_timeout: float):
        self.base_url = f"http://127.0.0.1:{port}"
        self.dimension = dimension
        # trust_env=False: a proxy from the environment must never see loopback traffic.
        self._session = LoopLocalSession(timeout=per_phase_timeout(request_timeout, connect=5.0), trust_env=False)

    async def _post(self, path: str, body: BaseModel) -> bytes:
        async with self._session.get().post(
            f"{self.base_url}{path}",
            data=body.model_dump_json(),
            headers={"Content-Type": "application/json"},
        ) as response:
            await raise_for_status(response)
            return await response.read()

    async def info(self) -> _InfoResponse:
        async with self._session.get().get(f"{self.base_url}/info") as response:
            await raise_for_status(response)
            return _InfoResponse.model_validate(pydantic_core.from_json(await response.read()))

    async def register(self) -> None:
        await self._post("/register", _RegisterRequest(pid=os.getpid()))

    async def embed(self, texts: list[str], input_type: Literal["query", "document"] | None) -> list[list[float]]:
        raw = await self._post("/embed", _EmbedRequest(texts=texts, input_type=input_type))
        return _EmbedResponse.model_validate(pydantic_core.from_json(raw)).vectors

    async def rerank(self, pairs: list[tuple[str, str]]) -> _RerankResponse:
        return _RerankResponse.model_validate(
            pydantic_core.from_json(await self._post("/rerank", _RerankRequest(pairs=pairs)))
        )


# Errors that mean "no usable server here", as opposed to the model itself failing.
_UNREACHABLE = (OSError, aiohttp.ClientError, TimeoutError, ValidationError, ValueError)


async def _connect(key: str, request_timeout: float) -> _ServerConnection | None:
    """Register with the live server for ``key``, or return None when there is none."""
    try:
        state = _ServerState.model_validate_json((state_dir() / f"{key}.json").read_bytes())
    except (FileNotFoundError, ValidationError):
        return None
    # Checked on a 5s timeout: a port that answers slowly is not a server worth waiting for.
    handshake = _ServerConnection(state.port, None, request_timeout=5.0)
    try:
        info = await handshake.info()
        # The port may have been reused by something else after a server died.
        if info.key != key or info.pid != state.pid:
            return None
        await handshake.register()
    except (*_UNREACHABLE, UpstreamHTTPError):
        return None
    return _ServerConnection(state.port, info.dimension, request_timeout)


def _spawn(spec: SharedModelSpec, key: str) -> subprocess.Popen[bytes]:
    directory = state_dir()
    with open(directory / f"{key}.log", "ab") as log:
        # start_new_session: the server outlives the process that started it and is not
        # hit by a Ctrl-C aimed at that process's terminal. The child keeps its own copy
        # of the log descriptor, so closing ours here is fine.
        return subprocess.Popen(
            [sys.executable, "-m", "hindsight_api.engine.shared_models", spec.model_dump_json()],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=directory,
            start_new_session=True,
        )


async def attach(spec: SharedModelSpec, *, start_timeout: float, request_timeout: float) -> _ServerConnection | None:
    """Connect to the shared server for ``spec``, starting it if needed; None means load in-process."""
    if sys.platform == "win32":
        return None
    key = spec.key()
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        connection = await _connect(key, request_timeout)
        if connection is not None:
            return connection
        return await _start_and_connect(spec, key, start_timeout, request_timeout)
    except Exception as e:
        logger.warning(f"Shared {spec.kind} model unavailable ({e}); loading {spec.model_name} in this process")
        return None


async def _start_and_connect(
    spec: SharedModelSpec, key: str, start_timeout: float, request_timeout: float
) -> _ServerConnection:
    deadline = time.monotonic() + start_timeout
    lock = filelock.FileLock(str(state_dir() / f"{key}.lock"))
    # Polled with timeout=0 rather than a blocking acquire so the event loop keeps running.
    while True:
        try:
            lock.acquire(timeout=0)
            break
        except filelock.Timeout:
            if time.monotonic() > deadline:
                raise TimeoutError(f"timed out waiting for another process to start the {spec.kind} model server")
            await asyncio.sleep(0.2)
    try:
        # Whoever held the lock may have just started it.
        connection = await _connect(key, request_timeout)
        if connection is not None:
            return connection
        logger.info(f"Starting shared {spec.kind} model server for {spec.model_name} (log: {state_dir()}/{key}.log)")
        process = _spawn(spec, key)
        while time.monotonic() < deadline:
            await asyncio.sleep(0.25)
            connection = await _connect(key, request_timeout)
            if connection is not None:
                logger.info(f"Shared {spec.kind} model server ready (pid {process.pid})")
                return connection
            if process.poll() is not None:
                raise RuntimeError(f"model server exited with code {process.returncode}, see {state_dir()}/{key}.log")
        # Do not leave a half-started server behind for the next caller to trip over.
        process.kill()
        raise TimeoutError(f"model server did not become ready within {start_timeout:g}s")
    finally:
        lock.release()


class _SharedHandle:
    """Routes calls to the shared server, falling back to the in-process model on loss."""

    def __init__(
        self,
        spec: SharedModelSpec,
        load_local: Callable[[], Coroutine[Any, Any, None]],
        *,
        start_timeout: float,
        request_timeout: float,
    ):
        self.spec = spec
        self._load_local = load_local
        self._start_timeout = start_timeout
        self._request_timeout = request_timeout
        self.connection: _ServerConnection | None = None
        self._local_loaded = False

    async def start(self) -> None:
        self.connection = await attach(
            self.spec, start_timeout=self._start_timeout, request_timeout=self._request_timeout
        )
        if self.connection is None:
            await self._go_local()

    async def _go_local(self) -> None:
        self.connection = None
        if not self._local_loaded:
            # Loading blocks for seconds; keep it off whichever loop called us. Callers
            # already run initialize() off the serving loop, so this nests one more thread.
            await asyncio.to_thread(lambda: asyncio.run(self._load_local()))
            self._local_loaded = True

    async def run(
        self,
        remote: Callable[[_ServerConnection], Awaitable[T]],
        local: Callable[[], Awaitable[T]],
    ) -> T:
        connection = self.connection
        if connection is None:
            return await local()
        try:
            return await remote(connection)
        except (aiohttp.ClientConnectionError, TimeoutError) as e:
            # The server went away (killed, crashed, machine slept past its idle window).
            # Find or start it again once; if that fails, load the model here.
            logger.warning(f"Shared {self.spec.kind} model server unreachable ({e}); reconnecting")
            connection = await attach(
                self.spec, start_timeout=self._start_timeout, request_timeout=self._request_timeout
            )
            if connection is None:
                await self._go_local()
                return await local()
            self.connection = connection
            return await remote(connection)


def _start_timeout() -> float:
    from ..config import get_config

    return get_config().model_init_timeout


class SharedLocalEmbeddings(Embeddings):
    """``local`` embeddings served by the machine's shared model server, else in-process."""

    def __init__(self, local: LocalSTEmbeddings):
        self._local = local
        spec = SharedModelSpec(
            kind="embeddings",
            model_name=local.model_name,
            force_cpu=local.force_cpu,
            trust_remote_code=local.trust_remote_code,
            max_concurrent=local.max_concurrent,
        )
        # The in-process provider has no request timeout; this only bounds a hung server.
        self._handle = _SharedHandle(spec, local.initialize, start_timeout=_start_timeout(), request_timeout=600.0)

    @property
    def provider_name(self) -> str:
        return "local"

    @property
    def dimension(self) -> int:
        connection = self._handle.connection
        if connection is not None and connection.dimension is not None:
            return connection.dimension
        return self._local.dimension

    async def initialize(self) -> None:
        await self._handle.start()

    async def encode(self, texts: list[str]) -> list[list[float]]:
        return await self._handle.run(lambda c: c.embed(texts, None), lambda: self._local.encode(texts))

    async def encode_query(self, texts: list[str]) -> list[list[float]]:
        return await self._handle.run(lambda c: c.embed(texts, "query"), lambda: self._local.encode_query(texts))

    async def encode_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._handle.run(lambda c: c.embed(texts, "document"), lambda: self._local.encode_documents(texts))


class SharedLocalCrossEncoder(CrossEncoderModel):
    """``local`` reranker served by the machine's shared model server, else in-process.

    Token truncation, retry and tracing stay in this process (the base class's
    ``predict``); the server only scores pairs.
    """

    def __init__(self, local: LocalSTCrossEncoder):
        self._local = local
        spec = SharedModelSpec(
            kind="reranker",
            model_name=local.model_name,
            force_cpu=local.force_cpu,
            trust_remote_code=local.trust_remote_code,
            max_concurrent=LocalSTCrossEncoder._max_concurrent,
            fp16=local.fp16,
            bucket_batching=local.bucket_batching,
            batch_size=local.batch_size,
            timeout=local.timeout,
        )
        # The server enforces the scoring budget itself; give it room to answer with the
        # partial scores before the HTTP read gives up.
        request_timeout = local.timeout + 60.0 if local.timeout > 0 else 600.0
        self._handle = _SharedHandle(
            spec, local.initialize, start_timeout=_start_timeout(), request_timeout=request_timeout
        )

    @property
    def provider_name(self) -> str:
        return "local"

    @property
    def blocking_init(self) -> bool:
        # Starting the server can wait for a model load, and the fallback loads in-process.
        return True

    async def initialize(self) -> None:
        await self._handle.start()

    async def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        async def remote(connection: _ServerConnection) -> list[float]:
            response = await connection.rerank(pairs)
            if response.timed_out:
                raise RerankTimeoutError(response.scores, self._local.timeout, self._local.model_name)
            return [0.0 if score is None else score for score in response.scores]

        return await self._handle.run(remote, lambda: self._local._predict(pairs))


# ---------------------------------------------------------------------------------------
# Server side: python -m hindsight_api.engine.shared_models '<spec json>'
# ---------------------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _json(model: BaseModel) -> web.Response:
    return web.Response(
        body=pydantic_core.to_json(model.model_dump(), inf_nan_mode="null"), content_type="application/json"
    )


async def _serve(spec: SharedModelSpec) -> None:
    key = spec.key()
    directory = state_dir()
    model: LocalSTEmbeddings | LocalSTCrossEncoder
    if spec.kind == "embeddings":
        model = LocalSTEmbeddings(
            model_name=spec.model_name,
            force_cpu=spec.force_cpu,
            trust_remote_code=spec.trust_remote_code,
            max_concurrent=spec.max_concurrent,
        )
    else:
        model = LocalSTCrossEncoder(
            model_name=spec.model_name,
            max_concurrent=spec.max_concurrent,
            force_cpu=spec.force_cpu,
            trust_remote_code=spec.trust_remote_code,
            fp16=spec.fp16,
            bucket_batching=spec.bucket_batching,
            batch_size=spec.batch_size,
            timeout=spec.timeout,
        )
    await model.initialize()
    dimension = model.dimension if isinstance(model, LocalSTEmbeddings) else None

    clients: set[int] = set()

    async def info(_: web.Request) -> web.Response:
        return _json(_InfoResponse(key=key, pid=os.getpid(), dimension=dimension))

    async def register(request: web.Request) -> web.Response:
        clients.add(_RegisterRequest.model_validate(pydantic_core.from_json(await request.read())).pid)
        return web.Response(status=204)

    async def embed(request: web.Request) -> web.Response:
        assert isinstance(model, LocalSTEmbeddings)
        body = _EmbedRequest.model_validate(pydantic_core.from_json(await request.read()))
        if body.input_type == "query":
            vectors = await model.encode_query(body.texts)
        elif body.input_type == "document":
            vectors = await model.encode_documents(body.texts)
        else:
            vectors = await model.encode(body.texts)
        return _json(_EmbedResponse(vectors=vectors))

    async def rerank(request: web.Request) -> web.Response:
        assert isinstance(model, LocalSTCrossEncoder)
        body = _RerankRequest.model_validate(pydantic_core.from_json(await request.read()))
        try:
            scores: list[float | None] = list(await model._predict(body.pairs))
        except RerankTimeoutError as e:
            return _json(_RerankResponse(scores=e.scores, timed_out=True))
        return _json(_RerankResponse(scores=scores))

    app = web.Application(client_max_size=MAX_REQUEST_BYTES)
    app.router.add_get("/info", info)
    app.router.add_post("/register", register)
    app.router.add_post(
        "/embed" if spec.kind == "embeddings" else "/rerank", embed if spec.kind == "embeddings" else rerank
    )

    # Bind first so the port is known before anyone is told about it.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.SockSite(runner, sock).start()

    state_path = directory / f"{key}.json"
    tmp_path = directory / f"{key}.json.{os.getpid()}.tmp"
    tmp_path.write_text(_ServerState(key=key, pid=os.getpid(), port=sock.getsockname()[1]).model_dump_json())
    os.replace(tmp_path, state_path)  # atomic: a reader never sees half a file
    logger.info(f"Shared {spec.kind} model server for {spec.model_name} listening on port {sock.getsockname()[1]}")

    idle_exit_seconds = float(os.environ.get(IDLE_EXIT_ENV, IDLE_EXIT_SECONDS))
    try:
        # Start the idle clock now: the process that started us registers right away.
        idle_since: float | None = time.monotonic()
        while True:
            await asyncio.sleep(CLIENT_CHECK_INTERVAL_SECONDS)
            clients.difference_update({pid for pid in clients if not _pid_alive(pid)})
            if clients:
                idle_since = None
            elif idle_since is None:
                idle_since = time.monotonic()
            elif time.monotonic() - idle_since >= idle_exit_seconds:
                logger.info("No Hindsight process uses this model any more; exiting")
                return
    finally:
        # Only remove the state file if it is still ours (a replacement may have taken over).
        try:
            if _ServerState.model_validate_json(state_path.read_bytes()).pid == os.getpid():
                state_path.unlink()
        except (FileNotFoundError, ValidationError):
            pass
        await runner.cleanup()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    asyncio.run(_serve(SharedModelSpec.model_validate_json(sys.argv[1])))


if __name__ == "__main__":
    main()
