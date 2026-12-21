"""A LoCoMo conversation retained the way a chat agent retains it: one append per turn.

The append cost problem in #7736 only shows when a document grows a turn at a time.
A one-shot retain of the same conversation hides it. This replays a LoCoMo conversation
the way the Hermes plugin does with ``retain_every_n_turns=1``: every reply is appended to the
document straight away, with nothing batched. Each arm is one bank, so arms can be compared:

* ``fixed`` / ``scan``: the bank's ``retain_chunking``, appended a turn at a time;
* ``fixed-oneshot`` / ``scan-oneshot``: the same text in ONE retain per session, the
  quality and cost ceiling the appends are measured against;
* ``sessions-<chunking>``: every reply posted to the Sessions API, which saves every few turns.

``--threads`` replays the interleaved-topic conversations in ``fixtures/append-threads`` and judges checks on the
stored facts; ``--clbench`` replays a CL-Bench agent session and scores the scan launch's strict text checks.

Per append it records the wall time and the LLM calls and tokens that append cost, read back from
the server's own trace of the document. At the end it asks every LoCoMo question whose evidence was
retained: one recall each, then the judge decides whether the recalled memories hold the gold answer.
That is how much of the answer retrieval can reach, not AMB's answer score. The full benchmark number
stays with AMB (``run-amb``).

The conversation is read from AMB's checkout, never copied here: AMB owns LoCoMo (see ``amb.py``).

    uv run python -m hindsight_system_evals.append_turns --arms fixed scan --sessions 3
    uv run python -m hindsight_system_evals.append_turns --arms scan scan-oneshot --doc-per session \\
        --output /tmp/append.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gzip
import json
import re
import statistics
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from hindsight_client import Hindsight
from hindsight_client_api.api.documents_api import DocumentsApi
from hindsight_client_api.api.llm_traces_api import LLMTracesApi
from hindsight_client_api.api.sessions_api import SessionsApi
from hindsight_client_api.exceptions import NotFoundException
from hindsight_client_api.models.session_append_request import SessionAppendRequest
from hindsight_client_api.models.session_message import SessionMessage
from hindsight_client_api.models.session_options import SessionOptions

from hindsight_system_evals.amb import AMB_REF_FILE, DEFAULT_CHECKOUT, ensure_checkout
from hindsight_system_evals.judge import evaluate
from hindsight_system_evals.retain_capabilities import stored_facts
from hindsight_system_evals.target import eval_target
from hindsight_system_evals.waiting import wait_until_settled

#: ``<chunking>``: one append per reply; ``-oneshot``: one retain per session; ``sessions-<chunking>``: turns sent
#: through the Sessions API, which saves them into the document every few turns (10 by default) and when idle.
ARMS = ("fixed", "scan", "fixed-oneshot", "scan-oneshot", "sessions-scan", "sessions-fixed")
#: USD per million tokens, input and output; set from --price-in / --price-out.
PRICE = {"in": 0.10, "out": 0.40}
THREADS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "append-threads"


@dataclass(frozen=True)
class Message:
    speaker: str
    text: str


@dataclass(frozen=True)
class Session:
    id: str
    timestamp: str
    messages: list[Message]


@dataclass(frozen=True)
class Question:
    id: str
    query: str
    gold: list[str]
    category: str
    query_timestamp: str
    gold_sessions: frozenset[str]  # the sessions holding its evidence


@dataclass(frozen=True)
class Check:
    """A claim about the stored facts. A trap is a mistake: it passes when the judge does NOT find it."""

    id: str
    criterion: str
    trap: bool = False


@dataclass(frozen=True)
class Threads:
    """A conversation whose topics interleave and come back unnamed, and what its facts must say."""

    id: str
    session: Session
    checks: list[Check]


def load_threads(name: str) -> Threads:
    path = Path(name) if name.endswith(".json") else THREADS_DIR / f"{name}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    messages = [Message(t["role"], t["content"]) for t in raw["turns"]]
    return Threads(
        raw["id"],
        Session(raw["id"], raw["timestamp"], messages),
        [Check(c["id"], c["criterion"], c.get("trap", False)) for c in raw["checks"]],
    )


@dataclass(frozen=True)
class ClbenchQuestion:
    """One CL-Bench question as the transcript tells it."""

    n: int
    ok: bool  # the agent's answer was judged correct
    answer: str
    correct: str
    idents: list[str]  # table/column names in the agent's final query


@dataclass(frozen=True)
class ClbenchScore:
    outcome: int  # questions with a memory holding the agent's answer and the correct value
    joined: int  # ...and, in that same memory, a table or column from the agent's final query
    joined_wrong_only: int
    wrong: int


@dataclass(frozen=True)
class Graded:
    question: Question
    ok: bool
    reasoning: str


@dataclass
class AppendRow:
    """One retain call: the document it grew, and what that one call cost."""

    step: int
    document_id: str
    doc_chars: int
    wall_s: float
    calls: int
    input_tokens: int
    output_tokens: int
    calls_by_scope: dict[str, int]


@dataclass
class ArmResult:
    arm: str
    bank_id: str
    appends: list[AppendRow] = field(default_factory=list)
    memories: int = 0
    answered: int = 0
    questions: int = 0
    by_category: dict[str, list[int]] = field(default_factory=dict)  # category -> [answered, total]
    misses: list[str] = field(default_factory=list)
    facts_text: str = ""  # the stored facts a threads run was judged on
    turns: int = 0  # reply pairs in the conversation
    wall_total_s: float = 0.0  # first write to the last memory stored
    #: what the client waits per reply: the append's latency (a retain, or a Sessions API post)
    wait_s: list[float] = field(default_factory=list)
    clbench: ClbenchScore | None = None  # the strict checks, on a CL-Bench run

    def totals(self) -> dict[str, float]:
        tin = sum(a.input_tokens for a in self.appends)
        tout = sum(a.output_tokens for a in self.appends)
        return {
            "wall_s": round(self.wall_total_s or sum(a.wall_s for a in self.appends), 1),
            "calls": sum(a.calls for a in self.appends),
            "input_tokens": tin,
            "output_tokens": tout,
            "cost_usd": round((tin * PRICE["in"] + tout * PRICE["out"]) / 1e6, 4),
            "wait_p50_s": round(statistics.median(self.wait_s), 2) if self.wait_s else 0.0,
            "wait_max_s": round(max(self.wait_s), 2) if self.wait_s else 0.0,
        }


def load_conversation(conv: str, checkout: Path) -> tuple[list[Session], list[Question]]:
    data = checkout / "data" / "locomo" / "locomo10"
    docs = [d for d in json.load(gzip.open(data / "documents.json.gz")) if d["user_id"] == conv]
    if not docs:
        raise SystemExit(f"no LoCoMo conversation {conv!r} in {data}")
    sessions = []
    for d in sorted(docs, key=lambda d: int(d["id"].rsplit("_", 1)[1])):
        messages = []
        for m in json.loads(d["content"]):
            # LoCoMo turns are {speaker, text}; a shared photo is only its caption.
            text = m.get("text", "")
            if caption := m.get("blip_caption"):
                text = f"{text} [shares a photo: {caption}]".strip()
            if not (m.get("speaker") and text):
                raise ValueError(f"empty LoCoMo turn in {d['id']}: {m}")  # an empty sender scores nothing
            messages.append(Message(m["speaker"], text))
        sessions.append(Session(d["id"], d["timestamp"], messages))
    questions = [
        Question(
            q["id"],
            q["query"],
            q["gold_answers"],
            q["meta"]["category"],
            q["meta"]["query_timestamp"],
            frozenset(q["gold_ids"]),
        )
        for q in json.load(gzip.open(data / "queries.json.gz"))
        if q["user_id"] == conv
    ]
    return sessions, questions


def _turns(messages: list[Message], timestamp: str) -> str:
    return json.dumps(
        [{"role": m.speaker, "content": m.text, "timestamp": timestamp} for m in messages], ensure_ascii=False
    )


async def _doc_calls(api: LLMTracesApi, bank_id: str, document_id: str) -> list:
    items, offset = [], 0
    while True:
        page = await api.list_llm_requests(bank_id, document_id=document_id, call_type="llm", limit=500, offset=offset)
        items += page.items
        offset += len(page.items)
        if not page.items or offset >= page.total:
            return items


async def run_arm(
    client: Hindsight, arm: str, sessions: list[Session], doc_per: str, turns_per_append: int
) -> ArmResult:
    if arm.startswith("sessions-"):
        return await run_sessions_arm(client, arm, sessions)
    chunking, _, oneshot = arm.partition("-")
    bank = f"append-{arm}-{uuid.uuid4().hex[:6]}"
    await client.acreate_bank(bank)
    # Retain only: no observations or consolidation calling the model on the same document.
    await client.aupdate_bank_config(
        bank, retain_chunking=chunking, enable_observations=False, enable_auto_consolidation=False
    )
    api = LLMTracesApi(client._api_client)
    result = ArmResult(arm, bank)
    seen: dict[str, int] = Counter()  # document -> calls already attributed
    doc_chars: Counter[str] = Counter()
    conv = sessions[0].id.rsplit("_session_", 1)[0]
    result.turns = sum(len(s.messages) for s in sessions) // 2
    began = time.monotonic()
    for session in sessions:
        doc = session.id if doc_per == "session" else conv
        # Each append carries the turns since the last one: a reply and the message it answers.
        step = len(session.messages) if oneshot else max(1, 2 * turns_per_append)
        for i in range(0, len(session.messages), step):
            body = _turns(session.messages[i : i + step], session.timestamp)
            doc_chars[doc] += len(body)
            started = time.monotonic()
            await client.aretain(
                bank, body, timestamp=session.timestamp, document_id=doc, update_mode="append", retain_async=False
            )
            wall = time.monotonic() - started
            result.wait_s.append(wall)
            calls = await _doc_calls(api, bank, doc)
            new = sorted(calls, key=lambda c: c.started_at or "")[seen[doc] :]
            seen[doc] = len(calls)
            row = AppendRow(
                step=len(result.appends) + 1,
                document_id=doc,
                doc_chars=doc_chars[doc],
                wall_s=round(wall, 2),
                calls=len(new),
                input_tokens=sum(c.input_tokens or 0 for c in new),
                output_tokens=sum(c.output_tokens or 0 for c in new),
                calls_by_scope=dict(Counter(c.scope or "?" for c in new)),
            )
            result.appends.append(row)
            print(
                f"  [{arm}] #{row.step:>3} {doc} {row.doc_chars:>7}c {row.wall_s:>6.1f}s "
                f"{row.calls:>3} calls {row.input_tokens:>7} in {row.output_tokens:>6} out {row.calls_by_scope}",
                flush=True,
            )
    result.wall_total_s = round(time.monotonic() - began, 1)
    result.memories = (await client.alist_memories(bank, limit=1)).total
    return result


async def run_sessions_arm(client: Hindsight, arm: str, sessions: list[Session], save_every: int = 10) -> ArmResult:
    """Every reply posted to the Sessions API as it happens. The server saves the turns into the session's document
    every few turn ends and when the session goes idle, so the client never waits for extraction. Per-save cost is
    read back from the document's trace, one row per save."""
    chunking = arm.removeprefix("sessions-")
    bank = f"append-{arm}-{uuid.uuid4().hex[:6]}"
    await client.acreate_bank(bank)
    await client.aupdate_bank_config(
        bank, retain_chunking=chunking, enable_observations=False, enable_auto_consolidation=False
    )
    api = SessionsApi(client._api_client)
    session_id = f"s-{uuid.uuid4().hex[:8]}"
    speakers = list(dict.fromkeys(m.speaker for s in sessions for m in s.messages))
    # The Sessions API takes chat roles; named speakers (LoCoMo) become user/assistant, named in the context.
    roles = (
        {sp: sp for sp in speakers}
        if set(speakers) <= {"user", "assistant"}
        else dict(zip(speakers, ("user", "assistant")))
    )
    context = (
        None
        if roles.get(speakers[0]) == speakers[0]
        else f"A conversation between {speakers[0]} (the user role) and {speakers[1]} (the assistant role)."
    )
    result = ArmResult(arm, bank, turns=sum(len(s.messages) for s in sessions) // 2)
    began = time.monotonic()
    n = 0
    pending: list[SessionMessage] = []
    for session in sessions:
        for m in session.messages:
            # from_dict: the generated model wraps `content` in a one-of type a plain string does not construct.
            pending.append(
                SessionMessage.from_dict(
                    {
                        "id": f"m{n}",
                        "role": roles.get(m.speaker, "user"),
                        "content": m.text,
                        "timestamp": session.timestamp,
                    }
                )
            )
            n += 1
            if roles.get(m.speaker) != "assistant":
                continue
            # The first post creates the session, saving into its document.
            options = SessionOptions(document=True, context=context) if n == len(pending) else None
            started = time.monotonic()
            await api.append_session(
                bank, session_id, SessionAppendRequest(messages=pending, turn_end=True, session=options)
            )
            result.wait_s.append(time.monotonic() - started)
            pending = []
            if len(result.wait_s) % save_every == 0:
                # A real chat leaves minutes between turns, so a save finishes before the next one starts. Posted
                # back to back, queued saves fold into one and the arm turns into a one-shot retain.
                await wait_until_settled(client, bank, timeout=3600)
    if pending:
        await api.append_session(bank, session_id, SessionAppendRequest(messages=pending, turn_end=True))
    # The last turns are saved when the session goes idle: wait until the document holds the last message.
    doc = f"session:{session_id}"
    last = sessions[-1].messages[-1].text[:200]
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        await wait_until_settled(client, bank, timeout=3600)
        # The document does not exist until the first save lands: a 404 means "not yet".
        with contextlib.suppress(NotFoundException):
            text = (await DocumentsApi(client._api_client).get_document(bank, doc)).original_text or ""
            if last in text or json.dumps(last)[1:-1] in text:
                break
        await asyncio.sleep(5)
    result.wall_total_s = round(time.monotonic() - began, 1)
    calls = await _doc_calls(LLMTracesApi(client._api_client), bank, doc)
    by_trace: dict[str, list] = {}
    for c in sorted(calls, key=lambda c: c.started_at or ""):
        by_trace.setdefault(c.trace_id or c.id, []).append(c)
    for i, group in enumerate(by_trace.values(), start=1):
        result.appends.append(
            AppendRow(
                step=i,
                document_id=doc,
                doc_chars=0,
                wall_s=round(sum((c.duration_ms or 0) for c in group) / 1000, 2),
                calls=len(group),
                input_tokens=sum(c.input_tokens or 0 for c in group),
                output_tokens=sum(c.output_tokens or 0 for c in group),
                calls_by_scope=dict(Counter(c.scope or "?" for c in group)),
            )
        )
    result.memories = (await client.alist_memories(bank, limit=1)).total
    return result


async def all_facts(client: Hindsight, bank_id: str) -> list[str]:
    texts, offset = [], 0
    while True:
        page = await client.alist_memories(bank_id, limit=500, offset=offset)
        texts += [i.text or "" for i in page.items if i.fact_type in ("world", "experience")]
        offset += len(page.items)
        if not page.items or offset >= page.total:
            return texts


def load_clbench(path: Path) -> Session:
    """A CL-Bench agent session (JSONL turns of role/content), as the scan chunking launch measured it."""
    turns = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return Session("clbench", "2026-12-01T00:00:00+00:00", [Message(t["role"], t["content"]) for t in turns])


def clbench_questions(messages: list[Message]) -> list[ClbenchQuestion]:
    """The session's questions, read from the transcript: the agent's answer, the verdict, the correct value and the
    table/column names of the agent's final query. Same reading as the launch's measurement (clb-rebuild rlm.py)."""
    starts: dict[int, int] = {}
    questions: dict[int, ClbenchQuestion] = {}
    for i, m in enumerate(messages):
        if m.speaker != "user":
            continue
        for n in re.findall(r"Question (\d+)/\d+", m.text):
            starts.setdefault(int(n), i)
        hit = re.search(r"That question is over\. Result: Question (\d+): (CORRECT|INCORRECT)", m.text)
        if not hit or int(hit.group(1)) not in starts or int(hit.group(1)) in questions:
            continue
        n = int(hit.group(1))
        answer = re.search(r"Your answer: (.*)", m.text)
        correct = re.search(r"Correct answer: (.*)", m.text)
        given = answer.group(1).strip() if answer else ""
        last = [x.text for x in messages[starts[n] : i] if x.speaker == "assistant" and '"QUERY"' in x.text]
        questions[n] = ClbenchQuestion(
            n=n,
            ok=hit.group(2) == "CORRECT",
            answer=given,
            correct=correct.group(1).strip() if correct else given,
            idents=sorted(set(re.findall(r"\b[a-z]+_[a-z0-9_]+\b", last[-1]))) if last else [],
        )
    return list(questions.values())


async def score_clbench(client: Hindsight, result: ArmResult, session: Session) -> None:
    """The launch's strict text checks, no judge: *outcome* = one memory holds the agent's answer and the correct
    value; *joined* = that memory also names a table or column from the agent's final query."""
    texts = [t.replace(",", "") for t in await all_facts(client, result.bank_id)]
    qs = clbench_questions(session.messages)

    def has(q: ClbenchQuestion, t: str) -> bool:
        return q.answer.replace(",", "") in t and q.correct.replace(",", "") in t

    outcome = [q for q in qs if any(has(q, t) for t in texts)]
    joined = [q for q in qs if any(has(q, t) and any(i in t for i in q.idents) for t in texts)]
    result.questions = len(qs)
    result.answered = len(joined)
    result.clbench = ClbenchScore(
        outcome=len(outcome),
        joined=len(joined),
        joined_wrong_only=sum(not q.ok for q in joined),
        wrong=sum(not q.ok for q in qs),
    )
    result.by_category = {"joined": [len(joined), len(qs)], "outcome": [len(outcome), len(qs)]}
    # For a miss: the stored facts that hold its answer, to read why method and verdict did not meet.
    result.misses = [
        f"Q{q.n} answer={q.answer} correct={q.correct} idents={q.idents[:4]} :: "
        + " || ".join(t for t in texts if q.correct.replace(",", "") in t)[:1500]
        for q in qs
        if q not in joined
    ]


async def score(client: Hindsight, result: ArmResult, questions: list[Question], concurrency: int = 8) -> None:
    gate = asyncio.Semaphore(concurrency)

    async def one(q: Question) -> Graded:
        async with gate:
            recalled = await client.arecall(result.bank_id, q.query, query_timestamp=q.query_timestamp, budget="mid")
            memories = "\n".join(
                f"- {r.text}" + (f" (occurred {r.occurred_start})" if getattr(r, "occurred_start", None) else "")
                for r in recalled.results
            )
            verdict = await evaluate(
                memories or "(nothing recalled)",
                f"The memories contain the information needed to answer the question with: {' / '.join(map(str, q.gold))}. "
                "Dates may be stated relative to when a memory occurred.",
                context=f"Question: {q.query}",
            )
            return Graded(q, verdict.meets_criteria, verdict.reasoning)

    for g in await asyncio.gather(*(one(q) for q in questions)):
        q, ok, why = g.question, g.ok, g.reasoning
        cat = result.by_category.setdefault(q.category, [0, 0])
        cat[0] += ok
        cat[1] += 1
        result.answered += ok
        result.questions += 1
        if not ok:
            result.misses.append(f"{q.id} [{q.category}] {q.query} -> {q.gold}: {why}")


async def score_checks(client: Hindsight, result: ArmResult, threads: Threads) -> None:
    """Judge each check against every fact the arm stored for this conversation."""
    facts = "\n".join(f"- [{f.fact_type}] {f.text}" for f in await stored_facts(client, result.bank_id))
    verdicts = await asyncio.gather(
        *(evaluate(facts or "(no facts)", c.criterion, context=threads.id, confirm_met=c.trap) for c in threads.checks)
    )
    for c, v in zip(threads.checks, verdicts, strict=True):
        ok = v.meets_criteria != c.trap
        cat = result.by_category.setdefault(threads.id, [0, 0])
        cat[0] += ok
        cat[1] += 1
        result.answered += ok
        result.questions += 1
        if not ok:
            result.misses.append(f"{threads.id}/{c.id}{' (trap)' if c.trap else ''}: {v.reasoning}")
    result.facts_text = facts


def _quartile_input(appends: list[AppendRow]) -> str:
    """Mean input tokens per append in the first and last quarter: flat when appends stay O(turn)."""
    n = max(1, len(appends) // 4)
    first = sum(a.input_tokens for a in appends[:n]) / n
    last = sum(a.input_tokens for a in appends[-n:]) / n
    return f"{first:,.0f} -> {last:,.0f}"


def report(results: list[ArmResult]) -> str:
    lines = [
        f"{'arm':<16} {'turns':>5} {'writes':>6} {'wall s':>8} {'wait/turn p50':>13} {'calls':>6} {'in tok':>10} "
        f"{'out tok':>9} {'cost $':>8} {'in/write 1st->last q':>21} {'memories':>8} {'quality':>9}"
    ]
    for r in results:
        t = r.totals()
        lines.append(
            f"{r.arm:<16} {r.turns:>5} {len(r.appends):>6} {t['wall_s']:>8} {t['wait_p50_s']:>13} {t['calls']:>6} "
            f"{t['input_tokens']:>10,} {t['output_tokens']:>9,} {t['cost_usd']:>8.4f} {_quartile_input(r.appends):>21} "
            f"{r.memories:>8} {r.answered:>4}/{r.questions:<4}"
        )
    for c in sorted({c for r in results for c in r.by_category}):
        lines.append(
            f"  {c:<12} "
            + "  ".join(f"{r.arm}={r.by_category.get(c, [0, 0])[0]}/{r.by_category.get(c, [0, 0])[1]}" for r in results)
        )
    return "\n".join(lines)


async def main_async(args: argparse.Namespace) -> list[ArmResult]:
    results = []
    with eval_target(args.api_url) as target:
        print(f"target: {target.describe()}")
        client = Hindsight(base_url=target.url, api_key=target.api_key, timeout=1800)
        try:
            if args.clbench:
                session = load_clbench(Path(args.clbench))
                print(
                    f"clbench: {len(session.messages)} messages, {len(clbench_questions(session.messages))} questions"
                )
                for arm in args.arms:
                    result = await run_arm(client, arm, [session], "session", args.turns_per_append)
                    await score_clbench(client, result, session)
                    results.append(result)
                    print(report([result]) + f"\n  {result.clbench}", flush=True)
            elif args.threads:
                for threads in map(load_threads, args.threads):
                    print(f"{threads.id}: {len(threads.session.messages)} messages, {len(threads.checks)} checks")
                    for arm in [a for a in args.arms for _ in range(args.repeat)]:
                        result = await run_arm(client, arm, [threads.session], "session", args.turns_per_append)
                        result.arm = f"{arm}:{threads.id}"[:14] if len(args.threads) > 1 else arm
                        await score_checks(client, result, threads)
                        results.append(result)
                        print(report([result]) + "\n" + "\n".join(f"  miss {m}" for m in result.misses), flush=True)
            else:
                checkout = args.checkout
                if not (checkout / "data" / "locomo").exists():  # never move a checkout someone is editing
                    ensure_checkout(checkout, AMB_REF_FILE.read_text().strip(), with_submodules=False)
                sessions, questions = load_conversation(args.conv, checkout)
                sessions = sessions[: args.sessions]
                kept = {s.id for s in sessions}
                questions = [q for q in questions if q.gold_sessions <= kept][: args.questions or None]
                print(f"{args.conv}: {len(sessions)} sessions, {sum(len(s.messages) for s in sessions)} messages")
                for arm in args.arms:
                    result = await run_arm(client, arm, sessions, args.doc_per, args.turns_per_append)
                    await score(client, result, questions)
                    results.append(result)
                    print(report([result]), flush=True)
        finally:
            await client.aclose()
    print("\n" + report(results))
    if args.output:
        Path(args.output).write_text(
            json.dumps([asdict(r) | {"totals": r.totals()} for r in results], indent=2), encoding="utf-8"
        )
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="append-turns", description=__doc__.split("\n\n")[0])
    p.add_argument("--arms", nargs="+", choices=ARMS, default=["fixed", "scan"])
    p.add_argument("--conv", default="conv-26", help="LoCoMo sample id")
    p.add_argument(
        "--threads",
        nargs="*",
        default=None,
        help=f"replay these interleaved-topic conversations instead of LoCoMo (names in {THREADS_DIR.name}/, or paths); "
        "with no name, all of them",
    )
    p.add_argument("--sessions", type=int, default=3, help="first N sessions of the conversation")
    p.add_argument("--questions", type=int, default=0, help="cap on questions scored (0 = all answerable)")
    p.add_argument(
        "--doc-per",
        choices=("conversation", "session"),
        default="conversation",
        help="one document for the whole conversation (a long-running chat), or one per session",
    )
    p.add_argument("--turns-per-append", type=int, default=1, help="reply pairs per append (1 = every reply)")
    p.add_argument(
        "--clbench", default=None, help="a CL-Bench session (JSONL role/content) to replay instead of LoCoMo"
    )
    p.add_argument("--price-in", type=float, default=PRICE["in"], help="USD per million input tokens")
    p.add_argument("--price-out", type=float, default=PRICE["out"], help="USD per million output tokens")
    p.add_argument(
        "--repeat", type=int, default=1, help="runs per arm on a threads conversation (judged checks are noisy)"
    )
    p.add_argument("--api-url", default=None, help="a server already up; omitted, one is started here")
    p.add_argument("--checkout", type=Path, default=DEFAULT_CHECKOUT, help="AMB checkout holding LoCoMo")
    p.add_argument("--output", default=None, help="write every append row and score as JSON here")
    args = p.parse_args(argv)
    PRICE.update({"in": args.price_in, "out": args.price_out})
    if args.threads == []:
        args.threads = sorted(f.stem for f in THREADS_DIR.glob("*.json"))
    asyncio.run(main_async(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
