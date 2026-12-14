#!/usr/bin/env python3
"""Unit tests for the verdict-parsing logic in ai_review.py.

These functions decide whether a PR gets APPROVE or REQUEST_CHANGES, so they are the
part of the gate that most needs tests. Stdlib unittest only (the reviewer is
stdlib-only, so the tests add no dependency and run in seconds). Run from this dir:

    python3 -m unittest test_ai_review -v
"""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import tempfile
import unittest
from dataclasses import dataclass
from unittest import mock

import ai_review as ar


@dataclass
class _MainRun:
    """Result of a main() invocation under test (named type, not a tuple — the repo's
    code-review standards forbid multi-item tuple returns, including in test helpers)."""

    rc: int
    verdict: str | None


class HasMustFixItems(unittest.TestCase):
    def test_must_fix_none_does_not_trip(self) -> None:
        for body in (
            "### Must fix\n\nNone",
            "### Must fix\n- None\n\n### Should fix\n- something",
            "**Must fix**\n\n- N/A",
            "## Must fix\n- No findings",
        ):
            with self.subTest(body=body):
                self.assertFalse(ar._has_must_fix_items(body))

    def test_real_must_fix_bullet_trips(self) -> None:
        body = "### Must fix\n- `a.py:1` missing test for new function"
        self.assertTrue(ar._has_must_fix_items(body))

    def test_bold_heading_with_trailing_clause(self) -> None:
        # A heading written as the rubric writes it — "**Must fix** — why" — does not
        # end in "**", yet must still be recognized as a heading.
        body = "**Must fix** — issues that will break CI:\n- `a.py:1` raw dict used"
        self.assertTrue(ar._has_must_fix_items(body))

    def test_numbered_findings_trip(self) -> None:
        body = "### Must fix\n1. `a.py:1` missing test\n2. `b.py:2` raw dict"
        self.assertTrue(ar._has_must_fix_items(body))

    def test_findings_only_in_other_sections_do_not_trip(self) -> None:
        body = "### Must fix\n- None\n\n### Should fix\n- `a.py:1` rename this\n\n### Note\n- `b.py:2` style"
        self.assertFalse(ar._has_must_fix_items(body))

    def test_sentence_with_colon_is_not_a_heading(self) -> None:
        body = "### Must fix\nThe following matters: see below\n- `a.py:1` real finding"
        self.assertTrue(ar._has_must_fix_items(body))

    def test_empty_body(self) -> None:
        self.assertFalse(ar._has_must_fix_items(""))

    def test_none_sentinel_with_following_commentary_bullets(self) -> None:
        # Regression: "Must fix\nNone.\n- Tests: fine\n- Secrets: fine" — confirmation
        # bullets under a "None" section must NOT count as findings.
        body = (
            "### Must fix\nNone.\n\n"
            "- **Tests:** new logic has tests\n"
            "- **Secrets:** no literals\n\n"
            "### Should fix\n- `a.py:1` rename"
        )
        self.assertFalse(ar._has_must_fix_items(body))

    def test_none_prose_does_not_mask_a_real_finding(self) -> None:
        body = "### Must fix\nNone of the others block, but:\n- `a.py:1` real bug"
        self.assertTrue(ar._has_must_fix_items(body))

    def test_decorated_headings_still_match(self) -> None:
        for body in (
            "### Must fix (2)\n- `a.py:1` bug",
            "### 🔴 Must fix\n- `a.py:1` bug",
        ):
            with self.subTest(body=body):
                self.assertTrue(ar._has_must_fix_items(body))


class HeadingLabel(unittest.TestCase):
    def test_recognizes_variants(self) -> None:
        for line, expected in (
            ("### Must fix", "must fix"),
            ("**Must fix**", "must fix"),
            ("**Must fix** — breaks CI", "must fix"),
            ("Must fix:", "must fix"),
            ("### Must fix (2)", "must fix"),
            ("## Should fix", "should fix"),
            ("### Note", "note"),
        ):
            with self.subTest(line=line):
                self.assertEqual(ar._heading_label(line), expected)

    def test_non_headings(self) -> None:
        for line in (
            "- Must fix this bullet",
            "* a bullet",
            "1. a numbered item",
            "just prose: ok",
            "Note that this is fine",
            "Notable risk: none",
        ):
            with self.subTest(line=line):
                self.assertIsNone(ar._heading_label(line))


class ParseVerdict(unittest.TestCase):
    def test_plain_approve(self) -> None:
        result = ar._parse_verdict("Looks good.\nVERDICT: APPROVE")
        self.assertEqual(result.verdict, ar.APPROVE)
        self.assertNotIn("VERDICT", result.body)

    def test_plain_request_changes(self) -> None:
        result = ar._parse_verdict("### Must fix\n- `a.py:1` bug\n\nVERDICT: REQUEST_CHANGES")
        self.assertEqual(result.verdict, ar.REQUEST_CHANGES)

    def test_approve_with_listed_must_fix_is_downgraded(self) -> None:
        text = "### Must fix\n- `a.py:1` missing test\n\nVERDICT: APPROVE"
        result = ar._parse_verdict(text)
        self.assertEqual(result.verdict, ar.REQUEST_CHANGES)
        self.assertIn("Gate override", result.body)

    def test_approve_with_none_section_and_commentary_stays_approve(self) -> None:
        # The exact shape that mis-fired on the deployment gate: "Must fix: None" plus
        # positive commentary bullets, model verdict APPROVE. Must NOT downgrade.
        text = (
            "## Review\n\n### Must fix\nNone.\n\n"
            "- **Tests:** new logic has tests\n"
            "- **Secrets:** no literals\n\n"
            "### Should fix\n- `a.py:1` a nit\n\nVERDICT: APPROVE"
        )
        result = ar._parse_verdict(text)
        self.assertEqual(result.verdict, ar.APPROVE)
        self.assertNotIn("Gate override", result.body)

    def test_missing_verdict_normalizes_to_request_changes(self) -> None:
        result = ar._parse_verdict("Some review text with no verdict line.")
        self.assertEqual(result.verdict, ar.REQUEST_CHANGES)

    def test_garbled_verdict_normalizes_to_request_changes(self) -> None:
        result = ar._parse_verdict("Review.\nVERDICT: maybe approve?")
        self.assertEqual(result.verdict, ar.REQUEST_CHANGES)

    def test_last_verdict_line_wins(self) -> None:
        text = "VERDICT: REQUEST_CHANGES\nmore text\nVERDICT: APPROVE"
        self.assertEqual(ar._parse_verdict(text).verdict, ar.APPROVE)

    def test_verdict_is_case_insensitive_and_stripped(self) -> None:
        self.assertEqual(ar._parse_verdict("ok\nverdict:  approve ").verdict, ar.APPROVE)

    def test_quoted_verdict_earlier_does_not_flip(self) -> None:
        # A VERDICT: line quoted earlier in the body must not override the final line.
        text = "Some diff quoted: VERDICT: APPROVE\nmore text\nVERDICT: REQUEST_CHANGES"
        self.assertEqual(ar._parse_verdict(text).verdict, ar.REQUEST_CHANGES)

    def test_verdict_must_be_final_nonempty_line(self) -> None:
        text = "VERDICT: APPROVE\nbut then a trailing sentence with no verdict."
        self.assertEqual(ar._parse_verdict(text).verdict, ar.REQUEST_CHANGES)

    def test_trailing_blank_lines_after_verdict(self) -> None:
        self.assertEqual(ar._parse_verdict("ok\nVERDICT: APPROVE\n\n").verdict, ar.APPROVE)

    def test_verdict_lines_stripped_from_body(self) -> None:
        self.assertNotIn("VERDICT", ar._parse_verdict("Review line.\nVERDICT: APPROVE").body)


class ParseMessagesResult(unittest.TestCase):
    def test_error_response(self) -> None:
        raw = {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}
        result = ar._parse_messages_result(raw)
        self.assertTrue(result.is_error)
        self.assertEqual(result.error_type, "overloaded_error")
        self.assertEqual(result.text, "")

    def test_empty_content_list(self) -> None:
        result = ar._parse_messages_result({"content": []})
        self.assertFalse(result.is_error)
        self.assertEqual(result.text, "")

    def test_concatenates_text_blocks(self) -> None:
        raw = {
            "content": [
                {"type": "text", "text": "Hello "},
                {"type": "thinking", "thinking": "ignored"},
                {"type": "text", "text": "world"},
            ]
        }
        self.assertEqual(ar._parse_messages_result(raw).text, "Hello world")

    def test_non_list_content(self) -> None:
        result = ar._parse_messages_result({"content": "oops"})
        self.assertFalse(result.is_error)
        self.assertEqual(result.text, "")


class NumberedPrefix(unittest.TestCase):
    def test_matches(self) -> None:
        self.assertEqual(ar._numbered_prefix_len("1. item"), 3)
        self.assertEqual(ar._numbered_prefix_len("12) item"), 4)

    def test_rejects(self) -> None:
        self.assertEqual(ar._numbered_prefix_len("1.item"), 0)
        self.assertEqual(ar._numbered_prefix_len("- item"), 0)
        self.assertEqual(ar._numbered_prefix_len("item"), 0)


class MainVerdict(unittest.TestCase):
    """The safety branches in main() that pick the final verdict written to disk.

    This gate is a real control on the OSS repo, so every fail-safe path must write
    REQUEST_CHANGES (fail closed) — never APPROVE.
    """

    def _run_main(
        self,
        *,
        diff: str = "diff --git a b\n+x",
        model_text: str = "All good.\nVERDICT: APPROVE",
        model_error: bool = False,
        diff_raises: bool = False,
        jwt: str = "fake-jwt",
    ) -> _MainRun:
        with tempfile.TemporaryDirectory() as d:
            dpath = pathlib.Path(d)
            skill = dpath / "SKILL.md"
            skill.write_text("# rubric\n")
            vfile = dpath / "verdict.txt"
            bfile = dpath / "review-body.md"
            diff_mock = (
                mock.patch.object(ar, "_get_diff", side_effect=ar.subprocess.CalledProcessError(1, "git"))
                if diff_raises
                else mock.patch.object(ar, "_get_diff", return_value=diff)
            )
            msg = ar.MessagesResult(
                is_error=model_error,
                error_type="overloaded_error" if model_error else None,
                text="" if model_error else model_text,
            )
            with mock.patch.multiple(ar, SKILL_PATH=skill, VERDICT_FILE=vfile, BODY_FILE=bfile), \
                mock.patch.dict(os.environ, {"JWT": jwt}, clear=False), \
                mock.patch.object(ar, "_exchange_jwt_for_access_token", return_value="tok"), \
                mock.patch.object(ar, "_call_messages", return_value=msg), \
                diff_mock, \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
                rc = ar.main()
            return _MainRun(rc=rc, verdict=(vfile.read_text().strip() if vfile.exists() else None))

    def test_empty_diff_approves(self) -> None:
        run = self._run_main(diff="")
        self.assertEqual(run.rc, 0)
        self.assertEqual(run.verdict, ar.APPROVE)

    def test_clean_model_approve(self) -> None:
        run = self._run_main(model_text="Looks good.\nVERDICT: APPROVE")
        self.assertEqual(run.rc, 0)
        self.assertEqual(run.verdict, ar.APPROVE)

    def test_model_must_fix_requests_changes(self) -> None:
        run = self._run_main(model_text="### Must fix\n- `a:1` bug\n\nVERDICT: REQUEST_CHANGES")
        self.assertEqual(run.rc, 0)
        self.assertEqual(run.verdict, ar.REQUEST_CHANGES)

    def test_truncated_diff_cannot_approve(self) -> None:
        big = "x\n" * (ar.MAX_DIFF_CHARS // 2 + 50)
        run = self._run_main(diff=big, model_text="fine\nVERDICT: APPROVE")
        self.assertGreater(len(big), ar.MAX_DIFF_CHARS)
        self.assertEqual(run.rc, 0)
        self.assertEqual(run.verdict, ar.REQUEST_CHANGES)

    def test_api_error_fails_closed(self) -> None:
        run = self._run_main(model_error=True)
        self.assertEqual(run.rc, 1)
        self.assertEqual(run.verdict, ar.REQUEST_CHANGES)

    def test_diff_failure_fails_closed(self) -> None:
        run = self._run_main(diff_raises=True)
        self.assertEqual(run.rc, 1)
        self.assertEqual(run.verdict, ar.REQUEST_CHANGES)

    def test_missing_jwt_fails_closed(self) -> None:
        run = self._run_main(jwt="")
        self.assertEqual(run.rc, 1)
        self.assertEqual(run.verdict, ar.REQUEST_CHANGES)


if __name__ == "__main__":
    unittest.main()
