"""Microsoft Entra ID sign-in for Azure OpenAI / Foundry, in place of a static resource key (#7609).

Set an API key to ``azure-entra`` and the client fetches an Entra token per request instead.
``DefaultAzureCredential`` finds the identity: a service principal from ``AZURE_TENANT_ID`` /
``AZURE_CLIENT_ID`` / ``AZURE_CLIENT_CERTIFICATE_PATH`` (or ``AZURE_CLIENT_SECRET``), workload or
managed identity, or a local ``az login``. azure-identity caches the token and refreshes it before
it expires.
"""

from collections.abc import Awaitable, Callable

from .aiohttp_session import LoopLocal, LoopLocalSession, per_phase_timeout

AZURE_ENTRA_API_KEY = "azure-entra"
_SCOPE = "https://cognitiveservices.azure.com/.default"


def is_azure_entra(api_key: str | None) -> bool:
    return api_key == AZURE_ENTRA_API_KEY


# Token requests go through Hindsight's own per-loop aiohttp session rather than one azure-identity
# opens itself: that session is closed at shutdown and released when its loop closes, where the SDK's
# own would leak an "Unclosed client session" for every loop that goes away.
_http = LoopLocalSession(timeout=per_phase_timeout(30.0))


def _new_async_token_provider() -> Callable[[], Awaitable[str]]:
    from azure.core.pipeline.transport import AioHttpTransport
    from azure.identity.aio import DefaultAzureCredential, get_bearer_token_provider

    transport = AioHttpTransport(session=_http.get(), session_owner=False)
    return get_bearer_token_provider(DefaultAzureCredential(transport=transport), _SCOPE)


# One async credential per event loop: its transport and token cache belong to the loop that first
# used it, and Hindsight runs more than one loop per process.
_token_providers: LoopLocal[Callable[[], Awaitable[str]]] = LoopLocal(_new_async_token_provider)


async def azure_entra_token() -> str:
    """A current Entra access token (cached by azure-identity until shortly before it expires)."""
    return await _token_providers.get()()


def openai_api_key(api_key: str) -> str | Callable[[], Awaitable[str]]:
    """The ``api_key`` to give the async OpenAI client: the key, or a token fetcher for ``azure-entra``."""
    return azure_entra_token if is_azure_entra(api_key) else api_key


def sync_openai_api_key(api_key: str) -> str | Callable[[], str]:
    """The same for the sync ``OpenAI`` client. Only for callers with no async API at all
    (markitdown's OCR runs the client inside its own executor thread), so the sync credential's
    blocking token fetch never runs on the event loop."""
    if not is_azure_entra(api_key):
        return api_key
    from azure.identity import DefaultAzureCredential, get_bearer_token_provider

    return get_bearer_token_provider(DefaultAzureCredential(), _SCOPE)
