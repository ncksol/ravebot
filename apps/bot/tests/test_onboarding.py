from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram.error import Forbidden, NetworkError

from onboarding import (
    PENDING_KEY,
    _cancel_onboarding_jobs,
    _delete_ids,
    _entry_matches,
    _has_live_job,
    _pending_view,
    _pop_legacy_keys,
    _take_message_ids,
    clean_up_joined_message,
    clean_up_warn_message,
    clean_up_welcome_message,
    kick_notice_job_name,
    onboarding_job_name,
)

CHAT_ID = -100123
OTHER_CHAT_ID = -100456
BOT_ID = 4242


def make_entry(
    generation="g1",
    name="First Last",
    username=None,
    welcome=None,
    warn=None,
    joined=None,
):
    return {
        "generation": generation,
        "name": name,
        "username": username,
        "welcome_msg_id": welcome,
        "warn_msg_id": warn,
        "joined_msg_id": joined,
    }


def make_context(chat_data=None, user_data=None):
    context = MagicMock()
    context.chat_data = {} if chat_data is None else chat_data
    context.user_data = {} if user_data is None else user_data
    context.bot.id = BOT_ID
    context.bot.delete_message = AsyncMock()
    context.bot.send_message = AsyncMock()
    context.job_queue.get_jobs_by_name.return_value = ()
    return context


def make_job(data, chat_id=CHAT_ID, user_id=7):
    job = MagicMock()
    job.data = data
    job.chat_id = chat_id
    job.user_id = user_id
    return job


def deleted_ids(context):
    return [
        call.kwargs["message_id"] for call in context.bot.delete_message.await_args_list
    ]


class TestState:
    def test_job_names_are_scoped_by_chat(self):
        assert onboarding_job_name(CHAT_ID, 7) == f"onboarding:{CHAT_ID}:7"
        assert kick_notice_job_name(CHAT_ID, 7) == f"kick_msg:{CHAT_ID}:7"

    def test_pending_view_does_not_create_state(self):
        chat_data = {"@guest": 7}

        assert _pending_view(chat_data) == {}
        assert chat_data == {"@guest": 7}

    def test_pending_view_returns_stored_dict(self):
        pending = {7: make_entry()}

        assert _pending_view({PENDING_KEY: pending}) is pending

    @pytest.mark.parametrize(
        "data",
        [None, "g1", ["g1"], {}, {"generation": None}, {"generation": "g2"}],
    )
    def test_entry_matches_rejects_stale_or_malformed_jobs(self, data):
        chat_data = {PENDING_KEY: {7: make_entry()}}

        assert _entry_matches(chat_data, 7, make_job(data)) is None

    def test_entry_matches_rejects_missing_entry(self):
        job = make_job({"generation": "g1"})

        assert _entry_matches({}, 7, job) is None
        assert _entry_matches({PENDING_KEY: {8: make_entry()}}, 7, job) is None

    def test_entry_matches_returns_same_entry(self):
        entry = make_entry()
        chat_data = {PENDING_KEY: {7: entry}}

        assert _entry_matches(chat_data, 7, make_job({"generation": "g1"})) is entry

    def test_legacy_job_in_other_chat_is_ignored(self):
        context = make_context()
        other_job = make_job(None, chat_id=OTHER_CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            (other_job,) if name == "7" else ()
        )

        assert _has_live_job(context, CHAT_ID, 7) is False
        _cancel_onboarding_jobs(context, CHAT_ID, 7)

        other_job.schedule_removal.assert_not_called()

    def test_live_jobs_in_this_chat_are_detected_and_cancelled(self):
        context = make_context()
        scoped_job = make_job({"generation": "g1"})
        legacy_job = make_job(None)
        other_job = make_job(None, chat_id=OTHER_CHAT_ID)
        jobs = {
            onboarding_job_name(CHAT_ID, 7): (scoped_job,),
            "7": (legacy_job, other_job),
        }
        context.job_queue.get_jobs_by_name.side_effect = lambda name: jobs.get(name, ())

        assert _has_live_job(context, CHAT_ID, 7) is True
        _cancel_onboarding_jobs(context, CHAT_ID, 7)

        scoped_job.schedule_removal.assert_called_once()
        legacy_job.schedule_removal.assert_called_once()
        other_job.schedule_removal.assert_not_called()

    def test_scoped_job_alone_counts_as_live(self):
        context = make_context()
        scoped_job = make_job({"generation": "g1"})
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            (scoped_job,) if name == onboarding_job_name(CHAT_ID, 7) else ()
        )

        assert _has_live_job(context, CHAT_ID, 7) is True
        assert _has_live_job(context, OTHER_CHAT_ID, 7) is False

    def test_pop_legacy_keys_returns_message_ids_and_preserves_others(self):
        cache = object()
        chat_data = {
            "welcome_7": 11,
            "warn_7": 13,
            "joined_7": 31,
            "7": "First Last",
            "@guest": 7,
            "@Guest": 7,
            "@None": 7,
            "@other": 8,
            "welcome_8": 99,
            "cache": cache,
        }

        assert _pop_legacy_keys(chat_data, 7) == [11, 13, 31]
        assert chat_data == {"@other": 8, "welcome_8": 99, "cache": cache}

    def _seeded_chat_data(self):
        return {
            PENDING_KEY: {7: make_entry(welcome=11, warn=12, joined=30)},
            "welcome_7": 11,
            "warn_7": 13,
            "joined_7": 31,
            "7": "First Last",
            "@guest": 7,
            "@other": 8,
            "cache": "cache",
        }

    @pytest.mark.parametrize(
        "include_joined, expected",
        [(False, [11, 12, 13]), (True, [11, 12, 13, 30, 31])],
    )
    def test_take_message_ids_by_role(self, include_joined, expected):
        chat_data = self._seeded_chat_data()
        entry = chat_data[PENDING_KEY].pop(7)

        ids = _take_message_ids(chat_data, 7, entry, include_joined=include_joined)

        assert ids == expected
        assert chat_data == {PENDING_KEY: {}, "@other": 8, "cache": "cache"}

    def test_take_message_ids_without_entry_uses_legacy_ids(self):
        chat_data = self._seeded_chat_data()

        ids = _take_message_ids(chat_data, 7, None, include_joined=True)

        assert ids == [11, 13, 31]

    async def test_delete_ids_skips_join_shared_with_pending_member(self):
        context = make_context({PENDING_KEY: {8: make_entry(joined=30)}})

        await _delete_ids(context, CHAT_ID, [11, 30, 12])

        assert deleted_ids(context) == [11, 12]
        context.bot.delete_message.assert_any_await(chat_id=CHAT_ID, message_id=11)

    async def test_delete_rechecks_shared_join_at_last_await(self):
        context = make_context({PENDING_KEY: {}})
        deleted = []

        async def fake_delete(chat_id, message_id):
            deleted.append(message_id)
            if message_id == 11:
                context.chat_data[PENDING_KEY][8] = make_entry(joined=30)

        context.bot.delete_message.side_effect = fake_delete

        await _delete_ids(context, CHAT_ID, [11, 30])
        assert deleted == [11]

        context.chat_data[PENDING_KEY].pop(8)
        await _delete_ids(context, CHAT_ID, [30])
        assert deleted == [11, 30]

    @pytest.mark.parametrize("error", [Forbidden("no"), NetworkError("down")])
    async def test_delete_ids_continues_after_telegram_error(self, error):
        context = make_context()
        context.bot.delete_message.side_effect = [error, None]

        await _delete_ids(context, CHAT_ID, [11, 12])

        assert deleted_ids(context) == [11, 12]

    @pytest.mark.parametrize(
        "wrapper, field, prefix",
        [
            (clean_up_welcome_message, "welcome_msg_id", "welcome_"),
            (clean_up_warn_message, "warn_msg_id", "warn_"),
            (clean_up_joined_message, "joined_msg_id", "joined_"),
        ],
    )
    @pytest.mark.parametrize("error", [Forbidden("no"), NetworkError("down")])
    async def test_cleanup_wrappers_are_best_effort(
        self, wrapper, field, prefix, error
    ):
        entry = make_entry()
        entry[field] = 11
        context = make_context(
            {PENDING_KEY: {7: entry}, f"{prefix}7": 12, "@guest": 7, "7": "Name"}
        )
        context.bot.delete_message.side_effect = [error, None]

        await wrapper(context, CHAT_ID, 7)

        assert deleted_ids(context) == [11, 12]
        assert entry[field] is None
        assert f"{prefix}7" not in context.chat_data
        assert context.chat_data["@guest"] == 7
        assert context.chat_data["7"] == "Name"
        assert 7 in context.chat_data[PENDING_KEY]
