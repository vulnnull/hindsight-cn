"""`scan` retain chunking: parsing, splitting a conversation into pieces of work, and the piece texts it hands extraction."""

import dataclasses
import json
from types import SimpleNamespace

import pytest

from hindsight_api.engine.retain import scan


def _session(n: int) -> str:
    return "\n".join(
        json.dumps({"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"}) for i in range(n)
    )


def test_parse_turns_drops_repeated_boilerplate_after_first_and_keeps_timestamps():
    rules = "RULES: reply in JSON"
    content = "\n".join(json.dumps({"role": "user", "content": f"q{i}\n{rules}"}) for i in range(6))
    turns = scan.parse_turns(scan.turn_lines(content))
    assert [t.text for t in turns][:2] == [f"q0\n{rules}", "q1"]
    dated = scan.parse_turns([json.dumps({"role": "user", "content": "hi", "timestamp": "2023-05-08T13:56:00Z"})])
    assert dated[0].at == "2023-05-08T13:56:00Z" and "2023-05-08T13:56" in scan.outline(dated)


def test_pieces_cover_every_turn_once_and_join_tiny_tails():
    turns = scan.parse_turns(scan.turn_lines(_session(12)))
    # a start at 10 leaves a 2-turn tail (a verdict cut off its task): it joins the piece before
    assert scan.pieces_from_starts(turns, [0, 5, 10, 99, -1]) == [list(range(0, 5)), list(range(5, 12))]
    # a header turn split off alone joins the piece after it
    assert scan.pieces_from_starts(turns, [1]) == [list(range(0, 12))]
    # a short piece in the middle joins the piece before it
    assert scan.pieces_from_starts(turns, [4, 6]) == [list(range(0, 6)), list(range(6, 12))]


@pytest.mark.asyncio
async def test_piece_texts_keep_the_documents_own_lines():
    content = "\n".join(
        json.dumps({"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}", "timestamp": f"t{i}"})
        for i in range(12)
    )

    async def ask(prompt, model, scope):
        return scan.Split(starts=[0, 6])

    pieces = await scan.piece_texts(content, ask)
    lines = content.splitlines()
    assert pieces == ["\n".join(lines[:6]), "\n".join(lines[6:])]
    assert await scan.piece_texts("plain prose", ask) == ["plain prose"]


def test_a_conversation_is_json_lines_or_a_json_array_of_turns_and_anything_else_is_prose():
    turns = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    assert scan.is_conversation("\n".join(json.dumps(t) for t in turns))
    assert scan.turn_lines(json.dumps(turns)) == [json.dumps(t) for t in turns]
    for prose in ["plain prose", "[1, 2]", "[]", '{"role": "user"}', "[not json", ""]:
        assert not scan.is_conversation(prose), prose


def _config(chunking: str = "scan", mode: str = "concise", batch: bool = False) -> SimpleNamespace:
    return SimpleNamespace(retain_chunking=chunking, retain_extraction_mode=mode, retain_batch_enabled=batch)


def test_only_a_conversation_on_a_scan_bank_is_kept_whole():
    assert scan.reads_whole_document(_config(), _session(4))
    assert not scan.reads_whole_document(_config(), "plain prose")
    assert not scan.reads_whole_document(_config("fixed"), _session(4))


def test_chunks_mode_and_batch_extraction_keep_fixed_chunking_on_a_scan_bank():
    """Neither runs scan's per-piece extraction, so the orchestrator must not store the conversation whole either:
    the extractor would slice it and its chunk indexes would collide with the one stored chunk."""
    assert not scan.scan_applies(_config(mode="chunks"))
    assert not scan.scan_applies(_config(batch=True))
    assert not scan.reads_whole_document(_config(mode="chunks"), _session(4))
    assert not scan.reads_whole_document(_config(batch=True), _session(4))


@pytest.mark.asyncio
async def test_a_long_session_is_split_in_bounded_windows_with_global_turn_ids():
    n = scan.OUTLINE_WINDOW_TURNS * 2 + 500
    turns = scan.parse_turns(scan.turn_lines(_session(n)))
    prompts = []

    async def ask(prompt, model, scope):
        prompts.append(prompt)
        first = int(prompt.split("\n#", 1)[1].split(" ", 1)[0])  # the window's first turn id
        return scan.Split(starts=[first + 10])

    pieces = await scan.split_pieces(turns, ask)
    assert len(prompts) == 3
    assert all(p.count("\n#") <= scan.OUTLINE_WINDOW_TURNS for p in prompts)
    assert [p[0] for p in pieces] == [0, 10, 1000, 1010, 2000, 2010]
    assert sum(len(p) for p in pieces) == n


@pytest.mark.asyncio
async def test_scan_extraction_reads_each_piece_whole_and_maps_its_facts_back(monkeypatch):
    """Each conversation piece is one extraction input; prose passes through; facts and chunks point at their item.
    A split reply that misses the schema is asked again rather than failing the retain."""
    from hindsight_api.config import _get_raw_config
    from hindsight_api.engine.response_models import LLMCallResult, TokenUsage
    from hindsight_api.engine.retain import fact_extraction
    from hindsight_api.engine.retain.types import ExtractedFact, ExtractionResult, RetainContent

    replies = iter([{}, {"starts": [0, 6]}])  # a model that first answers `{}`

    class LLM:
        async def call(self, **kwargs):
            return LLMCallResult(
                content=kwargs["response_format"].model_validate(next(replies)),
                usage=TokenUsage(input_tokens=10, output_tokens=1, total_tokens=11),
            )

    seen = {}

    async def extract(pieces, llm_config, config, **kwargs):
        seen["pieces"] = [p.content for p in pieces]
        seen["chunking"] = (config.retain_chunking, config.retain_chunk_size)
        facts = [ExtractedFact(fact_text=f"fact {i}", fact_type="world", content_index=i) for i in range(len(pieces))]
        return ExtractionResult(facts, [], TokenUsage(input_tokens=100, output_tokens=5, total_tokens=105))

    monkeypatch.setattr(fact_extraction, "extract_facts_from_contents", extract)
    conversation = _session(12)
    contents = [RetainContent(content=conversation), RetainContent(content="plain prose")]
    config = dataclasses.replace(_get_raw_config(), retain_chunking="scan")

    result = await fact_extraction._extract_facts_scan(contents, LLM(), config)

    lines = conversation.splitlines()
    assert seen["pieces"] == ["\n".join(lines[:6]), "\n".join(lines[6:]), "plain prose"]
    assert seen["chunking"] == ("fixed", scan.PIECE_CHAR_CAP)
    assert [(f.content_index, f.chunk_index) for f in result.facts] == [(0, 0), (0, 0), (1, 1)]
    assert [(c.chunk_text, c.fact_count) for c in result.chunks] == [(conversation, 2), ("plain prose", 1)]
    assert result.usage.total_tokens == 105 + 11  # the one split call that answered, plus extraction


@pytest.mark.asyncio
async def test_a_scan_bank_never_slices_a_conversation_into_sub_batches():
    """A big retain is sliced into sub-batches unless scan chunking must read one of its items whole: a scan bank
    in chunks mode or with batch extraction slices it like any other."""
    from hindsight_api.engine.memory_engine import MemoryEngine

    def engine(config: SimpleNamespace):
        async def resolve(bank_id, request_context, strategy):
            return config

        return SimpleNamespace(_resolve_retain_config=resolve)

    talk = [{"content": "plain prose"}, {"content": _session(6)}]
    prose = [{"content": "plain prose"}]
    assert await MemoryEngine._reads_a_whole_document(engine(_config()), "b", None, None, talk)
    assert not await MemoryEngine._reads_a_whole_document(engine(_config("fixed")), "b", None, None, talk)
    assert not await MemoryEngine._reads_a_whole_document(engine(_config(mode="chunks")), "b", None, None, talk)
    assert not await MemoryEngine._reads_a_whole_document(engine(_config(batch=True)), "b", None, None, talk)
    assert not await MemoryEngine._reads_a_whole_document(engine(_config()), "b", None, None, prose)


@pytest.mark.asyncio
async def test_a_session_too_short_to_split_still_keeps_pieces_under_the_cap():
    big = "x" * (scan.PIECE_CHAR_CAP // 2 + 1)
    content = "\n".join(json.dumps({"role": "user", "content": big}) for _ in range(4))

    async def ask(prompt, model, scope):
        raise AssertionError("a session this short is not sent to the split call")

    pieces = await scan.split_pieces(scan.parse_turns(scan.turn_lines(content)), ask)
    assert pieces == [[0], [1], [2], [3]]


@pytest.mark.asyncio
async def test_an_append_is_shown_the_earlier_turns_it_goes_back_to_even_when_not_contiguous():
    """A topic that comes back unnamed after others ("the earlier thing") is never in the neighbouring chunk: the
    relate call picks its turns from anywhere in the stored conversation, and they come back in order."""
    earlier = [
        {"role": "user", "content": "test_login_redirect is flaky in CI."},
        {"role": "assistant", "content": "Freeze the clock with freezegun."},
        *({"role": "user", "content": f"migration detail {i}"} for i in range(6)),
    ]
    tail = [{"role": "user", "content": "btw the earlier thing still fails with the clock frozen."}]
    seen: list[str] = []

    async def ask(prompt, model, scope):
        assert scope == "retain_scan_relate" and model is scan.Related
        seen.append(prompt)
        return scan.Related(turns=[1, 0, 1, 99])  # most needed first, a repeat, an id out of range

    context = await scan.related_context(json.dumps(earlier + tail), json.dumps(tail), ask)
    lines = context.splitlines()
    assert lines[1:] == [
        "#0 user: test_login_redirect is flaky in CI.",
        "#1 assistant: Freeze the clock with freezegun.",
    ]
    # The new turn is what the call reads in full, and it is never offered back as an earlier turn.
    assert "btw the earlier thing" in seen[0].split("NEW TURNS:")[1]
    assert "btw the earlier thing" not in seen[0].split("NEW TURNS:")[0]


@pytest.mark.asyncio
async def test_related_context_is_capped_and_empty_when_nothing_is_picked(monkeypatch):
    monkeypatch.setattr(scan, "RELATED_CONTEXT_CHARS", 50)
    earlier = json.dumps([{"role": "user", "content": "x" * 40}, {"role": "user", "content": "y" * 40}])
    new = json.dumps([{"role": "user", "content": "and then?"}])

    async def pick_both(prompt, model, scope):
        return scan.Related(turns=[1, 0])

    async def pick_none(prompt, model, scope):
        return scan.Related(turns=[])

    assert "y" * 40 in await scan.related_context(earlier, new, pick_both)
    assert "x" * 40 not in await scan.related_context(earlier, new, pick_both)  # over the cap
    assert await scan.related_context(earlier, new, pick_none) == ""
    assert await scan.related_context("plain prose", new, pick_both) == ""
