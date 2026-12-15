"""Callers can supply the transport the generated client sends with (#6498).

The reporter ran one low-level ``ApiClient`` per event loop with the bearer token passed per
call, and swapped the private ``rest_client`` attribute for an httpx-backed object so no aiohttp
session was left unclosed on loops they don't own. These tests replay that usage through the
public ``rest_client=`` parameter.
"""

import json
from typing import Any

from hindsight_client import Hindsight
from hindsight_client_api import ApiClient, Configuration
from hindsight_client_api.api.banks_api import BanksApi
from hindsight_client_api.rest import RESTClientObject


class _Response:
    """Shaped like ``rest.RESTResponse``, as the reporter's httpx adapter returns."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.reason = "OK"
        self.data = body
        self._headers = {"content-type": "application/json"}

    async def read(self) -> bytes:
        return self.data

    def getheader(self, name: str, default: str | None = None) -> str | None:
        return self._headers.get(name.lower(), default)

    def getheaders(self) -> dict[str, str]:
        return self._headers


class _CallerTransport:
    """Stands in for the reporter's httpx2 client: honours ``request()``/``close()``."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: Any = None,
        post_params: Any = None,
        _request_timeout: Any = None,
    ) -> _Response:
        self.requests.append((method, url, dict(headers or {})))
        page = {"banks": [], "total": 0, "limit": 100, "offset": 0}
        return _Response(200, json.dumps(page).encode())

    async def close(self) -> None:
        self.closed = True


async def test_generated_api_sends_through_caller_transport_and_leaves_it_open() -> None:
    transport = _CallerTransport()
    # The reporter's setup, minus the private-attribute swap.
    async with ApiClient(Configuration(host="http://hindsight.test"), rest_client=transport) as api_client:
        assert api_client.rest_client is transport
        page = await BanksApi(api_client).list_banks(_headers={"Authorization": "Bearer per-call-token"})

    assert page.total == 0
    [(method, url, headers)] = transport.requests
    assert (method, url) == ("GET", "http://hindsight.test/v1/default/banks")
    assert headers["Authorization"] == "Bearer per-call-token"
    # Leaving the context closed the ApiClient, but the transport is the caller's.
    assert transport.closed is False


async def test_library_created_rest_client_is_still_closed() -> None:
    api_client = ApiClient(Configuration(host="http://hindsight.test"))
    assert isinstance(api_client.rest_client, RESTClientObject)
    # Open the lazy aiohttp session so there is something to close.
    session = api_client.rest_client.pool_manager

    await api_client.close()

    assert session.closed


async def test_hindsight_wrapper_forwards_rest_client_and_leaves_it_open() -> None:
    transport = _CallerTransport()
    client = Hindsight(base_url="http://hindsight.test", api_key="k", rest_client=transport)

    await client.banks.list_banks()
    await client.aclose()

    [(_, url, headers)] = transport.requests
    assert url == "http://hindsight.test/v1/default/banks"
    assert headers["Authorization"] == "Bearer k"
    assert transport.closed is False


async def test_hindsight_wrapper_default_uses_and_closes_built_in_client() -> None:
    client = Hindsight(base_url="http://hindsight.test")
    rest_client = client._api_client.rest_client
    assert isinstance(rest_client, RESTClientObject)
    session = rest_client.pool_manager

    await client.aclose()

    assert session.closed
