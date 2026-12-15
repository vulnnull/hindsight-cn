"""An observation is labelled only with entities from sources inside its own scope (#7380).

A private fact can be consolidated into a wider scope through an explicit
``observation_scopes`` list. The bank's mission keeps the private name out of the
observation text, but the observation used to inherit every entity of every source,
so the name came back as an entity label: in the scope's observation tree (folder
titles, ``about``), on recall results, in the memory view and in the scope's entity
list. A source now lends its entities only when its tags contain the observation's or
are contained by them — so a superset-tagged source, as ``per_tag`` writes, still does
(the subset case, the default pass, is ``test_entity_tag_filter.py``'s observation).

No LLM: the observations are seeded with the shape consolidation writes.
"""

import uuid

import pytest
import pytest_asyncio

from hindsight_api import MemoryEngine, RequestContext
from hindsight_api.engine.retain import embedding_utils

# Seeds `memory_units` + `unit_entities` rows directly (an explicit scope that names a tag
# the source lacks needs a consolidation LLM call otherwise). A MEMORIES extension owns those
# rows in its own store, so the seed would land nowhere the code under test reads.
pytestmark = pytest.mark.memory_backend_incompatible

RC = RequestContext(tenant_id="default")
COMPANY = ["audience:company"]
OBS_TEXTS = [
    "Marta is away on Monday; Paolo covers orders.",
    "Marta is away on Tuesday; Paolo covers supplier calls.",
]


def _vec(emb: list[float]) -> str:
    return "[" + ",".join(str(v) for v in emb) + "]"


@pytest_asyncio.fixture
async def scoped(memory_no_llm_verify: MemoryEngine):
    """Two company observations, each citing a company fact (Marta, Paolo) and a private one (Dr. Bianchi)."""
    engine = memory_no_llm_verify
    bank_id = f"test-obs-entity-scope-{uuid.uuid4().hex[:8]}"
    await engine.ensure_bank_profile(bank_id, request_context=RC)
    texts = ["Marta's leave is covered by Paolo", "Marta sees Dr. Bianchi on Mondays", *OBS_TEXTS]
    embs = await embedding_utils.generate_embeddings_batch(engine.embeddings, texts)
    company_fact, private_fact = str(uuid.uuid4()), str(uuid.uuid4())

    pool = await engine._get_pool()
    async with pool.acquire() as conn:
        names = {}
        for name in ("Marta", "Paolo", "Dr. Bianchi"):
            names[name] = await conn.fetchval(
                "INSERT INTO entities (bank_id, canonical_name, mention_count) VALUES ($1, $2, 1) RETURNING id",
                bank_id,
                name,
            )
        # The company fact carries a tag beyond the scope's: a narrower source inside the scope.
        for fid, text, tags, emb, ents in (
            (company_fact, texts[0], [*COMPANY, "user:marta"], embs[0], ["Marta", "Paolo"]),
            (private_fact, texts[1], ["audience:private"], embs[1], ["Marta", "Dr. Bianchi"]),
        ):
            await conn.execute(
                "INSERT INTO memory_units (id, bank_id, text, fact_type, embedding, event_date, tags) "
                "VALUES ($1, $2, $3, 'world', $4::vector, now(), $5)",
                fid,
                bank_id,
                text,
                _vec(emb),
                tags,
            )
            for name in ents:
                await conn.execute("INSERT INTO unit_entities (unit_id, entity_id) VALUES ($1, $2)", fid, names[name])
        obs_ids = [str(uuid.uuid4()) for _ in OBS_TEXTS]
        for oid, text, emb in zip(obs_ids, OBS_TEXTS, embs[2:], strict=True):
            await conn.execute(
                "INSERT INTO memory_units (id, bank_id, text, fact_type, embedding, event_date, tags, "
                "source_memory_ids, proof_count) "
                "VALUES ($1, $2, $3, 'observation', $4::vector, now(), $5, $6::uuid[], 2)",
                oid,
                bank_id,
                text,
                _vec(emb),
                COMPANY,
                [company_fact, private_fact],
            )

    yield engine, bank_id, obs_ids
    await engine.delete_bank(bank_id, request_context=RC)


def _tree_observations(folder) -> list:
    return [o for f in folder.files for o in f.observations] + [
        o for sub in folder.folders for o in _tree_observations(sub)
    ]


def _tree_labels(folder) -> set[str]:
    labels = {name for f in folder.files for name in f.about}
    return labels.union(*(_tree_labels(sub) for sub in folder.folders))


@pytest.mark.asyncio
async def test_the_scope_tree_names_no_entity_only_a_private_source_carries(scoped):
    engine, bank_id, obs_ids = scoped

    tree = await engine.get_observation_tree(bank_id, tags=COMPANY, request_context=RC)

    # A folder's index lists its best-supported observations again, so one can appear twice.
    observations = {o.id: o for o in _tree_observations(tree)}
    assert sorted(observations) == sorted(obs_ids)
    for o in observations.values():
        assert sorted(o.entities) == ["Marta", "Paolo"]
    assert "Dr. Bianchi" not in _tree_labels(tree)


@pytest.mark.asyncio
async def test_recall_and_the_memory_view_carry_only_in_scope_entities(scoped):
    engine, bank_id, obs_ids = scoped

    result = await engine.recall_async(
        bank_id=bank_id,
        query="Marta away Paolo covers",
        fact_type=["observation"],
        tags=COMPANY,
        include_entities=True,
        max_entity_tokens=2000,
        request_context=RC,
    )
    assert sorted(str(r.id) for r in result.results) == sorted(obs_ids)
    for r in result.results:
        assert sorted(r.entities or []) == ["Marta", "Paolo"]
    assert result.entities is not None
    assert sorted(result.entities) == ["Marta", "Paolo"]

    for oid in obs_ids:
        unit = await engine.get_memory_unit(bank_id=bank_id, memory_id=oid, request_context=RC)
        assert unit is not None
        assert unit["entities"] == ["Marta", "Paolo"]


@pytest.mark.asyncio
async def test_the_graph_view_carries_only_in_scope_entities(scoped):
    engine, bank_id, obs_ids = scoped

    graph = await engine.get_graph_data(bank_id, "observation", tags=COMPANY, request_context=RC)

    rows = {r["id"]: sorted(r["entities"].split(", ")) for r in graph["table_rows"]}
    assert rows == {oid: ["Marta", "Paolo"] for oid in obs_ids}
    assert not any("Bianchi" in n["data"]["entities"] for n in graph["nodes"])


@pytest.mark.asyncio
async def test_the_scope_entity_list_holds_no_entity_only_a_private_source_carries(scoped):
    engine, bank_id, _ = scoped

    listing = await engine.list_entities(bank_id, tags=COMPANY, tags_match="all_strict", request_context=RC)

    # Marta: the company fact plus both observations (through the company fact only).
    assert {e["canonical_name"]: e["mention_count"] for e in listing["items"]} == {"Marta": 3, "Paolo": 3}
