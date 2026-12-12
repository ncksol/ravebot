import copy
import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Chat, Message, Update, User
from telegram.constants import ChatType
from telegram.error import Forbidden, NetworkError

from onboarding import (
    KNOWN_MEMBERS_KEY,
    KNOWN_MEMBERS_LIMIT,
    PENDING_KEY,
    _cancel_onboarding_jobs,
    _delete_ids,
    _entry_matches,
    _forget_member,
    _has_live_job,
    _pending_view,
    _pop_legacy_keys,
    _remember_member,
    _take_message_ids,
    clean_up_joined_message,
    clean_up_warn_message,
    clean_up_welcome_message,
    kick_notice_job_name,
    onboarding_job_name,
    track_group_member,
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


NOW = datetime.datetime(2026, 12, 12, 12, 0, tzinfo=datetime.timezone.utc)


def make_user(user_id=7, first_name="First", last_name="Last", username=None):
    return User(
        id=user_id,
        first_name=first_name,
        last_name=last_name,
        is_bot=False,
        username=username,
    )


def make_chat(chat_id=CHAT_ID, chat_type=ChatType.SUPERGROUP):
    return Chat(id=chat_id, type=chat_type)


def make_message(message_id=100, chat=None, from_user=None, **kwargs):
    return Message(
        message_id=message_id,
        date=NOW,
        chat=make_chat() if chat is None else chat,
        from_user=from_user,
        **kwargs,
    )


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


class TestMemberIndex:
    def test_usernames_are_lowercase_and_recency_ordered(self):
        chat_data = {}

        _remember_member(chat_data, make_user(7, username="Guest"))
        _remember_member(chat_data, make_user(8, "Else", None, username="Else"))
        _remember_member(chat_data, make_user(7, username="GUEST"))

        known = chat_data[KNOWN_MEMBERS_KEY]
        assert list(known) == ["else", "guest"]
        assert known["guest"] == {"user_id": 7, "name": "First Last"}
        assert known["else"] == {"user_id": 8, "name": "Else"}

    def test_oldest_alias_is_evicted_past_limit(self):
        chat_data = {}

        for user_id in range(1, KNOWN_MEMBERS_LIMIT + 2):
            _remember_member(chat_data, make_user(user_id, username=f"u{user_id}"))

        known = chat_data[KNOWN_MEMBERS_KEY]
        assert len(known) == KNOWN_MEMBERS_LIMIT
        assert "u1" not in known
        assert next(iter(known)) == "u2"
        assert f"u{KNOWN_MEMBERS_LIMIT + 1}" in known

    def test_rename_and_removal_drop_old_aliases_and_sync_pending(self):
        entry = make_entry(username="guest")
        chat_data = {
            PENDING_KEY: {7: entry},
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}},
        }

        _remember_member(chat_data, make_user(7, username="NewName"))

        assert chat_data[KNOWN_MEMBERS_KEY] == {
            "newname": {"user_id": 7, "name": "First Last"}
        }
        assert entry["username"] == "NewName"

        _remember_member(chat_data, make_user(7, username=None))

        assert chat_data[KNOWN_MEMBERS_KEY] == {}
        assert entry["username"] is None

    def test_new_owner_of_alias_wins_over_pending_user(self):
        entry = make_entry(username="Guest")
        chat_data = {
            PENDING_KEY: {7: entry},
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}},
        }

        _remember_member(chat_data, make_user(8, "Other", None, username="guest"))

        assert chat_data[KNOWN_MEMBERS_KEY] == {
            "guest": {"user_id": 8, "name": "Other"}
        }
        assert entry["username"] is None

    def test_user_without_username_creates_no_index(self):
        chat_data = {}

        _remember_member(chat_data, make_user(7, username=None))

        assert chat_data == {}

    def test_forget_member_drops_only_that_user(self):
        chat_data = {
            KNOWN_MEMBERS_KEY: {
                "guest": {"user_id": 7, "name": "A"},
                "old": {"user_id": 7, "name": "A"},
                "other": {"user_id": 8, "name": "B"},
            }
        }

        _forget_member(chat_data, 7)

        assert chat_data == {KNOWN_MEMBERS_KEY: {"other": {"user_id": 8, "name": "B"}}}

    def test_forget_member_without_index_creates_nothing(self):
        chat_data = {"@guest": 7}

        _forget_member(chat_data, 7)

        assert chat_data == {"@guest": 7}

    @pytest.mark.parametrize(
        "update",
        [
            Update(update_id=1),
            Update(
                update_id=1,
                edited_message=make_message(
                    from_user=make_user(username="guest"), text="hi"
                ),
            ),
            Update(
                update_id=1,
                message=make_message(
                    from_user=User(id=5, first_name="B", is_bot=True, username="b"),
                    text="hi",
                ),
            ),
            Update(
                update_id=1,
                message=make_message(
                    from_user=make_user(username="guest"),
                    sender_chat=make_chat(-100999, ChatType.CHANNEL),
                    text="hi",
                ),
            ),
            Update(
                update_id=1,
                message=make_message(
                    from_user=make_user(9, username="inviter"),
                    new_chat_members=[make_user(username="guest")],
                ),
            ),
            Update(
                update_id=1,
                message=make_message(
                    from_user=make_user(username="guest"),
                    left_chat_member=make_user(username="guest"),
                ),
            ),
        ],
        ids=["no-user", "no-message", "bot", "sender-chat", "join", "leave"],
    )
    async def test_tracker_ignores_irrelevant_updates(self, update):
        seeded = {"@guest": 7, "cache": "cache"}
        context = make_context(copy.deepcopy(seeded))

        await track_group_member(update, context)

        assert context.chat_data == seeded
        context.bot.send_message.assert_not_awaited()

    async def test_tracker_indexes_ordinary_sender_without_pending_state(self):
        context = make_context()
        update = Update(
            update_id=1,
            message=make_message(from_user=make_user(username="Guest"), text="hi"),
        )

        await track_group_member(update, context)

        assert context.chat_data == {
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}}
        }
        assert PENDING_KEY not in context.chat_data
        context.bot.send_message.assert_not_awaited()
