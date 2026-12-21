"""The sessions tests (test_sessions.py) on Oracle 23ai: the same scenarios, the other SQL dialect.

Marked `oracle`, so they run only with ORACLE_TEST_DSN set (see conftest's oracle_memory).
"""

import pytest

from tests import test_sessions as pg

pytestmark = pytest.mark.oracle


@pytest.fixture
def memory(oracle_memory):
    return oracle_memory


test_append_takes_each_message_once_and_a_retry_stores_nothing_twice = (
    pg.test_append_takes_each_message_once_and_a_retry_stores_nothing_twice
)
test_a_note_is_delivered_until_acked_and_never_repeated = pg.test_a_note_is_delivered_until_acked_and_never_repeated
test_a_turn_end_saves_the_unsaved_turns_into_the_document = pg.test_a_turn_end_saves_the_unsaved_turns_into_the_document
test_a_save_that_died_after_submitting_resubmits_the_same_operation = (
    pg.test_a_save_that_died_after_submitting_resubmits_the_same_operation
)
test_an_idle_session_saves_what_is_unsaved_and_document_off_never_does = (
    pg.test_an_idle_session_saves_what_is_unsaved_and_document_off_never_does
)
test_sessions_are_bank_scoped_and_listed_newest_first = pg.test_sessions_are_bank_scoped_and_listed_newest_first
test_a_check_waits_for_the_session_to_settle_on_a_queue = pg.test_a_check_waits_for_the_session_to_settle_on_a_queue
test_http_routes = pg.test_http_routes
test_notes_are_numbered_across_the_bank_and_found_by_number = (
    pg.test_notes_are_numbered_across_the_bank_and_found_by_number
)
test_turns_are_read_by_seq_in_pages = pg.test_turns_are_read_by_seq_in_pages
test_search_finds_turns_by_their_words_with_hatchery_filters = (
    pg.test_search_finds_turns_by_their_words_with_hatchery_filters
)
test_the_file_a_request_points_to_has_its_own_column_and_is_not_rewritten_with_the_state = (
    pg.test_the_file_a_request_points_to_has_its_own_column_and_is_not_rewritten_with_the_state
)
test_activity_times_the_prompts_and_thoughts_of_the_bank_or_one_session = (
    pg.test_activity_times_the_prompts_and_thoughts_of_the_bank_or_one_session
)
