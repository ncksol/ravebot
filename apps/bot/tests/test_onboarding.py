import asyncio
import contextlib
import copy
import datetime
import gc
import math
import pickle
import re
import time
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Chat, ForumTopicCreated, Message, MessageEntity, Update, User
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import Forbidden, NetworkError, TimedOut
from telegram.ext import ApplicationBuilder, CallbackContext, ExtBot, JobQueue

import onboarding
from onboarding import (
    JOB_KWARGS,
    KICK_DELAY_SECONDS,
    KICK_NOTICE_TTL_SECONDS,
    KICK_RETRY_SECONDS,
    KNOWN_MEMBERS_KEY,
    KNOWN_MEMBERS_LIMIT,
    PENDING_KEY,
    RESTORE_JOB_KWARGS,
    WARN_DELAY_SECONDS,
    Failure,
    Resolved,
    _cancel_onboarding_jobs,
    _delete_ids,
    _entry_matches,
    _forget_member,
    _has_live_job,
    _pending_view,
    _pop_legacy_keys,
    _post_kick_notice,
    _remember_member,
    _remove_member,
    _resolve_target_user,
    _take_message_ids,
    clean_up_joined_message,
    clean_up_warn_message,
    clean_up_welcome_message,
    delete_kick_message,
    kick_idle,
    kick_command,
    kick_notice_job_name,
    member_left_command,
    guest_list_command,
    new_member_welcome_command,
    onboarding_job_name,
    restore_onboarding_job,
    restore_onboarding_jobs,
    track_group_member,
    warn_idle,
    whois_reply_command,
)
from persistence import JsonPersistence
from text import (
    admin_access_error_message,
    event_creation_error_message,
    group_only_command_message,
    guest_list_success_message,
    kick_failed_message,
    kick_forbidden_target_message,
    kick_message,
    kick_not_member_message,
    kick_stale_username_message,
    kick_target_not_found_message,
    queue_user_not_found_message,
    success_message,
    warn_message,
    welcome_message,
)
from utils import get_mention

CHAT_ID = -100123
OTHER_CHAT_ID = -100456
BOT_ID = 4242
JOIN_TS = 1_765_713_600.25
_UNSET = object()


def make_entry(
    generation="g1",
    name="First Last",
    username=None,
    welcome=None,
    warn=None,
    joined=None,
    joined_at=_UNSET,
    chat_type=_UNSET,
    warned_at=_UNSET,
):
    entry = {
        "generation": generation,
        "name": name,
        "username": username,
        "welcome_msg_id": welcome,
        "warn_msg_id": warn,
        "joined_msg_id": joined,
    }
    optional = {"joined_at": joined_at, "chat_type": chat_type, "warned_at": warned_at}
    entry.update({key: value for key, value in optional.items() if value is not _UNSET})
    return entry


@pytest.fixture
def frozen_time(mocker):
    fake = mocker.patch.object(onboarding, "time")
    fake.time.return_value = JOIN_TS
    return fake


def make_context(chat_data=None, user_data=None):
    context = MagicMock()
    context.chat_data = {} if chat_data is None else chat_data
    context.user_data = {} if user_data is None else user_data
    context.bot.id = BOT_ID
    context.bot.delete_message = AsyncMock()
    context.bot.send_message = AsyncMock()
    context.job_queue.get_jobs_by_name.return_value = ()
    context.application.update_queue.empty.return_value = True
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


def make_message(message_id=100, chat=None, from_user=None, date=NOW, **kwargs):
    return Message(
        message_id=message_id,
        date=date,
        chat=make_chat() if chat is None else chat,
        from_user=from_user,
        **kwargs,
    )


ADMIN = User(id=123456, first_name="Admin", is_bot=False, username="admin")
BOT_USER = User(id=BOT_ID, first_name="Rave", is_bot=True, username="ravebot")


def utf16_len(text):
    return len(text.encode("utf-16-le")) // 2


def entity(kind, text, fragment, user=None):
    start = text.index(fragment)
    return MessageEntity(
        type=kind,
        offset=utf16_len(text[:start]),
        length=utf16_len(fragment),
        user=user,
    )


def command_update(
    text,
    *,
    mentions=(),
    text_mentions=(),
    codes=(),
    reply=None,
    chat=None,
    from_user=ADMIN,
    context=None,
    **kwargs,
):
    command = text.split()[0]
    entities = [entity(MessageEntity.BOT_COMMAND, text, command)]
    entities += [entity(MessageEntity.MENTION, text, handle) for handle in mentions]
    entities += [
        entity(MessageEntity.TEXT_MENTION, text, label, user)
        for label, user in text_mentions
    ]
    entities += [entity(MessageEntity.CODE, text, fragment) for fragment in codes]
    entities.sort(key=lambda item: item.offset)
    message = make_message(
        message_id=500,
        chat=chat,
        from_user=from_user,
        text=text,
        entities=entities,
        reply_to_message=reply,
        **kwargs,
    )
    if context is not None:
        message.set_bot(context.bot)
    return Update(update_id=1, message=message)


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

    @pytest.mark.parametrize("corrupt", [["junk"], None, "x", 5])
    def test_corrupt_index_is_rebuilt(self, corrupt):
        chat_data = {KNOWN_MEMBERS_KEY: corrupt}

        _remember_member(chat_data, make_user(7, username="Guest"))

        assert chat_data == {
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}}
        }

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


MEMBER_A = make_user(20, "Alice", "A", username="alice")
GUEST = make_user(7, "First", "Last", username="Guest")


class TestResolveTarget:
    def resolve(self, update, chat_data=None):
        context = make_context({} if chat_data is None else chat_data)
        before = copy.deepcopy(context.chat_data)
        result = _resolve_target_user(update, context)
        assert context.chat_data == before
        context.bot.get_chat_member.assert_not_called()
        return result

    def reply_from(self, user, message_id=200, **kwargs):
        return make_message(message_id=message_id, from_user=user, text="hi", **kwargs)

    def test_text_mention_resolves_without_handle_lookup(self):
        target = make_user(30, "Zoë", "Mentioned")
        update = command_update("/kick 🙂 Zoë", text_mentions=[("Zoë", target)])

        assert self.resolve(update) == Resolved(30, "Zoë Mentioned")

    def test_mixed_case_handle_resolves(self):
        update = command_update("/kick 🎉 @GuEsT", mentions=["@GuEsT"])

        result = self.resolve(
            update, {KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}}}
        )

        assert result == Resolved(7, "G", ("guest",))

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(text="/kick @guest", codes=["@guest"]),
            dict(text="/kick spam"),
            dict(text="/kick@ravebot Alice"),
            dict(text="/kick 🙂"),
        ],
        ids=["code-handle", "plain-word", "addressed-name", "emoji"],
    )
    def test_argument_text_never_falls_back_to_reply(self, kwargs):
        update = command_update(**kwargs, reply=self.reply_from(MEMBER_A))

        result = self.resolve(
            update, {KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}}}
        )

        assert result is Failure.NOT_FOUND

    @pytest.mark.parametrize("text", ["/kick", "/kick@ravebot", "/kick  \n "])
    def test_bare_command_falls_back_to_reply(self, text):
        update = command_update(text, reply=self.reply_from(MEMBER_A))

        assert self.resolve(update) == Resolved(20, "Alice A")

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            (
                dict(text="/kick @alice @guest", mentions=["@alice", "@guest"]),
                Failure.AMBIGUOUS,
            ),
            (
                dict(
                    text="/kick @guest Zoë",
                    mentions=["@guest"],
                    text_mentions=[("Zoë", make_user(30, "Zoë", None))],
                ),
                Failure.AMBIGUOUS,
            ),
            (
                dict(
                    text="/kick Zoë Bob",
                    text_mentions=[
                        ("Zoë", make_user(30, "Zoë", None)),
                        ("Bob", make_user(31, "Bob", None)),
                    ],
                ),
                Failure.AMBIGUOUS,
            ),
            (
                dict(text="/kick @guest @nobody", mentions=["@guest", "@nobody"]),
                Failure.NOT_FOUND,
            ),
            (
                dict(text="/kick @guest @GUEST", mentions=["@guest", "@GUEST"]),
                Resolved(7, "G", ("guest",)),
            ),
            (
                dict(
                    text="/kick @guest First",
                    mentions=["@guest"],
                    text_mentions=[("First", GUEST)],
                ),
                Resolved(7, "G", ("guest",)),
            ),
        ],
        ids=[
            "two-handles",
            "handle-and-text-mention",
            "two-text-mentions",
            "one-unknown-handle",
            "same-user-twice",
            "handle-and-text-mention-same-user",
        ],
    )
    def test_several_mentions_must_name_one_user(self, kwargs, expected):
        chat_data = {
            KNOWN_MEMBERS_KEY: {
                "guest": {"user_id": 7, "name": "G"},
                "alice": {"user_id": 20, "name": "Alice A"},
            }
        }

        assert self.resolve(command_update(**kwargs), chat_data) == expected

    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            (
                dict(
                    text="/kick Alice @oldname",
                    text_mentions=[("Alice", MEMBER_A)],
                    mentions=["@oldname"],
                ),
                Resolved(20, "Alice A", ("oldname",)),
            ),
            (
                dict(
                    text="/kick @oldname Alice",
                    mentions=["@oldname"],
                    text_mentions=[("Alice", MEMBER_A)],
                ),
                Resolved(20, "Old Alice", ("oldname",)),
            ),
            (
                dict(text="/kick @alice @OldName", mentions=["@alice", "@OldName"]),
                Resolved(20, "Alice A", ("alice", "oldname")),
            ),
        ],
        ids=["text-mention-then-handle", "handle-then-text-mention", "two-handles"],
    )
    def test_every_handle_naming_one_user_is_kept(self, kwargs, expected):
        chat_data = {
            KNOWN_MEMBERS_KEY: {
                "alice": {"user_id": 20, "name": "Alice A"},
                "oldname": {"user_id": 20, "name": "Old Alice"},
            }
        }

        assert self.resolve(command_update(**kwargs), chat_data) == expected

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(text="/kick thanks @alice", mentions=["@alice"]),
            dict(text="/kick thanks Alice", text_mentions=[("Alice", MEMBER_A)]),
        ],
        ids=["handle", "text-mention"],
    )
    def test_mention_conflicting_with_reply_is_ambiguous(self, kwargs):
        spammer = make_user(66, "Spam", "Mer", username="spammer")
        update = command_update(**kwargs, reply=self.reply_from(spammer))

        result = self.resolve(
            update, {KNOWN_MEMBERS_KEY: {"alice": {"user_id": 20, "name": "Alice A"}}}
        )

        assert result is Failure.AMBIGUOUS

    @pytest.mark.parametrize(
        "reply",
        [
            make_message(message_id=200, from_user=GUEST, text="hi"),
            make_message(
                message_id=200,
                from_user=MEMBER_A,
                forum_topic_created=ForumTopicCreated("Topic", 0x6FB9F0),
                message_thread_id=200,
                is_topic_message=True,
            ),
            make_message(
                message_id=200,
                from_user=User(id=777000, first_name="Telegram", is_bot=False),
                sender_chat=make_chat(-100999, ChatType.CHANNEL),
                text="hi",
            ),
        ],
        ids=["same-user", "topic-root", "channel-post"],
    )
    def test_mention_with_agreeing_or_unresolvable_reply_resolves(self, reply):
        update = command_update("/kick @guest", mentions=["@guest"], reply=reply)

        result = self.resolve(
            update, {KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}}}
        )

        assert result == Resolved(7, "G", ("guest",))

    def test_index_beats_pending_beats_legacy(self):
        update = command_update("/kick @guest", mentions=["@guest"])
        chat_data = {
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "Indexed"}},
            PENDING_KEY: {8: make_entry(name="Pending", username="Guest")},
            "@guest": 9,
        }

        assert self.resolve(update, chat_data) == Resolved(7, "Indexed", ("guest",))

        del chat_data[KNOWN_MEMBERS_KEY]
        assert self.resolve(update, chat_data) == Resolved(8, "Pending", ("guest",))

        del chat_data[PENDING_KEY]
        assert self.resolve(update, chat_data) == Resolved(9, "@guest", ("guest",))

    def test_duplicate_legacy_keys_for_one_user_resolve(self):
        update = command_update("/kick @guest", mentions=["@guest"])

        result = self.resolve(update, {"@Guest": 7, "@guest": 7})

        assert result == Resolved(7, "@guest", ("guest",))

    def test_conflicting_legacy_keys_are_ambiguous(self):
        update = command_update("/kick @guest", mentions=["@guest"])

        result = self.resolve(update, {"@Guest": 7, "@guest": 8})

        assert result is Failure.AMBIGUOUS

    @pytest.mark.parametrize(
        "text, handle, chat_data",
        [
            ("/kick @None", "@None", {"@None": 7}),
            ("/kick @guest", "@guest", {"@guest": "7"}),
            ("/kick @guest", "@guest", {"@guest": True}),
        ],
    )
    def test_literal_none_and_non_int_legacy_values_do_not_resolve(
        self, text, handle, chat_data
    ):
        update = command_update(text, mentions=[handle])

        assert self.resolve(update, chat_data) is Failure.NOT_FOUND

    @pytest.mark.parametrize(
        "chat_data, expected_failure",
        [
            ({}, Failure.NOT_FOUND),
            ({"@Guest": 7, "@guest": 8}, Failure.AMBIGUOUS),
        ],
        ids=["absent-handle", "conflicting-legacy"],
    )
    def test_explicit_handle_never_falls_back(self, chat_data, expected_failure):
        update = command_update(
            "/kick @guest",
            mentions=["@guest"],
            reply=self.reply_from(MEMBER_A),
        )

        result = self.resolve(update, chat_data)

        assert result is expected_failure
        assert result != Resolved(MEMBER_A.id, "Alice A")

    def test_reply_to_ordinary_member(self):
        update = command_update("/kick", reply=self.reply_from(MEMBER_A))

        assert self.resolve(update) == Resolved(20, "Alice A")

    def test_reply_to_join_with_one_human_targets_joiner_not_inviter(self):
        join = make_message(
            message_id=200,
            from_user=make_user(99, "Inviter", None),
            new_chat_members=[BOT_USER, GUEST],
        )
        update = command_update("/kick", reply=join)

        assert self.resolve(update) == Resolved(7, "First Last")

    @pytest.mark.parametrize(
        "members",
        [[BOT_USER], [GUEST, MEMBER_A]],
        ids=["bot-only", "two-humans"],
    )
    def test_reply_to_join_without_single_human_is_not_found(self, members):
        join = make_message(
            message_id=200,
            from_user=make_user(99, "Inviter", None),
            new_chat_members=members,
        )
        update = command_update("/kick", reply=join)

        assert self.resolve(update) is Failure.NOT_FOUND

    @pytest.mark.parametrize("field", ["welcome", "warn"])
    def test_reply_to_own_onboarding_message_targets_pending_member(self, field):
        entry = make_entry(name="Pending Person", **{field: 200})
        update = command_update("/kick", reply=self.reply_from(BOT_USER, 200))

        result = self.resolve(update, {PENDING_KEY: {7: entry}})

        assert result == Resolved(7, "Pending Person")

    def test_reply_to_unrelated_own_message_returns_bot(self):
        entry = make_entry(welcome=201, warn=202)
        update = command_update("/kick", reply=self.reply_from(BOT_USER, 200))

        result = self.resolve(update, {PENDING_KEY: {7: entry}})

        assert result == Resolved(BOT_ID, "Rave")

    @pytest.mark.parametrize(
        "reply",
        [
            None,
            make_message(
                message_id=200,
                from_user=User(id=5, first_name="Other", is_bot=True),
                text="hi",
            ),
            make_message(message_id=200, text="hi"),
            make_message(
                message_id=200,
                from_user=User(id=777000, first_name="Telegram", is_bot=False),
                sender_chat=make_chat(-100999, ChatType.CHANNEL),
                text="hi",
            ),
            make_message(
                message_id=200,
                from_user=User(id=1087968824, first_name="Group", is_bot=True),
                sender_chat=make_chat(),
                text="hi",
            ),
            make_message(
                message_id=200,
                from_user=MEMBER_A,
                forum_topic_created=ForumTopicCreated("Topic", 0x6FB9F0),
                message_thread_id=200,
                is_topic_message=True,
            ),
            make_message(message_id=200, from_user=MEMBER_A, left_chat_member=GUEST),
            make_message(message_id=200, from_user=GUEST, left_chat_member=GUEST),
        ],
        ids=[
            "no-reply",
            "other-bot",
            "no-sender",
            "channel-sender",
            "anonymous-admin",
            "topic-root",
            "removed-by-moderator",
            "left-voluntarily",
        ],
    )
    def test_unresolvable_replies_are_not_found(self, reply):
        update = command_update("/kick", reply=reply)

        assert self.resolve(update) is Failure.NOT_FOUND

    def test_explicit_reply_inside_forum_topic_resolves(self):
        reply = self.reply_from(MEMBER_A, message_thread_id=150, is_topic_message=True)
        update = command_update(
            "/kick", reply=reply, message_thread_id=150, is_topic_message=True
        )

        assert self.resolve(update) == Resolved(20, "Alice A")

    def test_nameless_pending_entry_resolves_with_empty_name(self):
        entry = make_entry(username="Guest", welcome=200)
        del entry["name"]
        chat_data = {PENDING_KEY: {7: entry}}
        by_handle = command_update("/kick @guest", mentions=["@guest"])
        by_reply = command_update("/kick", reply=self.reply_from(BOT_USER, 200))

        assert self.resolve(by_handle, chat_data) == Resolved(7, "", ("guest",))
        assert self.resolve(by_reply, chat_data) == Resolved(7, "")

    @pytest.mark.parametrize("record", [{"user_id": 7}, {"user_id": 7, "name": None}])
    def test_nameless_known_record_resolves_with_empty_name(self, record):
        chat_data = {KNOWN_MEMBERS_KEY: {"guest": record}}
        update = command_update("/kick @guest", mentions=["@guest"])

        assert self.resolve(update, chat_data) == Resolved(7, "", ("guest",))


def live(user, status=ChatMemberStatus.MEMBER, is_member=True):
    return SimpleNamespace(user=user, status=status, is_member=is_member)


def record_bot_calls(context):
    calls = []

    def recorder(name, result=None):
        async def side_effect(*args, **kwargs):
            calls.append((name, kwargs))
            return result

        return side_effect

    async def lookup(**kwargs):
        calls.append(("lookup", kwargs))
        return live(make_user(kwargs["user_id"]))

    context.bot.get_chat_member = AsyncMock(side_effect=lookup)
    context.bot.ban_chat_member = AsyncMock(side_effect=recorder("ban", True))
    context.bot.unban_chat_member = AsyncMock(side_effect=recorder("unban", True))
    context.bot.send_message = AsyncMock(
        side_effect=recorder("send", MagicMock(message_id=51))
    )
    context.bot.delete_message = AsyncMock(side_effect=recorder("delete", True))
    context.job_queue.run_once.side_effect = lambda callback, **kwargs: calls.append(
        ("schedule", {"callback": callback, **kwargs})
    )
    return calls


class TestRemovalPrimitives:
    async def test_supergroup_ban_expires_without_an_unban(self):
        context = make_context()
        calls = record_bot_calls(context)

        removed = await _remove_member(context, CHAT_ID, ChatType.SUPERGROUP, 7)

        assert removed is True
        assert [name for name, _ in calls] == ["ban"]
        context.bot.unban_chat_member.assert_not_awaited()
        ban_kwargs = calls[0][1]
        assert ban_kwargs["chat_id"] == CHAT_ID
        assert ban_kwargs["user_id"] == 7
        until = ban_kwargs["until_date"]
        assert until.tzinfo is not None
        seconds_ahead = (
            until - datetime.datetime.now(datetime.timezone.utc)
        ).total_seconds()
        assert 110 <= seconds_ahead <= 130

    async def test_basic_group_ban_has_no_window_or_unban(self):
        context = make_context()
        calls = record_bot_calls(context)

        removed = await _remove_member(context, CHAT_ID, ChatType.GROUP, 7)

        assert removed is True
        assert calls == [("ban", {"chat_id": CHAT_ID, "user_id": 7})]
        context.bot.unban_chat_member.assert_not_awaited()

    @pytest.mark.parametrize("chat_type", [ChatType.PRIVATE, ChatType.CHANNEL, None])
    async def test_other_chat_types_are_not_removed(self, chat_type):
        context = make_context()
        calls = record_bot_calls(context)

        assert await _remove_member(context, CHAT_ID, chat_type, 7) is False
        assert calls == []

    @pytest.mark.parametrize("chat_type", [ChatType.SUPERGROUP, ChatType.GROUP])
    @pytest.mark.parametrize("error", [TimedOut(), Forbidden("no rights")])
    async def test_ban_failure_is_not_removal(self, chat_type, error):
        context = make_context()
        record_bot_calls(context)
        context.bot.ban_chat_member.side_effect = error

        assert await _remove_member(context, CHAT_ID, chat_type, 7) is False
        context.bot.unban_chat_member.assert_not_awaited()

    async def test_notice_is_html_and_expires(self):
        context = make_context()
        calls = record_bot_calls(context)

        await _post_kick_notice(context, CHAT_ID, 7, "<A>")

        assert [name for name, _ in calls] == ["send", "schedule"]
        assert calls[0][1] == {
            "chat_id": CHAT_ID,
            "text": kick_message.format(name=get_mention(7, "<A>")),
            "parse_mode": ParseMode.HTML,
        }
        assert "&lt;A&gt;" in calls[0][1]["text"]
        context.job_queue.run_once.assert_called_once_with(
            delete_kick_message,
            when=300,
            chat_id=CHAT_ID,
            user_id=7,
            data={"message_id": 51},
            name=f"kick_msg:{CHAT_ID}:7",
            job_kwargs={"misfire_grace_time": 300},
        )
        assert KICK_NOTICE_TTL_SECONDS == 300
        assert JOB_KWARGS == {"misfire_grace_time": 300}

    async def test_failed_notice_schedules_nothing(self):
        context = make_context()
        record_bot_calls(context)
        context.bot.send_message.side_effect = Forbidden("no rights")

        await _post_kick_notice(context, CHAT_ID, 7, "A")

        context.job_queue.run_once.assert_not_called()

    @pytest.mark.parametrize("error", [Forbidden("no"), NetworkError("down")])
    async def test_kick_notice_deletion_is_best_effort(self, error):
        context = make_context()
        context.job = make_job({"message_id": 51})
        context.bot.delete_message.side_effect = error

        await delete_kick_message(context)

        context.bot.delete_message.assert_awaited_once_with(
            chat_id=CHAT_ID, message_id=51
        )


@pytest.fixture(autouse=True)
def reset_active_removals():
    onboarding._active_removals.clear()
    yield
    onboarding._active_removals.clear()


def idle_job(generation="g1", chat_type=ChatType.SUPERGROUP, user_id=7):
    return make_job({"generation": generation, "chat_type": chat_type}, user_id=user_id)


def idle_context(entry=None, chat_type=ChatType.SUPERGROUP, **chat_data):
    pending = {} if entry is None else {7: entry}
    context = make_context({PENDING_KEY: pending, **chat_data})
    context.job = idle_job(chat_type=chat_type)
    return context


class TestIdleKick:
    @pytest.mark.parametrize(
        "data",
        [None, "g1", {}, {"generation": None}, {"generation": "other"}],
    )
    async def test_unmatched_job_does_nothing(self, data):
        context = idle_context(make_entry(welcome=11))
        calls = record_bot_calls(context)
        context.job = make_job(data)

        await kick_idle(context)

        assert calls == []
        assert 7 in context.chat_data[PENDING_KEY]

    async def test_missing_entry_does_nothing(self):
        context = idle_context()
        calls = record_bot_calls(context)

        await kick_idle(context)

        assert calls == []

    async def test_claimed_key_reschedules_without_popping(self):
        entry = make_entry(welcome=11)
        context = idle_context(entry, **{"welcome_7": 11, "@guest": 7})
        calls = record_bot_calls(context)
        context.user_data["new_member"] = True
        onboarding._active_removals.add((CHAT_ID, 7))

        await kick_idle(context)

        context.job_queue.run_once.assert_called_once_with(
            kick_idle,
            when=60,
            chat_id=CHAT_ID,
            user_id=7,
            data=context.job.data,
            name=f"onboarding:{CHAT_ID}:7",
            job_kwargs={"misfire_grace_time": 300},
        )
        assert [name for name, _ in calls] == ["schedule"]
        assert context.chat_data[PENDING_KEY] == {7: entry}
        assert context.chat_data["welcome_7"] == 11
        assert context.chat_data["@guest"] == 7
        assert context.user_data == {"new_member": True}
        assert KICK_RETRY_SECONDS == 60

    @pytest.mark.parametrize(
        "deferrals, next_deferrals",
        [(None, 1), (0, 1), (5, 6), ("x", 1), (-3, 1), (True, 1)],
    )
    async def test_queued_updates_defer_the_kick(self, deferrals, next_deferrals):
        entry = make_entry(welcome=11)
        context = idle_context(entry, **{"welcome_7": 11})
        if deferrals is not None:
            context.job.data["queue_deferrals"] = deferrals
        context.application.update_queue.empty.return_value = False
        calls = record_bot_calls(context)

        await kick_idle(context)

        assert [name for name, _ in calls] == ["schedule"]
        assert calls[0][1] == {
            "callback": kick_idle,
            "when": 10,
            "chat_id": CHAT_ID,
            "user_id": 7,
            "data": {
                "generation": "g1",
                "chat_type": ChatType.SUPERGROUP,
                "queue_deferrals": next_deferrals,
            },
            "name": f"onboarding:{CHAT_ID}:7",
            "job_kwargs": {"misfire_grace_time": None},
        }
        assert context.chat_data == {PENDING_KEY: {7: entry}, "welcome_7": 11}
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "deferrals, warned", [(6, True), (7, False), (12, True), (50, False)]
    )
    async def test_long_backlog_keeps_deferring(self, mocker, deferrals, warned):
        log = mocker.patch("onboarding.logger")
        entry = make_entry(welcome=11)
        context = idle_context(entry)
        context.job.data["queue_deferrals"] = deferrals
        context.application.update_queue.empty.return_value = False
        calls = record_bot_calls(context)

        await kick_idle(context)

        assert names(calls) == ["schedule"]
        assert calls[0][1]["when"] == 10
        assert calls[0][1]["data"]["queue_deferrals"] == deferrals + 1
        assert context.chat_data[PENDING_KEY] == {7: entry}
        if warned:
            log.warning.assert_called_once_with(
                f"Kick of user 7 in chat {CHAT_ID} is still waiting for "
                f"queued updates after {deferrals} deferrals"
            )
        else:
            log.warning.assert_not_called()

    async def test_whois_queued_behind_a_slow_update_is_not_kicked(self, replies):
        context = idle_context(make_entry(welcome=11, warn=12))
        context.application.update_queue = asyncio.Queue()
        whois = whois_update()
        context.application.update_queue.put_nowait(whois)
        calls = record_bot_calls(context)

        await kick_idle(context)
        [deferred] = retries(calls)
        assert deferred["when"] == 10

        await whois_reply_command(
            context.application.update_queue.get_nowait(), context
        )
        await replay(context, deferred)

        context.bot.get_chat_member.assert_not_awaited()
        context.bot.ban_chat_member.assert_not_awaited()
        context.bot.send_message.assert_not_awaited()
        assert names(calls) == ["schedule"]
        assert context.chat_data[PENDING_KEY] == {}
        replies.html.assert_awaited_once_with(
            success_message.format(name=get_mention(7, "First Last"))
        )

    async def test_update_queued_during_lookup_defers_the_kick(self):
        entry = make_entry(welcome=11)
        context = idle_context(entry)
        context.application.update_queue = asyncio.Queue()
        calls = record_bot_calls(context)

        async def lookup(**kwargs):
            calls.append(("lookup", kwargs))
            context.application.update_queue.put_nowait(whois_update())
            return live(make_user(kwargs["user_id"]))

        context.bot.get_chat_member.side_effect = lookup

        await kick_idle(context)

        assert names(calls) == ["lookup", "schedule"]
        [deferred] = retries(calls)
        assert deferred["when"] == 10
        assert deferred["data"] == {
            "generation": "g1",
            "chat_type": ChatType.SUPERGROUP,
            "queue_deferrals": 1,
        }
        context.bot.ban_chat_member.assert_not_awaited()
        assert context.chat_data == {PENDING_KEY: {7: entry}}
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "status",
        [ChatMemberStatus.MEMBER, ChatMemberStatus.RESTRICTED],
    )
    async def test_supergroup_state_consumed_before_ban_then_ordered(self, status):
        entry = make_entry(name="<Guest>", welcome=11, warn=12, joined=13)
        context = idle_context(
            entry,
            **{
                "welcome_7": 11,
                "joined_7": 13,
                "7": True,
                "@guest": 7,
                "@other": 8,
                KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}},
            },
        )
        context.user_data.update(new_member=True, event="keep")
        calls = record_bot_calls(context)
        seen = {}

        async def lookup(**kwargs):
            seen["claimed_during_lookup"] = (CHAT_ID, 7) in onboarding._active_removals
            seen["pending_during_lookup"] = dict(context.chat_data[PENDING_KEY])
            calls.append(("lookup", kwargs))
            return live(GUEST, status)

        async def ban(**kwargs):
            seen["pending"] = dict(context.chat_data[PENDING_KEY])
            seen["keys"] = set(context.chat_data)
            seen["known"] = dict(context.chat_data[KNOWN_MEMBERS_KEY])
            seen["user_data"] = dict(context.user_data)
            seen["claimed"] = (CHAT_ID, 7) in onboarding._active_removals
            calls.append(("ban", kwargs))
            return True

        context.bot.get_chat_member.side_effect = lookup
        context.bot.ban_chat_member.side_effect = ban

        await kick_idle(context)

        assert seen == {
            "claimed_during_lookup": True,
            "pending_during_lookup": {7: entry},
            "pending": {},
            "keys": {PENDING_KEY, KNOWN_MEMBERS_KEY, "@other"},
            "known": {},
            "user_data": {"event": "keep"},
            "claimed": True,
        }
        assert [name for name, _ in calls] == [
            "lookup",
            "ban",
            "send",
            "schedule",
            "delete",
            "delete",
            "delete",
        ]
        assert calls[0][1] == {"chat_id": CHAT_ID, "user_id": 7}
        assert "until_date" in calls[1][1]
        assert "&lt;Guest&gt;" in calls[2][1]["text"]
        assert calls[3][1]["name"] == f"kick_msg:{CHAT_ID}:7"
        assert deleted_ids(context) == [11, 12, 13]
        context.bot.unban_chat_member.assert_not_awaited()
        assert onboarding._active_removals == set()

    async def test_basic_group_has_no_unban(self):
        context = idle_context(make_entry(welcome=11), chat_type=ChatType.GROUP)
        calls = record_bot_calls(context)

        await kick_idle(context)

        assert [name for name, _ in calls] == [
            "lookup",
            "ban",
            "send",
            "schedule",
            "delete",
        ]
        assert calls[1][1] == {"chat_id": CHAT_ID, "user_id": 7}
        context.bot.unban_chat_member.assert_not_awaited()

    async def test_nameless_entry_is_announced_by_live_name(self):
        context = idle_context(make_entry(name="", welcome=11))
        calls = record_bot_calls(context)

        await kick_idle(context)

        assert names(calls)[:3] == ["lookup", "ban", "send"]
        assert calls[2][1]["text"] == kick_message.format(
            name=get_mention(7, "First Last")
        )

    async def test_ban_failure_consumes_entry_without_notice_or_retry(self):
        context = idle_context(make_entry(welcome=11, warn=12))
        calls = record_bot_calls(context)
        context.bot.ban_chat_member.side_effect = Forbidden("no rights")

        await kick_idle(context)

        assert [name for name, _ in calls] == ["lookup"]
        assert context.chat_data[PENDING_KEY] == {}
        assert onboarding._active_removals == set()
        context.bot.send_message.assert_not_awaited()
        context.bot.delete_message.assert_not_awaited()

    @pytest.mark.parametrize(
        "status, is_member",
        [
            (ChatMemberStatus.LEFT, False),
            (ChatMemberStatus.BANNED, False),
            (ChatMemberStatus.RESTRICTED, False),
        ],
    )
    async def test_member_already_gone_is_released_without_ban(self, status, is_member):
        entry = make_entry(welcome=11, warn=12, joined=13)
        context = idle_context(
            entry,
            **{
                "welcome_7": 11,
                "7": True,
                "@guest": 7,
                KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}},
            },
        )
        context.user_data.update(new_member=True, event="keep")
        calls = record_bot_calls(context)
        context.bot.get_chat_member.side_effect = None
        context.bot.get_chat_member.return_value = live(GUEST, status, is_member)

        await kick_idle(context)

        context.bot.ban_chat_member.assert_not_awaited()
        context.bot.send_message.assert_not_awaited()
        assert [name for name, _ in calls] == ["delete", "delete"]
        assert deleted_ids(context) == [11, 12]
        assert context.chat_data == {PENDING_KEY: {}, KNOWN_MEMBERS_KEY: {}}
        assert context.user_data == {"event": "keep"}
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "status", [ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR]
    )
    async def test_promoted_member_completes_silently(self, status):
        entry = make_entry(welcome=11, warn=12, joined=13)
        known = {"guest": {"user_id": 7, "name": "G"}}
        context = idle_context(
            entry, **{"welcome_7": 11, "7": True, "@guest": 7, KNOWN_MEMBERS_KEY: known}
        )
        context.user_data.update(new_member=True, event="keep")
        calls = record_bot_calls(context)
        context.bot.get_chat_member.side_effect = None
        context.bot.get_chat_member.return_value = live(GUEST, status)

        await kick_idle(context)

        assert calls == []
        context.bot.ban_chat_member.assert_not_awaited()
        context.bot.delete_message.assert_not_awaited()
        assert context.chat_data == {
            PENDING_KEY: {},
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}},
        }
        assert context.user_data == {"event": "keep"}
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize("error", [Forbidden("no rights"), TimedOut()])
    async def test_failed_lookup_fails_closed(self, error):
        entry = make_entry(welcome=11, warn=12)
        context = idle_context(entry, **{"welcome_7": 11, "@guest": 7})
        context.user_data["new_member"] = True
        before = pickle.dumps(context.chat_data)
        calls = record_bot_calls(context)
        context.bot.get_chat_member.side_effect = error

        await kick_idle(context)

        assert calls == []
        assert pickle.dumps(context.chat_data) == before
        assert context.user_data == {"new_member": True}
        context.bot.ban_chat_member.assert_not_awaited()
        context.bot.send_message.assert_not_awaited()
        context.job_queue.run_once.assert_not_called()
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "during_lookup",
        ["whois", "rejoin", "guestlist"],
    )
    async def test_generation_is_rechecked_after_lookup(self, during_lookup):
        context = idle_context(make_entry(welcome=11, warn=12))
        calls = record_bot_calls(context)
        newer = make_entry("g2", welcome=61, joined=301)

        async def lookup(**kwargs):
            pending = context.chat_data[PENDING_KEY]
            if during_lookup == "rejoin":
                pending[7] = newer
            else:
                pending.pop(7)
            return live(GUEST)

        context.bot.get_chat_member.side_effect = lookup

        await kick_idle(context)

        assert calls == []
        context.bot.ban_chat_member.assert_not_awaited()
        context.bot.send_message.assert_not_awaited()
        expected = {7: newer} if during_lookup == "rejoin" else {}
        assert context.chat_data[PENDING_KEY] == expected
        assert onboarding._active_removals == set()

    async def test_notice_or_delete_failure_keeps_remaining_cleanup(self):
        context = idle_context(make_entry(welcome=11, warn=12, joined=13))
        record_bot_calls(context)
        context.bot.send_message.side_effect = Forbidden("no rights")
        context.bot.delete_message.side_effect = [NetworkError("down"), True, True]

        await kick_idle(context)

        assert deleted_ids(context) == [11, 12, 13]
        context.job_queue.run_once.assert_not_called()

    async def test_shared_join_survives_for_other_pending_member(self):
        context = idle_context(make_entry(welcome=11, joined=13))
        context.chat_data[PENDING_KEY][8] = make_entry("g8", joined=13)
        record_bot_calls(context)

        await kick_idle(context)

        assert deleted_ids(context) == [11]

    async def test_concurrent_kicks_delete_a_shared_join_once(self):
        first = idle_context(make_entry(welcome=11, joined=30))
        first.chat_data[PENDING_KEY][8] = make_entry(
            "g8", name="Second", welcome=21, joined=30
        )
        second = make_context(first.chat_data)
        second.job = idle_job("g8", user_id=8)
        first_calls = record_bot_calls(first)
        record_bot_calls(second)
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_ban(**kwargs):
            first_calls.append(("ban", kwargs))
            entered.set()
            await release.wait()
            return True

        first.bot.ban_chat_member.side_effect = slow_ban
        first_kick = asyncio.create_task(kick_idle(first))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await kick_idle(second)
        finally:
            release.set()
            await asyncio.wait_for(first_kick, 2)

        assert deleted_ids(first) == [11]
        assert deleted_ids(second) == [21, 30]
        assert first.chat_data[PENDING_KEY] == {}


class TestWarning:
    @pytest.mark.parametrize(
        "pending, data",
        [
            ({}, {"generation": "g1"}),
            ({7: make_entry("g2")}, {"generation": "g1"}),
            ({7: "broken"}, {"generation": "g1"}),
            ({7: make_entry()}, None),
            ({7: make_entry()}, {"chat_type": ChatType.SUPERGROUP}),
        ],
    )
    async def test_unmatched_job_sends_nothing(self, pending, data):
        context = make_context({PENDING_KEY: pending})
        context.job = make_job(data)

        await warn_idle(context)

        context.bot.send_message.assert_not_awaited()
        context.job_queue.run_once.assert_not_called()

    async def test_warning_records_id_and_schedules_same_generation_kick(self):
        entry = make_entry(name="<Guest>", welcome=11)
        context = idle_context(entry)
        context.bot.send_message.return_value = MagicMock(message_id=71)

        await warn_idle(context)

        context.bot.send_message.assert_awaited_once_with(
            chat_id=CHAT_ID,
            text=warn_message.format(name=get_mention(7, "<Guest>")),
            parse_mode=ParseMode.HTML,
        )
        assert entry["warn_msg_id"] == 71
        context.job_queue.run_once.assert_called_once_with(
            kick_idle,
            when=1800,
            chat_id=CHAT_ID,
            user_id=7,
            data={"generation": "g1", "chat_type": ChatType.SUPERGROUP},
            name=f"onboarding:{CHAT_ID}:7",
            job_kwargs={"misfire_grace_time": 300},
        )
        assert KICK_DELAY_SECONDS == 1800

    async def test_send_failure_still_schedules_kick(self, mocker):
        log = mocker.patch("onboarding.logger")
        entry = make_entry()
        context = idle_context(entry)
        context.bot.send_message.side_effect = Forbidden("no rights")

        await warn_idle(context)

        assert entry["warn_msg_id"] is None
        context.job_queue.run_once.assert_called_once()
        assert context.job_queue.run_once.call_args.kwargs["data"] == context.job.data
        assert "no rights" in log.warning.call_args.args[0]

    @pytest.mark.parametrize("delete_error", [None, NetworkError("down")])
    async def test_completion_during_send_deletes_only_the_warning(self, delete_error):
        context = idle_context(make_entry(welcome=11))
        context.bot.delete_message.side_effect = delete_error

        async def send(**kwargs):
            context.chat_data[PENDING_KEY].pop(7)
            return MagicMock(message_id=71)

        context.bot.send_message.side_effect = send

        await warn_idle(context)

        assert deleted_ids(context) == [71]
        context.job_queue.run_once.assert_not_called()

    @pytest.mark.parametrize("delete_error", [None, NetworkError("down")])
    async def test_warn_rejoin_during_send(self, delete_error):
        context = idle_context(make_entry("g1", welcome=10))
        context.bot.delete_message.side_effect = delete_error
        new_entry = make_entry("g2", welcome=12)
        new_entry_snapshot = copy.deepcopy(new_entry)

        async def send(**kwargs):
            context.chat_data[PENDING_KEY][7] = new_entry
            return MagicMock(message_id=71)

        context.bot.send_message.side_effect = send

        await warn_idle(context)

        assert deleted_ids(context) == [71]
        assert context.chat_data[PENDING_KEY][7] == new_entry_snapshot
        context.job_queue.run_once.assert_not_called()

    async def test_failed_send_after_completion_schedules_nothing(self):
        context = idle_context(make_entry())

        async def send(**kwargs):
            context.chat_data[PENDING_KEY].pop(7)
            raise NetworkError("down")

        context.bot.send_message.side_effect = send

        await warn_idle(context)

        context.bot.delete_message.assert_not_awaited()
        context.job_queue.run_once.assert_not_called()

    async def test_warn_stamps_warned_at(self, frozen_time):
        frozen_time.time.return_value = JOIN_TS + WARN_DELAY_SECONDS
        entry = make_entry(joined_at=JOIN_TS, chat_type="supergroup")
        context = idle_context(entry)
        context.bot.send_message.return_value = MagicMock(message_id=71)

        await warn_idle(context)

        assert entry["warn_msg_id"] == 71
        assert entry["warned_at"] == JOIN_TS + WARN_DELAY_SECONDS
        assert entry["joined_at"] == JOIN_TS
        assert context.job_queue.run_once.call_args.kwargs["when"] == 1800
        assert context.job_queue.run_once.call_args.kwargs["job_kwargs"] == JOB_KWARGS

    async def test_failed_warn_sets_no_warned_at(self, frozen_time):
        entry = make_entry(joined_at=JOIN_TS, chat_type="supergroup")
        context = idle_context(entry)
        context.bot.send_message.side_effect = TimedOut("slow")

        await warn_idle(context)

        assert entry["warn_msg_id"] is None
        assert "warned_at" not in entry
        context.job_queue.run_once.assert_called_once()
        assert context.job_queue.run_once.call_args.args == (kick_idle,)
        assert context.job_queue.run_once.call_args.kwargs["when"] == 1800


INVITER = make_user(99, "Inviter", None, "inviter")
SECOND = make_user(8, "Second", None, None)


def join_update(*members, chat=None, inviter=INVITER, message_id=300):
    message = make_message(
        message_id, chat=chat, from_user=inviter, new_chat_members=list(members)
    )
    return Update(update_id=1, message=message)


def scheduled(context):
    return [call.kwargs for call in context.job_queue.run_once.call_args_list]


class TestEnrollment:
    async def test_join_batch_enrolls_each_human(self, frozen_time):
        context = make_context()
        context.bot.send_message.side_effect = [
            MagicMock(message_id=61),
            MagicMock(message_id=62),
        ]

        await new_member_welcome_command(join_update(BOT_USER, GUEST, SECOND), context)

        pending = context.chat_data[PENDING_KEY]
        assert set(pending) == {7, 8}
        generations = {pending[7]["generation"], pending[8]["generation"]}
        assert len(generations) == 2
        assert all(re.fullmatch(r"[0-9a-f]{32}", g) for g in generations)
        assert pending[7] == make_entry(
            pending[7]["generation"],
            name="First Last",
            username="Guest",
            welcome=61,
            joined=300,
            joined_at=JOIN_TS,
            chat_type="supergroup",
        )
        assert pending[8] == make_entry(
            pending[8]["generation"],
            name="Second",
            welcome=62,
            joined=300,
            joined_at=JOIN_TS,
            chat_type="supergroup",
        )
        assert context.user_data == {}
        assert context.chat_data[KNOWN_MEMBERS_KEY] == {
            "guest": {"user_id": 7, "name": "First Last"}
        }
        assert [call.args for call in context.job_queue.run_once.call_args_list] == [
            (warn_idle,),
            (warn_idle,),
        ]
        assert scheduled(context) == [
            {
                "when": 5400,
                "chat_id": CHAT_ID,
                "user_id": user_id,
                "data": {
                    "generation": pending[user_id]["generation"],
                    "chat_type": ChatType.SUPERGROUP,
                },
                "name": f"onboarding:{CHAT_ID}:{user_id}",
                "job_kwargs": {"misfire_grace_time": 300},
            }
            for user_id in (7, 8)
        ]
        assert [call.kwargs for call in context.bot.send_message.await_args_list] == [
            {
                "chat_id": CHAT_ID,
                "text": welcome_message.format(name=get_mention(user_id, name)),
                "parse_mode": ParseMode.HTML,
                "disable_web_page_preview": False,
            }
            for user_id, name in ((7, "First Last"), (8, "Second"))
        ]
        assert WARN_DELAY_SECONDS == 5400

    async def test_bot_only_join_creates_no_state(self):
        context = make_context()

        await new_member_welcome_command(join_update(BOT_USER), context)

        assert context.chat_data == {}
        context.job_queue.run_once.assert_not_called()

    async def test_failed_welcome_keeps_timer_and_welcomes_next(self):
        context = make_context()
        context.bot.send_message.side_effect = [
            Forbidden("no rights"),
            MagicMock(message_id=62),
        ]

        await new_member_welcome_command(join_update(GUEST, SECOND), context)

        pending = context.chat_data[PENDING_KEY]
        assert pending[7]["welcome_msg_id"] is None
        assert pending[8]["welcome_msg_id"] == 62
        assert [kwargs["user_id"] for kwargs in scheduled(context)] == [7, 8]

    async def test_member_without_username_writes_no_alias_or_index(self):
        context = make_context()
        context.bot.send_message.return_value = MagicMock(message_id=62)

        await new_member_welcome_command(join_update(SECOND), context)

        assert set(context.chat_data) == {PENDING_KEY}
        assert context.chat_data[PENDING_KEY][8]["username"] is None

    async def test_rejoin_replaces_entry_before_deleting_old_messages(
        self, frozen_time
    ):
        old_entry = make_entry("old", welcome=11, warn=12, joined=13)
        context = make_context(
            {
                PENDING_KEY: {7: old_entry},
                "welcome_7": 11,
                "joined_7": 15,
                "7": "First Last",
                "@Guest": 7,
            }
        )
        old_job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [old_job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        context.bot.send_message.return_value = MagicMock(message_id=61)
        seen = []

        async def delete(**kwargs):
            entry = context.chat_data[PENDING_KEY][7]
            seen.append((entry["generation"], old_job.schedule_removal.called))

        context.bot.delete_message.side_effect = delete

        await new_member_welcome_command(join_update(GUEST), context)

        new_entry = context.chat_data[PENDING_KEY][7]
        assert new_entry["generation"] != "old"
        assert seen == [(new_entry["generation"], True)] * 4
        assert deleted_ids(context) == [11, 12, 13, 15]
        assert set(context.chat_data) == {PENDING_KEY, KNOWN_MEMBERS_KEY}
        assert new_entry == make_entry(
            new_entry["generation"],
            username="Guest",
            welcome=61,
            joined=300,
            joined_at=JOIN_TS,
            chat_type="supergroup",
        )

    async def test_returning_member_keeps_legacy_history(self):
        context = make_context(
            {
                "welcome_7": 11,
                "warn_7": 12,
                "joined_7": 15,
                "7": "First Last",
                "@Guest": 7,
            }
        )
        context.bot.send_message.return_value = MagicMock(message_id=61)

        await new_member_welcome_command(join_update(GUEST), context)

        context.bot.delete_message.assert_not_awaited()
        assert set(context.chat_data) == {PENDING_KEY, KNOWN_MEMBERS_KEY}
        new_entry = context.chat_data[PENDING_KEY][7]
        assert new_entry["welcome_msg_id"] == 61

    async def test_batch_enrolls_everyone_before_any_await(self):
        context = make_context(
            {PENDING_KEY: {8: make_entry("old", name="Second", welcome=21)}}
        )
        stale_runs = []
        welcome_ids = iter([61, 62])

        async def send(**kwargs):
            if not stale_runs:
                pending = context.chat_data[PENDING_KEY]
                stale_runs.append(
                    {
                        "generations": {
                            uid: e["generation"] for uid, e in pending.items()
                        },
                        "scheduled": [job["user_id"] for job in scheduled(context)],
                    }
                )
                stale = make_context(context.chat_data)
                stale_calls = record_bot_calls(stale)
                stale.job = idle_job("old", user_id=8)
                await kick_idle(stale)
                stale_runs.append(stale_calls)
            return MagicMock(message_id=next(welcome_ids))

        context.bot.send_message.side_effect = send

        await new_member_welcome_command(join_update(GUEST, SECOND), context)

        before_first_send, stale_calls = stale_runs
        assert set(before_first_send["generations"]) == {7, 8}
        assert before_first_send["generations"][8] != "old"
        assert before_first_send["scheduled"] == [7, 8]
        assert stale_calls == []
        pending = context.chat_data[PENDING_KEY]
        assert pending[8]["generation"] == before_first_send["generations"][8]
        assert (pending[7]["welcome_msg_id"], pending[8]["welcome_msg_id"]) == (61, 62)
        assert deleted_ids(context) == [21]

    async def test_stale_callbacks_after_rejoin_do_nothing(self):
        context = make_context({PENDING_KEY: {7: make_entry("old", welcome=11)}})
        context.bot.send_message.return_value = MagicMock(message_id=61)
        await new_member_welcome_command(join_update(GUEST), context)
        new_entry = copy.deepcopy(context.chat_data[PENDING_KEY][7])

        for callback in (warn_idle, kick_idle):
            stale = make_context(context.chat_data)
            calls = record_bot_calls(stale)
            stale.job = idle_job("old")

            await callback(stale)

            assert calls == []
        assert context.chat_data[PENDING_KEY][7] == new_entry

    async def test_welcome_is_not_stored_on_a_newer_enrollment(self):
        context = make_context()
        newer = make_entry("newer", username="Guest", joined=301)

        async def send(**kwargs):
            context.chat_data[PENDING_KEY][7] = newer
            return MagicMock(message_id=61)

        context.bot.send_message.side_effect = send

        await new_member_welcome_command(join_update(GUEST), context)

        assert context.chat_data[PENDING_KEY][7] is newer
        assert newer["welcome_msg_id"] is None

    async def test_same_user_in_two_chats_is_independent(self):
        job_a = MagicMock(chat_id=CHAT_ID)
        legacy_a = MagicMock(chat_id=CHAT_ID)
        jobs = {f"onboarding:{CHAT_ID}:7": [job_a], "7": [legacy_a]}
        context_b = make_context()
        context_b.job_queue.get_jobs_by_name.side_effect = lambda name: jobs.get(
            name, ()
        )
        context_b.bot.send_message.return_value = MagicMock(message_id=61)

        await new_member_welcome_command(
            join_update(GUEST, chat=make_chat(OTHER_CHAT_ID)), context_b
        )

        job_a.schedule_removal.assert_not_called()
        legacy_a.schedule_removal.assert_not_called()
        assert scheduled(context_b)[0]["name"] == f"onboarding:{OTHER_CHAT_ID}:7"
        assert scheduled(context_b)[0]["chat_id"] == OTHER_CHAT_ID

    async def test_basic_group_enrollment_records_chat_type(self):
        context = make_context()
        context.bot.send_message.return_value = MagicMock(message_id=61)

        await new_member_welcome_command(
            join_update(GUEST, chat=make_chat(chat_type=ChatType.GROUP)), context
        )

        assert scheduled(context)[0]["data"]["chat_type"] == ChatType.GROUP
        assert context.chat_data[PENDING_KEY][7]["chat_type"] == "group"

    @pytest.mark.parametrize(
        "chat_type, expected",
        [(ChatType.SUPERGROUP, "supergroup"), (ChatType.GROUP, "group")],
    )
    async def test_joined_at_and_chat_type_are_plain(
        self, frozen_time, chat_type, expected
    ):
        context = make_context()
        context.bot.send_message.return_value = MagicMock(message_id=61)

        await new_member_welcome_command(
            join_update(GUEST, chat=make_chat(chat_type=chat_type)), context
        )

        entry = context.chat_data[PENDING_KEY][7]
        assert type(entry["chat_type"]) is str
        assert entry["chat_type"] == expected
        assert type(entry["joined_at"]) is float
        assert entry["joined_at"] == JOIN_TS
        assert "warned_at" not in entry

    async def test_enrollment_pickle_subtrees(self, tmp_path):
        context = make_context()
        context.bot.send_message.side_effect = [
            MagicMock(message_id=61),
            MagicMock(message_id=62),
        ]
        await new_member_welcome_command(join_update(GUEST, SECOND), context)

        restored = pickle.loads(pickle.dumps(context.chat_data))

        def assert_plain(value):
            assert type(value) in (dict, int, float, str, type(None))
            if isinstance(value, dict):
                for key, item in value.items():
                    assert_plain(key)
                    assert_plain(item)

        assert restored == context.chat_data
        assert_plain(restored[PENDING_KEY])
        assert_plain(restored[KNOWN_MEMBERS_KEY])

        await JsonPersistence(tmp_path / "s.json").update_chat_data(
            CHAT_ID, context.chat_data
        )
        reloaded = await JsonPersistence(tmp_path / "s.json").get_chat_data()
        assert reloaded[CHAT_ID][PENDING_KEY] == context.chat_data[PENDING_KEY]
        assert (
            reloaded[CHAT_ID][KNOWN_MEMBERS_KEY] == context.chat_data[KNOWN_MEMBERS_KEY]
        )
        assert_plain(reloaded[CHAT_ID][PENDING_KEY])


@pytest.fixture
def replies(mocker):
    return SimpleNamespace(
        html=mocker.patch.object(Message, "reply_html", new_callable=AsyncMock),
        text=mocker.patch.object(Message, "reply_text", new_callable=AsyncMock),
    )


def whois_update(user=GUEST, chat=None, text="#whois Hi, I'm new"):
    message = make_message(400, chat=chat, from_user=user, text=text)
    return Update(update_id=2, message=message)


def pending_context(entry=None, user_data=None, **chat_data):
    pending = {7: make_entry(username="Guest", welcome=11) if entry is None else entry}
    return make_context({PENDING_KEY: pending, **chat_data}, user_data)


class TestCompletion:
    async def test_invitee_introduction_completes_without_deleting(self, replies):
        context = pending_context(
            make_entry(username="Guest", welcome=11, warn=12, joined=13),
            {"new_member": True, "event": "keep"},
            **{
                "welcome_7": 11,
                "7": "First Last",
                "@Guest": 7,
                "@other": 8,
                KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}},
            },
        )
        job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        seen = {}

        async def reply(text):
            seen["chat_data"] = copy.deepcopy(context.chat_data)
            seen["user_data"] = dict(context.user_data)
            seen["cancelled"] = job.schedule_removal.called

        replies.html.side_effect = reply

        await whois_reply_command(whois_update(), context)

        expected_chat_data = {
            PENDING_KEY: {},
            "@other": 8,
            KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}},
        }
        assert seen == {
            "chat_data": expected_chat_data,
            "user_data": {"event": "keep"},
            "cancelled": True,
        }
        replies.html.assert_awaited_once_with(
            success_message.format(name=get_mention(7, "First Last"))
        )
        context.bot.delete_message.assert_not_awaited()
        assert context.chat_data == expected_chat_data

    async def test_introduction_completes_with_no_scheduled_jobs(self, replies):
        context = pending_context()

        await whois_reply_command(whois_update(), context)

        assert context.chat_data[PENDING_KEY] == {}
        replies.html.assert_awaited_once()

    async def test_reply_uses_escaped_current_name(self, replies):
        context = pending_context()
        renamed = make_user(7, "<New>", None, "Guest")

        await whois_reply_command(whois_update(renamed), context)

        replies.html.assert_awaited_once_with(
            success_message.format(name=get_mention(7, "<New>"))
        )
        assert "&lt;New&gt;" in replies.html.await_args.args[0]

    async def test_inviter_introduction_does_nothing(self, replies):
        context = pending_context(user_data={"new_member": True})
        before = pickle.dumps(context.chat_data)

        await whois_reply_command(whois_update(INVITER), context)

        replies.html.assert_not_awaited()
        assert pickle.dumps(context.chat_data) == before
        assert context.user_data == {"new_member": True}

    async def test_introduction_in_other_chat_does_nothing(self, replies):
        context_a = pending_context()
        context_b = make_context(user_data={"new_member": True})

        await whois_reply_command(
            whois_update(chat=make_chat(OTHER_CHAT_ID)), context_b
        )

        replies.html.assert_not_awaited()
        assert context_b.chat_data == {}
        assert context_b.user_data == {"new_member": True}
        assert 7 in context_a.chat_data[PENDING_KEY]

    async def test_legacy_only_member_is_not_pending(self, replies):
        context = make_context(
            {"welcome_7": 11, "joined_7": 13, "7": "First Last", "@Guest": 7},
            {"new_member": True},
        )
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [MagicMock(chat_id=CHAT_ID)] if name == "7" else ()
        )
        before = pickle.dumps(context.chat_data)

        await whois_reply_command(whois_update(), context)

        replies.html.assert_not_awaited()
        assert pickle.dumps(context.chat_data) == before
        assert PENDING_KEY not in context.chat_data
        assert context.user_data == {"new_member": True}

    @pytest.mark.parametrize("missing", ["user", "message", "bot"])
    async def test_missing_or_bot_sender_does_nothing(self, missing, replies):
        context = pending_context()
        context.chat_data[PENDING_KEY][BOT_ID] = make_entry("gb")
        update = MagicMock()
        if missing == "user":
            update.effective_user = None
        elif missing == "message":
            update.effective_message = None
            update.effective_user = GUEST
        else:
            update.effective_user = BOT_USER
        before = pickle.dumps(context.chat_data)

        await whois_reply_command(update, context)

        assert pickle.dumps(context.chat_data) == before
        if update.effective_message is not None:
            update.effective_message.reply_html.assert_not_called()

    async def test_reply_failure_keeps_completion(self, replies):
        context = pending_context()
        replies.html.side_effect = NetworkError("down")

        await whois_reply_command(whois_update(), context)

        assert context.chat_data[PENDING_KEY] == {}

    async def test_completion_racing_a_warning_send(self, replies):
        context = idle_context(make_entry(username="Guest", welcome=11))
        whois_context = make_context(context.chat_data)

        async def send(**kwargs):
            await whois_reply_command(whois_update(), whois_context)
            return MagicMock(message_id=71)

        context.bot.send_message.side_effect = send

        await warn_idle(context)

        replies.html.assert_awaited_once()
        assert deleted_ids(context) == [71]
        whois_context.bot.delete_message.assert_not_awaited()
        context.job_queue.run_once.assert_not_called()
        assert context.chat_data[PENDING_KEY] == {}


NOW_TS = 1_800_000_000.0


def restore_app(pending=None, chats=None):
    application = MagicMock()
    chat_data = {CHAT_ID: {PENDING_KEY: {} if pending is None else pending}}
    chat_data.update(chats or {})
    application.chat_data = chat_data
    application.job_queue.get_jobs_by_name.return_value = ()
    return application


def restored_calls(application):
    return [
        (call.args[0], call.kwargs)
        for call in application.job_queue.run_once.call_args_list
    ]


def pending_entry(**kwargs):
    kwargs.setdefault("chat_type", "supergroup")
    kwargs.setdefault("joined_at", NOW_TS - 3600)
    return make_entry(**kwargs)


class TestRestoreOnboardingJobs:
    def restore_one(self, entry):
        application = restore_app({7: entry})
        count = restore_onboarding_jobs(application, now=NOW_TS)
        ((callback, kwargs),) = restored_calls(application)
        assert count == 1
        return application, callback, kwargs

    def test_not_warned_due_later(self):
        application, callback, kwargs = self.restore_one(pending_entry())

        assert callback is warn_idle
        assert kwargs["when"] == 1800
        application.mark_data_for_update_persistence.assert_not_called()

    def test_not_warned_overdue_uses_floor(self):
        _, callback, kwargs = self.restore_one(pending_entry(joined_at=NOW_TS - 9000))

        assert callback is warn_idle
        assert kwargs["when"] == 60

    def test_warned_valid_warned_at(self):
        application, callback, kwargs = self.restore_one(
            pending_entry(warn=5, warned_at=NOW_TS - 600)
        )

        assert callback is kick_idle
        assert kwargs["when"] == 1200
        application.mark_data_for_update_persistence.assert_not_called()

    def test_warned_overdue_uses_floor(self):
        _, callback, kwargs = self.restore_one(
            pending_entry(warn=5, warned_at=NOW_TS - 3600)
        )

        assert callback is kick_idle
        assert kwargs["when"] == 60

    @pytest.mark.parametrize(
        "warned_at",
        [_UNSET, None, "x", math.nan, NOW_TS + 301],
        ids=["missing", "none", "str", "nan", "future"],
    )
    def test_warned_missing_or_invalid_warned_at(self, warned_at):
        entry = pending_entry(warn=5, warned_at=warned_at)
        application, callback, kwargs = self.restore_one(entry)

        assert callback is kick_idle
        assert kwargs["when"] == 1800
        assert entry["warned_at"] == NOW_TS
        assert entry["joined_at"] == NOW_TS - 3600
        application.mark_data_for_update_persistence.assert_called_once_with(
            chat_ids=CHAT_ID
        )

    def test_late_warning_kick_ignores_joined_at(self):
        _, callback, kwargs = self.restore_one(
            pending_entry(joined_at=NOW_TS - 9000, warn=5, warned_at=NOW_TS - 60)
        )

        assert callback is kick_idle
        assert kwargs["when"] == 1740

    @pytest.mark.parametrize(
        "joined_at",
        [True, "x", math.nan, math.inf, 0, -5, NOW_TS + 301, _UNSET],
        ids=["true", "str", "nan", "inf", "zero", "negative", "future", "missing"],
    )
    def test_invalid_joined_at_restamped(self, joined_at):
        entry = pending_entry(joined_at=joined_at)
        application, callback, kwargs = self.restore_one(entry)

        assert entry["joined_at"] == NOW_TS
        assert type(entry["joined_at"]) is float
        application.mark_data_for_update_persistence.assert_called_once_with(
            chat_ids=CHAT_ID
        )
        assert callback is warn_idle
        assert kwargs["when"] == 5400

    def test_huge_timestamps_do_not_block_other_members(self):
        huge = 10**400
        joined = pending_entry(joined_at=huge)
        warned = pending_entry(warn=5, warned_at=huge)
        healthy = pending_entry()
        application = restore_app({7: joined, 8: warned, 9: healthy})

        assert restore_onboarding_jobs(application, now=NOW_TS) == 3

        assert joined["joined_at"] == NOW_TS
        assert warned["warned_at"] == NOW_TS
        assert healthy["joined_at"] == NOW_TS - 3600
        assert [
            (kwargs["user_id"], callback, kwargs["when"])
            for callback, kwargs in restored_calls(application)
        ] == [(7, warn_idle, 5400), (8, kick_idle, 1800), (9, warn_idle, 1800)]

    def test_joined_at_within_skew_is_kept(self):
        entry = pending_entry(joined_at=NOW_TS + 299)
        application, callback, kwargs = self.restore_one(entry)

        assert entry["joined_at"] == NOW_TS + 299
        assert kwargs["when"] == 5400 + 299
        application.mark_data_for_update_persistence.assert_not_called()

    def test_invalid_entries_skipped_with_one_warning(self, mocker):
        log = mocker.patch("onboarding.logger")
        missing_chat_type = make_entry(joined_at=NOW_TS - 60)
        pending = {
            7: missing_chat_type,
            8: pending_entry(chat_type="channel"),
            9: "broken",
            "7": pending_entry(),
            10: pending_entry(generation=5),
        }
        snapshot = copy.deepcopy(pending)
        application = restore_app(pending)

        count = restore_onboarding_jobs(application, now=NOW_TS)

        assert count == 0
        application.job_queue.run_once.assert_not_called()
        application.mark_data_for_update_persistence.assert_not_called()
        assert pending == snapshot
        log.warning.assert_called_once_with(
            "Skipped 5 onboarding entries that cannot be restored"
        )

    def test_non_dict_containers_are_ignored(self, mocker):
        log = mocker.patch("onboarding.logger")
        application = restore_app()
        application.chat_data = {CHAT_ID: {PENDING_KEY: ["x"]}, OTHER_CHAT_ID: "bad"}

        assert restore_onboarding_jobs(application, now=NOW_TS) == 0
        application.job_queue.run_once.assert_not_called()
        log.warning.assert_not_called()

    @pytest.mark.parametrize(
        "live_name", [f"onboarding:{CHAT_ID}:7", "7"], ids=["new_name", "legacy_name"]
    )
    def test_existing_live_job_is_skipped(self, live_name):
        application = restore_app({7: pending_entry()})
        live_job = MagicMock(chat_id=CHAT_ID)
        application.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [live_job] if name == live_name else ()
        )

        assert restore_onboarding_jobs(application, now=NOW_TS) == 0
        application.job_queue.run_once.assert_not_called()

    def test_legacy_job_in_another_chat_does_not_block(self):
        application = restore_app({7: pending_entry()})
        other = MagicMock(chat_id=OTHER_CHAT_ID)
        application.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [other] if name == "7" else ()
        )

        assert restore_onboarding_jobs(application, now=NOW_TS) == 1

    @pytest.mark.parametrize(
        "entry, callback",
        [
            (pending_entry(), warn_idle),
            (pending_entry(warn=5, warned_at=NOW_TS - 600), kick_idle),
        ],
        ids=["warn", "kick"],
    )
    def test_restore_call_shape(self, entry, callback):
        application = restore_app({7: entry})

        restore_onboarding_jobs(application, now=NOW_TS)

        application.job_queue.run_once.assert_called_once_with(
            callback,
            when=application.job_queue.run_once.call_args.kwargs["when"],
            chat_id=CHAT_ID,
            user_id=7,
            data={"generation": "g1", "chat_type": "supergroup"},
            name=onboarding_job_name(CHAT_ID, 7),
            job_kwargs=RESTORE_JOB_KWARGS,
        )
        data = application.job_queue.run_once.call_args.kwargs["data"]
        assert type(data["chat_type"]) is str
        assert RESTORE_JOB_KWARGS == {"misfire_grace_time": None}

    def test_returns_scheduled_count(self):
        application = restore_app(
            {7: pending_entry(), 8: pending_entry(chat_type="channel")},
            chats={OTHER_CHAT_ID: {PENDING_KEY: {9: pending_entry(chat_type="group")}}},
        )

        assert restore_onboarding_jobs(application, now=NOW_TS) == 2
        assert [
            (kwargs["chat_id"], kwargs["user_id"], kwargs["data"]["chat_type"])
            for _, kwargs in restored_calls(application)
        ] == [(CHAT_ID, 7, "supergroup"), (OTHER_CHAT_ID, 9, "group")]

    async def test_restore_onboarding_job_logs_count(self, mocker, frozen_time):
        log = mocker.patch("onboarding.logger")
        restore = mocker.patch("onboarding.restore_onboarding_jobs", return_value=3)
        context = MagicMock()

        await restore_onboarding_job(context)

        restore.assert_called_once_with(context.application, now=JOIN_TS)
        log.info.assert_called_once_with("Restored 3 onboarding timers")

    async def test_restore_waits_until_polling_starts(self, mocker):
        restore = mocker.patch("onboarding.restore_onboarding_jobs")
        context = MagicMock()
        context.application.updater.running = False

        await restore_onboarding_job(context)

        restore.assert_not_called()
        context.job_queue.run_once.assert_called_once_with(
            restore_onboarding_job,
            when=5,
            name=onboarding.RESTORE_JOB_NAME,
            job_kwargs=RESTORE_JOB_KWARGS,
        )
        assert onboarding.RESTORE_JOB_NAME == "onboarding-restore"

    async def test_restore_runs_once_polling(self, mocker):
        restore = mocker.patch("onboarding.restore_onboarding_jobs", return_value=0)
        context = MagicMock()
        context.application.updater.running = True

        await restore_onboarding_job(context)

        restore.assert_called_once()
        context.job_queue.run_once.assert_not_called()

    async def test_restore_waits_for_the_first_successful_poll(self, mocker):
        restore = mocker.patch("onboarding.restore_onboarding_jobs", return_value=0)
        context = MagicMock()
        context.application.updater.running = True
        polled = []
        onboarding.watch_first_poll(context.application, lambda: bool(polled))

        await restore_onboarding_job(context)

        restore.assert_not_called()
        context.job_queue.run_once.assert_called_once_with(
            restore_onboarding_job,
            when=5,
            name=onboarding.RESTORE_JOB_NAME,
            job_kwargs=RESTORE_JOB_KWARGS,
        )

        polled.append(True)
        context.job_queue.run_once.reset_mock()
        await restore_onboarding_job(context)

        restore.assert_called_once_with(context.application, now=mocker.ANY)
        context.job_queue.run_once.assert_not_called()

    async def test_first_poll_watch_does_not_keep_the_application(self):
        application = MagicMock()
        onboarding.watch_first_poll(application, lambda: False)
        assert onboarding._has_polled(application) is False

        ref = weakref.ref(application)
        del application
        gc.collect()

        assert ref() is None


@contextlib.asynccontextmanager
async def job_app(path=None, start=True):
    builder = ApplicationBuilder().token("123:ABC").updater(None)
    if path is not None:
        builder = builder.persistence(JsonPersistence(path))
    app = builder.build()
    errors = []

    async def record_error(update, context):
        errors.append(context.error)

    app.add_error_handler(record_error)
    with (
        patch.object(ExtBot, "initialize", new_callable=AsyncMock),
        patch.object(ExtBot, "shutdown", new_callable=AsyncMock),
    ):
        await app.initialize()
        try:
            if start:
                await app.job_queue.start()
            yield app, errors
        finally:
            await app.job_queue.stop(wait=False)
            await app.shutdown()


async def wait_until(predicate, timeout=5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        assert loop.time() < deadline, "timed out waiting for the job queue"
        await asyncio.sleep(0.01)


def missed_by(seconds):
    return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        seconds=seconds
    )


@pytest.fixture
def live_bot(mocker):
    async def lookup(**kwargs):
        return live(make_user(kwargs["user_id"]))

    return SimpleNamespace(
        send=mocker.patch.object(
            ExtBot,
            "send_message",
            new_callable=AsyncMock,
            return_value=MagicMock(message_id=71),
        ),
        delete=mocker.patch.object(ExtBot, "delete_message", new_callable=AsyncMock),
        ban=mocker.patch.object(ExtBot, "ban_chat_member", new_callable=AsyncMock),
        lookup=mocker.patch.object(
            ExtBot, "get_chat_member", new_callable=AsyncMock, side_effect=lookup
        ),
    )


def member_jobs(app, user_id=7):
    return app.job_queue.get_jobs_by_name(onboarding_job_name(CHAT_ID, user_id))


class TestRestoreWithJobQueue:
    async def test_bootstrap_job_runs_after_slow_start(self, live_bot, mocker):
        async with job_app(start=False) as (app, errors):
            joined_at = time.time() - 9000
            app.chat_data[CHAT_ID][PENDING_KEY] = {
                7: pending_entry(joined_at=joined_at)
            }
            control_runs = []

            async def control(context):
                control_runs.append(context.job.name)

            app.job_queue.run_once(
                restore_onboarding_job,
                when=1,
                name="onboarding-restore",
                job_kwargs=RESTORE_JOB_KWARGS,
            )
            app.job_queue.run_once(
                control, when=1, name="control", job_kwargs=JOB_KWARGS
            )
            for job in app.job_queue.jobs():
                job.job.modify(next_run_time=missed_by(400))
            spy = mocker.spy(JobQueue, "run_once")

            await app.job_queue.start()
            await wait_until(lambda: member_jobs(app))

            ((callback, kwargs),) = [
                (call.args[1], call.kwargs) for call in spy.call_args_list
            ]
            assert callback is warn_idle
            assert kwargs["when"] == 60
            assert kwargs["job_kwargs"] == RESTORE_JOB_KWARGS
            assert control_runs == []

            (warn_job,) = member_jobs(app)
            warn_job.job.modify(next_run_time=missed_by(400))
            await wait_until(
                lambda: any(job.callback is kick_idle for job in member_jobs(app))
            )

            live_bot.send.assert_awaited_once()
            entry = app.chat_data[CHAT_ID][PENDING_KEY][7]
            assert entry["warn_msg_id"] == 71
            assert isinstance(entry["warned_at"], float)
            assert entry["joined_at"] == joined_at
            assert errors == []

    async def test_slow_first_poll_holds_off_restored_kicks(self, live_bot, mocker):
        async with job_app(start=False) as (app, errors):
            app.updater = SimpleNamespace(running=True, shutdown=AsyncMock())
            polled = []
            onboarding.watch_first_poll(app, lambda: bool(polled))
            now = time.time()
            app.chat_data[CHAT_ID][PENDING_KEY] = {
                7: pending_entry(joined_at=now - 9000, warn=5, warned_at=now - 3600)
            }
            app.job_queue.run_once(
                restore_onboarding_job,
                when=1,
                name=onboarding.RESTORE_JOB_NAME,
                job_kwargs=RESTORE_JOB_KWARGS,
            )

            # Thirteen 5 s retries: more than 60 s without a successful getUpdates.
            for _ in range(13):
                (job,) = app.job_queue.get_jobs_by_name(onboarding.RESTORE_JOB_NAME)
                job.schedule_removal()
                await job.run(app)
                assert member_jobs(app) == ()

            polled.append(True)
            (job,) = app.job_queue.get_jobs_by_name(onboarding.RESTORE_JOB_NAME)
            job.schedule_removal()
            spy = mocker.spy(JobQueue, "run_once")
            await job.run(app)

            assert app.job_queue.get_jobs_by_name(onboarding.RESTORE_JOB_NAME) == ()
            ((callback, kwargs),) = [
                (call.args[1], call.kwargs) for call in spy.call_args_list
            ]
            assert callback is kick_idle
            assert kwargs["when"] == 60
            assert kwargs["job_kwargs"] == RESTORE_JOB_KWARGS
            live_bot.ban.assert_not_awaited()
            assert errors == []

    async def test_busy_queue_keeps_deferring_and_a_late_deferral_still_runs(
        self, live_bot
    ):
        async with job_app() as (app, errors):
            now = time.time()
            app.chat_data[CHAT_ID][PENDING_KEY] = {
                7: pending_entry(joined_at=now - 9000, warn=5, warned_at=now - 3600)
            }
            assert restore_onboarding_jobs(app, now=now) == 1
            app.update_queue.put_nowait(object())

            # Thirteen 10 s deferrals: updates still queued after more than 120 s.
            for count in range(1, 14):
                (job,) = member_jobs(app)
                job.schedule_removal()
                await job.run(app)
                (deferred,) = member_jobs(app)
                assert deferred.callback is kick_idle
                assert deferred.data["queue_deferrals"] == count
                assert deferred.job.misfire_grace_time is None
            live_bot.lookup.assert_not_awaited()
            live_bot.ban.assert_not_awaited()

            app.update_queue.get_nowait()
            (deferred,) = member_jobs(app)
            # APScheduler drops a job that is later than its grace time.
            deferred.job.modify(next_run_time=missed_by(400))
            await wait_until(lambda: live_bot.ban.await_count == 1)

            assert app.chat_data[CHAT_ID][PENDING_KEY] == {}
            assert errors == []

    async def test_second_restart_keeps_remaining_kick_window(
        self, tmp_path, live_bot, frozen_time, mocker
    ):
        path = tmp_path / "bot_state.json"
        warned_at = NOW_TS + 1800
        async with job_app(path) as (app, errors):
            app.chat_data[CHAT_ID][PENDING_KEY] = {7: pending_entry()}
            assert restore_onboarding_jobs(app, now=NOW_TS) == 1
            (warn_job,) = member_jobs(app)
            assert warn_job.callback is warn_idle
            frozen_time.time.return_value = warned_at

            await warn_job.run(app)

            assert errors == []
            assert {job.callback for job in member_jobs(app)} == {warn_idle, kick_idle}

        async with job_app(path) as (app, errors):
            entry = app.chat_data[CHAT_ID][PENDING_KEY][7]
            assert (entry["warn_msg_id"], entry["warned_at"]) == (71, warned_at)
            spy = mocker.spy(JobQueue, "run_once")

            assert restore_onboarding_jobs(app, now=warned_at + 100) == 1

            assert spy.call_args.args == (app.job_queue, kick_idle)
            assert spy.call_args.kwargs["when"] == 1700
            assert errors == []

    async def test_restored_warn_with_stale_generation_is_noop(self, live_bot):
        async with job_app() as (app, errors):
            entry = pending_entry()
            app.chat_data[CHAT_ID][PENDING_KEY] = {7: entry}
            restore_onboarding_jobs(app, now=NOW_TS)
            (warn_job,) = member_jobs(app)
            entry["generation"] = "g2"

            await warn_job.run(app)

            live_bot.send.assert_not_awaited()
            assert [job.callback for job in app.job_queue.jobs()] == [warn_idle]
            assert "warned_at" not in entry
            assert errors == []

    @pytest.mark.parametrize(
        "chat_type, has_until", [("supergroup", True), ("group", False)]
    )
    async def test_restored_kick_passes_chat_type(self, live_bot, chat_type, has_until):
        async with job_app() as (app, errors):
            app.chat_data[CHAT_ID][PENDING_KEY] = {
                7: pending_entry(
                    chat_type=chat_type, warn=5, warned_at=NOW_TS - 600, welcome=4
                )
            }
            restore_onboarding_jobs(app, now=NOW_TS)
            (kick_job,) = member_jobs(app)
            assert kick_job.callback is kick_idle

            await kick_job.run(app)

            assert errors == []
            assert app.chat_data[CHAT_ID][PENDING_KEY] == {}
        live_bot.ban.assert_awaited_once()
        kwargs = live_bot.ban.await_args.kwargs
        assert (kwargs["chat_id"], kwargs["user_id"]) == (CHAT_ID, 7)
        assert ("until_date" in kwargs) is has_until

    async def test_whois_after_restore_cancels_restored_timer(self, live_bot, replies):
        async with job_app() as (app, errors):
            app.chat_data[CHAT_ID][PENDING_KEY] = {
                7: make_entry(
                    generation="g1", joined_at=NOW_TS - 3600, chat_type="supergroup"
                )
            }
            assert restore_onboarding_jobs(app, now=NOW_TS) == 1
            context = pending_context()
            context.chat_data = app.chat_data[CHAT_ID]
            context.job_queue = app.job_queue

            await whois_reply_command(whois_update(), context)

            assert member_jobs(app) == ()
            assert 7 not in app.chat_data[CHAT_ID][PENDING_KEY]
            assert not any(
                job.callback in (warn_idle, kick_idle) for job in app.job_queue.jobs()
            )
            assert errors == []
        live_bot.ban.assert_not_awaited()
        replies.html.assert_awaited_once()


async def stored_pending(path):
    chats = await JsonPersistence(path).get_chat_data()
    return chats.get(CHAT_ID, {}).get(PENDING_KEY)


class TestImmediatePersistence:
    async def seed(self, app, path):
        app.chat_data[CHAT_ID][PENDING_KEY] = {
            7: pending_entry(name="Guest", username="Guest", welcome=11)
        }
        app.mark_data_for_update_persistence(chat_ids=CHAT_ID)
        await app.update_persistence()
        assert list(await stored_pending(path)) == [7]

    async def test_whois_is_saved_before_the_reply(self, tmp_path, live_bot, replies):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            update = whois_update()
            context = CallbackContext.from_update(update, app)
            seen = []

            async def reply(text):
                seen.append(await stored_pending(path))

            replies.html.side_effect = reply

            await whois_reply_command(update, context)

            assert seen == [{}]
            assert errors == []

    async def test_guestlist_is_saved_before_the_reply(
        self, tmp_path, admin, live_bot, replies
    ):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            update = admin_command("/guestlist Guest", text_mentions=[("Guest", GUEST)])
            context = CallbackContext.from_update(update, app)
            seen = []

            async def reply(text):
                seen.append(await stored_pending(path))

            replies.html.side_effect = reply

            await guest_list_command(update, context)

            assert seen == [{}]
            assert errors == []
            live_bot.send.assert_awaited_once()

    async def back_off(self, app, path):
        # A failed periodic save leaves the store inside its 5 s retry window.
        fail_writes(app.persistence, 1)
        app.chat_data[CHAT_ID]["touched"] = True
        app.mark_data_for_update_persistence(chat_ids=CHAT_ID)
        await app.update_persistence()
        assert app.persistence.last_commit_failed is True
        assert list(await stored_pending(path)) == [7]

    async def test_whois_is_saved_inside_the_retry_window(
        self, tmp_path, live_bot, replies
    ):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            await self.back_off(app, path)
            errors.clear()
            update = whois_update()
            context = CallbackContext.from_update(update, app)
            seen = []

            async def reply(text):
                seen.append(await stored_pending(path))

            replies.html.side_effect = reply

            await whois_reply_command(update, context)

            assert seen == [{}]
            assert app.persistence.last_commit_failed is False
            assert errors == []

    async def test_guestlist_is_saved_inside_the_retry_window(
        self, tmp_path, admin, live_bot, replies
    ):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            await self.back_off(app, path)
            errors.clear()
            update = admin_command("/guestlist Guest", text_mentions=[("Guest", GUEST)])
            context = CallbackContext.from_update(update, app)
            seen = []

            async def reply(text):
                seen.append(await stored_pending(path))

            replies.html.side_effect = reply

            await guest_list_command(update, context)

            assert seen == [{}]
            assert app.persistence.last_commit_failed is False
            assert errors == []
            live_bot.send.assert_awaited_once()

    async def test_whois_is_not_thanked_when_the_save_fails(
        self, tmp_path, live_bot, replies, mocker
    ):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            fail_writes(app.persistence)
            logger = mocker.patch.object(onboarding, "logger")
            update = whois_update()
            context = CallbackContext.from_update(update, app)

            await whois_reply_command(update, context)

            replies.html.assert_not_awaited()
            replies.text.assert_not_awaited()
            live_bot.send.assert_not_awaited()
            assert 7 not in app.chat_data[CHAT_ID][PENDING_KEY]
            assert member_jobs(app) == ()
            assert app.persistence.last_commit_failed is True
            assert list(await stored_pending(path)) == [7]
            logger.error.assert_called_once()
            assert await onboarding._persist_now(context, CHAT_ID, 7) is False
            assert list(await stored_pending(path)) == [7]

    async def test_guestlist_reports_a_failed_save(
        self, tmp_path, admin, live_bot, replies, mocker
    ):
        path = tmp_path / "bot_state.json"
        async with job_app(path) as (app, errors):
            await self.seed(app, path)
            fail_writes(app.persistence)
            logger = mocker.patch.object(onboarding, "logger")
            update = admin_command("/guestlist Guest", text_mentions=[("Guest", GUEST)])
            context = CallbackContext.from_update(update, app)

            await guest_list_command(update, context)

            replies.html.assert_not_awaited()
            replies.text.assert_awaited_once_with(event_creation_error_message)
            live_bot.send.assert_not_awaited()
            assert [
                call.kwargs["message_id"] for call in live_bot.delete.await_args_list
            ] == [11]
            assert 7 not in app.chat_data[CHAT_ID][PENDING_KEY]
            assert app.persistence.last_commit_failed is True
            assert list(await stored_pending(path)) == [7]
            logger.error.assert_called_once()

    async def test_without_json_persistence_nothing_is_saved(self):
        context = SimpleNamespace(application=SimpleNamespace(persistence=None))

        assert await onboarding._persist_now(context, CHAT_ID, 7) is True


def fail_writes(store, times=math.inf):
    real_write = store._write_atomic
    failures = []

    def write(payload):
        if len(failures) < times:
            failures.append(payload)
            raise OSError(5, "x")
        real_write(payload)

    store._write_atomic = write
    return failures


def left_update(member, chat=None):
    message = make_message(410, chat=chat, from_user=member, left_chat_member=member)
    return Update(update_id=3, message=message)


class TestDeparture:
    @pytest.mark.parametrize(
        "member",
        [None, BOT_USER, SimpleNamespace(is_bot=False, id=None)],
    )
    async def test_missing_bot_or_idless_member_does_nothing(self, member):
        context = pending_context()
        before = pickle.dumps(context.chat_data)
        update = MagicMock()
        update.effective_message.left_chat_member = member
        update.effective_chat.id = CHAT_ID

        await member_left_command(update, context)

        assert pickle.dumps(context.chat_data) == before
        context.job_queue.get_jobs_by_name.assert_not_called()
        context.bot.delete_message.assert_not_awaited()

    async def test_pending_leaver_is_cleaned_up_without_join_message(self):
        context = pending_context(
            make_entry(username="Guest", welcome=11, warn=12, joined=13),
            {"new_member": True, "event": "keep"},
            **{
                "joined_7": 14,
                "@Guest": 7,
                KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "First Last"}},
            },
        )
        job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        seen = []

        async def delete(**kwargs):
            seen.append((dict(context.chat_data), job.schedule_removal.called))

        context.bot.delete_message.side_effect = delete

        await member_left_command(left_update(GUEST), context)

        assert deleted_ids(context) == [11, 12]
        expected = {PENDING_KEY: {}, KNOWN_MEMBERS_KEY: {}}
        assert seen == [(expected, True)] * 2
        assert context.chat_data == expected
        assert context.user_data == {"new_member": True, "event": "keep"}

    async def test_live_job_without_entry_counts_as_pending(self):
        context = make_context(
            {"welcome_7": 11, "warn_7": 12, "joined_7": 13, "7": "First Last"}
        )
        legacy = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [legacy] if name == "7" else ()
        )

        await member_left_command(left_update(GUEST), context)

        legacy.schedule_removal.assert_called_once()
        assert deleted_ids(context) == [11, 12]
        assert context.chat_data == {}

    async def test_live_job_in_other_chat_does_not_count(self):
        context = make_context({"welcome_7": 11, "@Guest": 7})
        legacy = MagicMock(chat_id=OTHER_CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [legacy] if name == "7" else ()
        )

        await member_left_command(left_update(GUEST), context)

        legacy.schedule_removal.assert_not_called()
        context.bot.delete_message.assert_not_awaited()
        assert context.chat_data == {"welcome_7": 11, "@Guest": 7}

    async def test_nonpending_leaver_only_loses_index_aliases(self):
        context = make_context(
            {
                PENDING_KEY: {8: make_entry("g8", joined=13)},
                "welcome_7": 11,
                "@Guest": 7,
                KNOWN_MEMBERS_KEY: {
                    "guest": {"user_id": 7, "name": "First Last"},
                    "second": {"user_id": 8, "name": "Second"},
                },
            },
            {"new_member": True},
        )

        await member_left_command(left_update(GUEST), context)

        context.bot.delete_message.assert_not_awaited()
        assert context.chat_data == {
            PENDING_KEY: {8: make_entry("g8", joined=13)},
            "welcome_7": 11,
            "@Guest": 7,
            KNOWN_MEMBERS_KEY: {"second": {"user_id": 8, "name": "Second"}},
        }
        assert context.user_data == {"new_member": True}
        assert _resolve_target_user(
            command_update("/kick @guest", mentions=["@guest"]), context
        ) == Resolved(7, "@guest", ("guest",))


@pytest.fixture
def admin(mocker):
    mocker.patch("onboarding.BotConfiguration.admin_id", ADMIN.id)
    return ADMIN


def admin_command(text, **kwargs):
    return command_update(
        text, date=datetime.datetime.now(datetime.timezone.utc), **kwargs
    )


GUEST_POST = make_message(150, from_user=GUEST, text="hi")


def guestlist_targets():
    return {
        "reply": dict(text="/guestlist", reply=GUEST_POST),
        "text_mention": dict(text="/guestlist Guest", text_mentions=[("Guest", GUEST)]),
        "mention": dict(text="/guestlist @guest", mentions=["@guest"]),
    }


def record_visible(context, replies):
    calls = []

    def track(name, mock):
        original = mock.side_effect

        async def side_effect(*args, **kwargs):
            calls.append(name)
            if original is not None:
                return await original(*args, **kwargs)

        mock.side_effect = side_effect

    track("reply_html", replies.html)
    track("reply_text", replies.text)
    track("delete", context.bot.delete_message)
    track("send", context.bot.send_message)
    return calls


class TestGuestlist:
    def guestlist_context(self, **chat_data):
        entry = make_entry(
            name="<Guest>", username="Guest", welcome=11, warn=12, joined=13
        )
        context = make_context({PENDING_KEY: {7: entry}, **chat_data})
        context.bot.get_chat_member = AsyncMock()
        return context

    async def test_nameless_records_fall_back_to_user_id(self, admin, replies):
        context = make_context(
            {
                PENDING_KEY: {7: make_entry(name="", welcome=11)},
                KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7}},
            }
        )

        await guest_list_command(
            admin_command("/guestlist @guest", mentions=["@guest"]), context
        )

        mention = get_mention(7, None)
        assert ">7</a>" in mention
        replies.html.assert_awaited_once_with(
            guest_list_success_message.format(name=mention)
        )

    async def test_ordinary_group_caller_gets_admin_error(self, admin, replies):
        context = self.guestlist_context()
        before = pickle.dumps(context.chat_data)

        await guest_list_command(
            admin_command("/guestlist", reply=GUEST_POST, from_user=MEMBER_A),
            context,
        )

        replies.text.assert_awaited_once_with(admin_access_error_message)
        assert pickle.dumps(context.chat_data) == before

    async def test_private_non_admin_is_silent(self, admin, replies):
        context = self.guestlist_context()

        await guest_list_command(
            admin_command(
                "/guestlist",
                from_user=MEMBER_A,
                chat=make_chat(MEMBER_A.id, ChatType.PRIVATE),
            ),
            context,
        )

        replies.text.assert_not_awaited()
        replies.html.assert_not_awaited()

    async def test_private_admin_gets_group_only_message(self, admin, replies, mocker):
        context = self.guestlist_context()
        resolver = mocker.spy(onboarding, "_resolve_target_user")

        await guest_list_command(
            admin_command(
                "/guestlist @guest",
                mentions=["@guest"],
                chat=make_chat(ADMIN.id, ChatType.PRIVATE),
            ),
            context,
        )

        replies.text.assert_awaited_once_with(group_only_command_message)
        resolver.assert_not_called()
        assert 7 in context.chat_data[PENDING_KEY]

    async def test_stale_command_is_ignored(self, admin, replies):
        context = self.guestlist_context()

        await guest_list_command(
            command_update(
                "/guestlist",
                reply=GUEST_POST,
                date=datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(minutes=5),
            ),
            context,
        )

        replies.text.assert_not_awaited()
        replies.html.assert_not_awaited()
        assert 7 in context.chat_data[PENDING_KEY]

    @pytest.mark.parametrize("target", list(guestlist_targets()))
    async def test_pending_target_is_guestlisted(self, admin, replies, target):
        context = self.guestlist_context(welcome_7=11, **{"@Guest": 7})
        job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        seen = {}

        async def reply(text):
            seen["pending"] = dict(context.chat_data[PENDING_KEY])
            seen["cancelled"] = job.schedule_removal.called
            seen["legacy"] = {"welcome_7", "@Guest"} & set(context.chat_data)

        replies.html.side_effect = reply
        calls = record_visible(context, replies)

        await guest_list_command(admin_command(**guestlist_targets()[target]), context)

        mention = get_mention(7, "<Guest>")
        assert seen == {"pending": {}, "cancelled": True, "legacy": set()}
        assert calls == ["reply_html", "delete", "delete", "send"]
        replies.html.assert_awaited_once_with(
            guest_list_success_message.format(name=mention)
        )
        assert deleted_ids(context) == [11, 12]
        context.bot.send_message.assert_awaited_once_with(
            chat_id=CHAT_ID,
            text=success_message.format(name=mention),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=False,
        )
        context.bot.get_chat_member.assert_not_awaited()

    @pytest.mark.parametrize("failing", ["reply_html", "delete", "send"])
    async def test_each_visible_step_is_best_effort(self, admin, replies, failing):
        context = self.guestlist_context()
        if failing == "reply_html":
            replies.html.side_effect = Forbidden("no rights")
        elif failing == "delete":
            context.bot.delete_message.side_effect = [NetworkError("down"), True]
        else:
            context.bot.send_message.side_effect = NetworkError("down")

        await guest_list_command(admin_command("/guestlist", reply=GUEST_POST), context)

        replies.html.assert_awaited_once()
        assert deleted_ids(context) == [11, 12]
        context.bot.send_message.assert_awaited_once()
        assert context.chat_data[PENDING_KEY] == {}

    @pytest.mark.parametrize(
        "chat_data, kwargs",
        [
            ({}, dict(text="/guestlist")),
            (
                {"@Guest": 7, "@guest": 8},
                dict(text="/guestlist @guest", mentions=["@guest"]),
            ),
            (
                {"@guest": 7, "welcome_7": 11, "7": "First Last"},
                dict(text="/guestlist @guest", mentions=["@guest"]),
            ),
            (
                {"@guest": 7, "welcome_7": 11, "7": "First Last"},
                dict(text="/guestlist", reply=GUEST_POST),
            ),
            (
                {PENDING_KEY: {8: make_entry("g8")}},
                dict(
                    text="/guestlist",
                    reply=make_message(151, from_user=MEMBER_A, text="hi"),
                ),
            ),
        ],
        ids=[
            "unresolved",
            "ambiguous",
            "legacy-mention",
            "legacy-reply",
            "not-pending",
        ],
    )
    async def test_non_pending_target_is_not_found(
        self, admin, replies, chat_data, kwargs
    ):
        context = make_context(copy.deepcopy(chat_data))
        before = pickle.dumps(context.chat_data)

        await guest_list_command(admin_command(**kwargs), context)

        replies.text.assert_awaited_once_with(queue_user_not_found_message)
        replies.html.assert_not_awaited()
        context.bot.delete_message.assert_not_awaited()
        context.bot.send_message.assert_not_awaited()
        assert pickle.dumps(context.chat_data) == before

    async def test_legacy_handle_still_resolves_after_refusal(self, admin, replies):
        context = make_context({"@guest": 7, "welcome_7": 11})

        await guest_list_command(
            admin_command("/guestlist @guest", mentions=["@guest"]), context
        )

        assert _resolve_target_user(
            command_update("/kick @guest", mentions=["@guest"]), context
        ) == Resolved(7, "@guest", ("guest",))

    async def test_recordless_live_job_is_guestlisted(self, admin, replies):
        context = make_context({"welcome_7": 11, "warn_7": 12, "7": "First Last"})
        legacy = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [legacy] if name == "7" else ()
        )

        await guest_list_command(admin_command("/guestlist", reply=GUEST_POST), context)

        mention = get_mention(7, "First Last")
        legacy.schedule_removal.assert_called_once()
        replies.html.assert_awaited_once_with(
            guest_list_success_message.format(name=mention)
        )
        assert deleted_ids(context) == [11, 12]
        assert context.chat_data == {}


def kick_context(chat_data=None, members=None):
    context = make_context({} if chat_data is None else chat_data)
    calls = record_bot_calls(context)
    by_id = {
        member.user.id: member
        for member in ([live(GUEST)] if members is None else members)
    }

    async def lookup(**kwargs):
        calls.append(("lookup", kwargs))
        return by_id[kwargs["user_id"]]

    context.bot.get_chat_member = AsyncMock(side_effect=lookup)
    return context, calls


def names(calls):
    return [name for name, _ in calls]


def retries(calls):
    return [
        kwargs
        for name, kwargs in calls
        if name == "schedule" and kwargs["callback"] is kick_idle
    ]


def replay(context, retry):
    context.job = make_job(
        retry["data"], chat_id=retry["chat_id"], user_id=retry["user_id"]
    )
    return kick_idle(context)


ALICE_RECORD = {"user_id": 20, "name": "Alice A"}


def pending_kick_chat_data():
    return {
        PENDING_KEY: {
            7: make_entry(
                name="<Guest>", username="Guest", welcome=11, warn=12, joined=13
            )
        },
        "welcome_7": 11,
        "@Guest": 7,
        KNOWN_MEMBERS_KEY: {
            "guest": {"user_id": 7, "name": "G"},
            "alice": dict(ALICE_RECORD),
        },
    }


KICK_TARGETS = {
    "reply": dict(text="/kick", reply=GUEST_POST),
    "text_mention": dict(text="/kick Guest", text_mentions=[("Guest", GUEST)]),
    "mixed_case_handle": dict(text="/kick @GuEsT", mentions=["@GuEsT"]),
    "same_handle_twice": dict(
        text="/kick @guest @GUEST", mentions=["@guest", "@GUEST"]
    ),
    "handle_matching_reply": dict(
        text="/kick @GuEsT", mentions=["@GuEsT"], reply=GUEST_POST
    ),
    "bot_welcome": dict(
        text="/kick", reply=make_message(11, from_user=BOT_USER, text="welcome")
    ),
}


class TestManualKick:
    async def test_ordinary_group_caller_gets_admin_error(self, admin, replies):
        context, calls = kick_context(pending_kick_chat_data())
        before = pickle.dumps(context.chat_data)

        await kick_command(
            admin_command("/kick", reply=GUEST_POST, from_user=MEMBER_A), context
        )

        replies.text.assert_awaited_once_with(admin_access_error_message)
        assert calls == []
        assert pickle.dumps(context.chat_data) == before

    async def test_private_non_admin_is_silent(self, admin, replies):
        context, calls = kick_context()

        await kick_command(
            admin_command(
                "/kick",
                from_user=MEMBER_A,
                chat=make_chat(MEMBER_A.id, ChatType.PRIVATE),
            ),
            context,
        )

        replies.text.assert_not_awaited()
        assert calls == []

    async def test_private_admin_gets_group_only_message(self, admin, replies, mocker):
        context, calls = kick_context(pending_kick_chat_data())
        resolver = mocker.spy(onboarding, "_resolve_target_user")

        await kick_command(
            admin_command(
                "/kick @guest",
                mentions=["@guest"],
                chat=make_chat(ADMIN.id, ChatType.PRIVATE),
            ),
            context,
        )

        replies.text.assert_awaited_once_with(group_only_command_message)
        resolver.assert_not_called()
        assert calls == []

    @pytest.mark.parametrize("target", list(KICK_TARGETS))
    async def test_pending_target_is_removed_after_live_check(
        self, admin, replies, target
    ):
        context, calls = kick_context(pending_kick_chat_data())
        job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        # Only the index is refreshed from the live lookup before the ban.
        before = copy.deepcopy(context.chat_data)
        before[KNOWN_MEMBERS_KEY]["guest"] = {"user_id": 7, "name": "First Last"}
        seen = {}

        async def ban(**kwargs):
            calls.append(("ban", kwargs))
            seen["chat_data"] = copy.deepcopy(context.chat_data)
            seen["cancelled"] = job.schedule_removal.called
            seen["claimed"] = (CHAT_ID, 7) in onboarding._active_removals
            return True

        context.bot.ban_chat_member.side_effect = ban

        await kick_command(admin_command(**KICK_TARGETS[target]), context)

        assert seen == {"chat_data": before, "cancelled": False, "claimed": True}
        assert names(calls) == [
            "lookup",
            "ban",
            "send",
            "schedule",
            "delete",
            "delete",
            "delete",
        ]
        assert calls[0][1] == {"chat_id": CHAT_ID, "user_id": 7}
        assert calls[2][1] == {
            "chat_id": CHAT_ID,
            "text": kick_message.format(name=get_mention(7, "<Guest>")),
            "parse_mode": ParseMode.HTML,
        }
        assert deleted_ids(context) == [11, 12, 13]
        job.schedule_removal.assert_called_once()
        assert context.chat_data == {
            PENDING_KEY: {},
            KNOWN_MEMBERS_KEY: {"alice": ALICE_RECORD},
        }
        assert onboarding._active_removals == set()
        replies.text.assert_not_awaited()

    async def test_established_member_keeps_history(self, admin, replies):
        context, calls = kick_context(
            {
                "welcome_8": 40,
                "warn_8": 41,
                "8": True,
                "@second": 8,
                "@guest": 7,
                KNOWN_MEMBERS_KEY: {"alice": dict(ALICE_RECORD)},
            },
            members=[live(SECOND)],
        )

        await kick_command(
            admin_command(
                "/kick", reply=make_message(152, from_user=SECOND, text="hi")
            ),
            context,
        )

        assert names(calls) == ["lookup", "ban", "send", "schedule"]
        assert calls[2][1]["text"] == kick_message.format(name=get_mention(8, "Second"))
        context.bot.delete_message.assert_not_awaited()
        assert context.chat_data == {
            "@guest": 7,
            KNOWN_MEMBERS_KEY: {"alice": ALICE_RECORD},
        }

    async def test_legacy_handle_notice_is_html_mention(self, admin, replies):
        context, calls = kick_context(
            {"@guest": 7}, members=[live(make_user(7, username="guest"))]
        )

        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        assert names(calls) == ["lookup", "ban", "send", "schedule"]
        assert calls[2][1] == {
            "chat_id": CHAT_ID,
            "text": kick_message.format(name=get_mention(7, "First Last")),
            "parse_mode": ParseMode.HTML,
        }
        assert context.chat_data == {KNOWN_MEMBERS_KEY: {}}

    async def test_recordless_live_job_counts_as_pending(self, admin, replies):
        context, calls = kick_context(
            {"@guest": 7, "welcome_7": 11, "warn_7": 12, "7": "First Last"},
            members=[live(make_user(7, username="Guest"))],
        )
        legacy = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [legacy] if name == "7" else ()
        )

        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        legacy.schedule_removal.assert_called_once()
        assert calls[2][1]["text"] == kick_message.format(
            name=get_mention(7, "First Last")
        )
        assert deleted_ids(context) == [11, 12]
        assert context.chat_data == {KNOWN_MEMBERS_KEY: {}}

    async def test_shared_join_is_deleted_with_last_pending_member(
        self, admin, replies
    ):
        context, calls = kick_context(
            {
                PENDING_KEY: {
                    7: make_entry("g7", welcome=11, joined=30),
                    8: make_entry("g8", name="Second", welcome=21, joined=30),
                }
            },
            members=[live(GUEST), live(SECOND)],
        )

        await kick_command(
            admin_command("/kick Guest", text_mentions=[("Guest", GUEST)]), context
        )
        assert deleted_ids(context) == [11]

        await kick_command(
            admin_command("/kick Second", text_mentions=[("Second", SECOND)]),
            context,
        )
        assert deleted_ids(context) == [11, 21, 30]
        assert context.chat_data == {PENDING_KEY: {}, KNOWN_MEMBERS_KEY: {}}

    async def test_basic_group_restricted_member_is_removed_once(self, admin, replies):
        context, calls = kick_context(
            members=[live(GUEST, ChatMemberStatus.RESTRICTED, True)]
        )

        await kick_command(
            admin_command(
                "/kick", reply=GUEST_POST, chat=make_chat(chat_type=ChatType.GROUP)
            ),
            context,
        )

        assert names(calls) == ["lookup", "ban", "send", "schedule"]
        assert calls[1][1] == {"chat_id": CHAT_ID, "user_id": 7}

    @pytest.mark.parametrize(
        "kwargs, chat_data, expected",
        [
            (dict(text="/kick"), {}, kick_target_not_found_message),
            (
                dict(text="/kick @nobody", mentions=["@nobody"]),
                {},
                kick_target_not_found_message,
            ),
            (
                dict(text="/kick @guest", mentions=["@guest"]),
                {"@Guest": 7, "@guest": 8},
                kick_stale_username_message,
            ),
            (
                dict(
                    text="/kick", reply=make_message(160, from_user=BOT_USER, text="x")
                ),
                {},
                kick_forbidden_target_message,
            ),
            (
                dict(text="/kick Admin", text_mentions=[("Admin", ADMIN)]),
                {},
                kick_forbidden_target_message,
            ),
            (
                dict(text="/kick @guest", codes=["@guest"], reply=GUEST_POST),
                {KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7, "name": "G"}}},
                kick_target_not_found_message,
            ),
            (
                dict(text="/kick thanks @alice", mentions=["@alice"], reply=GUEST_POST),
                {KNOWN_MEMBERS_KEY: {"alice": dict(ALICE_RECORD)}},
                kick_stale_username_message,
            ),
        ],
        ids=[
            "no-target",
            "unknown-handle",
            "ambiguous",
            "own-bot",
            "invoker",
            "code-handle-on-reply",
            "mention-conflicts-with-reply",
        ],
    )
    async def test_refused_before_live_check(
        self, admin, replies, kwargs, chat_data, expected
    ):
        context, calls = kick_context(copy.deepcopy(chat_data))
        before = pickle.dumps(context.chat_data)

        await kick_command(admin_command(**kwargs), context)

        replies.text.assert_awaited_once_with(expected)
        assert calls == []
        assert pickle.dumps(context.chat_data) == before
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "status, is_member, expected, reconciled",
        [
            (ChatMemberStatus.LEFT, False, kick_not_member_message, False),
            (ChatMemberStatus.BANNED, False, kick_not_member_message, False),
            (ChatMemberStatus.RESTRICTED, False, kick_not_member_message, False),
            (ChatMemberStatus.OWNER, True, kick_forbidden_target_message, True),
            (ChatMemberStatus.ADMINISTRATOR, True, kick_forbidden_target_message, True),
        ],
    )
    async def test_live_status_refusals(
        self, admin, replies, status, is_member, expected, reconciled
    ):
        context, calls = kick_context(
            pending_kick_chat_data(), members=[live(GUEST, status, is_member)]
        )
        after = pending_kick_chat_data()
        if reconciled:
            # A member still in the chat refreshes the index from live data.
            after[KNOWN_MEMBERS_KEY]["guest"] = {"user_id": 7, "name": "First Last"}

        await kick_command(admin_command("/kick", reply=GUEST_POST), context)

        replies.text.assert_awaited_once_with(expected)
        assert names(calls) == ["lookup"]
        assert context.chat_data == after
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize(
        "status, is_member, expected, known",
        [
            (
                ChatMemberStatus.LEFT,
                False,
                kick_not_member_message,
                {"alice": ALICE_RECORD},
            ),
            (
                ChatMemberStatus.BANNED,
                False,
                kick_not_member_message,
                {"alice": ALICE_RECORD},
            ),
            (
                ChatMemberStatus.RESTRICTED,
                False,
                kick_not_member_message,
                {"alice": ALICE_RECORD},
            ),
            (
                ChatMemberStatus.OWNER,
                True,
                kick_forbidden_target_message,
                {
                    "alice": ALICE_RECORD,
                    "renamed": {"user_id": 7, "name": "First Last"},
                },
            ),
            (
                ChatMemberStatus.ADMINISTRATOR,
                True,
                kick_forbidden_target_message,
                {
                    "alice": ALICE_RECORD,
                    "renamed": {"user_id": 7, "name": "First Last"},
                },
            ),
        ],
        ids=["left", "banned", "restricted", "owner", "administrator"],
    )
    async def test_refused_member_still_loses_disproven_handle(
        self, admin, replies, status, is_member, expected, known
    ):
        context, calls = kick_context(
            pending_kick_chat_data(),
            members=[live(make_user(7, username="Renamed"), status, is_member)],
        )

        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        replies.text.assert_awaited_once_with(expected)
        assert names(calls) == ["lookup"]
        assert context.chat_data[KNOWN_MEMBERS_KEY] == known
        assert "@Guest" not in context.chat_data
        # A departed member is not indexed under their live handle.
        live_handle = None if expected == kick_not_member_message else "Renamed"
        assert context.chat_data[PENDING_KEY][7]["username"] == live_handle

        await guest_list_command(
            admin_command("/guestlist @guest", mentions=["@guest"]), context
        )

        assert replies.text.await_args_list[-1].args == (queue_user_not_found_message,)
        assert 7 in context.chat_data[PENDING_KEY]

    async def test_renamed_member_takes_over_new_handle(self, admin, replies):
        context, calls = kick_context(
            {
                PENDING_KEY: {
                    7: make_entry("g7", name="Seven", username="oldname", welcome=11),
                    8: make_entry("g8", name="Eight", username="newname", welcome=21),
                },
                KNOWN_MEMBERS_KEY: {
                    "oldname": {"user_id": 7, "name": "Seven"},
                    "newname": {"user_id": 8, "name": "Eight"},
                },
                "@NewName": 8,
            },
            members=[live(make_user(7, "Seven", None, username="NewName"))],
        )

        await kick_command(
            admin_command("/kick @oldname", mentions=["@oldname"]), context
        )

        replies.text.assert_awaited_once_with(kick_stale_username_message)
        assert names(calls) == ["lookup"]
        assert context.chat_data[KNOWN_MEMBERS_KEY] == {
            "newname": {"user_id": 7, "name": "Seven"}
        }
        assert "@NewName" not in context.chat_data
        assert context.chat_data[PENDING_KEY][7]["username"] == "NewName"
        assert context.chat_data[PENDING_KEY][8]["username"] is None

        await guest_list_command(
            admin_command("/guestlist @newname", mentions=["@newname"]), context
        )

        replies.html.assert_awaited_once_with(
            guest_list_success_message.format(name=get_mention(7, "Seven"))
        )
        assert list(context.chat_data[PENDING_KEY]) == [8]

    async def test_departed_member_releases_live_handle(self, admin, replies):
        context, calls = kick_context(
            {
                PENDING_KEY: {
                    7: make_entry("g7", name="Seven", username="oldname", welcome=11),
                    8: make_entry("g8", name="Eight", username="newname", welcome=21),
                },
                KNOWN_MEMBERS_KEY: {
                    "oldname": {"user_id": 7, "name": "Seven"},
                    "newname": {"user_id": 8, "name": "Eight"},
                },
                "@NewName": 8,
            },
            members=[
                live(
                    make_user(7, "Seven", None, username="newname"),
                    ChatMemberStatus.LEFT,
                    False,
                )
            ],
        )

        await kick_command(
            admin_command("/kick @oldname", mentions=["@oldname"]), context
        )

        replies.text.assert_awaited_once_with(kick_not_member_message)
        assert names(calls) == ["lookup"]
        assert context.chat_data[KNOWN_MEMBERS_KEY] == {}
        assert "@NewName" not in context.chat_data
        assert context.chat_data[PENDING_KEY][7]["username"] is None
        assert context.chat_data[PENDING_KEY][8]["username"] is None

        await guest_list_command(
            admin_command("/guestlist @newname", mentions=["@newname"]), context
        )

        assert replies.text.await_args_list[-1].args == (queue_user_not_found_message,)
        replies.html.assert_not_awaited()
        assert sorted(context.chat_data[PENDING_KEY]) == [7, 8]

    async def test_refused_bot_target_is_not_indexed(self, admin, replies):
        helper = User(id=99, first_name="Helper", is_bot=True, username="helperbot")
        context, calls = kick_context(
            {
                KNOWN_MEMBERS_KEY: {
                    "alice": dict(ALICE_RECORD),
                    "helperbot": {"user_id": 8, "name": "Eight"},
                },
                "@HelperBot": 8,
            },
            members=[live(helper, ChatMemberStatus.ADMINISTRATOR)],
        )

        await kick_command(
            admin_command("/kick Helper", text_mentions=[("Helper", helper)]),
            context,
        )

        replies.text.assert_awaited_once_with(kick_forbidden_target_message)
        assert context.chat_data == {KNOWN_MEMBERS_KEY: {"alice": ALICE_RECORD}}

    @pytest.mark.parametrize(
        "chat_data, kwargs",
        [
            (
                {PENDING_KEY: {7: make_entry(name="", welcome=11)}},
                dict(text="/kick", reply=GUEST_POST),
            ),
            (
                {KNOWN_MEMBERS_KEY: {"guest": {"user_id": 7}}},
                dict(text="/kick @guest", mentions=["@guest"]),
            ),
        ],
        ids=["nameless-entry", "nameless-record"],
    )
    async def test_nameless_target_is_announced_by_live_name(
        self, admin, replies, chat_data, kwargs
    ):
        context, calls = kick_context(chat_data)

        await kick_command(admin_command(**kwargs), context)

        assert names(calls)[:3] == ["lookup", "ban", "send"]
        assert calls[2][1]["text"] == kick_message.format(
            name=get_mention(7, "First Last")
        )

    @pytest.mark.parametrize("live_username", ["Renamed", None])
    async def test_changed_handle_evicts_every_stale_alias(
        self, admin, replies, live_username
    ):
        chat_data = pending_kick_chat_data()
        chat_data["@other"] = 8
        context, calls = kick_context(
            chat_data, members=[live(make_user(7, username=live_username))]
        )
        expected_entry = {**chat_data[PENDING_KEY][7], "username": live_username}
        expected_known = {"alice": ALICE_RECORD}
        if live_username:
            expected_known["renamed"] = {"user_id": 7, "name": "First Last"}

        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        replies.text.assert_awaited_once_with(kick_stale_username_message)
        assert names(calls) == ["lookup"]
        assert context.chat_data[KNOWN_MEMBERS_KEY] == expected_known
        assert context.chat_data[PENDING_KEY] == {7: expected_entry}
        assert "@Guest" not in context.chat_data
        assert context.chat_data["@other"] == 8
        assert context.chat_data["welcome_7"] == 11
        assert onboarding._active_removals == set()

    async def test_stale_handle_stops_matching_after_live_mismatch(
        self, admin, replies
    ):
        context, calls = kick_context(
            pending_kick_chat_data(),
            members=[live(make_user(7, username="Renamed"))],
        )
        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        await guest_list_command(
            admin_command("/guestlist @guest", mentions=["@guest"]), context
        )

        assert replies.text.await_args_list[-1].args == (queue_user_not_found_message,)
        assert 7 in context.chat_data[PENDING_KEY]

        await guest_list_command(
            admin_command("/guestlist @renamed", mentions=["@renamed"]), context
        )

        assert context.chat_data[PENDING_KEY] == {}
        replies.html.assert_awaited_once()

    @pytest.mark.parametrize(
        "kwargs",
        [
            dict(
                text="/kick Alice @oldname",
                text_mentions=[("Alice", MEMBER_A)],
                mentions=["@oldname"],
            ),
            dict(
                text="/kick @oldname Alice",
                mentions=["@oldname"],
                text_mentions=[("Alice", MEMBER_A)],
            ),
            dict(text="/kick @alice @oldname", mentions=["@alice", "@oldname"]),
        ],
        ids=["text-mention-then-handle", "handle-then-text-mention", "two-handles"],
    )
    async def test_every_named_handle_must_match_live_username(
        self, admin, replies, kwargs
    ):
        context, calls = kick_context(
            {
                KNOWN_MEMBERS_KEY: {
                    "alice": dict(ALICE_RECORD),
                    "oldname": {"user_id": 20, "name": "Alice A"},
                },
                "@OldName": 20,
            },
            members=[live(MEMBER_A)],
        )

        await kick_command(admin_command(**kwargs), context)

        replies.text.assert_awaited_once_with(kick_stale_username_message)
        assert names(calls) == ["lookup"]
        assert context.chat_data == {KNOWN_MEMBERS_KEY: {"alice": ALICE_RECORD}}
        assert onboarding._active_removals == set()

    @pytest.mark.parametrize("failing", ["lookup", "ban"])
    @pytest.mark.parametrize("error", [Forbidden("no rights"), TimedOut()])
    async def test_failed_check_or_ban_leaves_state_untouched(
        self, admin, replies, failing, error
    ):
        context, calls = kick_context(pending_kick_chat_data())
        job = MagicMock(chat_id=CHAT_ID)
        context.job_queue.get_jobs_by_name.side_effect = lambda name: (
            [job] if name == f"onboarding:{CHAT_ID}:7" else ()
        )
        if failing == "lookup":
            context.bot.get_chat_member.side_effect = error
        else:
            context.bot.ban_chat_member.side_effect = error
        after = pending_kick_chat_data()
        if failing == "ban":
            # The successful lookup already refreshed the index from live data.
            after[KNOWN_MEMBERS_KEY]["guest"] = {"user_id": 7, "name": "First Last"}

        await kick_command(admin_command("/kick @guest", mentions=["@guest"]), context)

        replies.text.assert_awaited_once_with(kick_failed_message)
        assert context.chat_data == after
        job.schedule_removal.assert_not_called()
        context.bot.send_message.assert_not_awaited()
        context.bot.delete_message.assert_not_awaited()
        context.job_queue.run_once.assert_not_called()
        assert onboarding._active_removals == set()

    async def test_overlapping_kicks_remove_and_announce_once(self, admin, replies):
        context, calls = kick_context(pending_kick_chat_data())
        entered, release = asyncio.Event(), asyncio.Event()

        async def ban(**kwargs):
            calls.append(("ban", kwargs))
            entered.set()
            await release.wait()
            return True

        context.bot.ban_chat_member.side_effect = ban
        manual = asyncio.create_task(
            kick_command(admin_command("/kick", reply=GUEST_POST), context)
        )
        try:
            await asyncio.wait_for(entered.wait(), 2)
            context.job = idle_job()
            await kick_idle(context)
            await kick_command(admin_command("/kick", reply=GUEST_POST), context)
            assert len(retries(calls)) == 1
            assert context.bot.get_chat_member.await_count == 1
        finally:
            release.set()
            await asyncio.wait_for(manual, 2)

        await replay(context, retries(calls)[0])

        notices = names(calls).count("send")
        assert (context.bot.ban_chat_member.await_count, notices) == (1, 1)
        replies.text.assert_not_awaited()
        assert onboarding._active_removals == set()

    async def test_refused_manual_check_preserves_idle_retry(self, admin, replies):
        context, calls = kick_context(pending_kick_chat_data())
        entry = context.chat_data[PENDING_KEY][7]
        entered, release = asyncio.Event(), asyncio.Event()

        async def lookup(**kwargs):
            calls.append(("lookup", kwargs))
            entered.set()
            await release.wait()
            raise Forbidden("no rights")

        context.bot.get_chat_member.side_effect = lookup
        manual = asyncio.create_task(
            kick_command(admin_command("/kick", reply=GUEST_POST), context)
        )
        try:
            await asyncio.wait_for(entered.wait(), 2)
            context.job = idle_job()
            await kick_idle(context)
            [retry] = retries(calls)
            assert retry["when"] == 60
            assert retry["data"] == {
                "generation": "g1",
                "chat_type": ChatType.SUPERGROUP,
            }
            context.bot.ban_chat_member.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(manual, 2)

        replies.text.assert_awaited_once_with(kick_failed_message)
        assert onboarding._active_removals == set()
        assert context.chat_data[PENDING_KEY] == {7: entry}

        context.bot.get_chat_member.side_effect = None
        context.bot.get_chat_member.return_value = live(GUEST)
        await replay(context, retry)

        assert names(calls).count("ban") == 1
        assert names(calls).count("send") == 1
        assert context.chat_data[PENDING_KEY] == {}

    async def test_manual_kick_is_silent_while_idle_holds_claim(self, admin, replies):
        context, calls = kick_context(pending_kick_chat_data())
        entered, release = asyncio.Event(), asyncio.Event()

        async def ban(**kwargs):
            calls.append(("ban", kwargs))
            entered.set()
            await release.wait()
            return True

        context.bot.ban_chat_member.side_effect = ban
        context.job = idle_job()
        idle = asyncio.create_task(kick_idle(context))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await kick_command(admin_command("/kick", reply=GUEST_POST), context)
            assert names(calls).count("lookup") == 1
            replies.text.assert_not_awaited()
        finally:
            release.set()
            await asyncio.wait_for(idle, 2)

        assert names(calls).count("ban") == 1
        assert names(calls).count("send") == 1
        assert onboarding._active_removals == set()


ALICE = make_user(user_id=31, first_name="Alice", last_name=None, username="Alice")


def routing_app():
    import main
    from telegram.ext import Application

    application = Application.builder().token("123:offline").build()
    main.register_handlers(application)
    return application


def routed_update(field="message", chat_type=ChatType.SUPERGROUP, **kwargs):
    bot = MagicMock()
    bot.username = "ravebot"
    message = make_message(chat=make_chat(chat_type=chat_type), **kwargs)
    message.set_bot(bot)
    return Update(update_id=1, **{field: message})


def tracker_matches(application, update):
    return [
        handler
        for handler in application.handlers.get(1, [])
        if handler.check_update(update)
    ]


TRACKED_UPDATES = {
    "group text": lambda: routed_update(
        chat_type=ChatType.GROUP, from_user=ALICE, text="hello"
    ),
    "supergroup text": lambda: routed_update(from_user=ALICE, text="hello"),
    "supergroup command": lambda: routed_update(
        from_user=ALICE,
        text="/rave",
        entities=[MessageEntity(MessageEntity.BOT_COMMAND, 0, 5)],
    ),
    "group whois": lambda: routed_update(
        chat_type=ChatType.GROUP, from_user=ALICE, text="#whois Alice"
    ),
}
UNTRACKED_UPDATES = {
    "private": lambda: routed_update(
        chat_type=ChatType.PRIVATE, from_user=ALICE, text="hello"
    ),
    "edited": lambda: routed_update(
        field="edited_message", from_user=ALICE, text="hello", edit_date=NOW
    ),
    "join": lambda: routed_update(from_user=ALICE, new_chat_members=[ALICE]),
    "leave": lambda: routed_update(from_user=ALICE, left_chat_member=ALICE),
    "topic created": lambda: routed_update(
        from_user=ALICE,
        forum_topic_created=ForumTopicCreated(name="t", icon_color=7322096),
    ),
}


class TestTrackerRouting:
    @pytest.mark.parametrize("build", TRACKED_UPDATES.values(), ids=TRACKED_UPDATES)
    @pytest.mark.asyncio
    async def test_group_message_reaches_only_tracker(self, build):
        update = build()
        context = make_context()

        matched = tracker_matches(routing_app(), update)

        assert [handler.callback for handler in matched] == [track_group_member]
        assert bool(matched[0].block) is True
        await matched[0].callback(update, context)
        assert context.chat_data[KNOWN_MEMBERS_KEY]["alice"] == {
            "user_id": ALICE.id,
            "name": "Alice",
        }

    @pytest.mark.parametrize("build", UNTRACKED_UPDATES.values(), ids=UNTRACKED_UPDATES)
    def test_non_group_or_service_message_is_not_tracked(self, build):
        assert tracker_matches(routing_app(), build()) == []

    @pytest.mark.asyncio
    async def test_leave_dispatched_in_group_order_does_not_reinsert(self):
        application = routing_app()
        update = UNTRACKED_UPDATES["leave"]()
        context = make_context()
        onboarding._remember_member(context.chat_data, ALICE)
        ran = []

        for group in sorted(application.handlers):
            for handler in application.handlers[group]:
                check = handler.check_update(update)
                if check is not None and check is not False:
                    ran.append(handler.callback)
                    await handler.callback(update, context)
                    break

        assert ran == [member_left_command]
        assert context.chat_data[KNOWN_MEMBERS_KEY] == {}
