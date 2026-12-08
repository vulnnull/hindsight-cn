"""A bank whose first write is a page folder still gets the server's default bank template.

An operator sets HINDSIGHT_API_DEFAULT_BANK_TEMPLATE so every new bank starts with their
settings. A coding agent's first act in a new repository can be to file a page folder
("Initiatives") before any memory is retained. That folder creates the bank, and every later
write sees the bank as existing, so if the folder skipped the template nothing ever applied it
(#7279). The seam is the folder meeting the template; a retain afterwards must not be what
repairs it.
"""

from __future__ import annotations

import json
import uuid

import pytest
from hindsight_client import Hindsight

from hindsight_system_tests import start_hindsight_server

pytestmark = pytest.mark.asyncio

TEMPLATE = {"version": "1", "bank": {"retain_chunk_size": 1024, "reflect_mission": "Track this repository."}}


async def test_a_folder_first_bank_gets_the_default_template(stub_server, tmp_path):
    server = start_hindsight_server(
        stub_url=stub_server.url,
        log_path=tmp_path / "server.log",
        extra_env={"HINDSIGHT_API_DEFAULT_BANK_TEMPLATE": json.dumps(TEMPLATE)},
    )
    client = Hindsight(base_url=server.url)
    bank = f"folder-first-{uuid.uuid4().hex[:8]}"
    try:
        folder = await client.acreate_page_folder(bank_id=bank, name="Initiatives")
        assert folder.name == "Initiatives"

        config = await client.aget_bank_config(bank)
        assert config["overrides"] == TEMPLATE["bank"]
    finally:
        await client.aclose()
        server.stop()
