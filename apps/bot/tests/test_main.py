import asyncio
import contextlib
import copy
import functools
import gc
import io
import json
import logging
import os
import re
import sys
import threading
import time
import types
import weakref
from collections import defaultdict
from html.parser import HTMLParser
from types import MappingProxyType

import pytest
from unittest.mock import MagicMock, AsyncMock, call, patch
import datetime
from telegram import (
    CallbackQuery,
    Chat,
    Message,
    MessageEntity,
    PhotoSize,
    Update,
    User,
)
from telegram.constants import ChatType
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError, TimedOut
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackContext,
    ContextTypes,
    ExtBot,
    JobQueue,
)
from telegram.request import HTTPXRequest
from main import (
    MAX_MESSAGE_HTML_BYTES,
    create_event_command,
    format_rave_message,
    get_configured_announcement_job_name,
    register_configured_announcement_job,
    remove_job_if_exists,
    get_rave_message,
    update_cache,
    is_old_command,
    should_ignore_command,
    update_announcement_timer,
)
from models import Cache, Event
import dice
import healthcheck
import main
import onboarding
from onboarding import RESTORE_JOB_KWARGS, restore_onboarding_job
from persistence import JsonPersistence, PersistenceLoadError
from text import (
    admin_access_error_message,
    calendar_unavailable_message,
    duplicate_event_expired_message,
    duplicate_event_message,
    duplicate_event_not_owner_message,
    duplicate_event_question_message,
    duplicate_event_sent_as_chat_message,
    event_created_message,
    event_creation_error_message,
    events_truncated_message,
    events_truncated_unlinked_message,
    no_upcoming_events_message,
    upcoming_events_header,
)
import utils


@pytest.fixture(autouse=True)
def _fresh_announcement_locks():
    main._announcement_locks.clear()
    yield
    main._announcement_locks.clear()


class TestRemoveJobIfExists:
    def test_remove_job_if_exists_job_found(self):
        """Test removing an existing job"""
        context = MagicMock()
        mock_job = MagicMock()
        context.job_queue.get_jobs_by_name.return_value = [mock_job]

        result = remove_job_if_exists("test_job", context)

        assert result is True
        mock_job.schedule_removal.assert_called_once()

    def test_remove_job_if_exists_no_job(self):
        """Test removing a non-existent job"""
        context = MagicMock()
        context.job_queue.get_jobs_by_name.return_value = []

        result = remove_job_if_exists("test_job", context)

        assert result is False

    def test_remove_job_if_exists_multiple_jobs(self):
        """Test removing multiple jobs with same name"""
        context = MagicMock()
        mock_job1 = MagicMock()
        mock_job2 = MagicMock()
        context.job_queue.get_jobs_by_name.return_value = [mock_job1, mock_job2]

        result = remove_job_if_exists("test_job", context)

        assert result is True
        mock_job1.schedule_removal.assert_called_once()
        mock_job2.schedule_removal.assert_called_once()


@pytest.mark.parametrize(
    "name", ["remove_job_if_exists", "should_ignore_command", "is_old_command"]
)
def test_main_shares_handler_utils(name):
    import handler_utils
    import main

    assert getattr(main, name) is getattr(handler_utils, name)


class TestConfiguredAnnouncementJob:
    def test_get_configured_announcement_job_name(self):
        assert (
            get_configured_announcement_job_name(-1001234567890)
            == "configured_update_-1001234567890"
        )

    def test_register_configured_announcement_job_skips_when_chat_not_configured(
        self, monkeypatch
    ):
        import main

        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)
        application = MagicMock()

        result = register_configured_announcement_job(application)

        assert result is False
        application.job_queue.get_jobs_by_name.assert_not_called()
        application.job_queue.run_repeating.assert_not_called()

    def test_register_configured_announcement_job_is_idempotent(self):
        application = MagicMock()
        existing_job = MagicMock()
        application.job_queue.get_jobs_by_name.return_value = [existing_job]
        chat_id = -1001234567890

        result = register_configured_announcement_job(
            application,
            chat_id=chat_id,
            interval_seconds=1800,
            first_run_seconds=15,
        )

        assert result is True
        existing_job.schedule_removal.assert_called_once()
        application.job_queue.get_jobs_by_name.assert_called_once_with(
            get_configured_announcement_job_name(chat_id)
        )
        application.job_queue.run_repeating.assert_called_once_with(
            update_announcement_timer,
            interval=1800,
            first=15,
            chat_id=chat_id,
            name=get_configured_announcement_job_name(chat_id),
        )


def _refreshing_update_cache(events=()):
    async def refresh(context, chat_data=None):
        data = context.chat_data if chat_data is None else chat_data
        data["cache"] = _fresh_cache(events)
        return True

    return AsyncMock(side_effect=refresh)


def _fresh_cache(events=()):
    return Cache(datetime.datetime.now(datetime.timezone.utc), list(events))


def _stale_cache(events=()):
    return Cache(
        datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc), list(events)
    )


def _pinnable(message_id):
    message = MagicMock()
    message.message_id = message_id
    message.pin = AsyncMock()
    return message


def _announcement_context(chat_data):
    context = MagicMock()
    context.chat_data = chat_data
    context.bot_data = {}
    for method in (
        "send_message",
        "edit_message_text",
        "pin_chat_message",
        "unpin_chat_message",
        "delete_message",
    ):
        setattr(context.bot, method, AsyncMock())
    return context


def _assert_nothing_published(context):
    context.bot.send_message.assert_not_awaited()
    context.bot.edit_message_text.assert_not_awaited()
    context.bot.pin_chat_message.assert_not_awaited()
    context.bot.unpin_chat_message.assert_not_awaited()
    context.bot.delete_message.assert_not_awaited()


class TestUpdateAnnouncement:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored", ["abc", True, 1.5, [111]])
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_ignores_malformed_id(
        self, mock_format, mock_update_cache, stored
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        new_message = MagicMock()
        new_message.message_id = 222
        new_message.pin = AsyncMock()
        context = MagicMock()
        context.chat_data = {"announcement_id": stored}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock()
        context.bot.send_message = AsyncMock(return_value=new_message)
        context.bot.delete_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        context.bot.edit_message_text.assert_not_called()
        context.bot.send_message.assert_awaited_once()
        context.bot.delete_message.assert_not_called()
        assert context.chat_data["announcement_id"] == 222
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_edits_existing_message(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        edited_message = MagicMock()
        edited_message.message_id = 111
        edited_message.pin = AsyncMock()

        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(return_value=edited_message)
        context.bot.send_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        context.bot.edit_message_text.assert_called_once()
        context.bot.send_message.assert_not_called()
        edited_message.pin.assert_called_once_with(disable_notification=True)
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"
        mock_update_cache.assert_awaited_once_with(context, chat_data=context.chat_data)
        mock_format.assert_called_once_with([])

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_treats_not_modified_as_success(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message is not modified")
        )
        context.bot.send_message = AsyncMock()
        context.bot.pin_chat_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        context.bot.send_message.assert_not_called()
        context.bot.pin_chat_message.assert_called_once_with(
            chat_id=-1001234567890,
            message_id=111,
            disable_notification=True,
        )
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"
        assert (
            "not modified" in context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        )

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_records_failure_when_unchanged_pin_raises(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message is not modified")
        )
        context.bot.send_message = AsyncMock()
        context.bot.pin_chat_message = AsyncMock(side_effect=TelegramError("Can't pin"))

        await update_announcement(context, -1001234567890)

        context.bot.send_message.assert_not_called()
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert "pin failed" in context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_recovers_from_stale_message_id(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        new_message = MagicMock()
        new_message.message_id = 222
        new_message.pin = AsyncMock()

        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message to edit not found")
        )
        context.bot.send_message = AsyncMock(return_value=new_message)
        context.bot.unpin_chat_message = AsyncMock()
        context.bot.delete_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        context.bot.send_message.assert_called_once()
        new_message.pin.assert_called_once_with(disable_notification=True)
        assert context.chat_data["announcement_id"] == 222
        context.bot.unpin_chat_message.assert_called_once_with(
            chat_id=-1001234567890, message_id=111
        )
        context.bot.delete_message.assert_called_once_with(
            chat_id=-1001234567890, message_id=111
        )
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_does_not_create_new_message_for_bad_html(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Broken"
        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Can't parse entities")
        )
        context.bot.send_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        context.bot.send_message.assert_not_called()
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_records_failure_when_send_message_raises(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message to edit not found")
        )
        context.bot.send_message = AsyncMock(side_effect=TelegramError("Network error"))

        await update_announcement(context, -1001234567890)

        context.bot.send_message.assert_called_once()
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert (
            "create failed" in context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        )

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_announcement_records_failure_and_keeps_new_id_when_pin_raises(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        new_message = MagicMock()
        new_message.message_id = 222
        new_message.pin = AsyncMock(side_effect=TelegramError("Can't pin"))

        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {}
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message to edit not found")
        )
        context.bot.send_message = AsyncMock(return_value=new_message)
        context.bot.unpin_chat_message = AsyncMock()
        context.bot.delete_message = AsyncMock()

        await update_announcement(context, -1001234567890)

        assert context.chat_data["announcement_id"] == 222
        assert context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert "pin failed" in context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        context.bot.unpin_chat_message.assert_not_called()
        context.bot.delete_message.assert_not_called()

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=_refreshing_update_cache)
    @patch("main.format_rave_message")
    async def test_update_removes_only_legacy_status(
        self, mock_format, mock_update_cache
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        mock_format.return_value = "<b>Upcoming events</b>"
        edited_message = MagicMock()
        edited_message.message_id = 111
        edited_message.pin = AsyncMock()

        context = MagicMock()
        context.chat_data = {"announcement_id": 111}
        context.bot_data = {
            K: {
                "timestamp": "legacy-time",
                "outcome": "failure",
                "reason": "legacy",
            },
            "update_timers": {-2: True},
        }
        context.bot.edit_message_text = AsyncMock(return_value=edited_message)

        await update_announcement(context, -1001234567890)

        assert context.bot_data == {"update_timers": {-2: True}}
        assert context.chat_data[K]["outcome"] == "success"
        assert set(context.chat_data[K]) == {"timestamp", "outcome", "reason"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("force_refresh", [False, True])
    async def test_cold_refresh_failure_publishes_nothing(self, force_refresh):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        context = _announcement_context({})
        refresh = AsyncMock(return_value=False)

        with patch("main.update_cache", refresh):
            await update_announcement(context, GROUP_ID, force_refresh=force_refresh)

        refresh.assert_awaited_once_with(context, chat_data=context.chat_data)
        _assert_nothing_published(context)
        assert set(context.chat_data) == {K}
        assert context.chat_data[K]["outcome"] == "failure"
        assert context.chat_data[K]["reason"] == "calendar fetch failed"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cache_factory, force_refresh",
        [(_stale_cache, False), (_fresh_cache, True)],
    )
    async def test_warm_refresh_failure_keeps_announcement(
        self, cache_factory, force_refresh
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        cache = cache_factory([_event("Kept")])
        context = _announcement_context({"announcement_id": 111, "cache": cache})

        with patch("main.update_cache", AsyncMock(return_value=False)):
            await update_announcement(context, GROUP_ID, force_refresh=force_refresh)

        _assert_nothing_published(context)
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data["cache"] is cache
        assert context.chat_data[K]["outcome"] == "failure"
        assert (
            context.chat_data[K]["reason"]
            == "calendar fetch failed (kept cached events)"
        )

    @pytest.mark.asyncio
    async def test_forced_refresh_fetches_even_with_fresh_cache(self):
        from main import update_announcement

        context = _announcement_context(
            {"announcement_id": 111, "cache": _fresh_cache([_event("Old")])}
        )
        context.bot.edit_message_text = AsyncMock(return_value=_pinnable(111))
        refresh = _refreshing_update_cache([_event("Forced")])

        with patch("main.update_cache", refresh):
            await update_announcement(context, GROUP_ID, force_refresh=True)

        refresh.assert_awaited_once_with(context, chat_data=context.chat_data)
        text = context.bot.edit_message_text.await_args.kwargs["text"]
        assert "Forced" in text
        assert "Old" not in text

    @pytest.mark.asyncio
    async def test_fresh_cache_without_force_does_not_fetch(self):
        from main import update_announcement

        context = _announcement_context(
            {"announcement_id": 111, "cache": _fresh_cache([_event("Cached")])}
        )
        context.bot.edit_message_text = AsyncMock(return_value=_pinnable(111))
        refresh = _refreshing_update_cache()

        with patch("main.update_cache", refresh):
            await update_announcement(context, GROUP_ID)

        refresh.assert_not_awaited()
        assert "Cached" in context.bot.edit_message_text.await_args.kwargs["text"]

    @pytest.mark.asyncio
    async def test_explicit_empty_target_receives_all_writes(self):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        own_cache = _fresh_cache([_event("Own")])
        context = _announcement_context({"announcement_id": 5, "cache": own_cache})
        context.bot.send_message = AsyncMock(return_value=_pinnable(77))
        target = {}

        with patch("main.update_cache", _refreshing_update_cache([_event("Target")])):
            await update_announcement(context, GROUP_ID, chat_data=target)

        context.bot.edit_message_text.assert_not_awaited()
        assert "Target" in context.bot.send_message.await_args.kwargs["text"]
        assert target["announcement_id"] == 77
        assert target[K]["outcome"] == "success"
        assert [event.title for event in target["cache"].events] == ["Target"]
        assert context.chat_data == {"announcement_id": 5, "cache": own_cache}
        assert [event.title for event in own_cache.events] == ["Own"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [Forbidden("Not enough rights"), TimedOut()],
        ids=["forbidden", "timeout"],
    )
    async def test_other_edit_errors_are_recorded(self, error):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        context = _announcement_context(
            {"announcement_id": 111, "cache": _fresh_cache()}
        )
        context.bot.edit_message_text = AsyncMock(side_effect=error)

        await update_announcement(context, GROUP_ID)

        context.bot.send_message.assert_not_awaited()
        context.bot.pin_chat_message.assert_not_awaited()
        assert context.chat_data["announcement_id"] == 111
        assert context.chat_data[K]["outcome"] == "failure"
        assert context.chat_data[K]["reason"] == f"edit failed: {error.message}"

    @pytest.mark.asyncio
    async def test_cleanup_errors_do_not_undo_success(self):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        context = _announcement_context(
            {"announcement_id": 111, "cache": _fresh_cache()}
        )
        context.bot.edit_message_text = AsyncMock(
            side_effect=BadRequest("Message to edit not found")
        )
        context.bot.send_message = AsyncMock(return_value=_pinnable(222))
        context.bot.unpin_chat_message = AsyncMock(side_effect=Forbidden("No rights"))
        context.bot.delete_message = AsyncMock(side_effect=Forbidden("No rights"))

        with patch("main.logger") as log:
            await update_announcement(context, GROUP_ID)

        context.bot.unpin_chat_message.assert_awaited_once_with(
            chat_id=GROUP_ID, message_id=111
        )
        context.bot.delete_message.assert_awaited_once_with(
            chat_id=GROUP_ID, message_id=111
        )
        warnings = [call.args[0] for call in log.warning.call_args_list]
        assert "Failed to unpin old announcement: No rights" in warnings
        assert "Failed to delete old announcement: No rights" in warnings
        log.error.assert_not_called()
        assert context.chat_data["announcement_id"] == 222
        assert context.chat_data[K]["outcome"] == "success"
        assert context.chat_data[K]["reason"] == "announcement updated"

    @pytest.mark.asyncio
    async def test_concurrent_cold_updates_send_once(self):
        from main import update_announcement

        context = _announcement_context({})
        context.bot.send_message = AsyncMock(return_value=_pinnable(77))
        context.bot.edit_message_text = AsyncMock(return_value=_pinnable(77))

        async def slow_refresh(ctx, chat_data=None):
            await asyncio.sleep(0)
            chat_data["cache"] = _fresh_cache([_event("Cold")])
            return True

        refresh = AsyncMock(side_effect=slow_refresh)
        with patch("main.update_cache", refresh):
            await asyncio.wait_for(
                asyncio.gather(
                    update_announcement(context, GROUP_ID),
                    update_announcement(context, GROUP_ID),
                ),
                5,
            )

        refresh.assert_awaited_once()
        context.bot.send_message.assert_awaited_once()
        context.bot.edit_message_text.assert_awaited_once()
        assert context.chat_data["announcement_id"] == 77

    def test_locks_are_bound_to_their_event_loop(self):
        from main import _announcement_lock

        async def grab():
            lock = _announcement_lock(GROUP_ID)
            assert _announcement_lock(GROUP_ID) is lock
            assert _announcement_lock(GROUP_ID + 1) is not lock
            return lock, asyncio.get_running_loop()

        first_lock, first_loop = asyncio.run(grab())
        second_lock, second_loop = asyncio.run(grab())

        assert first_loop is not second_loop
        assert first_lock is not second_lock

    def test_finished_loops_are_not_kept_alive(self):
        from main import _announcement_lock

        async def contend():
            lock = _announcement_lock(GROUP_ID)
            assert asyncio.get_running_loop() in main._announcement_locks
            async with lock:
                waiter = asyncio.ensure_future(lock.acquire())
                await asyncio.sleep(0)
                assert _announcement_lock(GROUP_ID) is lock
            await waiter
            lock.release()
            return weakref.ref(asyncio.get_running_loop())

        loop_refs = [asyncio.run(contend()) for _ in range(3)]
        gc.collect()

        assert [ref() for ref in loop_refs] == [None] * 3

    @pytest.mark.asyncio
    async def test_two_forced_refreshes_share_one_pin(self):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K, update_announcement

        context = _announcement_context({})
        weeks = iter([[_event("Week A")], [_event("Week B", day=16)]])
        fetched = []

        def fetch():
            week = next(weeks)
            fetched.append(week[0].title)
            return week

        send_entered = asyncio.Event()
        release_send = asyncio.Event()
        second_entered = asyncio.Event()

        async def blocking_send(**kwargs):
            send_entered.set()
            await release_send.wait()
            return _pinnable(77)

        context.bot.send_message = AsyncMock(side_effect=blocking_send)
        context.bot.edit_message_text = AsyncMock(return_value=_pinnable(77))

        async def second_update():
            second_entered.set()
            await update_announcement(context, GROUP_ID, force_refresh=True)

        with patch("main.get_events", side_effect=fetch):
            first = asyncio.create_task(
                update_announcement(context, GROUP_ID, force_refresh=True)
            )
            await asyncio.wait_for(send_entered.wait(), 5)
            second = asyncio.create_task(second_update())
            await asyncio.wait_for(second_entered.wait(), 5)
            for _ in range(5):
                await asyncio.sleep(0)

            assert fetched == ["Week A"]
            context.bot.send_message.assert_awaited_once()
            context.bot.edit_message_text.assert_not_awaited()

            release_send.set()
            await asyncio.wait_for(asyncio.gather(first, second), 5)

        assert fetched == ["Week A", "Week B"]
        context.bot.send_message.assert_awaited_once()
        assert "Week A" in context.bot.send_message.await_args.kwargs["text"]
        context.bot.edit_message_text.assert_awaited_once()
        edit = context.bot.edit_message_text.await_args.kwargs
        assert edit["message_id"] == 77
        assert "Week B" in edit["text"]
        assert context.chat_data["announcement_id"] == 77
        assert context.chat_data[K]["outcome"] == "success"


class _GatedFetches:
    """A get_events stand-in whose concurrent calls finish in a chosen order."""

    def __init__(self, *results):
        self._results = results
        self._calls = 0
        self._lock = threading.Lock()
        self.started = [threading.Event() for _ in results]
        self.release = [threading.Event() for _ in results]

    def __call__(self):
        with self._lock:
            index, self._calls = self._calls, self._calls + 1
        self.started[index].set()
        assert self.release[index].wait(5)
        return self._results[index]

    async def start(self, coro, index):
        task = asyncio.create_task(coro)
        assert await asyncio.to_thread(self.started[index].wait, 5)
        return task


class TestUpdateCache:
    @pytest.mark.asyncio
    @patch("main.get_events")
    async def test_update_cache_new_events(self, mock_get_events):
        """Test updating cache with new events"""
        mock_events = [
            Event(
                title="Event 1",
                start_time="2024-01-15T20:00:00",
                end_time="2024-01-15T23:00:00",
                location="Venue 1",
                url="https://example.com/1",
                description="Description 1",
            )
        ]
        mock_get_events.return_value = mock_events

        context = MagicMock()
        context.chat_data = {}

        assert await update_cache(context) is True

        assert "cache" in context.chat_data
        assert context.chat_data["cache"].events == mock_events
        mock_get_events.assert_called_once()

    @pytest.mark.asyncio
    @patch("main.get_events")
    async def test_update_cache_keeps_existing_cache_on_api_failure(
        self, mock_get_events
    ):
        existing_events = [
            Event(
                title="Existing Event",
                start_time="2024-01-15T20:00:00",
                end_time="2024-01-15T23:00:00",
                location="Existing Venue",
                url="https://example.com/existing",
                description="Existing description",
            )
        ]
        legacy_timestamp = datetime.datetime(2024, 1, 1)
        existing_cache = Cache(legacy_timestamp, existing_events)
        mock_get_events.return_value = None
        context = MagicMock()
        context.chat_data = {"cache": existing_cache}

        assert await update_cache(context) is False

        assert context.chat_data["cache"] is existing_cache
        assert context.chat_data["cache"].events == existing_events
        assert existing_cache.last_update is legacy_timestamp

    @pytest.mark.asyncio
    @patch("main.get_events", return_value=None)
    async def test_update_cache_cold_failure_writes_nothing(self, mock_get_events):
        context = MagicMock()
        context.chat_data = {}

        assert await update_cache(context) is False

        assert context.chat_data == {}

    @pytest.mark.asyncio
    @patch("main.get_events")
    async def test_update_cache_accepts_empty_calendar_response(self, mock_get_events):
        existing_events = [
            Event(
                title="Existing Event",
                start_time="2024-01-15T20:00:00",
                end_time="2024-01-15T23:00:00",
                location="Existing Venue",
                url="https://example.com/existing",
                description="Existing description",
            )
        ]
        existing_cache = Cache(datetime.datetime(2024, 1, 1), existing_events)
        mock_get_events.return_value = []
        context = MagicMock()
        context.chat_data = {"cache": existing_cache}

        assert await update_cache(context) is True

        assert context.chat_data["cache"] is existing_cache
        assert context.chat_data["cache"].events == []
        assert context.chat_data["cache"].last_update.tzinfo is datetime.timezone.utc

    @pytest.mark.asyncio
    @patch("main.get_events")
    async def test_update_cache_writes_explicit_empty_target(self, mock_get_events):
        mock_get_events.return_value = [_event("Target")]
        own_cache = Cache(datetime.datetime(2024, 1, 1), [_event("Own")])
        context = MagicMock()
        context.chat_data = {"cache": own_cache}
        target = {}

        assert await update_cache(context, chat_data=target) is True

        assert [event.title for event in target["cache"].events] == ["Target"]
        assert context.chat_data == {"cache": own_cache}
        assert [event.title for event in own_cache.events] == ["Own"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("finish_order", ["older-first", "newer-first"])
    @pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
    async def test_fetch_started_later_always_wins(self, finish_order, warm):
        context = MagicMock()
        stale = Cache(datetime.datetime.now(datetime.timezone.utc), [_event("Stale")])
        context.chat_data = {"cache": stale} if warm else {}
        gate = _GatedFetches([_event("A")], [_event("B")])

        with patch("main.get_events", side_effect=gate):
            fetch_a = await gate.start(update_cache(context), 0)
            fetch_b = await gate.start(update_cache(context), 1)
            for index in (0, 1) if finish_order == "older-first" else (1, 0):
                gate.release[index].set()
                assert await (fetch_a, fetch_b)[index] is True

        cache = context.chat_data["cache"]
        assert [event.title for event in cache.events] == ["B"]
        assert cache is stale or not warm

    @pytest.mark.asyncio
    @pytest.mark.parametrize("finish_order", ["older-first", "newer-first"])
    async def test_hourly_refresh_publishes_its_newer_fetch(self, finish_order):
        chat_data = {}
        context = _announcement_context(chat_data)
        context.bot.send_message.return_value = _pinnable(77)
        gate = _GatedFetches([_event("Older night")], [_event("Newer night")])

        with patch("main.get_events", side_effect=gate):
            rave = await gate.start(get_rave_message(context), 0)
            hourly = await gate.start(
                main.update_announcement(context, GROUP_ID, force_refresh=True), 1
            )
            for index in (0, 1) if finish_order == "older-first" else (1, 0):
                gate.release[index].set()
                await (rave, hourly)[index]

        context.bot.send_message.assert_awaited_once()
        published = context.bot.send_message.await_args.kwargs["text"]
        assert "Newer night" in published
        assert "Older night" not in published
        assert chat_data[main.LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"
        assert [event.title for event in chat_data["cache"].events] == ["Newer night"]
        if finish_order == "newer-first":
            assert "Newer night" in rave.result()

    @pytest.mark.asyncio
    async def test_naive_cache_written_during_fetch_is_replaced(self):
        context = MagicMock()
        legacy = Cache(datetime.datetime(2999, 1, 1), [_event("Legacy")])

        def fetch():
            context.chat_data["cache"] = legacy
            return [_event("Fresh")]

        context.chat_data = {}
        with patch("main.get_events", side_effect=fetch):
            assert await update_cache(context) is True

        assert context.chat_data["cache"] is legacy
        assert [event.title for event in legacy.events] == ["Fresh"]
        assert legacy.last_update.tzinfo is datetime.timezone.utc

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"events": None},
            {"events": []},
            {"events": [None]},
            {"events": [{"start_dt": "bad"}]},
        ],
    )
    @patch("events_calendar.requests.get")
    async def test_invalid_envelope_preserves_cache(self, mock_get, body):
        event = Event(
            title="Existing Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Existing Venue",
            url="https://example.com/existing",
            description="Existing description",
        )
        previous_timestamp = datetime.datetime(2024, 1, 1)
        cache = Cache(previous_timestamp, [event])
        mock_get.return_value.json.return_value = body
        context = MagicMock()
        context.chat_data = {"cache": cache}

        await update_cache(context)

        malformed = body != {"events": []}
        assert context.chat_data["cache"] is cache
        assert cache.events == ([event] if malformed else [])
        assert (cache.last_update == previous_timestamp) is malformed


class TestGetRaveMessage:
    @pytest.mark.parametrize(
        "instant, zone",
        [
            (datetime.datetime.min, "America/New_York"),
            (datetime.datetime.max, "Asia/Tokyo"),
        ],
        ids=["year_1", "year_9999"],
    )
    def test_unconvertible_cache_time_is_stale(self, monkeypatch, instant, zone):
        from main import _cache_needs_refresh

        monkeypatch.setattr("events_calendar.CalendarConfiguration.timezone", zone)
        cache = Cache(instant.replace(tzinfo=datetime.timezone.utc), [])

        assert _cache_needs_refresh(cache) is True

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_refreshes_year_one_cache(
        self, mock_update_cache, monkeypatch
    ):
        monkeypatch.setattr(
            "events_calendar.CalendarConfiguration.timezone", "America/New_York"
        )
        mock_update_cache.return_value = False
        context = MagicMock()
        year_one = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
        context.chat_data = {"cache": Cache(year_one, [])}

        message = await get_rave_message(context)

        mock_update_cache.assert_awaited_once_with(context)
        assert message == upcoming_events_header + no_upcoming_events_message

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_with_events(self, mock_update_cache):
        events = [
            Event(
                title="Event 1",
                start_time="2024-01-15T20:00:00",
                end_time="2024-01-15T23:00:00",
                location="Venue 1",
                url="https://example.com/1",
                description="Description 1",
            )
        ]
        context = MagicMock()
        cache = Cache(
            datetime.datetime(2026, 8, 9, 12, tzinfo=datetime.timezone.utc),
            events,
        )
        context.chat_data = {"cache": cache}

        with patch(
            "main.get_calendar_date",
            side_effect=[
                datetime.date(2026, 8, 9),
                datetime.date(2026, 8, 9),
            ],
        ):
            message = await get_rave_message(context)

        assert "Event 1" in message
        assert "Venue 1" in message
        mock_update_cache.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_renders_legacy_non_string_fields(
        self, mock_update_cache
    ):
        legacy = Event(
            title=2026,
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location=123,
            url=["https://ra.co/events/7"],
            description="",
        )
        current = Event(
            title="Event 2",
            start_time="2024-01-16T20:00:00",
            end_time="2024-01-16T23:00:00",
            location="Venue 2",
            url="https://ra.co/events/8",
            description="",
        )
        context = MagicMock()
        cache = Cache(
            datetime.datetime(2026, 8, 9, 12, tzinfo=datetime.timezone.utc),
            [legacy, current],
        )
        context.chat_data = {"cache": cache}

        with patch(
            "main.get_calendar_date",
            side_effect=[datetime.date(2026, 8, 9), datetime.date(2026, 8, 9)],
        ):
            message = await get_rave_message(context)

        assert '<b>15.01</b> -  @  - <a href=""></a>\n' in message
        assert "Event 2 @ Venue 2" in message
        mock_update_cache.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_keeps_fresh_empty_cache(self, mock_update_cache):
        context = MagicMock()
        cache = Cache(
            datetime.datetime(2026, 8, 9, 12, tzinfo=datetime.timezone.utc),
            [],
        )
        context.chat_data = {"cache": cache}

        with patch(
            "main.get_calendar_date",
            side_effect=[
                datetime.date(2026, 8, 9),
                datetime.date(2026, 8, 9),
            ],
        ):
            message = await get_rave_message(context)

        assert no_upcoming_events_message in message
        mock_update_cache.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_refreshes_missing_cache(self, mock_update_cache):
        mock_update_cache.return_value = False
        context = MagicMock()
        context.chat_data = {}

        message = await get_rave_message(context)

        assert message == upcoming_events_header + calendar_unavailable_message
        assert calendar_unavailable_message in message
        assert no_upcoming_events_message not in message
        mock_update_cache.assert_awaited_once_with(context)

    @pytest.mark.asyncio
    async def test_cold_start_with_empty_calendar_says_no_events(self):
        context = MagicMock()
        context.chat_data = {}

        with patch("main.get_events", return_value=[]):
            message = await get_rave_message(context)

        assert message == upcoming_events_header + no_upcoming_events_message

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock, return_value=False)
    async def test_stale_cache_survives_failed_refresh(self, mock_update_cache):
        context = MagicMock()
        cache = Cache(
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
            [_event("Kept")],
        )
        context.chat_data = {"cache": cache}

        message = await get_rave_message(context)

        assert message == format_rave_message([_event("Kept")])
        assert calendar_unavailable_message not in message
        mock_update_cache.assert_awaited_once_with(context)

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_refreshes_legacy_naive_cache(
        self, mock_update_cache
    ):
        context = MagicMock()
        cache = Cache(datetime.datetime(2026, 8, 9, 12), [])
        context.chat_data = {"cache": cache}

        await get_rave_message(context)

        mock_update_cache.assert_awaited_once_with(context)

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_refreshes_when_calendar_timezone_enters_new_day(
        self, mock_update_cache
    ):
        class FrozenDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                current = cls(
                    2026,
                    8,
                    9,
                    23,
                    30,
                    tzinfo=datetime.timezone.utc,
                )
                return current if tz is None else current.astimezone(tz)

        event = Event(
            title="Sunday Event",
            start_time="2026-08-09T20:00:00",
            end_time="2026-08-09T23:00:00",
            location="Venue",
            url="https://example.com/sunday",
            description="Description",
        )
        context = MagicMock()
        cache = Cache(
            datetime.datetime(
                2026,
                8,
                9,
                22,
                30,
                tzinfo=datetime.timezone.utc,
            ),
            [event],
        )
        context.chat_data = {"cache": cache}

        with (
            patch("events_calendar.datetime.datetime", FrozenDateTime),
            patch(
                "events_calendar.CalendarConfiguration.timezone",
                "Europe/London",
            ),
        ):
            await get_rave_message(context)

        mock_update_cache.assert_awaited_once_with(context)

    @pytest.mark.asyncio
    @patch("main.update_cache", new_callable=AsyncMock)
    async def test_get_rave_message_refreshes_outdated_aware_cache(
        self, mock_update_cache
    ):
        context = MagicMock()
        cache = Cache(
            datetime.datetime(2026, 8, 8, 12, tzinfo=datetime.timezone.utc),
            [],
        )
        context.chat_data = {"cache": cache}

        with patch(
            "main.get_calendar_date",
            side_effect=[
                datetime.date(2026, 8, 8),
                datetime.date(2026, 8, 9),
            ],
        ):
            await get_rave_message(context)

        mock_update_cache.assert_awaited_once_with(context)


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _visible_len(text):
    parser = _VisibleText()
    parser.feed(text)
    parser.close()
    return len("".join(parser.parts))


def _raw_len(text):
    return len(text.encode("utf-8"))


def _fits(text):
    return _visible_len(text) <= 4096 and _raw_len(text) <= MAX_MESSAGE_HTML_BYTES


def _event(title, url="https://ra.co/events/1", day=15):
    return Event(
        title=title,
        start_time=f"2026-12-{day:02d}T20:00:00",
        end_time=f"2026-12-{day:02d}T23:00:00",
        location="Venue",
        url=url,
        description="",
    )


CALENDAR_LINK = 'https://teamup.com/ks?a=1&b="2"'
ESCAPED_LINK = "https://teamup.com/ks?a=1&amp;b=&quot;2&quot;"


def _footer(count):
    return events_truncated_message.format(count=count, url=ESCAPED_LINK)


class TestFormatRaveMessage:
    @pytest.fixture(autouse=True)
    def calendar_link(self):
        with patch("main.get_calendar_link", return_value=CALENDAR_LINK):
            yield

    def test_lone_surrogates_are_replaced(self):
        result = format_rave_message([_event("Party \ud800 night \udfff")])

        assert "Party \ufffd night \ufffd" in result
        result.encode("utf-8")

    def test_lone_surrogates_are_replaced_when_truncating(self):
        events = [
            _event("\udc00" * 60 + f" {i:03d}", f"https://ra.co/events/{i}")
            for i in range(300)
        ]

        result = format_rave_message(events)

        assert "\udc00" not in result
        assert _fits(result)
        assert result.endswith(_footer(300 - result.count("\ufffd" * 60)))

    def test_no_events(self):
        assert (
            format_rave_message([])
            == upcoming_events_header + no_upcoming_events_message
        )

    @pytest.mark.parametrize("extra", [0, 1])
    def test_exact_visible_limit(self, extra):
        first = _event("First & <b>", day=15)
        base = [first, _event("&<b>", day=16)]
        lines = [str(event) + "\n" for event in base]
        pad = 4096 - _visible_len(upcoming_events_header + "".join(lines)) + extra
        second = _event("&<b>" + "\U0001f389" * pad, day=16)
        lines = [str(first) + "\n", str(second) + "\n"]
        full = upcoming_events_header + "".join(lines)
        assert _visible_len(full) == 4096 + extra
        assert _raw_len(full) < MAX_MESSAGE_HTML_BYTES

        result = format_rave_message([first, second])

        if extra:
            assert result == upcoming_events_header + lines[0] + _footer(1)
        else:
            assert result == full

    def test_many_events_keep_longest_fitting_prefix(self):
        events = [
            _event(f"Event {i:03d} " + "x" * 40, f"https://ra.co/events/{i}")
            for i in range(300)
        ]
        lines = [str(event) + "\n" for event in events]
        expected = next(
            candidate
            for shown in range(len(lines), -1, -1)
            for candidate in [
                upcoming_events_header
                + "".join(lines[:shown])
                + _footer(len(lines) - shown)
            ]
            if _fits(candidate)
        )

        result = format_rave_message(events)

        assert result == expected
        assert _fits(result)
        shown = sum(1 for line in lines if line in result)
        assert 0 < shown < 300
        assert result.endswith(_footer(300 - shown))
        assert f'href="{ESCAPED_LINK}"' in result

    def test_oversized_first_line_counts_all_events(self):
        events = [_event("x" * 5000), _event("small", day=16)]

        result = format_rave_message(events)

        assert result == upcoming_events_header + _footer(2)

    def test_raw_limit_exact_and_plus_one(self):
        first = _event("A", "https://ra.co/events/1", day=15)
        base_url = "https://ra.co/events/2?q="
        baseline = upcoming_events_header + "".join(
            str(event) + "\n" for event in [first, _event("B", base_url, day=16)]
        )
        ampersands = (MAX_MESSAGE_HTML_BYTES - _raw_len(baseline)) // 10
        url = base_url + "&" * ampersands
        probe = upcoming_events_header + "".join(
            str(event) + "\n" for event in [first, _event("B", url, day=16)]
        )
        title = "B" + "y" * (MAX_MESSAGE_HTML_BYTES - _raw_len(probe))
        second = _event(title, url, day=16)
        lines = [str(first) + "\n", str(second) + "\n"]
        full = upcoming_events_header + "".join(lines)
        assert _raw_len(full) == MAX_MESSAGE_HTML_BYTES
        assert _visible_len(full) < 4096

        assert format_rave_message([first, second]) == full

        longer = _event(title + "x", url, day=16)
        over = upcoming_events_header + lines[0] + str(longer) + "\n"
        assert _raw_len(over) == MAX_MESSAGE_HTML_BYTES + 1
        assert _visible_len(over) < 4096

        assert format_rave_message([first, longer]) == (
            upcoming_events_header + lines[0] + _footer(1)
        )

    @pytest.mark.parametrize(
        "link",
        [
            "https://teamup.com/" + "a" * MAX_MESSAGE_HTML_BYTES,
            "https://teamup.com/?" + "&" * (MAX_MESSAGE_HTML_BYTES // 5),
        ],
        ids=["long", "escapes-long"],
    )
    @pytest.mark.parametrize("many", [False, True], ids=["first-too-big", "many"])
    def test_oversized_reader_link_drops_the_link(self, link, many):
        if many:
            events = [
                _event(f"Event {i:03d} " + "x" * 40, f"https://ra.co/events/{i}")
                for i in range(300)
            ]
        else:
            events = [_event("x" * 5000), _event("small", day=16)]
        lines = [str(event) + "\n" for event in events]

        def unlinked(count):
            return events_truncated_unlinked_message.format(count=count)

        expected = next(
            candidate
            for shown in range(len(lines), -1, -1)
            for candidate in [
                upcoming_events_header
                + "".join(lines[:shown])
                + unlinked(len(lines) - shown)
            ]
            if _fits(candidate)
        )

        with patch("main.get_calendar_link", return_value=link):
            result = format_rave_message(events)

        assert result == expected
        assert _fits(result)
        assert "teamup.com" not in result
        assert result.endswith(
            unlinked(len(lines) - sum(line in result for line in lines))
        )
        if many:
            assert 0 < sum(line in result for line in lines) < len(lines)
        else:
            assert result == upcoming_events_header + unlinked(2)

    def test_link_that_fits_alone_keeps_the_link(self):
        link = "https://teamup.com/" + "a" * 30000
        events = [_event("x" * 5000), _event("small", day=16)]
        footer = events_truncated_message.format(count=2, url=link)
        assert _fits(upcoming_events_header + footer)

        with patch("main.get_calendar_link", return_value=link):
            result = format_rave_message(events)

        assert result == upcoming_events_header + footer

    @pytest.mark.asyncio
    async def test_get_rave_message_uses_formatter(self):
        context = MagicMock()
        events = [_event("x" * 5000), _event("small", day=16)]
        context.chat_data = {
            "cache": Cache(
                datetime.datetime(2026, 8, 9, 12, tzinfo=datetime.timezone.utc),
                events,
            )
        }

        with (
            patch("main._cache_needs_refresh", return_value=False),
            patch("main.update_cache", new_callable=AsyncMock) as refresh,
        ):
            message = await get_rave_message(context)

        assert message == upcoming_events_header + _footer(2)
        refresh.assert_not_awaited()


class TestIsOldCommand:
    def test_is_old_command_no_message(self):
        update = MagicMock()
        update.message = None

        assert is_old_command(update, MagicMock()) is True

    def test_is_old_command_fresh(self):
        """Test is_old_command with fresh command"""
        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        context = MagicMock()

        result = is_old_command(update, context)

        assert result is False

    def test_is_old_command_old(self):
        """Test is_old_command with old command"""
        update = MagicMock()
        old_time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
            seconds=120
        )
        update.message.date = old_time
        context = MagicMock()

        result = is_old_command(update, context)

        assert result is True


ADMIN_ID = 123456
MEMBER_ID = 7
GROUP_ID = -1001234567890
SENTINEL_TEXT = "private text sentinel"
GUARDED_COMMANDS = [
    "rave_command",
    "update_command",
    "help_command",
    "set_command",
    "unset_command",
    "create_event_command",
    "guest_list_command",
    "kick_command",
    "calendar_command",
    "status_command",
]


def _rendered(mock_log):
    return "\n".join(
        logging.LogRecord(
            "test", 20, "", 0, call.args[0], call.args[1:], None
        ).getMessage()
        for call in mock_log.call_args_list
    )


def _command_update(chat_type, user_id, age_seconds=0, has_message=True):
    update = MagicMock()
    if has_message:
        update.message.date = datetime.datetime.now(
            datetime.timezone.utc
        ) - datetime.timedelta(seconds=age_seconds)
        update.message.text = SENTINEL_TEXT
        update.effective_message.text = SENTINEL_TEXT
    else:
        update.message = None
    update.effective_chat.type = chat_type
    update.effective_chat.id = 42
    update.effective_user = None if user_id is None else MagicMock(id=user_id)
    update.effective_message.sender_chat = None
    update.effective_message.reply_text = AsyncMock()
    update.effective_message.reply_html = AsyncMock()
    return update


def _command_context():
    context = MagicMock()
    context.bot.send_message = AsyncMock()
    return context


class TestShouldIgnoreCommand:
    @pytest.mark.parametrize(
        ("chat_type", "user_id", "age", "has_message", "expected", "reason"),
        [
            (ChatType.PRIVATE, None, 0, False, True, "non-message"),
            (ChatType.GROUP, MEMBER_ID, 0, False, True, "non-message"),
            (ChatType.PRIVATE, None, 0, True, True, "private"),
            (ChatType.PRIVATE, MEMBER_ID, 0, True, True, "private"),
            (ChatType.PRIVATE, ADMIN_ID, 0, True, False, None),
            (ChatType.GROUP, MEMBER_ID, 0, True, False, None),
            (ChatType.SUPERGROUP, MEMBER_ID, 0, True, False, None),
            (ChatType.GROUP, MEMBER_ID, 120, True, True, "stale"),
            (ChatType.GROUP, MEMBER_ID, -120, True, True, "stale"),
        ],
    )
    def test_ignore_matrix(
        self, chat_type, user_id, age, has_message, expected, reason
    ):
        update = _command_update(chat_type, user_id, age, has_message)
        context = _command_context()

        with (
            patch("main.BotConfiguration.admin_id", ADMIN_ID),
            patch("main.logger.info") as info,
        ):
            assert should_ignore_command(update, context) is expected

        assert info.call_count == int(expected)
        if expected:
            logged = _rendered(info)
            assert reason in logged and SENTINEL_TEXT not in logged
            if user_id is not None:
                assert str(user_id) in logged


class TestCommandHandlers:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", GUARDED_COMMANDS)
    async def test_guard_first(self, name):
        import main

        handler = getattr(main, name)
        owner = sys.modules[handler.__module__]
        update = _command_update(ChatType.PRIVATE, None, has_message=False)
        context = _command_context()

        with patch.object(
            owner, "should_ignore_command", wraps=owner.should_ignore_command
        ) as guard:
            await handler(update, context)

        guard.assert_called_once_with(update, context)
        context.bot.send_message.assert_not_awaited()
        update.effective_message.reply_text.assert_not_awaited()
        update.effective_message.reply_html.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["help_command", "status_command"])
    async def test_private_member_commands_silent(self, name):
        import main

        update = _command_update(ChatType.PRIVATE, MEMBER_ID)
        context = _command_context()

        with patch("main.BotConfiguration.admin_id", ADMIN_ID):
            await getattr(main, name)(update, context)

        context.bot.send_message.assert_not_awaited()
        update.effective_message.reply_text.assert_not_awaited()
        update.effective_message.reply_html.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_group_admin_check_unchanged(self):
        from main import status_command

        update = _command_update(ChatType.GROUP, MEMBER_ID)
        context = _command_context()

        with patch("main.BotConfiguration.admin_id", ADMIN_ID):
            await status_command(update, context)

        update.effective_message.reply_text.assert_awaited_once_with(
            admin_access_error_message
        )

    @pytest.mark.asyncio
    @patch("main.get_events")
    async def test_rave_command_basic(self, mock_get_events):
        """Test basic rave command execution"""
        from main import rave_command

        mock_get_events.return_value = []

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_chat.id = 12345

        context = MagicMock()
        context.bot.send_message = AsyncMock()
        cache = Cache(datetime.datetime.now(), [])
        context.chat_data = {"cache": cache}

        await rave_command(update, context)

        context.bot.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_help_command(self):
        """Test help command execution"""
        from main import help_command

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_chat.id = 12345

        context = MagicMock()
        context.bot.send_message = AsyncMock()

        await help_command(update, context)

        context.bot.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_calendar_command(self):
        """Test calendar command execution"""
        from main import calendar_command

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_chat.id = 12345

        context = MagicMock()
        context.bot.send_message = AsyncMock()

        await calendar_command(update, context)

        context.bot.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_set_command_configured_chat(self):
        """Test set_command when chat_id equals configured announcement chat"""
        from main import set_command

        configured_chat_id = -1001234567890

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_user.id = 12345
        update.effective_message.chat_id = configured_chat_id
        update.effective_message.reply_text = AsyncMock()

        manual_job = MagicMock()
        context = MagicMock()
        context.application = MagicMock()
        context.bot_data = {"update_timers": {configured_chat_id: True}}
        context.job_queue.get_jobs_by_name.return_value = [manual_job]

        with patch("main.BotConfiguration.admin_id", 12345):
            with patch("main.AnnouncementConfiguration.chat_id", configured_chat_id):
                await set_command(update, context)

        manual_job.schedule_removal.assert_called_once()
        from text import configured_announcement_set_message

        update.effective_message.reply_text.assert_called_once_with(
            configured_announcement_set_message
        )
        context.application.job_queue.run_repeating.assert_called_once()
        assert configured_chat_id not in context.bot_data["update_timers"]

    @pytest.mark.asyncio
    async def test_unset_command_configured_chat(self):
        """Test unset_command when chat_id equals configured announcement chat"""
        from main import unset_command
        from text import configured_announcement_unset_message

        configured_chat_id = -1001234567890

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_user.id = 12345
        update.effective_message.chat_id = configured_chat_id
        update.effective_message.reply_text = AsyncMock()

        context = MagicMock()
        context.bot_data = {"update_timers": {configured_chat_id: True}}

        with patch("main.BotConfiguration.admin_id", 12345):
            with patch("main.AnnouncementConfiguration.chat_id", configured_chat_id):
                await unset_command(update, context)

        update.effective_message.reply_text.assert_called_once_with(
            configured_announcement_unset_message
        )
        context.job_queue.get_jobs_by_name.assert_not_called()

    @pytest.mark.asyncio
    async def test_status_command_reports_announcement_configuration(self, monkeypatch):
        import main
        from main import (
            LAST_ANNOUNCEMENT_UPDATE_KEY,
            status_command,
            get_configured_announcement_job_name,
        )

        monkeypatch.setattr(main.BotConfiguration, "admin_id", 123456)
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", -1001234567890)

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_user.id = 123456
        update.effective_message.reply_html = AsyncMock()

        context = MagicMock()
        # Status invoked from outside announcement chat, so use application.chat_data
        context.chat_data = {}
        context.application.chat_data = {
            -1001234567890: {
                "announcement_id": 222,
                "cache": Cache(datetime.datetime.now(), []),
                LAST_ANNOUNCEMENT_UPDATE_KEY: {
                    "timestamp": "2026-06-05 10:00:00",
                    "outcome": "success",
                    "reason": "announcement updated",
                },
            }
        }
        context.bot_data = {}
        context.job_queue.jobs.return_value = [MagicMock()]
        context.job_queue.get_jobs_by_name.return_value = [MagicMock()]

        await status_command(update, context)

        status_text = update.effective_message.reply_html.call_args.args[0]
        assert "📌 Announcement config: Enabled" in status_text
        assert "📌 Announcement job: Active" in status_text
        assert "📌 Announcement message: 222" in status_text
        assert (
            "🧾 Last announcement update: success at 2026-06-05 10:00:00" in status_text
        )

        # Verify that get_jobs_by_name was called with the right job name
        context.job_queue.get_jobs_by_name.assert_called_with(
            get_configured_announcement_job_name(-1001234567890)
        )

    @pytest.mark.asyncio
    async def test_status_command_with_disabled_announcement(self, monkeypatch):
        import main
        from main import status_command

        monkeypatch.setattr(main.BotConfiguration, "admin_id", 123456)
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_user.id = 123456
        update.effective_message.reply_html = AsyncMock()

        context = MagicMock()
        context.chat_data = {"cache": Cache(datetime.datetime.now(), [])}
        context.bot_data = {}
        context.job_queue.jobs.return_value = [MagicMock()]

        await status_command(update, context)

        status_text = update.effective_message.reply_html.call_args.args[0]
        assert "📌 Announcement config: Disabled" in status_text
        assert "📌 Announcement job: Inactive" in status_text
        assert "🧾 Last announcement update: Not recorded" in status_text

    @pytest.mark.asyncio
    async def test_status_command_with_malformed_last_update(self, monkeypatch):
        import main
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, status_command

        monkeypatch.setattr(main.BotConfiguration, "admin_id", 123456)
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)

        update = MagicMock()
        update.message.date = datetime.datetime.now(datetime.timezone.utc)
        update.effective_user.id = 123456
        update.effective_message.reply_html = AsyncMock()

        context = MagicMock()
        # Malformed: missing "timestamp" key
        context.chat_data = {
            "cache": Cache(datetime.datetime.now(), []),
            LAST_ANNOUNCEMENT_UPDATE_KEY: {"outcome": "failure"},
        }
        context.bot_data = {}
        context.job_queue.jobs.return_value = [MagicMock()]

        await status_command(update, context)

        status_text = update.effective_message.reply_html.call_args.args[0]
        # Should still show the outcome and use "unknown" for missing timestamp
        assert "🧾 Last announcement update: failure at unknown" in status_text

    @pytest.mark.asyncio
    async def test_status_uses_configured_chat(self):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = _status_chat("failure", "B-time", 1, 333)
        context.application.chat_data = {
            GROUP_ID: _status_chat("success", "A-time", 2, 222)
        }
        context.bot_data = {K: {"timestamp": "legacy-time", "outcome": "failure"}}

        text = await _status_text(update, context)

        assert all(
            s in text
            for s in (
                "Cache: 2 events loaded",
                "Announcement message: 222",
                "success at A-time",
            )
        )
        assert all(
            s not in text
            for s in ("Cache: 1 events loaded", "Announcement message: 333", "B-time")
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("configured", [None, []])
    async def test_status_configured_chat_unavailable(self, configured):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = _status_chat("failure", "B-time", 1, 333)
        context.application.chat_data = (
            {} if configured is None else {GROUP_ID: configured}
        )
        context.bot_data = {K: {"timestamp": "legacy-time", "outcome": "failure"}}

        text = await _status_text(update, context)

        assert all(
            s in text
            for s in (
                "Cache: Not initialized",
                "Announcement message: Not initialized",
                "Last announcement update: Not recorded",
            )
        )
        assert all(s not in text for s in ("333", "B-time", "legacy-time"))

    @pytest.mark.asyncio
    async def test_status_ignores_legacy_only(self):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = {}
        context.bot_data = {
            K: {"timestamp": "legacy-time", "outcome": "success", "reason": "x"}
        }

        text = await _status_text(update, context, configured_chat_id=None)

        assert "Last announcement update: Not recorded" in text
        assert "legacy-time" not in text

    @pytest.mark.asyncio
    async def test_status_escapes_dynamic_fields(self, monkeypatch):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        monkeypatch.setenv("APP_VERSION", '<v&"')
        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = {
            K: {"outcome": "<ok>", "timestamp": "t&", "reason": "<b>&'"}
        }
        context.bot_data = {}

        text = await _status_text(update, context, configured_chat_id=None)

        assert "Version: &lt;v&amp;&quot;" in text
        assert (
            "Last announcement update: &lt;ok&gt; at t&amp; (&lt;b&gt;&amp;&#x27;)"
            in text
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("announcement_id", ["<b>7</b>", True, 1.5, [7]])
    async def test_status_hides_malformed_announcement_id(self, announcement_id):
        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = {"announcement_id": announcement_id}
        context.bot_data = {}

        text = await _status_text(update, context, configured_chat_id=None)

        assert "Announcement message: Not initialized" in text
        assert "<b>7</b>" not in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("record", ["<b>ok</b>", ["success"], 5])
    async def test_status_ignores_malformed_last_update_record(self, record):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        update = _command_update(ChatType.PRIVATE, ADMIN_ID)
        context = _command_context()
        context.chat_data = {K: record}
        context.bot_data = {}

        text = await _status_text(update, context, configured_chat_id=None)

        assert "Last announcement update: Not recorded" in text
        assert "<b>ok</b>" not in text


def _status_chat(outcome, timestamp, event_count, announcement_id):
    from main import LAST_ANNOUNCEMENT_UPDATE_KEY

    events = [MagicMock() for _ in range(event_count)]
    return {
        "cache": Cache(datetime.datetime.now(), events),
        "announcement_id": announcement_id,
        LAST_ANNOUNCEMENT_UPDATE_KEY: {
            "timestamp": timestamp,
            "outcome": outcome,
            "reason": "unit",
        },
    }


async def _status_text(update, context, configured_chat_id=GROUP_ID):
    from main import status_command

    context.job_queue.jobs.return_value = []
    context.job_queue.get_jobs_by_name.return_value = []
    with (
        patch("main.BotConfiguration.admin_id", ADMIN_ID),
        patch("main.AnnouncementConfiguration.chat_id", configured_chat_id),
    ):
        await status_command(update, context)
    return update.effective_message.reply_html.await_args.args[0]


RA_EVENT_URL = "https://ra.co/events/7"
DUP_URL = "https://teamup.com/public/events/7"
DUP_PROMPT = duplicate_event_question_message + "\n\n" + DUP_URL
OTHER_MEMBER_ID = 8


def _routing_bot():
    bot = MagicMock()
    bot.username = "unit_bot"
    bot.defaults = None
    bot.answer_callback_query = AsyncMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock()
    return bot


def _routing_app():
    import main

    application = Application.builder().token("123:offline").build()
    main.register_handlers(application)
    return application


def _routed_callbacks(application, update):
    return [
        handler.callback
        for handler in application.handlers.get(0, [])
        if handler.check_update(update)
    ]


def _routed_message(
    bot,
    chat_type,
    chat_id,
    text,
    user_id=MEMBER_ID,
    edited=False,
    caption=False,
):
    now = datetime.datetime.now(datetime.timezone.utc)
    entities = []
    if text.startswith("/"):
        command = text.split()[0]
        entities.append(MessageEntity(MessageEntity.BOT_COMMAND, 0, len(command)))
    if RA_EVENT_URL in text:
        entities.append(
            MessageEntity(
                MessageEntity.URL, text.index(RA_EVENT_URL), len(RA_EVENT_URL)
            )
        )
    content = (
        dict(
            caption=text,
            photo=[PhotoSize(file_id="p", file_unique_id="u", width=1, height=1)],
        )
        if caption
        else dict(text=text, entities=entities)
    )
    message = Message(
        message_id=1,
        date=now,
        chat=Chat(id=chat_id, type=chat_type),
        from_user=(
            None
            if user_id is None
            else User(id=user_id, first_name="Unit", is_bot=False)
        ),
        edit_date=now if edited else None,
        **content,
    )
    message.set_bot(bot)
    return message


def _routing_context(bot, pending=None):
    context = MagicMock()
    context.bot = bot
    context.chat_data = {}
    context.user_data = {} if pending is None else {"event": pending}
    return context


def _callback_update(
    bot, user_id, message=None, data="duplicate_event_create", query_id="callback-1"
):
    query = CallbackQuery(
        id=query_id,
        from_user=User(id=user_id, first_name="Unit", is_bot=False),
        chat_instance="instance-1",
        message=message,
        inline_message_id="inline-1" if message is None else None,
        data=data,
    )
    query.set_bot(bot)
    return Update(update_id=1, callback_query=query)


def _pending_fields(**overrides):
    fields = {field: f"{field}-value" for field in main.EVENT_FIELDS}
    fields.update(overrides)
    return fields


DUP_MESSAGE_ID = 50


def _pending_entry(owner=7, created_at=1000.0, message_id=DUP_MESSAGE_ID, **overrides):
    return {
        "owner_user_id": owner,
        "message_id": message_id,
        "created_at": created_at,
        "event": _pending_fields(**overrides),
    }


def _issue(chat_data, owner, event, now, message_id=DUP_MESSAGE_ID):
    token = main._new_pending_token(chat_data)
    assert main._store_pending_duplicate(
        chat_data, token, message_id, owner, event, now
    )
    return token


def _without(mapping, key):
    return {k: v for k, v in mapping.items() if k != key}


def _is_primitive(value):
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_primitive(item) for key, item in value.items()
        )
    return type(value) in (str, int, float)


class TestPendingDuplicates:
    @pytest.mark.parametrize(
        "stored", [None, "junk", ["junk"]], ids=["missing", "string", "list"]
    )
    def test_bad_container_is_replaced_in_place(self, stored):
        chat_data = {"unrelated": {"keep": 1}}
        if stored is not None:
            chat_data[main.PENDING_DUPLICATES_KEY] = stored

        pending = main._pending_duplicates(chat_data)

        assert pending == {}
        assert chat_data[main.PENDING_DUPLICATES_KEY] is pending
        assert chat_data["unrelated"] == {"keep": 1}

    def test_existing_container_is_returned_by_identity(self):
        existing = {"tok": _pending_entry()}
        chat_data = {main.PENDING_DUPLICATES_KEY: existing}

        assert main._pending_duplicates(chat_data) is existing
        assert existing == {"tok": _pending_entry()}

    @pytest.mark.parametrize(
        "entry",
        [
            "not-a-dict",
            {**_pending_entry(), "owner_user_id": "7"},
            {**_pending_entry(), "owner_user_id": True},
            _without(_pending_entry(), "owner_user_id"),
            {**_pending_entry(), "created_at": "1000"},
            _without(_pending_entry(), "created_at"),
            {**_pending_entry(), "message_id": "50"},
            {**_pending_entry(), "message_id": True},
            _without(_pending_entry(), "message_id"),
            {**_pending_entry(), "event": "not-a-dict"},
            {**_pending_entry(), "event": _without(_pending_fields(), "url")},
            _pending_entry(description=None),
            _pending_entry(title=5),
        ],
        ids=[
            "not-dict",
            "owner-str",
            "owner-bool",
            "owner-missing",
            "created-str",
            "created-missing",
            "message-str",
            "message-bool",
            "message-missing",
            "event-not-dict",
            "field-missing",
            "field-none",
            "field-int",
        ],
    )
    def test_invalid_entries_are_rejected_and_pruned(self, entry):
        pending = {"bad": entry, "good": _pending_entry()}

        assert not main._valid_pending_entry(entry)
        main._prune_pending_duplicates(pending, 1000.0)

        assert list(pending) == ["good"]

    def test_extra_keys_are_ignored(self):
        entry = {**_pending_entry(event_id="9", extra="x"), "note": "x"}

        assert main._valid_pending_entry(entry)
        assert main._valid_pending_entry(_pending_entry(created_at=1000))

    @pytest.mark.parametrize(
        "age, expired",
        [(0.0, False), (899.9, False), (900.0, True), (-0.1, True)],
    )
    def test_expiry_boundaries(self, age, expired):
        entry = _pending_entry(created_at=1000.0)

        assert main._pending_expired(entry, 1000.0 + age) is expired

    @pytest.mark.parametrize(
        "created_at",
        [10**400, -(10**400), float("nan"), float("inf"), float("-inf")],
        ids=["overflow", "neg-overflow", "nan", "inf", "neg-inf"],
    )
    def test_corrupt_timestamps_expire_without_crashing(self, created_at):
        entry = _pending_entry(created_at=created_at)
        pending = {"corrupt": entry, "none": None, "live": _pending_entry()}

        assert main._pending_expired(entry, 1000.0) is True
        main._prune_pending_duplicates(pending, 1000.0)

        assert list(pending) == ["live"]

    def test_prune_retains_the_addressed_entry(self):
        pending = {
            "expired": _pending_entry(created_at=0.0),
            "addressed": _pending_entry(created_at=0.0),
            "invalid-addressed": "junk",
            "live": _pending_entry(created_at=1000.0),
        }

        main._prune_pending_duplicates(pending, 1000.0, keep="addressed")

        assert sorted(pending) == ["addressed", "live"]

    def test_store_caps_at_fifty_evicting_the_oldest(self):
        chat_data, other_chat = {}, {}
        other = _issue(other_chat, 7, _scraped_event(), 1000.0)

        tokens = [_issue(chat_data, 7, _scraped_event(), 1000.0 + i) for i in range(51)]

        pending = chat_data[main.PENDING_DUPLICATES_KEY]
        assert len(pending) == main.MAX_PENDING_DUPLICATES == 50
        assert tokens[0] not in pending
        assert set(pending) == set(tokens[1:])
        assert list(other_chat[main.PENDING_DUPLICATES_KEY]) == [other]

    def test_store_prunes_expired_entries_first(self):
        chat_data = {
            main.PENDING_DUPLICATES_KEY: {"old": _pending_entry(created_at=0.0)}
        }

        token = _issue(chat_data, 7, _scraped_event(), 1000.0)

        assert list(chat_data[main.PENDING_DUPLICATES_KEY]) == [token]

    @pytest.mark.parametrize(
        "stored", [None, "junk", ["junk"]], ids=["missing", "string", "list"]
    )
    def test_new_token_never_touches_chat_data(self, stored):
        chat_data = {} if stored is None else {main.PENDING_DUPLICATES_KEY: stored}
        before = copy.deepcopy(chat_data)

        token = main._new_pending_token(chat_data)

        assert re.fullmatch(r"[A-Za-z0-9_-]{11}", token)
        assert chat_data == before

    def test_store_never_replaces_an_issued_token(self):
        chat_data = {}
        token = _issue(chat_data, 7, _scraped_event(), 1000.0, message_id=50)
        original = copy.deepcopy(chat_data)

        stored = main._store_pending_duplicate(
            chat_data, token, 51, 8, _scraped_event(), 1001.0
        )

        assert stored is False
        assert chat_data == original

    def test_token_collision_is_regenerated(self):
        chat_data = {}
        with patch(
            "main.secrets.token_urlsafe", side_effect=["tok-A", "tok-A", "tok-B"]
        ) as token_urlsafe:
            first = _issue(chat_data, 7, _scraped_event(), 1000.0)
            original = copy.deepcopy(chat_data[main.PENDING_DUPLICATES_KEY]["tok-A"])
            second = _issue(chat_data, 8, _scraped_event(), 1001.0)

        pending = chat_data[main.PENDING_DUPLICATES_KEY]
        assert (first, second) == ("tok-A", "tok-B")
        assert token_urlsafe.call_args_list == [call(8)] * 3
        assert pending["tok-A"] == original
        assert pending["tok-B"]["owner_user_id"] == 8

    @pytest.mark.asyncio
    async def test_stored_entry_is_primitive_and_serialises(self, tmp_path):
        event = Event(
            title="Night",
            start_time="2026-12-12T23:00:00",
            end_time="2026-12-13T05:00:00",
            location=None,
            url="https://ra.co/events/7",
            description=None,
            event_id="ignored",
        )
        chat_data = {"unrelated": 1}

        token = _issue(chat_data, 7, event, 1234.5, message_id=77)

        assert chat_data[main.PENDING_DUPLICATES_KEY][token] == {
            "owner_user_id": 7,
            "message_id": 77,
            "created_at": 1234.5,
            "event": {
                "title": "Night",
                "start_time": "2026-12-12T23:00:00",
                "end_time": "2026-12-13T05:00:00",
                "location": "",
                "url": "https://ra.co/events/7",
                "description": "",
            },
        }
        assert _is_primitive(chat_data)
        path = tmp_path / "bot_state.json"
        await JsonPersistence(path).update_chat_data(GROUP_ID, chat_data)
        stored = await JsonPersistence(path).get_chat_data()
        assert stored[GROUP_ID] == chat_data

    def test_stored_text_is_clipped_to_teamup_limits(self):
        event = _scraped_event()
        event.title, event.location = "t" * 1000, "l" * 1000
        event.description = "d" * 1_000_000
        chat_data = {}

        token = _issue(chat_data, 7, event, 1000.0)

        stored = chat_data[main.PENDING_DUPLICATES_KEY][token]["event"]
        assert (
            [len(stored[f]) for f in ("title", "location", "description")]
            == [
                main.MAX_TITLE_LENGTH,
                main.MAX_LOCATION_LENGTH,
                main.MAX_DESCRIPTION_LENGTH,
            ]
            == [255, 255, 65535]
        )
        assert stored["description"].endswith("d...")
        assert {f: stored[f] for f in ("start_time", "end_time", "url")} == {
            f: getattr(event, f) for f in ("start_time", "end_time", "url")
        }
        with patch("events_calendar.requests.post") as post:
            post.return_value.status_code = 201
            main.create_calendar_event(event)
            main.create_calendar_event(main._event_from_pending(stored))
        direct, restored = (c.kwargs["json"] for c in post.call_args_list)
        assert restored == direct

    def test_event_is_rebuilt_from_named_fields_only(self):
        fields = _pending_fields()

        rebuilt = main._event_from_pending({**fields, "event_id": "999", "extra": "x"})

        assert isinstance(rebuilt, Event)
        assert {f: getattr(rebuilt, f) for f in main.EVENT_FIELDS} == fields
        assert rebuilt.event_id is None
        assert not hasattr(rebuilt, "extra")


WHOIS_MATCHES = [
    "#whois",
    "hi #whois",
    "Hi! #WHOIS,",
    "(#whois)",
    "#whois: Nick",
    "#whois!",
    "#whois\nhello",
]
WHOIS_NON_MATCHES = ["#whois_me", "foo#whois", "#whoisNick", "#whoisпривет"]


def _teamup_response(events):
    response = MagicMock()
    response.json.return_value = {"events": events}
    return response


class TestAnnouncementRefreshTriggers:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_name",
        [get_configured_announcement_job_name(GROUP_ID), f"update_{GROUP_ID}"],
    )
    async def test_timer_forces_announcement_refresh(self, job_name):
        context = MagicMock()
        context.job.chat_id = GROUP_ID
        context.job.name = job_name

        with patch("main.update_announcement", new_callable=AsyncMock) as announce:
            await update_announcement_timer(context)

        announce.assert_awaited_once_with(context, GROUP_ID, force_refresh=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_name",
        [get_configured_announcement_job_name(GROUP_ID), f"update_{GROUP_ID}"],
    )
    async def test_every_tick_fetches_teamup_once(self, job_name):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        context = _announcement_context(
            {"announcement_id": 111, "cache": _fresh_cache()}
        )
        context.job.chat_id = GROUP_ID
        context.job.name = job_name
        context.bot.edit_message_text = AsyncMock(return_value=_pinnable(111))

        with patch(
            "events_calendar.requests.get", return_value=_teamup_response([])
        ) as teamup:
            await update_announcement_timer(context)
            await update_announcement_timer(context)

        assert teamup.call_count == 2
        assert context.bot.edit_message_text.await_count == 2
        assert context.chat_data[K]["outcome"] == "success"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "chat_data, reason",
        [
            ({}, "calendar fetch failed"),
            (
                {"announcement_id": 111, "cache": _stale_cache()},
                "calendar fetch failed (kept cached events)",
            ),
        ],
        ids=["cold", "stale"],
    )
    async def test_update_command_fetches_once(self, chat_data, reason):
        import requests
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        application = _routing_app()
        bot = _routing_bot()
        bot.pin_chat_message = AsyncMock()
        update = Update(
            update_id=1,
            message=_routed_message(bot, ChatType.SUPERGROUP, GROUP_ID, "/update"),
        )
        context = _routing_context(bot)
        context.chat_data = chat_data
        context.bot_data = {}
        [callback] = _routed_callbacks(application, update)

        with patch(
            "events_calendar.requests.get",
            side_effect=requests.exceptions.ConnectionError("down"),
        ) as teamup:
            await callback(update, context)

        assert teamup.call_count == 1
        bot.send_message.assert_not_awaited()
        bot.edit_message_text.assert_not_awaited()
        bot.pin_chat_message.assert_not_awaited()
        assert context.chat_data[K]["outcome"] == "failure"
        assert context.chat_data[K]["reason"] == reason


class TestHandlerRouting:
    @pytest.mark.parametrize(
        ("chat_type", "chat_id", "text", "edited", "expected"),
        [
            (ChatType.SUPERGROUP, GROUP_ID, "/update", False, "update_command"),
            (
                ChatType.SUPERGROUP,
                GROUP_ID,
                f"/createevent {RA_EVENT_URL}",
                False,
                "create_event_command",
            ),
            (ChatType.PRIVATE, MEMBER_ID, "/help", False, "help_command"),
            (ChatType.SUPERGROUP, GROUP_ID, "/rave", True, None),
        ],
    )
    def test_command_routing(self, chat_type, chat_id, text, edited, expected):
        import main

        message = _routed_message(
            _routing_bot(), chat_type, chat_id, text, edited=edited
        )
        update = (
            Update(update_id=1, edited_message=message)
            if edited
            else Update(update_id=1, message=message)
        )

        callbacks = _routed_callbacks(_routing_app(), update)

        assert callbacks == ([] if expected is None else [getattr(main, expected)])

    @pytest.mark.asyncio
    async def test_public_group_commands_run(self):
        application = _routing_app()

        bot = _routing_bot()
        update = Update(
            update_id=1,
            message=_routed_message(bot, ChatType.SUPERGROUP, GROUP_ID, "/update"),
        )
        context = _routing_context(bot)
        [callback] = _routed_callbacks(application, update)
        with (
            patch("main.update_cache", new_callable=AsyncMock) as update_cache,
            patch(
                "main.update_announcement", new_callable=AsyncMock
            ) as update_announcement,
        ):
            await callback(update, context)
        update_cache.assert_not_awaited()
        update_announcement.assert_awaited_once_with(
            context, GROUP_ID, force_refresh=True
        )

        bot = _routing_bot()
        update = Update(
            update_id=2,
            message=_routed_message(
                bot, ChatType.SUPERGROUP, GROUP_ID, f"/createevent {RA_EVENT_URL}"
            ),
        )
        context = _routing_context(bot)
        [callback] = _routed_callbacks(application, update)
        with (
            patch("main.is_rate_limited", return_value=False),
            patch(
                "main.process_ra_event", new_callable=AsyncMock, return_value=None
            ) as process_ra_event,
        ):
            await callback(update, context)
        process_ra_event.assert_awaited_once_with(RA_EVENT_URL)
        assert bot.send_message.await_args.kwargs["text"] == (
            event_creation_error_message
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_admin", [False, True])
    async def test_routed_private_help(self, is_admin):
        user_id = ADMIN_ID if is_admin else MEMBER_ID
        bot = _routing_bot()
        update = Update(
            update_id=1,
            message=_routed_message(
                bot, ChatType.PRIVATE, user_id, "/help", user_id=user_id
            ),
        )
        context = _routing_context(bot)
        [callback] = _routed_callbacks(_routing_app(), update)

        with patch("main.BotConfiguration.admin_id", ADMIN_ID):
            await callback(update, context)

        assert bot.send_message.await_count == int(is_admin)

    @pytest.mark.parametrize("text", WHOIS_MATCHES + WHOIS_NON_MATCHES)
    @pytest.mark.parametrize("caption", [False, True], ids=["text", "caption"])
    @pytest.mark.parametrize(
        ("chat_type", "chat_id", "update_field", "user_id", "is_group"),
        [
            (ChatType.PRIVATE, MEMBER_ID, "message", MEMBER_ID, False),
            (ChatType.CHANNEL, GROUP_ID, "channel_post", None, False),
            (ChatType.GROUP, GROUP_ID, "message", MEMBER_ID, True),
            (ChatType.SUPERGROUP, GROUP_ID, "message", MEMBER_ID, True),
            (ChatType.SUPERGROUP, GROUP_ID, "edited_message", MEMBER_ID, True),
        ],
    )
    def test_whois_routing(
        self, chat_type, chat_id, update_field, user_id, is_group, caption, text
    ):
        import main

        message = _routed_message(
            _routing_bot(),
            chat_type,
            chat_id,
            text,
            user_id=user_id,
            edited=update_field == "edited_message",
            caption=caption,
        )
        update = Update(update_id=1, **{update_field: message})

        callbacks = _routed_callbacks(_routing_app(), update)

        matches = is_group and text in WHOIS_MATCHES
        assert callbacks == ([main.whois_reply_command] if matches else [])

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("/rave #whois", "rave_command"),
            ("/createevent #whois", "whois_reply_command"),
            ("/kick #whois", "kick_command"),
            ("/kick @spammer no #whois", "kick_command"),
            ("/guestlist #whois", "guest_list_command"),
        ],
    )
    def test_command_with_whois_routes_to_first_match(self, text, expected):
        import main

        message = _routed_message(_routing_bot(), ChatType.SUPERGROUP, GROUP_ID, text)
        update = Update(update_id=1, message=message)

        callbacks = _routed_callbacks(_routing_app(), update)

        assert callbacks[0] is getattr(main, expected)

    def test_onboarding_handlers_registered_once_in_place(self):
        import main
        import onboarding

        application = _routing_app()

        assert [handler.callback for handler in application.handlers[0]] == [
            main.rave_command,
            main.update_command,
            main.help_command,
            main.set_command,
            main.unset_command,
            onboarding.new_member_welcome_command,
            onboarding.member_left_command,
            onboarding.guest_list_command,
            onboarding.kick_command,
            onboarding.whois_reply_command,
            main.create_event_command,
            main.calendar_command,
            main.status_command,
            main.button_click_handler,
        ]
        assert [handler.callback for handler in application.handlers[1]] == [
            onboarding.track_group_member
        ]
        assert sorted(application.handlers) == [0, 1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("has_message", [False, True])
    async def test_old_callback_ack_only(self, has_message):
        import main

        bot = _routing_bot()
        message = (
            _routed_message(
                bot, ChatType.PRIVATE, MEMBER_ID, duplicate_event_question_message
            )
            if has_message
            else None
        )
        update = _callback_update(bot, MEMBER_ID, message)
        pending = object()
        context = _routing_context(bot, pending)

        callbacks = _routed_callbacks(_routing_app(), update)
        assert callbacks == [main.button_click_handler]
        with (
            patch("main.BotConfiguration.admin_id", ADMIN_ID),
            patch("main.create_calendar_event") as create_calendar_event,
            patch("main.update_cache", new_callable=AsyncMock) as update_cache,
            patch(
                "main.refresh_after_event_created", new_callable=AsyncMock
            ) as refresh_after,
        ):
            await callbacks[0](update, context)

        bot.answer_callback_query.assert_awaited_once()
        assert _answers(bot) == [(None, None)]
        bot.edit_message_text.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        create_calendar_event.assert_not_called()
        update_cache.assert_not_awaited()
        refresh_after.assert_not_awaited()
        assert context.user_data == {"event": pending}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("chat_type", "chat_id", "user_id"),
        [
            (ChatType.PRIVATE, ADMIN_ID, ADMIN_ID),
            (ChatType.GROUP, GROUP_ID, MEMBER_ID),
        ],
    )
    async def test_allowed_callback(self, chat_type, chat_id, user_id):
        import main

        trace = []
        bot = _routing_bot()
        bot.answer_callback_query.side_effect = lambda *a, **k: trace.append("answer")
        bot.edit_message_text.side_effect = lambda *a, **k: trace.append("edit")
        context = _routing_context(bot)
        event = _scraped_event()
        message = _routed_message(bot, chat_type, chat_id, DUP_PROMPT, user_id=user_id)
        token = _issue(
            context.chat_data,
            user_id,
            event,
            time.time(),
            message_id=message.message_id,
        )
        update = _callback_update(bot, user_id, message, data=f"dup:create:{token}")

        callbacks = _routed_callbacks(_routing_app(), update)
        assert callbacks == [main.button_click_handler]
        with _dup_mocks(trace=trace) as mocks:
            await callbacks[0](update, context)

        assert trace == ["answer", "post", "edit", "refresh"]
        assert mocks.posted == [_stored_fields(event)]
        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == [event_created_message]
        mocks.refresh.assert_awaited_once_with(context, chat_id)
        assert token not in context.chat_data[main.PENDING_DUPLICATES_KEY]


def _scraped_event():
    return Event(
        title="Scraped",
        start_time="2026-12-12T23:00:00",
        end_time="2026-12-13T05:00:00",
        location="Venue",
        url=RA_EVENT_URL,
        description="",
    )


async def _run_create_event(
    search_result,
    created=True,
    reply_error=None,
    chat_data=None,
    sent=types.SimpleNamespace(message_id=DUP_MESSAGE_ID),
    user_id=MEMBER_ID,
    sender_chat=None,
):
    from events_calendar import EventSearchResult

    trace = []

    async def reply(*args, **kwargs):
        trace.append("reply")
        if reply_error is not None:
            raise reply_error
        return sent

    def post(event):
        trace.append("post")
        return created

    async def refresh_after(context, chat_id):
        trace.append("refresh")

    update = _command_update(ChatType.SUPERGROUP, user_id)
    update.effective_message.sender_chat = sender_chat
    update.effective_chat.id = GROUP_ID
    update.effective_user.username = "unit"
    update.effective_message.parse_entities.return_value = {object(): RA_EVENT_URL}
    update.effective_message.reply_text = AsyncMock(side_effect=reply)
    context = _command_context()
    context.chat_data = {} if chat_data is None else chat_data
    context.user_data = {"unrelated": "keep"}
    event = _scraped_event()
    with (
        patch("main.is_rate_limited", return_value=False),
        patch("main.process_ra_event", new_callable=AsyncMock, return_value=event),
        patch(
            "main.search_event", return_value=EventSearchResult(*search_result)
        ) as search,
        patch("main.create_calendar_event", side_effect=post) as create,
        patch(
            "main.refresh_after_event_created",
            new_callable=AsyncMock,
            side_effect=refresh_after,
        ) as refresh,
        patch("main.update_cache", new_callable=AsyncMock) as cache,
        patch("main.logger.error") as error,
    ):
        await create_event_command(update, context)
    search.assert_called_once_with(event)
    cache.assert_not_awaited()
    return update, context, event, create, refresh, error, trace


class TestCreateEventSearch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "search_result", [("error",), ("found", None), ("found", "")]
    )
    async def test_lookup_failure_never_creates(self, search_result):
        update, context, _, create, refresh, error, _ = await _run_create_event(
            search_result
        )

        create.assert_not_called()
        refresh.assert_not_awaited()
        update.effective_message.reply_text.assert_awaited_once_with(
            event_creation_error_message
        )
        assert "Duplicate check failed; event not created" in _rendered(error)

    @pytest.mark.asyncio
    async def test_found_prompts_with_known_url(self):
        known = "https://teamup.com/public/events/7"

        before = time.time()

        update, context, event, create, refresh, _, _ = await _run_create_event(
            ("found", known)
        )

        create.assert_not_called()
        refresh.assert_not_awaited()
        reply = update.effective_message.reply_text.await_args
        assert reply.args[0].startswith(duplicate_event_question_message)
        assert reply.args[0].endswith("\n\n" + known)
        [buttons] = reply.kwargs["reply_markup"].inline_keyboard
        create_data, skip_data = (button.callback_data for button in buttons)
        wire = r"dup:(create|skip):([A-Za-z0-9_-]{11})"
        create_match = re.fullmatch(wire, create_data)
        skip_match = re.fullmatch(wire, skip_data)
        assert create_match.group(1) == "create"
        assert skip_match.group(1) == "skip"
        token = create_match.group(2)
        assert skip_match.group(2) == token
        assert all(len(data.encode("utf-8")) <= 64 for data in (create_data, skip_data))
        entry = context.chat_data[main.PENDING_DUPLICATES_KEY][token]
        assert entry["owner_user_id"] == MEMBER_ID
        assert entry["message_id"] == DUP_MESSAGE_ID
        assert before <= entry["created_at"] <= time.time()
        assert entry["event"] == _stored_fields(event)
        assert context.user_data == {"unrelated": "keep"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "user_id, sender_chat",
        [
            (MEMBER_ID, Chat(id=-100777, type=ChatType.CHANNEL)),
            (MEMBER_ID, Chat(id=GROUP_ID, type=ChatType.SUPERGROUP)),
            (1087968824, None),
            (136817688, None),
        ],
        ids=["as-channel", "as-group", "anonymous-admin", "channel-bot"],
    )
    async def test_sender_posting_as_a_chat_gets_no_buttons(self, user_id, sender_chat):
        known = "https://teamup.com/public/events/7"

        update, context, _, create, refresh, _, trace = await _run_create_event(
            ("found", known), user_id=user_id, sender_chat=sender_chat
        )

        update.effective_message.reply_text.assert_awaited_once_with(
            duplicate_event_sent_as_chat_message + "\n\n" + known,
            disable_web_page_preview=True,
        )
        assert trace == ["reply"]
        assert main.PENDING_DUPLICATES_KEY not in context.chat_data
        create.assert_not_called()
        refresh.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply_error, sent",
        [
            (TelegramError("reply-down"), None),
            (None, None),
            (None, types.SimpleNamespace(message_id="50")),
            (None, types.SimpleNamespace(message_id=True)),
        ],
        ids=["reply-error", "no-message", "id-str", "id-bool"],
    )
    async def test_unsent_prompt_at_cap_keeps_every_entry(self, reply_error, sent):
        now = time.time()
        pending = {
            f"live{i:02d}": _pending_entry(owner=MEMBER_ID, created_at=now - 50 + i)
            for i in range(main.MAX_PENDING_DUPLICATES)
        }
        chat_data = {main.PENDING_DUPLICATES_KEY: pending}
        before = copy.deepcopy(chat_data)

        update, context, _, create, refresh, error, trace = await _run_create_event(
            ("found", "https://teamup.com/public/events/7"),
            reply_error=reply_error,
            chat_data=chat_data,
            sent=sent,
        )

        assert trace == ["reply"]
        assert context.chat_data == before
        create.assert_not_called()
        refresh.assert_not_awaited()
        if reply_error is not None:
            assert "Failed to send duplicate prompt: reply-down" in _rendered(error)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reply_error", [None, TelegramError("reply-down")], ids=["sent", "unsent"]
    )
    async def test_created_event_refreshes_after_reply(self, reply_error):
        from text import event_created_message

        update, context, event, create, refresh, error, trace = await _run_create_event(
            ("not_found",), reply_error=reply_error
        )

        create.assert_called_once_with(event)
        update.effective_message.reply_text.assert_awaited_once_with(
            event_created_message
        )
        refresh.assert_awaited_once_with(context, GROUP_ID)
        assert trace == ["post", "reply", "refresh"]
        if reply_error is not None:
            assert "Failed to send event-created reply: reply-down" in _rendered(error)

    @pytest.mark.asyncio
    async def test_failed_post_never_refreshes(self):
        update, _, event, create, refresh, _, trace = await _run_create_event(
            ("not_found",), created=False
        )

        create.assert_called_once_with(event)
        update.effective_message.reply_text.assert_awaited_once_with(
            event_creation_error_message
        )
        refresh.assert_not_awaited()
        assert trace == ["post", "reply"]


def _stored_fields(event):
    return {field: str(getattr(event, field) or "") for field in main.EVENT_FIELDS}


def _answers(bot, query_id=None):
    return [
        (call_.kwargs.get("text"), call_.kwargs.get("show_alert"))
        for call_ in bot.answer_callback_query.await_args_list
        if query_id is None or call_.kwargs.get("callback_query_id") == query_id
    ]


def _edits(bot):
    return [call_.kwargs["text"] for call_ in bot.edit_message_text.await_args_list]


def _dup_prompt(bot, text=DUP_PROMPT, chat_type=ChatType.SUPERGROUP, chat_id=GROUP_ID):
    message = Message(
        message_id=DUP_MESSAGE_ID,
        date=datetime.datetime.now(datetime.timezone.utc),
        chat=Chat(id=chat_id, type=chat_type),
        text=text,
    )
    message.set_bot(bot)
    return message


def _dup_update(bot, data, user_id=MEMBER_ID, text=DUP_PROMPT, query_id="callback-1"):
    return _callback_update(
        bot, user_id, _dup_prompt(bot, text), data=data, query_id=query_id
    )


def _store_dup(
    context, owner=MEMBER_ID, event=None, created_at=None, message_id=DUP_MESSAGE_ID
):
    return _issue(
        context.chat_data,
        owner,
        _scraped_event() if event is None else event,
        time.time() if created_at is None else created_at,
        message_id=message_id,
    )


@contextlib.contextmanager
def _dup_mocks(created=True, trace=None):
    trace = [] if trace is None else trace
    posted = []

    def post(event):
        trace.append("post")
        posted.append({field: getattr(event, field) for field in main.EVENT_FIELDS})
        return created

    async def refresh_after(context, chat_id):
        trace.append("refresh")

    with (
        patch("main.BotConfiguration.admin_id", ADMIN_ID),
        patch("main.create_calendar_event", side_effect=post) as create,
        patch(
            "main.refresh_after_event_created",
            new_callable=AsyncMock,
            side_effect=refresh_after,
        ) as refresh,
        patch("main.search_event") as search,
        patch("main.update_cache", new_callable=AsyncMock) as cache,
    ):
        yield types.SimpleNamespace(
            create=create, refresh=refresh, posted=posted, trace=trace
        )
    search.assert_not_called()
    cache.assert_not_awaited()


def _pending(context):
    return context.chat_data[main.PENDING_DUPLICATES_KEY]


class TestDuplicateCallback:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "data",
        [
            None,
            "dup:create:",
            "dup:delete:tok",
            "dup:create:bad token",
            "dup:create:" + "a" * 33,
            "dup:create:tok:extra",
            "dup:create:tok\n",
            "something-else",
        ],
        ids=[
            "none",
            "empty-token",
            "bad-action",
            "bad-char",
            "too-long",
            "extra-part",
            "trailing-newline",
            "unrelated",
        ],
    )
    async def test_unusable_data_answers_plainly(self, data):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context)

        with _dup_mocks() as mocks:
            await main.button_click_handler(_dup_update(bot, data), context)

        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        assert token in _pending(context)

    @pytest.mark.asyncio
    async def test_inline_click_without_message_answers_plainly(self):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context)
        update = _callback_update(bot, MEMBER_ID, None, data=f"dup:create:{token}")

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        assert token in _pending(context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("chat_type", [ChatType.SUPERGROUP, ChatType.PRIVATE])
    async def test_click_without_user_answers_before_reading_id(self, chat_type):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context)
        query = MagicMock()
        query.from_user = None
        query.data = f"dup:create:{token}"
        query.message = _dup_prompt(bot, chat_type=chat_type)
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        update = MagicMock()
        update.callback_query = query

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        query.answer.assert_awaited_once()
        assert query.answer.await_args.kwargs.get("text") is None
        query.edit_message_text.assert_not_awaited()
        mocks.create.assert_not_called()
        assert token in _pending(context)

    @pytest.mark.asyncio
    async def test_private_non_admin_click_is_ignored(self):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context)
        message = _dup_prompt(bot, chat_type=ChatType.PRIVATE, chat_id=MEMBER_ID)
        update = _callback_update(bot, MEMBER_ID, message, data=f"dup:create:{token}")

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        assert token in _pending(context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("data", ["duplicate_event_create", "duplicate_event_skip"])
    async def test_legacy_click_in_group_expires_without_edit(self, data):
        bot = _routing_bot()
        context = _routing_context(bot)
        context.user_data = {"event": object(), "unrelated": 1}
        token = _store_dup(context)

        with _dup_mocks() as mocks:
            await main.button_click_handler(_dup_update(bot, data), context)

        assert context.user_data == {"unrelated": 1}
        assert _answers(bot) == [(duplicate_event_expired_message, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert token in _pending(context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["create", "skip"])
    async def test_non_owner_is_refused_and_entry_kept(self, action):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context, owner=MEMBER_ID)
        before = copy.deepcopy(_pending(context))
        update = _dup_update(bot, f"dup:{action}:{token}", user_id=OTHER_MEMBER_ID)

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        assert _answers(bot) == [(duplicate_event_not_owner_message, True)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert _pending(context) == before

    @pytest.mark.asyncio
    async def test_admin_may_confirm_another_owners_entry(self):
        bot = _routing_bot()
        context = _routing_context(bot)
        event = _scraped_event()
        token = _store_dup(context, owner=MEMBER_ID, event=event)
        update = _dup_update(bot, f"dup:create:{token}", user_id=ADMIN_ID)

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        assert mocks.posted == [_stored_fields(event)]
        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == [event_created_message]
        mocks.refresh.assert_awaited_once_with(context, GROUP_ID)
        assert token not in _pending(context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["create", "skip"])
    async def test_unknown_token_toasts_without_edit(self, action):
        bot = _routing_bot()
        context = _routing_context(bot)
        live = _store_dup(context)

        with _dup_mocks() as mocks:
            await main.button_click_handler(
                _dup_update(bot, f"dup:{action}:neverIssued"), context
            )

        assert _answers(bot) == [(duplicate_event_expired_message, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert list(_pending(context)) == [live]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kind, edits_prompt",
        [
            ("expired", True),
            ("future", True),
            ("corrupt-time", True),
            ("expired-elsewhere", False),
            ("invalid", False),
            ("unbound", False),
            ("none", False),
        ],
    )
    async def test_dead_entry_is_removed_and_its_prompt_expired(
        self, kind, edits_prompt
    ):
        bot = _routing_bot()
        context = _routing_context(bot)
        live = _store_dup(context)
        now = time.time()
        _pending(context)["deadToken"] = {
            "expired": _pending_entry(owner=MEMBER_ID, created_at=now - 900.0),
            "future": _pending_entry(owner=MEMBER_ID, created_at=now + 60.0),
            "corrupt-time": _pending_entry(owner=MEMBER_ID, created_at=10**400),
            "expired-elsewhere": _pending_entry(
                owner=MEMBER_ID, created_at=now - 900.0, message_id=99
            ),
            "invalid": {**_pending_entry(owner=MEMBER_ID), "owner_user_id": "7"},
            "unbound": _without(_pending_entry(owner=MEMBER_ID), "message_id"),
            "none": None,
        }[kind]

        with _dup_mocks() as mocks:
            await main.button_click_handler(
                _dup_update(bot, "dup:create:deadToken"), context
            )

        assert _answers(bot) == [(duplicate_event_expired_message, None)]
        expected = [duplicate_event_expired_message] if edits_prompt else []
        assert _edits(bot) == expected
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert list(_pending(context)) == [live]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["create", "skip"])
    @pytest.mark.parametrize("user_id", [MEMBER_ID, ADMIN_ID], ids=["owner", "admin"])
    async def test_token_on_another_message_changes_nothing(self, action, user_id):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context, owner=MEMBER_ID, message_id=DUP_MESSAGE_ID + 1)
        before = copy.deepcopy(_pending(context))
        update = _dup_update(bot, f"dup:{action}:{token}", user_id=user_id)
        assert update.callback_query.message.message_id == DUP_MESSAGE_ID

        with _dup_mocks() as mocks:
            await main.button_click_handler(update, context)

        assert _answers(bot) == [(duplicate_event_expired_message, None)]
        assert _edits(bot) == []
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert _pending(context) == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text, expected",
        [
            (DUP_PROMPT, duplicate_event_message + "\n\n" + DUP_URL),
            ("unrelated text", duplicate_event_message),
            (None, duplicate_event_message),
        ],
        ids=["question", "unrelated", "none"],
    )
    async def test_skip_replaces_only_the_question(self, text, expected):
        bot = _routing_bot()
        context = _routing_context(bot)
        token = _store_dup(context)

        with _dup_mocks() as mocks:
            await main.button_click_handler(
                _dup_update(bot, f"dup:skip:{token}", text=text), context
            )

        assert _answers(bot) == [(None, None)]
        assert _edits(bot) == [expected]
        mocks.create.assert_not_called()
        mocks.refresh.assert_not_awaited()
        assert token not in _pending(context)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("created", [True, False])
    async def test_create_answers_before_post_and_edits_once(self, created):
        trace = []
        bot = _routing_bot()
        bot.answer_callback_query.side_effect = lambda *a, **k: trace.append("answer")
        bot.edit_message_text.side_effect = lambda *a, **k: trace.append("edit")
        context = _routing_context(bot)
        event = _scraped_event()
        token = _store_dup(context, event=event)

        with _dup_mocks(created=created, trace=trace) as mocks:
            await main.button_click_handler(
                _dup_update(bot, f"dup:create:{token}"), context
            )

        assert mocks.posted == [_stored_fields(event)]
        assert token not in _pending(context)
        if created:
            assert trace == ["answer", "post", "edit", "refresh"]
            assert _edits(bot) == [event_created_message]
            mocks.refresh.assert_awaited_once_with(context, GROUP_ID)
        else:
            assert trace == ["answer", "post", "edit"]
            assert _edits(bot) == [event_creation_error_message]
            mocks.refresh.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stale_answer_still_consumes_and_creates(self):
        bot = _routing_bot()
        bot.answer_callback_query.side_effect = BadRequest(
            "Query is too old and response timeout expired or query id is invalid"
        )
        context = _routing_context(bot)
        event = _scraped_event()
        token = _store_dup(context, event=event)

        with _dup_mocks() as mocks:
            await main.button_click_handler(
                _dup_update(bot, f"dup:create:{token}"), context
            )

        bot.answer_callback_query.assert_awaited_once()
        assert mocks.posted == [_stored_fields(event)]
        assert _edits(bot) == [event_created_message]
        mocks.refresh.assert_awaited_once_with(context, GROUP_ID)
        assert token not in _pending(context)

    @pytest.mark.asyncio
    async def test_edit_failure_after_success_still_refreshes(self):
        bot = _routing_bot()
        bot.edit_message_text.side_effect = TelegramError("edit-down")
        context = _routing_context(bot)
        event = _scraped_event()
        token = _store_dup(context, event=event)

        with _dup_mocks() as mocks:
            await main.button_click_handler(
                _dup_update(bot, f"dup:create:{token}"), context
            )

        assert mocks.posted == [_stored_fields(event)]
        bot.edit_message_text.assert_awaited_once()
        mocks.refresh.assert_awaited_once_with(context, GROUP_ID)
        assert token not in _pending(context)

    @pytest.mark.asyncio
    async def test_inflight_replay_preserves_other_prompt(self):
        bot = _routing_bot()
        context = _routing_context(bot)
        older, newer = _scraped_event(), _scraped_event()
        newer.title = "Newer"
        now = time.time()
        token_a = _store_dup(context, event=older, created_at=now - 10)
        token_b = _store_dup(context, event=newer, created_at=now - 5)
        entered, release = asyncio.Event(), asyncio.Event()

        async def answer(*args, **kwargs):
            if kwargs.get("callback_query_id") == "first":
                entered.set()
                await release.wait()

        bot.answer_callback_query.side_effect = answer
        data = f"dup:create:{token_a}"

        with _dup_mocks() as mocks:
            first = asyncio.create_task(
                main.button_click_handler(
                    _dup_update(bot, data, query_id="first"), context
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert token_a not in _pending(context)
            assert token_b in _pending(context)

            await main.button_click_handler(
                _dup_update(bot, data, query_id="replay"), context
            )
            assert _answers(bot, "replay") == [(duplicate_event_expired_message, None)]
            assert _edits(bot) == []

            release.set()
            await asyncio.wait_for(first, timeout=5)
            assert mocks.posted == [_stored_fields(older)]
            assert _edits(bot) == [event_created_message]
            mocks.refresh.assert_awaited_once_with(context, GROUP_ID)

            await main.button_click_handler(
                _dup_update(bot, data, query_id="late"), context
            )

        assert _answers(bot, "late") == [(duplicate_event_expired_message, None)]
        assert _edits(bot) == [event_created_message]
        assert mocks.posted == [_stored_fields(older)]
        assert list(_pending(context)) == [token_b]


CFG_ID = -1009876543210
DM_ID = ADMIN_ID


def _post_create_context(invoking_chat_id, chats=None):
    store = defaultdict(dict)
    for chat_id, data in (chats or {}).items():
        store[chat_id] = data
    context = _announcement_context(store[invoking_chat_id])
    context.application.chat_data = MappingProxyType(store)
    trace = []
    context.application.mark_data_for_update_persistence = MagicMock(
        side_effect=lambda chat_ids=None, user_ids=None: trace.append(
            ("mark", *sorted(chat_ids))
        )
    )
    return context, store, trace


@contextlib.contextmanager
def _post_create_mocks(trace, on_refresh=None):
    async def record_refresh(context, chat_id, force_refresh=False, chat_data=None):
        trace.append(("refresh", chat_id))
        if on_refresh is not None:
            on_refresh(chat_id, chat_data)

    async def record_cache(context, chat_data=None):
        trace.append(("cache",))
        return True

    with (
        patch(
            "main.update_announcement",
            new_callable=AsyncMock,
            side_effect=record_refresh,
        ) as announce,
        patch(
            "main.update_cache", new_callable=AsyncMock, side_effect=record_cache
        ) as cache,
        patch("main.logger.error") as error,
    ):
        yield announce, cache, error


class TestPostCreateRefresh:
    @pytest.fixture(autouse=True)
    def _no_configured_chat(self, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "pinned"])
    async def test_configured_invoking_chat_refreshes_once(self, monkeypatch, pinned):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", GROUP_ID)
        chats = {GROUP_ID: {"announcement_id": 111}} if pinned else {}
        context, store, trace = _post_create_context(GROUP_ID, chats)

        with _post_create_mocks(trace) as (announce, cache, _):
            await main.refresh_after_event_created(context, GROUP_ID)

        announce.assert_awaited_once_with(
            context, GROUP_ID, force_refresh=True, chat_data=store[GROUP_ID]
        )
        assert announce.await_args.kwargs["chat_data"] is context.chat_data
        cache.assert_not_awaited()
        assert trace == [("refresh", GROUP_ID), ("mark", GROUP_ID)]

    @pytest.mark.asyncio
    async def test_unconfigured_pinned_invoking_chat_refreshes(self):
        context, store, trace = _post_create_context(
            GROUP_ID, {GROUP_ID: {"announcement_id": 111}}
        )

        with _post_create_mocks(trace) as (announce, cache, _):
            await main.refresh_after_event_created(context, GROUP_ID)

        announce.assert_awaited_once_with(
            context, GROUP_ID, force_refresh=True, chat_data=store[GROUP_ID]
        )
        assert announce.await_args.kwargs["chat_data"] is context.chat_data
        cache.assert_not_awaited()
        assert trace == [("refresh", GROUP_ID), ("mark", GROUP_ID)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "chats", [{}, {GROUP_ID: {"announcement_id": None}}], ids=["empty", "no-pin"]
    )
    async def test_without_targets_refreshes_cache_only(self, chats):
        context, _, trace = _post_create_context(GROUP_ID, chats)

        with _post_create_mocks(trace) as (announce, cache, _):
            await main.refresh_after_event_created(context, GROUP_ID)

        announce.assert_not_awaited()
        cache.assert_awaited_once_with(context)
        context.application.mark_data_for_update_persistence.assert_not_called()
        assert trace == [("cache",)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cfg_known", [False, True], ids=["unseen", "known"])
    async def test_configured_chat_differs_from_dm(self, monkeypatch, cfg_known):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        dm_status = {"outcome": "failure", "reason": "dm", "timestamp": "t"}
        chats = {DM_ID: {K: dict(dm_status)}}
        if cfg_known:
            chats[CFG_ID] = {"announcement_id": 333}
        context, store, trace = _post_create_context(DM_ID, chats)

        def publish(chat_id, chat_data):
            chat_data["announcement_id"] = 444
            chat_data[K] = {"outcome": "success"}

        with _post_create_mocks(trace, publish) as (announce, cache, _):
            await main.refresh_after_event_created(context, DM_ID)

        announce.assert_awaited_once_with(
            context, CFG_ID, force_refresh=True, chat_data=store[CFG_ID]
        )
        assert announce.await_args.kwargs["chat_data"] is store[CFG_ID]
        assert store[CFG_ID]["announcement_id"] == 444
        cache.assert_awaited_once_with(context)
        assert trace == [("refresh", CFG_ID), ("mark", CFG_ID), ("cache",)]
        assert context.chat_data is store[DM_ID]
        assert store[DM_ID] == {K: dm_status}

    @pytest.mark.asyncio
    async def test_real_refresh_updates_only_configured_chat(self, monkeypatch):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY as K

        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        dm_status = {"outcome": "failure", "reason": "dm", "timestamp": "t"}
        context, store, _ = _post_create_context(DM_ID, {DM_ID: {K: dict(dm_status)}})
        context.bot.send_message = AsyncMock(return_value=_pinnable(555))
        snapshots = []
        context.application.mark_data_for_update_persistence.side_effect = (
            lambda chat_ids=None, user_ids=None: snapshots.append(
                (set(chat_ids), dict(store[CFG_ID]), dict(store[DM_ID]))
            )
        )

        with patch(
            "events_calendar.requests.get", return_value=_teamup_response([])
        ) as teamup:
            await main.refresh_after_event_created(context, DM_ID)

        [(marked, cfg, dm)] = snapshots
        assert marked == {CFG_ID}
        assert cfg["announcement_id"] == 555
        assert isinstance(cfg["cache"], Cache)
        assert cfg[K]["outcome"] == "success"
        assert dm == {K: dm_status}
        context.bot.send_message.assert_awaited_once()
        assert context.bot.send_message.await_args.kwargs["chat_id"] == CFG_ID
        assert teamup.call_count == 2
        # The cache-only DM fallback may refresh only the DM's own cache.
        assert (
            sorted(store[DM_ID]),
            store[DM_ID][K],
            store[DM_ID]["cache"] is store[CFG_ID]["cache"],
        ) == (sorted(["cache", K]), dm_status, False)

    @pytest.mark.asyncio
    async def test_cache_fallback_failure_is_logged_by_class(self):
        context, _, trace = _post_create_context(GROUP_ID)

        with _post_create_mocks(trace) as (announce, cache, error):
            cache.side_effect = RuntimeError("private-marker")
            await main.refresh_after_event_created(context, GROUP_ID)

        announce.assert_not_awaited()
        cache.assert_awaited_once_with(context)
        log = _rendered(error)
        assert "Post-create cache refresh failed: RuntimeError" in log
        assert "private-marker" not in log

    @pytest.mark.asyncio
    async def test_post_create_first_target_failure_does_not_skip_second(
        self, monkeypatch
    ):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        context, store, trace = _post_create_context(
            GROUP_ID, {GROUP_ID: {"announcement_id": 222}}
        )
        states = []

        def mark(chat_ids=None, user_ids=None):
            [target] = chat_ids
            trace.append(("mark", target))
            states.append((target, store[target].get("attempted")))

        context.application.mark_data_for_update_persistence.side_effect = mark

        def publish(chat_id, chat_data):
            chat_data["attempted"] = True
            if chat_id == CFG_ID:
                raise RuntimeError("private-marker")

        with _post_create_mocks(trace, publish) as (announce, cache, error):
            await main.refresh_after_event_created(context, GROUP_ID)

        assert trace == [
            ("refresh", CFG_ID),
            ("mark", CFG_ID),
            ("refresh", GROUP_ID),
            ("mark", GROUP_ID),
        ]
        assert states == [(CFG_ID, True), (GROUP_ID, True)]
        first, second = announce.await_args_list
        assert first.kwargs["chat_data"] is store[CFG_ID]
        assert second.kwargs["chat_data"] is context.chat_data
        assert context.chat_data is store[GROUP_ID]
        cache.assert_not_awaited()
        log = _rendered(error)
        assert "Post-create announcement refresh failed: RuntimeError" in log
        assert "private-marker" not in log

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marking", [True, False], ids=["marked", "unmarked"])
    async def test_post_create_json_round_trip(self, tmp_path, monkeypatch, marking):
        path = tmp_path / "bot_state.json"
        app = (
            ApplicationBuilder()
            .token("123:ABC")
            .persistence(JsonPersistence(path))
            .updater(None)
            .build()
        )
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)

        async def publish(context, chat_id, force_refresh=False, chat_data=None):
            chat_data["post_create_marker"] = 1

        suppress_mark = (
            contextlib.nullcontext()
            if marking
            else patch.object(Application, "mark_data_for_update_persistence")
        )
        with (
            patch.object(ExtBot, "initialize", new_callable=AsyncMock),
            patch.object(ExtBot, "shutdown", new_callable=AsyncMock),
        ):
            await app.initialize()
            try:
                context = CallbackContext(app, chat_id=DM_ID)
                with (
                    patch(
                        "main.update_announcement",
                        new_callable=AsyncMock,
                        side_effect=publish,
                    ),
                    patch("main.update_cache", new_callable=AsyncMock),
                    suppress_mark,
                ):
                    await main.refresh_after_event_created(context, DM_ID)
                assert app.chat_data[CFG_ID] == {"post_create_marker": 1}
                await app.update_persistence()
            finally:
                await app.shutdown()

        reader = JsonPersistence(path)
        reader.set_bot(app.bot)
        stored = await reader.get_chat_data()
        if marking:
            assert stored[CFG_ID] == {"post_create_marker": 1}
        else:
            assert CFG_ID not in stored


class TestCreateEventLogs:
    @pytest.mark.asyncio
    async def test_logs_omit_query_and_fragment(self):
        url = f"{RA_EVENT_URL}?code=secret#frag"
        update = _command_update(ChatType.SUPERGROUP, MEMBER_ID)
        update.effective_user.username = "unit"
        update.effective_message.parse_entities.return_value = {object(): url}
        context = _command_context()

        with (
            patch("main.is_rate_limited", return_value=False),
            patch(
                "main.process_ra_event", new_callable=AsyncMock, return_value=None
            ) as process_ra_event,
            patch("main.logger.info") as info,
            patch("main.logger.error") as error,
        ):
            await create_event_command(update, context)

        process_ra_event.assert_awaited_once_with(url)
        logged = _rendered(info) + "\n" + _rendered(error)
        assert f"unit (ID: {MEMBER_ID}): {RA_EVENT_URL}, domain: ra.co" in logged
        assert f"Event processing failed for URL: {RA_EVENT_URL}" in logged
        assert "code=secret" not in logged and "frag" not in logged

    @pytest.mark.parametrize(
        ("url", "logged_url", "hidden"),
        [
            (
                "https://dice.fm/event/test?code=secret#frag",
                "https://dice.fm/event/test",
                ("code=secret", "frag"),
            ),
            (
                "https://dice.fm/event/new-year's-eve?campaign=sample#preview",
                "https://dice.fm/event/new-year's-eve",
                ("campaign", "sample", "preview"),
            ),
            (
                "https://dice.fm/event/x?token='secret123'",
                "https://dice.fm/event/x",
                ("token", "secret123"),
            ),
        ],
        ids=["query", "apostrophe-path", "apostrophe-query"],
    )
    @pytest.mark.parametrize(
        "formatter",
        [utils.LineSafeFormatter("%(levelname)s - %(message)s"), utils.JsonFormatter()],
        ids=["plain", "json"],
    )
    @pytest.mark.asyncio
    async def test_dice_url_reaches_scraper_but_not_logs(
        self, formatter, url, logged_url, hidden
    ):
        update = _command_update(ChatType.SUPERGROUP, MEMBER_ID)
        update.effective_user.username = "unit"
        update.effective_message.parse_entities.return_value = {object(): url}
        context = _command_context()
        response = MagicMock(
            status_code=200, headers={"Content-Type": "text/html"}, encoding=None
        )
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([b"<html></html>"])
        handler = utils.logger.handlers[0]
        stream = io.StringIO()

        with (
            patch("main.is_rate_limited", return_value=False),
            patch.object(dice._NoRedirectSession, "get", return_value=response) as get,
            patch.object(handler, "stream", stream),
            patch.object(handler, "formatter", formatter),
        ):
            await create_event_command(update, context)

        assert get.call_args.args[0] == url
        logged = stream.getvalue()
        assert f"Retrieving the URL: {logged_url}" in logged
        assert not [part for part in hidden if part in logged]


OTHER_TIMER_ID = -1001111111111


def _plain_app(persistence=None):
    builder = ApplicationBuilder().token("123:ABC").updater(None)
    if persistence is not None:
        builder = builder.persistence(persistence)
    return builder.build()


@contextlib.contextmanager
def _offline_bot():
    with (
        patch.object(ExtBot, "initialize", new_callable=AsyncMock),
        patch.object(ExtBot, "shutdown", new_callable=AsyncMock),
    ):
        yield


class TestBuildApplication:
    @staticmethod
    def _build(tmp_path, heartbeat_path=None):
        persistence = JsonPersistence(tmp_path / "bot_state.json")
        app = main.build_application(
            persistence, token="123:ABC", heartbeat_path=heartbeat_path
        )
        return persistence, app

    def test_registers_handlers_once(self, tmp_path):
        with patch("main.register_handlers", wraps=main.register_handlers) as register:
            _, app = self._build(tmp_path)

        register.assert_called_once_with(app)
        assert app.handlers

    def test_error_handler_registered(self, tmp_path):
        _, app = self._build(tmp_path)

        assert main.error_handler in app.error_handlers

    @pytest.mark.parametrize("heartbeat", [None, "hb"], ids=["no-heartbeat", "path"])
    def test_lifecycle_hooks_are_partials(self, tmp_path, heartbeat):
        hb = None if heartbeat is None else str(tmp_path / heartbeat)
        _, app = self._build(tmp_path, heartbeat_path=hb)

        for hook, func in (
            (app.post_init, main.post_init),
            (app.post_shutdown, main.post_shutdown),
        ):
            assert isinstance(hook, functools.partial)
            assert hook.func is func
            assert hook.args == ()
            assert hook.keywords == {"heartbeat_path": hb}

    def test_uses_given_persistence(self, tmp_path):
        persistence, app = self._build(tmp_path)

        assert app.persistence is persistence

    def test_token_defaults_to_configuration(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main.BotConfiguration, "token", "456:DEF")

        app = main.build_application(JsonPersistence(tmp_path / "s.json"))

        assert app.bot.token == "456:DEF"

    def test_builds_nothing_at_import(self):
        assert not [
            value for value in vars(main).values() if isinstance(value, Application)
        ]

    @pytest.mark.asyncio
    async def test_only_a_successful_get_updates_is_the_first_poll(self, tmp_path):
        _, app = self._build(tmp_path)

        def respond(**kwargs):
            return patch.object(HTTPXRequest, "do_request", AsyncMock(**kwargs))

        assert onboarding._has_polled(app) is False
        with respond(side_effect=NetworkError("down")):
            with pytest.raises(NetworkError):
                await app.bot.get_updates()
        with respond(return_value=(200, b'{"ok":true,"result":true}')):
            assert await app.bot.delete_webhook() is True
        assert onboarding._has_polled(app) is False

        with respond(return_value=(200, b'{"ok":true,"result":[]}')):
            assert await app.bot.get_updates() == ()

        assert onboarding._has_polled(app) is True

    def test_bot_matches_the_default_builder_bot(self, tmp_path):
        _, app = self._build(tmp_path)
        stock = ApplicationBuilder().token("123:ABC").build().bot

        assert isinstance(app.bot, ExtBot)
        for mine, theirs in zip(app.bot._request, stock._request):
            assert type(mine) is type(theirs)
            assert mine._client_kwargs == theirs._client_kwargs
            assert mine._media_write_timeout == theirs._media_write_timeout
        assert (app.bot.base_url, app.bot.defaults, app.bot.rate_limiter) == (
            stock.base_url,
            stock.defaults,
            stock.rate_limiter,
        )
        assert app.bot.callback_data_cache is None

    @staticmethod
    def _page(count):
        body = {"ok": True, "result": [{"update_id": n} for n in range(count)]}
        return patch.object(
            HTTPXRequest,
            "do_request",
            AsyncMock(return_value=(200, json.dumps(body).encode())),
        )

    @pytest.mark.asyncio
    async def test_an_update_that_fails_to_decode_leaves_the_gate_closed(
        self, tmp_path
    ):
        _, app = self._build(tmp_path)

        with (
            self._page(1),
            patch.object(Update, "de_list", side_effect=ValueError("bad update")),
        ):
            with pytest.raises(ValueError):
                await app.bot.get_updates()

        assert onboarding._has_polled(app) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("limit", "count", "caught_up"),
        [
            (None, 0, True),
            (None, 1, False),
            (None, 50, False),
            (None, 99, False),
            (None, 100, False),
            (5, 0, True),
            (5, 4, False),
        ],
    )
    async def test_only_an_empty_page_means_the_backlog_is_fetched(
        self, tmp_path, limit, count, caught_up
    ):
        # Telegram can return a short page while more updates are pending,
        # for example when the response reaches its size cap.
        _, app = self._build(tmp_path)

        with self._page(count):
            updates = await app.bot.get_updates(limit=limit)

        assert len(updates) == count
        assert onboarding._has_polled(app) is caught_up

    @pytest.mark.asyncio
    async def test_pages_with_updates_wait_for_the_next_empty_page(self, tmp_path):
        _, app = self._build(tmp_path)

        with self._page(100):
            await app.bot.get_updates(offset=1, timeout=10)
        assert onboarding._has_polled(app) is False
        with patch.object(
            HTTPXRequest, "do_request", AsyncMock(side_effect=NetworkError("down"))
        ):
            with pytest.raises(NetworkError):
                await app.bot.get_updates(offset=101, timeout=10)
        assert onboarding._has_polled(app) is False
        with self._page(3):
            await app.bot.get_updates(offset=101, timeout=10)
        assert onboarding._has_polled(app) is False

        with self._page(0):
            await app.bot.get_updates(offset=104, timeout=10)
        assert onboarding._has_polled(app) is True
        with self._page(100):
            await app.bot.get_updates(offset=104, timeout=10)
        assert onboarding._has_polled(app) is True

    @pytest.mark.asyncio
    async def test_catch_up_polls_return_at_once(self, tmp_path):
        # Until the backlog is fetched, getUpdates asks for timeout 0, so a
        # busy chat can't hold the restore; after that the caller's long poll
        # goes through unchanged.
        _, app = self._build(tmp_path)
        pages = iter([1, 0, 0, 0])
        sent = []

        async def do_request(**kwargs):
            sent.append(
                (
                    kwargs["request_data"].parameters.get("timeout"),
                    kwargs["read_timeout"],
                )
            )
            body = {"ok": True, "result": [{"update_id": 1}] * next(pages)}
            return 200, json.dumps(body).encode()

        with patch.object(
            HTTPXRequest, "do_request", AsyncMock(side_effect=do_request)
        ):
            await app.bot.get_updates(offset=1, timeout=datetime.timedelta(seconds=10))
            await app.bot.get_updates(offset=2, timeout=10)
            assert onboarding._has_polled(app) is True
            await app.bot.get_updates(offset=2, timeout=10)
            await app.bot.get_updates(offset=2)

        base = app.bot._request[0].read_timeout
        assert sent == [(0, base), (0, base), (10, base + 10), (None, base)]

    @pytest.mark.asyncio
    async def test_error_handler_logs_with_traceback(self):
        error = RuntimeError("boom")
        context = MagicMock(error=error)

        with patch("main.logger.error") as log:
            await main.error_handler(None, context)

        log.assert_called_once_with(
            "Exception while handling an update: boom", exc_info=error
        )


class TestPostInit:
    @pytest.fixture(autouse=True)
    def _no_configured_chat(self, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)

    @pytest.mark.asyncio
    async def test_registers_configured_announcement_job(self, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        app = _plain_app()

        await main.post_init(app)

        [job] = app.job_queue.get_jobs_by_name(
            get_configured_announcement_job_name(CFG_ID)
        )
        assert job.callback is update_announcement_timer
        assert job.chat_id == CFG_ID

    @pytest.mark.asyncio
    async def test_restores_manual_timers_except_configured(self, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        app = _plain_app()
        app.bot_data["update_timers"] = {
            CFG_ID: True,
            OTHER_TIMER_ID: True,
            -1002222222222: False,
        }

        await main.post_init(app)

        [job] = app.job_queue.get_jobs_by_name(f"update_{OTHER_TIMER_ID}")
        assert job.callback is update_announcement_timer
        assert job.chat_id == OTHER_TIMER_ID
        assert job.job.trigger.interval == datetime.timedelta(hours=1)
        assert app.job_queue.get_jobs_by_name(f"update_{CFG_ID}") == ()
        assert app.job_queue.get_jobs_by_name("update_-1002222222222") == ()

    @pytest.mark.asyncio
    async def test_update_timers_restore_through_json_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        path = tmp_path / "bot_state.json"
        writer = _plain_app(JsonPersistence(path))

        with _offline_bot():
            await writer.initialize()
            try:
                writer.bot_data["update_timers"] = {CFG_ID: True, OTHER_TIMER_ID: True}
                await writer.update_persistence()
            finally:
                await writer.shutdown()

            app = main.build_application(JsonPersistence(path), token="123:ABC")
            await app.initialize()
            try:
                await main.post_init(app)
                manual = [
                    job
                    for job in app.job_queue.jobs()
                    if job.name.startswith("update_")
                ]
            finally:
                await app.shutdown()

        [job] = manual
        assert job.name == f"update_{OTHER_TIMER_ID}"
        assert job.chat_id == OTHER_TIMER_ID
        assert type(job.chat_id) is int

    @pytest.mark.asyncio
    async def test_schedules_onboarding_restore_bootstrap(self, mocker):
        app = _plain_app()
        run_once = mocker.spy(JobQueue, "run_once")

        await main.post_init(app)

        run_once.assert_called_once_with(
            app.job_queue,
            restore_onboarding_job,
            when=1,
            name="onboarding-restore",
            job_kwargs=RESTORE_JOB_KWARGS,
        )
        [job] = app.job_queue.get_jobs_by_name("onboarding-restore")
        assert job.job.misfire_grace_time is None

    @pytest.mark.asyncio
    async def test_writes_initial_heartbeat_before_jobs_run(self, tmp_path):
        hb = tmp_path / "hb"
        app = _plain_app()

        await main.post_init(app, heartbeat_path=str(hb))

        assert not app.job_queue.scheduler.running
        assert healthcheck.is_fresh(str(hb))
        assert sorted(os.listdir(tmp_path)) == ["hb"]

    @pytest.mark.asyncio
    async def test_schedules_heartbeat_job(self, tmp_path, mocker):
        hb = str(tmp_path / "hb")
        app = _plain_app()
        run_repeating = mocker.spy(JobQueue, "run_repeating")

        await main.post_init(app, heartbeat_path=hb)

        run_repeating.assert_called_once_with(
            app.job_queue,
            main._heartbeat,
            interval=30,
            first=30,
            name="heartbeat",
            data=hb,
        )
        assert len(app.job_queue.get_jobs_by_name("heartbeat")) == 1

    @pytest.mark.asyncio
    async def test_no_heartbeat_without_path(self, tmp_path):
        app = _plain_app()

        with patch("main.write_heartbeat") as write:
            await main.post_init(app)

        write.assert_not_called()
        assert app.job_queue.get_jobs_by_name("heartbeat") == ()

    @pytest.mark.asyncio
    async def test_heartbeat_write_error_is_warning(self, tmp_path):
        app = _plain_app()

        with (
            patch("main.write_heartbeat", side_effect=OSError("private-marker")),
            patch("main.logger.warning") as warning,
        ):
            await main.post_init(app, heartbeat_path=str(tmp_path / "hb"))

        warning.assert_any_call("Could not write heartbeat file (OSError)")
        assert "private-marker" not in str(warning.call_args_list)
        assert len(app.job_queue.get_jobs_by_name("heartbeat")) == 1

    @pytest.mark.asyncio
    async def test_logs_startup_restore_counts(self, monkeypatch):
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", CFG_ID)
        app = _plain_app()
        app.bot_data["update_timers"] = {
            CFG_ID: True,
            OTHER_TIMER_ID: True,
            -1002222222222: False,
        }

        with patch("main.logger.info") as info:
            await main.post_init(app)

        info.assert_called_with(
            "Startup restore: 1 manual timers; onboarding restore scheduled"
        )


class TestHeartbeatJob:
    @pytest.mark.asyncio
    async def test_writes_heartbeat(self, tmp_path):
        hb = tmp_path / "hb"

        await main._heartbeat(MagicMock(job=MagicMock(data=str(hb))))

        assert healthcheck.is_fresh(str(hb))

    @pytest.mark.asyncio
    async def test_write_error_is_warning(self, tmp_path):
        context = MagicMock(job=MagicMock(data=str(tmp_path / "hb")))

        with (
            patch("main.write_heartbeat", side_effect=PermissionError("private")),
            patch("main.logger.warning") as warning,
        ):
            await main._heartbeat(context)

        warning.assert_called_once_with(
            "Could not write heartbeat file (PermissionError)"
        )


class TestPostShutdown:
    @pytest.mark.asyncio
    async def test_removes_heartbeat(self, tmp_path):
        hb = tmp_path / "hb"
        hb.write_text("1")

        await main.post_shutdown(MagicMock(), heartbeat_path=str(hb))

        assert not hb.exists()

    @pytest.mark.asyncio
    async def test_missing_heartbeat_is_fine(self, tmp_path):
        await main.post_shutdown(MagicMock(), heartbeat_path=str(tmp_path / "hb"))

        assert os.listdir(tmp_path) == []

    @pytest.mark.asyncio
    async def test_remove_error_is_logged(self, tmp_path):
        with (
            patch.object(
                healthcheck.os, "remove", side_effect=PermissionError("private")
            ),
            patch.object(healthcheck.logger, "warning") as warning,
        ):
            await main.post_shutdown(MagicMock(), heartbeat_path=str(tmp_path / "hb"))

        warning.assert_called_once_with(
            "Could not remove heartbeat file (%s)", "PermissionError"
        )

    @pytest.mark.asyncio
    async def test_without_path_removes_nothing(self):
        with patch("main.remove_heartbeat") as remove:
            await main.post_shutdown(MagicMock())

        remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_state_file_untouched(self, tmp_path):
        state = tmp_path / "state" / "bot_state.json"
        state.parent.mkdir()
        state.write_bytes(b'{"schema_version": 1}')
        hb = tmp_path / "hb"
        hb.write_text("1")

        await main.post_shutdown(MagicMock(), heartbeat_path=str(hb))

        assert not hb.exists()
        assert state.read_bytes() == b'{"schema_version": 1}'
        assert os.listdir(state.parent) == ["bot_state.json"]


@pytest.fixture
def fresh_loop():
    # run_polling closes the event loop it runs on.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        yield loop
    finally:
        if not loop.is_closed():
            loop.close()
        asyncio.set_event_loop(None)


class TestRun:
    @pytest.fixture
    def config(self, tmp_path, monkeypatch):
        config = types.SimpleNamespace(
            path=str(tmp_path / "state" / "bot_state.json"),
            require_mount=False,
            healthcheck_file=str(tmp_path / "hb"),
        )
        monkeypatch.setattr(main, "PersistenceConfiguration", config)
        return config

    @pytest.fixture
    def patched(self, config):
        with (
            patch("main.build_application") as build,
            patch("main.JsonPersistence") as persistence_class,
            patch("main.remove_heartbeat") as remove,
        ):
            persistence_class.return_value.last_commit_failed = False
            yield types.SimpleNamespace(
                build=build,
                app=build.return_value,
                persistence=persistence_class.return_value,
                persistence_class=persistence_class,
                remove=remove,
            )

    def test_run_polls_with_phase4_arguments(self, config, patched):
        with patch("main.logger.info") as info:
            assert main.run() == 0

        patched.persistence_class.assert_called_once_with(
            config.path, require_mount=False
        )
        patched.build.assert_called_once_with(
            patched.persistence, heartbeat_path=config.healthcheck_file
        )
        patched.app.run_polling.assert_called_once_with(
            drop_pending_updates=False,
            bootstrap_retries=-1,
            allowed_updates=Update.ALL_TYPES,
        )
        patched.remove.assert_called_once_with(config.healthcheck_file)
        info.assert_any_call(
            f"State file: {healthcheck.canonical_path(config.path)} "
            "(require_mount=False)"
        )

    def test_run_returns_1_on_load_error(self, config, patched):
        patched.app.run_polling.side_effect = PersistenceLoadError(
            "state directory missing"
        )

        with patch("main.logger.critical") as critical:
            assert main.run() == 1

        critical.assert_called_once_with(
            "Cannot load bot state: state directory missing"
        )
        patched.remove.assert_called_once_with(config.healthcheck_file)

    def test_run_returns_1_after_failed_final_write(self, patched):
        patched.persistence.last_commit_failed = True

        with patch("main.logger.error") as error:
            assert main.run() == 1

        error.assert_called_once_with("Final state write failed; exiting with status 1")

    def test_run_propagates_other_errors_and_removes_heartbeat(self, config, patched):
        patched.app.run_polling.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            main.run()

        patched.remove.assert_called_once_with(config.healthcheck_file)

    def test_run_exits_1_when_state_dir_is_not_a_mount(
        self, tmp_path, monkeypatch, fresh_loop
    ):
        state_dir = tmp_path / "state"
        state_dir.mkdir()
        hb = str(tmp_path / "hb")
        config = types.SimpleNamespace(
            path=str(state_dir / "bot_state.json"),
            require_mount=True,
            healthcheck_file=hb,
        )
        monkeypatch.setattr(main, "PersistenceConfiguration", config)
        monkeypatch.setattr(main.BotConfiguration, "token", "123:ABC")
        post_shutdown = AsyncMock()
        monkeypatch.setattr(main, "post_shutdown", post_shutdown)

        with _offline_bot(), patch("main.logger.critical") as critical:
            assert main.run() == 1

        critical.assert_called_once_with(
            "Cannot load bot state: state directory is not a mount point"
        )
        assert os.listdir(state_dir) == []
        post_shutdown.assert_awaited_once()
        assert post_shutdown.await_args.kwargs == {"heartbeat_path": hb}

    def test_failed_final_write_still_runs_post_shutdown(
        self, tmp_path, monkeypatch, fresh_loop
    ):
        hb = tmp_path / "hb"
        config = types.SimpleNamespace(
            path=str(tmp_path / "bot_state.json"),
            require_mount=False,
            healthcheck_file=str(hb),
        )
        monkeypatch.setattr(main, "PersistenceConfiguration", config)
        monkeypatch.setattr(main.BotConfiguration, "token", "123:ABC")
        monkeypatch.setattr(main.AnnouncementConfiguration, "chat_id", None)
        real_post_init = main.post_init
        seen = []

        async def post_init(application, *, heartbeat_path=None):
            await real_post_init(application, heartbeat_path=heartbeat_path)
            seen.append(os.path.exists(heartbeat_path))
            application.bot_data["k"] = 1
            application.stop_running()

        monkeypatch.setattr(main, "post_init", post_init)
        post_shutdown = AsyncMock(side_effect=main.post_shutdown)
        monkeypatch.setattr(main, "post_shutdown", post_shutdown)

        with (
            _offline_bot(),
            patch.object(JsonPersistence, "_write_atomic", side_effect=OSError(5, "x")),
            patch("main.logger.error") as error,
        ):
            assert main.run() == 1

        assert seen == [True]
        post_shutdown.assert_awaited_once()
        assert not hb.exists()
        assert not os.path.exists(config.path)
        error.assert_any_call("Final state write failed; exiting with status 1")
