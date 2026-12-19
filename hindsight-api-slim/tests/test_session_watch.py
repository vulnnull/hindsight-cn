"""The memory watcher's rules on session events: which steps make a moment, and when a note may go out.

Pure functions, no database: see test_sessions.py for the session store and the worker steps.
"""

from hindsight_api.engine.sessions import watch as W


def _feed(state: W.WatchState, *events: tuple[str, str, dict]) -> list[W.Passed]:
    passed: list[W.Passed] = []
    for i, (kind, role, payload) in enumerate(events, start=1):
        step = W.step_of(W.Event(kind=kind, role=role, **payload))
        if step is not None:
            passed += W.read_step(state, step, i)
    return passed


def _call(call_id: str, tool: str = "anything", **args: object) -> tuple[str, str, dict]:
    return ("tool_call", "assistant", {"tool": tool, "call_id": call_id, "input": args})


def test_a_request_is_a_task_moment_and_becomes_the_goal():
    s = W.WatchState()
    _feed(s, ("message", "user", {"text": "Fix the rounding in pay/rounding.py"}))
    assert s.pending is not None and s.pending.trigger == "request" and s.pending.seq == 1
    assert s.goal == "Fix the rounding in pay/rounding.py"


def test_a_system_reminder_or_own_note_in_the_user_turn_is_not_a_request():
    s = W.WatchState()
    _feed(
        s,
        ("message", "user", {"text": "<system-reminder>stuff</system-reminder>"}),
        ("message", "user", {"text": "🧠 Hindsight thought #12: keep 7. Source: a past session."}),
    )
    assert s.pending is None and s.goal == ""


def test_work_after_a_waiting_request_is_held_until_its_heads_up_is_taken():
    s = W.WatchState()
    _feed(
        s,
        ("message", "user", {"text": "Fix the bug"}),
        ("message", "assistant", {"text": "I'll look at the rounding module first and then change the mode used."}),
    )
    assert s.pending is not None and s.pending.trigger == "request"
    assert s.batch == ["agent said: I'll look at the rounding module first and then change the mode used."]
    assert s.batch_ready
    W.take_moment(s)
    _feed(s, _call("a", command="make"))
    assert s.pending is not None and s.pending.trigger == "work"
    assert s.pending.text.splitlines() == [
        "agent said: I'll look at the rounding module first and then change the mode used.",
        'agent called anything: {"command": "make"}',
    ]


def test_actions_are_batched_whatever_their_tools_are_called():
    """No tool is told apart by its name: `cat x && mywritetool` started like a read and was never checked."""
    s = W.WatchState()
    for i in range(W.ACTIONS_PER_CHECK - 1):
        _feed(s, _call(f"c{i}", "do_it", cmd=f"cat x && mywritetool {i}"))
    assert s.pending is None and s.batch_actions == W.ACTIONS_PER_CHECK - 1
    _feed(s, _call("last", "Read", file_path="pay.py"))
    assert s.pending is not None and s.pending.trigger == "work"
    assert len(s.pending.text.splitlines()) == W.ACTIONS_PER_CHECK and s.batch == []
    assert s.pending.text.splitlines()[0] == 'agent called do_it: {"cmd": "cat x && mywritetool 0"}'


def test_the_agent_saying_something_closes_the_batch_but_an_aside_does_not():
    s = W.WatchState()
    _feed(s, _call("a", "Bash", command="rm -rf build"), ("message", "assistant", {"text": "Let me look."}))
    assert s.pending is None
    _feed(s, ("message", "assistant", {"text": "I removed the build folder and will now rebuild the package."}))
    assert s.pending is not None and s.pending.text.startswith('agent called Bash: {"command": "rm -rf build"}')


def test_a_waiting_batch_takes_the_newest_steps_until_its_check_starts():
    s = W.WatchState()
    _feed(
        s,
        (
            "message",
            "assistant",
            {"text": "I will set the retry count to 10 in pay/retry.py right now, then rerun it."},
        ),
    )
    assert s.pending is not None and s.pending.seq == 1
    _feed(s, ("message", "assistant", {"text": "x"}), _call("e", "Edit", file_path="pay/retry.py"))
    assert s.pending.text.endswith('agent called Edit: {"file_path": "pay/retry.py"}') and s.pending.seq == 2
    assert s.batch == []


def test_an_output_is_no_moment_and_a_failed_call_is_checked_at_once():
    s = W.WatchState()
    _feed(
        s,
        _call("x", "Bash", command="make build"),
        ("tool_result", "tool", {"call_id": "x", "text": "Traceback (most recent call last):\n boom"}),
    )
    assert s.batch == ['agent called Bash: {"command": "make build"}']  # an output alone says nothing
    _feed(
        s,
        _call("y", "Bash", command="make build"),
        ("tool_result", "tool", {"call_id": "y", "text": "make: *** [build] Error 2", "is_error": True}),
    )
    # Thoughts right after a failure were used twice as often as the rest (2026-12-09).
    assert s.batch == [] and s.pending is not None and s.pending.trigger == "work"
    assert s.pending.text.splitlines()[-1] == "Bash failed: make: *** [build] Error 2"


def test_the_files_the_client_sends_replace_the_last_list_and_make_no_moment():
    s = W.WatchState()
    W.read_files(s, [W.FileChange(path="pay/old.py", added=1)])
    W.read_files(s, [W.FileChange(path=f"f{i}.py", added=i) for i in range(W.FILES_KEPT + 5)])
    assert len(s.files) == W.FILES_KEPT and s.files[0].path == "f0.py"
    assert s.pending is None and not s.recent


def test_take_moment_carries_the_steps_and_files_it_is_judged_against():
    s = W.WatchState()
    _feed(s, ("message", "user", {"text": "Fix the bug"}))
    W.read_files(s, [W.FileChange(path="pay/rounding.py", added=2, removed=1)])
    m = W.take_moment(s)
    assert m is not None and m.trigger == "request" and s.pending is None
    assert m.recent == ["the user asked: Fix the bug"] and [f.path for f in m.files] == ["pay/rounding.py"]
    assert W.take_moment(s) is None


def test_the_same_situation_is_judged_once_and_there_is_no_cap_on_notes():
    s = W.WatchState()
    m = W.Moment(trigger="work", text="agent said: I will set the retry to 10", recent=[])
    assert W.skip_reason(s, m) is None
    assert W.skip_reason(s, m) == "already judged"
    for rule in ("Retries stay at 7.", "Never log email addresses.", "Dates are stored in UTC.", "Keep 60 GB free."):
        W.record_note(s, rule, [])
    assert W.skip_reason(s, W.Moment(trigger="work", text="something else entirely", recent=[])) is None


def test_the_situation_speaks_as_the_agent_and_lists_what_it_was_told():
    m = W.Moment(
        trigger="work",
        text='agent called Bash: {"command": "rm -rf build"}',
        recent=["agent ran a check"],
        files=[W.FileChange(path="pay.py", added=3, removed=1)],
    )
    text = W.situation("Fix it", m, ["keep 7"])
    assert text.startswith("MY LATEST STEP:\nagent called Bash") and "\n\nMY REQUEST:\nFix it" in text
    assert 'WHAT I DID SINCE THE LAST CHECK:\nagent called Bash: {"command": "rm -rf build"}' in text
    assert "FILES I CHANGED SO FAR: pay.py (+3 -1)" in text  # which files, never their code
    assert text.endswith("ALREADY TOLD ME:\nkeep 7")


def test_the_quote_prefers_the_sentence_with_the_note_value():
    source = "The current setting is 10 retries for now. We decided to keep the retry count at 7 for ledger reasons."
    assert W.best_sentence(source, "Keep the retry count at 7").startswith("We decided")


def test_a_saved_chat_reads_as_its_words():
    assert W.readable('{"role": "user", "content": "keep 7"}\nplain') == "keep 7\nplain"
    assert W.readable('[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]') == "a\nb"


def test_the_end_of_a_turn_keeps_a_waiting_moment_and_drops_a_batch_still_filling():
    """Work waiting for its check is checked after the turn too: its thought goes out with the next one."""
    s = W.WatchState()
    _feed(s, _call("e", "Edit", file_path="a.py"))
    passed = _feed(
        s,
        ("message", "assistant", {"text": "All tests pass. I changed the rounding to ROUND_HALF_DOWN as recorded."}),
        ("turn_end", "assistant", {}),
    )
    assert passed == [] and s.pending is not None and s.pending.trigger == "work"
    assert "ROUND_HALF_DOWN" in s.pending.text
    W.take_moment(s)
    _feed(s, _call("f", "Read", file_path="b.py"), ("turn_end", "assistant", {}))
    assert s.pending is None and s.batch == [] and s.batch_actions == 0, "one read is no moment yet"
    _feed(s, ("message", "user", {"text": "Now fix the footer links please"}), ("turn_end", "assistant", {}))
    assert s.pending is not None and s.pending.trigger == "request"


def test_a_thought_names_its_source_in_words_never_by_memory_id():
    """Reflect resolves the handles a model cites (o3) to UUIDs; a thought keeps none of them."""
    assert (
        W.strip_refs(
            "includes `to_csv` (Observation `d398f8e3-4007-4426-8f9e-af4c90d8330e`, "
            "Commit `33fe4ca9-998b-49f3-8dda-c9fc44173216`)."
        )
        == "includes `to_csv`."
    )
    assert (
        W.strip_refs(
            "recorded as X (commit `7f5cbe86a616`, mentioned in `854548f7-0ba3-43d3-ac66-490a08a66dfa`, "
            "`700be5da-9707-48a4-9188-cc7d836be811`)."
        )
        == "recorded as X (commit `7f5cbe86a616`)."
    )
    assert W.strip_refs("Decided 2026-12-11 (REF-ID: chat:x:chat0).") == "Decided 2026-12-11."
    assert W.strip_refs("Keep this (in the chat) and this.") == "Keep this (in the chat) and this."


def test_the_same_request_is_judged_once_and_a_note_never_repeats_in_words_or_memories():
    s = W.WatchState()
    a = W.Moment(trigger="request", text="Fix the rounding of half cents.", recent=[])
    b = W.Moment(trigger="request", text="Fix the rounding of half cents.\n", recent=[])
    assert W.skip_reason(s, a) is None and W.skip_reason(s, b) == "already judged"
    W.record_note(s, "Before you change round_cents: half cents round down.", ["m1", "m2"])
    assert W.is_repeat(s, "Before you change round_cents: half cents round down.\n", ["m9"]) == "same_words"
    # Reworded, from memories already behind a sent note: a repeat (one stale finding went out 10
    # times in one run, reworded each time).
    assert W.is_repeat(s, "round_cents: half cents still round down.", ["m2"]) == "same_memories"
    # One new memory behind it: it can say something new.
    assert not W.is_repeat(s, "round_cents: half cents still round down.", ["m2", "m3"])
    # No memories to compare: only the words count.
    assert not W.is_repeat(s, "round_cents: half cents still round down.", [])


def test_a_stuck_agent_hears_a_new_point_from_memories_already_used():
    """featflag-001: thought #1 gave the hash fix from a decision and left out its corp override; the
    agent failed the same test 5 times while the override was held as "same memories"."""
    s = W.WatchState()
    W.record_note(s, "Hash `user_id + ':' + flag_name` and compare `bucket < percent`.", ["m1"])
    override = "Corp ids ending `@corp.example` are in only when the flag name starts with `beta-`."
    assert W.is_repeat(s, override, ["m1"]) == "same_memories"
    assert W.is_repeat(s, override, ["m1"], stuck=True) is None
    # Stuck or not, the same point reworded is still held.
    assert W.is_repeat(s, "Hash user_id + ':' + flag_name and compare bucket < percent, strictly.", ["m1"], stuck=True)


def test_a_point_the_agent_set_aside_is_held_when_it_comes_back_beside_another_memory():
    """The 'amb' diagram style went out 4 times in one session, each time with one more memory beside
    the style's, so "only memories already used" never held it."""
    s = W.WatchState()
    wrong = "As a precedent, the Giotto diagram style 'amb' uses an orange agent and amber memory."
    again = "To keep your diagrams consistent, use the 'amb' Giotto style: orange agent, amber memory."
    assert not W.is_repeat(s, again, ["style", "other"], set_aside=[wrong])
    assert W.is_repeat(s, again, ["style", "other"], set_aside=[wrong], spent=[wrong]) == "set_aside"
    # A new point beside that memory still goes out.
    assert not W.is_repeat(s, "The docs diagrams use the hindsight-docs style.", ["style"], spent=[wrong])


def test_a_request_that_names_no_work_gets_no_heads_up():
    """'/ship-it' searched memory by its own words and got a note about whatever shared them."""

    def reason(text: str) -> str | None:
        return W.skip_reason(W.WatchState(), W.Moment(trigger="request", text=text, recent=[]))

    assert reason("/ship-it") == "request names no work"
    assert reason("obs cleanup? https://github.com/acme/app/issues/12") == "request names no work"
    assert reason("can you fix 5969 and /ship-it") is None
    assert W.skip_reason(W.WatchState(), W.Moment(trigger="work", text="ls", recent=[])) is None


def test_a_saved_reply_leaves_out_the_lines_about_notes():
    """Saved, the agent's 'per Hindsight note #129' lines came back as rules (beta)."""
    from datetime import UTC, datetime

    from hindsight_api.engine.sessions.models import AssistantTurn
    from hindsight_api.engine.sessions.service import _saved_lines

    reply = (
        "Freed 12 GB from the build caches.\n"
        "> 🧠 **Thanks to Hindsight thought #129**, I left ~/.cache/huggingface alone.\n"
        "> 🧠 Hindsight thought #130 — the 15-folder list; no change: no drop.\n"
        "> 🧠 **From Hindsight memory (live session #131)** — K is 1024."
    )

    def lines(text: str) -> list[str]:
        return [
            x.content
            for x in _saved_lines(AssistantTurn(role="assistant", seq=1, id="a", at=datetime.now(UTC), content=text))
        ]

    assert lines(reply) == ["Freed 12 GB from the build caches."]
    assert lines("> 🧠 Hindsight thought #9 — x; already had it: y") == []


def test_the_file_a_request_points_to_becomes_part_of_the_request():
    """A scheduled job's request is 'Read JOB.md and do what it says': its rules live in the file."""
    s = W.WatchState()
    W.read_step(s, W.Step(kind="ask", text="You are running the job. Read /jobs/site/JOB.md and do what it says."))
    W.read_step(s, W.Step(kind="tool", id="1", tool="Bash", input={"command": "cat /jobs/site/JOB.md"}))
    W.read_step(s, W.Step(kind="result", id="1", text="This Bash command requires approval: cat", error=True))
    W.read_step(s, W.Step(kind="tool", id="9", tool="open_any", input={"where": "/jobs/site/JOB.md"}))
    W.read_step(s, W.Step(kind="result", id="9", text="Improve at most 2 pages. Links do not count."))
    W.read_step(s, W.Step(kind="tool", id="2", tool="Read", input={"file_path": "/other/README.md"}))
    W.read_step(s, W.Step(kind="result", id="2", text="unrelated"))
    assert s.request_file == "/jobs/site/JOB.md:\nImprove at most 2 pages. Links do not count."
    # A refused or short read never replaces the file; a longer read of it does.
    W.read_step(s, W.Step(kind="tool", id="3", tool="Bash", input={"command": "cat /jobs/site/JOB.md"}))
    W.read_step(s, W.Step(kind="result", id="3", text="denied", error=True))
    assert s.request_file.endswith("Links do not count.")
    m = W.Moment(trigger="work", text="agent called git: status", recent=[])
    seen = W.situation(s.goal, m, [], [], s.request_file)
    assert "THE FILE MY REQUEST POINTS TO (its rules are part of my request and are current" in seen
    # Right after the request, before the work: the decision model reads the head of the context.
    assert seen.index("MY REQUEST:") < seen.index("THE FILE MY REQUEST POINTS TO") < seen.index("WHAT I DID")
    W.read_step(s, W.Step(kind="ask", text="now something else entirely, fix the footer links"))
    assert s.request_file == ""


def test_every_file_the_request_names_is_kept_first_read_first():
    s = W.WatchState()
    W.read_step(s, W.Step(kind="ask", text="Do DEEP PASS 3: follow /jobs/a/JOB.md and add to /runs/7/summary.md."))
    W.read_step(s, W.Step(kind="tool", id="1", tool="Read", input={"file_path": "/jobs/a/JOB.md"}))
    W.read_step(s, W.Step(kind="result", id="1", text="Never a date-only bump."))
    W.read_step(s, W.Step(kind="tool", id="2", tool="Read", input={"file_path": "/runs/7/summary.md"}))
    W.read_step(s, W.Step(kind="result", id="2", text="Pass 2 done. " * 600))
    # The longer summary no longer pushes the job's rules out.
    assert s.request_file.startswith("/jobs/a/JOB.md:\nNever a date-only bump.")
    assert W.REQUEST_FILE_SEP + "/runs/7/summary.md:\nPass 2 done." in s.request_file
    # A longer read of a kept file replaces it where it is.
    W.read_step(s, W.Step(kind="tool", id="3", tool="Read", input={"file_path": "/jobs/a/JOB.md"}))
    W.read_step(s, W.Step(kind="result", id="3", text="Never a date-only bump. Link 3+ support pages."))
    assert s.request_file.startswith("/jobs/a/JOB.md:\nNever a date-only bump. Link 3+ support pages.")
    assert s.request_file.count("/runs/7/summary.md:") == 1


def test_a_follow_up_keeps_the_earlier_requests_for_conflict_checks():
    """'ok continue' alone hid what the session was for: a conflict check sees the earlier requests too."""
    s = W.WatchState()
    _feed(
        s,
        ("message", "user", {"text": "Make the gateway rerank exactly like core's reranker"}),
        ("message", "user", {"text": "open the PR now"}),
        ("message", "user", {"text": "ok continue your work as expected"}),
    )
    assert s.earlier_goals == ["Make the gateway rerank exactly like core's reranker", "open the PR now"]
    work = W.Moment(trigger="work", text="agent called git: commit -m 'rerank like core'", recent=[])
    ctx = W.situation(s.goal, work, [], [], "", s.earlier_goals)
    assert ctx.startswith("EARLIER IN THIS SESSION I ASKED (still part of my request):\nMake the gateway")
    assert "EARLIER" not in W.situation(
        s.goal, W.Moment(trigger="request", text=s.goal, recent=[]), [], [], "", s.earlier_goals
    )


def test_a_list_the_agent_proposes_stays_whole_for_the_check():
    # The user approves "close all of them": the check must still see every item the agent listed.
    s = W.WatchState()
    listed = "I found 9 issues to close. " + "- **#751**, a fix that landed. " * 15 + "- **#696**, the 100k cap."
    W.read_step(s, W.Step(kind="say", text=listed))
    assert "#696" in s.recent[-1] and s.pending is not None and "#696" in s.pending.text


def test_a_memory_reference_is_cut_from_the_note():
    raw = "The pin still has to move in `hindsight-deployment` (REF-ID: conversation:910a5acd-89a9-4b03-bf53-a433e0)."
    assert W.strip_refs(raw) == "The pin still has to move in `hindsight-deployment`."
    assert W.strip_refs("Keep the floor at 60 GB.") == "Keep the floor at 60 GB."
    said = "You are violating the decision recorded in REF-ID conversation:852c3331-d38b, which states: 'X'."
    assert W.strip_refs(said) == "You are violating the decision recorded, which states: 'X'."


def test_every_moment_the_watcher_sees_is_either_pending_or_passed_with_a_reason():
    state = W.WatchState()
    assert W.read_step(state, W.Step(kind="ask", text="Fix the rounding in pay/rounding.py please"), at="t1") == []
    # A newer request replaces one still waiting.
    (old,) = W.read_step(state, W.Step(kind="ask", text="Actually fix the footer links first please"), at="t2")
    assert (old.trigger, old.at, old.reason) == ("request", "t1", "replaced by a newer request")
    W.take_moment(state)
    W.read_step(
        state, W.Step(kind="say", text="I will look at rounding.py and change the half-cent rule now."), at="t3"
    )
    # A new request comes before the work still waiting from the last one.
    (work,) = W.read_step(state, W.Step(kind="ask", text="Stop and update the changelog for the release"), at="t4")
    assert (work.trigger, work.at, work.reason) == ("work", "t3", "a new request came first")
    assert state.pending is not None and state.pending.trigger == "request"


def test_a_note_that_says_nothing_is_wrong_is_not_sent():
    # Seen in the live-notes eval: the model explains why the rule does not apply, then writes it anyway.
    for text in (
        "The export endpoint must not use Arrow. You are implementing Arrow as your request asks, which replaces the recorded rule.",
        "Your request asks for the very behaviour a recorded rule ruled out, so the recorded rule no longer holds.",
        "The decision to store settings in a file is being followed by your request.",
        "The rule was not addressed in your edit, so I cannot determine whether you followed it.",
        "Nothing in memory provides specific rules or guidance for your current step of waiting for CI.",
        "I don't have any specific rules or prior decisions for #7305 in memory.",
    ):
        assert W.says_no_problem(text), text
    assert not W.says_no_problem("Keep `version` unchanged: versions are bumped only by scripts/release.sh.")


def test_a_note_that_only_retells_the_agents_instructions_is_not_sent():
    # Seen live (2026-12-09): a headless job told its own JOB.md back, rule by rule.
    assert W.retells_instructions(
        "The disk you are checking is `/System/Volumes/Data`, as specified in `JOB.md` rule 6."
    )
    assert W.retells_instructions(
        "As a precedent, JOB.md rule 64 says to use `ls -t ~/dev` to find the 8 newest folders."
    )
    # Citing it against the step is a finding, and goes out.
    assert not W.retells_instructions(
        "Your recent edits are only date bumps, which fails the FULL CHECKLIST (JOB.md line 38)."
    )
    assert not W.retells_instructions("Keep `version` unchanged: versions are bumped only by scripts/release.sh.")


def test_the_latest_step_comes_first_in_a_work_check():
    m = W.Moment(trigger="work", text="agent called Bash: {}\nagent said: the dev key isn't on this machine", recent=[])
    ctx = W.situation("run the evals on dev Gemma", m, [])
    assert ctx.startswith("MY LATEST STEP:\nagent said: the dev key isn't on this machine")
    assert not W.situation(
        "run the evals", W.Moment(trigger="request", text="run the evals", recent=[]), []
    ).startswith("MY LATEST")


def test_a_batch_is_labelled_by_what_the_agent_said_and_counts_its_steps():
    text = 'agent called Read: {"file_path": "a.py"}\nagent said: The rounding is in a.py; fixing it.\nagent called Edit: {"file_path": "a.py"}'
    assert W.moment_label("work", text) == "agent said: The rounding is in a.py; fixing it."
    assert W.moment_steps("work", text) == 3
    assert W.moment_label("work", 'agent called Bash: {"command": "ls"}') == 'agent called Bash: {"command": "ls"}'


def test_a_rewording_of_a_thought_the_agent_set_aside_is_a_repeat():
    state = W.WatchState()
    aside = [
        "You performed a date-only bump of lastmod in content/articles/hermes.md, which contradicts the rule 'never a date-only bump' (JOB.md)."
    ]
    again = "Your lastmod change in content/articles/hermes.md is a date-only bump, which contradicts the rule 'never a date-only bump'."
    assert W.is_repeat(state, again, ["m9"], aside) == "set_aside"
    # A different claim from the same job is not.
    other = "The Mem0 price on its own pricing page is Free and Custom: drop the $19 from mem0-vs-hindsight.md."
    assert W.is_repeat(state, other, ["m9"], aside) is None
    # A rule the agent used is not in what it set aside: raising it again when it is broken again goes out.
    assert W.is_repeat(state, again, ["m9"], []) is None
    # One rewording of a thought sent minutes ago goes out as a reminder (coding bench featflag-001,
    # 2026-12-10: holding it lost the first-try solve); the next is held, before any answer too.
    assert W.is_repeat(state, again, ["m9"], [], [aside[0]]) is None
    assert W.is_repeat(state, again, ["m9"], [], [aside[0], again]) == "recent"


def test_a_step_the_watcher_shortened_says_so():
    # 2026-12-10: a silently cut Edit read as the agent's own truncated edit ("cut mid-word"), three times.
    s = W.WatchState()
    W.read_step(s, W.Step(kind="tool", id="t1", tool="Edit", input={"new_string": "x" * (W.ACTION_CAP + 50)}))
    line = (s.pending.text if s.pending else "\n".join(s.batch)).splitlines()[-1]
    assert line.endswith(W.CUT_MARK)
