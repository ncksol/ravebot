import logging

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
import datetime
from telegram import Update, User, Chat, Message
from telegram.constants import ChatType
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes
from main import (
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
from text import admin_access_error_message, no_upcoming_events_message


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


class TestUpdateAnnouncement:
    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_edits_existing_message(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_treats_not_modified_as_success(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"
        assert (
            "not modified" in context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        )

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_records_failure_when_unchanged_pin_raises(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert "pin failed" in context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_recovers_from_stale_message_id(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "success"

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_does_not_create_new_message_for_bad_html(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Broken"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_records_failure_when_send_message_raises(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert (
            "create failed" in context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        )

    @pytest.mark.asyncio
    @patch("main.get_rave_message", new_callable=AsyncMock)
    async def test_update_announcement_records_failure_and_keeps_new_id_when_pin_raises(
        self, mock_get_rave_message
    ):
        from main import LAST_ANNOUNCEMENT_UPDATE_KEY, update_announcement

        mock_get_rave_message.return_value = "<b>Upcoming events</b>"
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
        assert context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["outcome"] == "failure"
        assert "pin failed" in context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]["reason"]
        context.bot.unpin_chat_message.assert_not_called()
        context.bot.delete_message.assert_not_called()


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

        await update_cache(context)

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
        existing_cache = Cache(datetime.datetime(2024, 1, 1), existing_events)
        mock_get_events.return_value = None
        context = MagicMock()
        context.chat_data = {"cache": existing_cache}

        await update_cache(context)

        assert context.chat_data["cache"] is existing_cache
        assert context.chat_data["cache"].events == existing_events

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

        await update_cache(context)

        assert context.chat_data["cache"] is existing_cache
        assert context.chat_data["cache"].events == []
        assert context.chat_data["cache"].last_update.tzinfo is datetime.timezone.utc

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{}, {"events": None}, {"events": []}])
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
        context = MagicMock()
        context.chat_data = {}

        message = await get_rave_message(context)

        assert message is not None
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
        update = _command_update(ChatType.PRIVATE, None, has_message=False)
        context = _command_context()

        with patch(
            "main.should_ignore_command", wraps=main.should_ignore_command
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
            }
        }
        context.bot_data = {
            LAST_ANNOUNCEMENT_UPDATE_KEY: {
                "timestamp": "2026-06-05 10:00:00",
                "outcome": "success",
                "reason": "announcement updated",
            }
        }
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
        context.chat_data = {"cache": Cache(datetime.datetime.now(), [])}
        # Malformed: missing "timestamp" key
        context.bot_data = {
            LAST_ANNOUNCEMENT_UPDATE_KEY: {
                "outcome": "failure",
            }
        }
        context.job_queue.jobs.return_value = [MagicMock()]

        await status_command(update, context)

        status_text = update.effective_message.reply_html.call_args.args[0]
        # Should still show the outcome and use "unknown" for missing timestamp
        assert "🧾 Last announcement update: failure at unknown" in status_text
