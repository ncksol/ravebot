import logging

import pytest
import requests
from unittest.mock import patch, MagicMock
import datetime
from events_calendar import (
    _get_current_week_range,
    _redact_secrets,
    get_calendar_date,
    get_events,
    search_event,
    create_calendar_event,
    get_calendar_link,
)
from models import Event


@pytest.fixture
def synthetic_keys():
    with patch.multiple(
        "events_calendar.CalendarConfiguration",
        calendar_key="unit-key-long",
        api_key="unit-key",
        calendar_reader_key="public-reader",
    ):
        yield


def _rendered(mock_log):
    return "\n".join(
        logging.LogRecord(
            "test", 40, "", 0, call.args[0], call.args[1:], None
        ).getMessage()
        for call in mock_log.call_args_list
    )


def _assert_redacted(mock_log):
    logged = _rendered(mock_log)
    assert "[REDACTED]" in logged
    assert "unit-key" not in logged
    assert "[REDACTED]-long" not in logged


def _sample_event():
    return Event(
        title="Test Event",
        start_time="2024-01-15T20:00:00",
        end_time="2024-01-15T23:00:00",
        location="Test Venue",
        url="https://example.com/event",
        description="Test description",
    )


class TestRedactSecrets:
    def test_redact_empty_keys(self):
        with patch.multiple(
            "events_calendar.CalendarConfiguration",
            calendar_key=None,
            api_key="",
        ):
            assert _redact_secrets(ValueError("unchanged")) == "unchanged"

    @pytest.mark.parametrize(
        ("calendar_key", "api_key"),
        [("unit-key-long", "unit-key"), ("unit-key", "unit-key-long")],
    )
    def test_redact_overlapping_keys(self, calendar_key, api_key):
        with patch.multiple(
            "events_calendar.CalendarConfiguration",
            calendar_key=calendar_key,
            api_key=api_key,
            calendar_reader_key="public-reader",
        ):
            result = _redact_secrets("unit-key-long unit-key public-reader")

        assert result == "[REDACTED] [REDACTED] public-reader"


class TestCurrentWeekRange:
    @pytest.mark.parametrize(
        ("now", "expected_start", "expected_end"),
        [
            (
                datetime.datetime(2026, 8, 3, 12, tzinfo=datetime.timezone.utc),
                datetime.date(2026, 8, 3),
                datetime.date(2026, 8, 9),
            ),
            (
                datetime.datetime(2026, 8, 5, 12, tzinfo=datetime.timezone.utc),
                datetime.date(2026, 8, 5),
                datetime.date(2026, 8, 9),
            ),
            (
                datetime.datetime(2026, 8, 9, 12, tzinfo=datetime.timezone.utc),
                datetime.date(2026, 8, 9),
                datetime.date(2026, 8, 9),
            ),
        ],
    )
    def test_current_week_range_stops_on_sunday(
        self, now, expected_start, expected_end
    ):
        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            "Europe/London",
        ):
            result = _get_current_week_range(now)

        assert result == (expected_start, expected_end)

    def test_current_week_range_uses_calendar_timezone(self):
        now = datetime.datetime(2026, 8, 9, 23, 30, tzinfo=datetime.timezone.utc)

        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            "Europe/London",
        ):
            result = _get_current_week_range(now)

        assert result == (
            datetime.date(2026, 8, 10),
            datetime.date(2026, 8, 16),
        )

    def test_production_clock_uses_calendar_timezone(self):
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

        with (
            patch("events_calendar.datetime.datetime", FrozenDateTime),
            patch(
                "events_calendar.CalendarConfiguration.timezone",
                "Europe/London",
            ),
        ):
            local_date = get_calendar_date()
            result = _get_current_week_range()

        assert local_date == datetime.date(2026, 8, 10)
        assert result == (
            datetime.date(2026, 8, 10),
            datetime.date(2026, 8, 16),
        )

    def test_current_week_range_rejects_naive_now(self):
        now = datetime.datetime(2026, 8, 5, 12)

        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            "Europe/London",
        ):
            with pytest.raises(ValueError, match="timezone-aware"):
                _get_current_week_range(now)


class TestGetEvents:
    @patch("events_calendar.requests.get")
    def test_get_events_success(self, mock_get):
        """Test successful events retrieval"""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "events": [
                {
                    "id": "1",
                    "title": "Test Event 1",
                    "start_dt": "2024-01-15T20:00:00+00:00",
                    "end_dt": "2024-01-15T23:00:00+00:00",
                    "location": "Venue 1",
                    "custom": {"url": "https://example.com/1"},
                    "notes": "Description 1",
                },
                {
                    "id": "2",
                    "title": "Test Event 2",
                    "start_dt": "2024-01-16T20:00:00+00:00",
                    "end_dt": "2024-01-16T23:00:00+00:00",
                    "location": "Venue 2",
                    "custom": {"url": "https://example.com/2"},
                    "notes": "Description 2",
                },
            ]
        }
        mock_get.return_value = mock_response

        events = get_events()

        assert len(events) == 2
        assert events[0].title == "Test Event 1"
        assert events[0].event_id == "1"
        assert events[1].title == "Test Event 2"

    @patch("events_calendar.requests.get")
    def test_get_events_empty(self, mock_get):
        """Test events retrieval with no events"""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"events": []}
        mock_get.return_value = mock_response

        events = get_events()

        assert len(events) == 0

    @patch("events_calendar._get_current_week_range")
    @patch("events_calendar.requests.get")
    def test_get_events_uses_current_week_range(
        self, mock_get, mock_get_current_week_range
    ):
        mock_get_current_week_range.return_value = (
            datetime.date(2026, 8, 5),
            datetime.date(2026, 8, 9),
        )
        mock_response = MagicMock()
        mock_response.json.return_value = {"events": []}
        mock_get.return_value = mock_response

        result = get_events()

        assert result == []
        assert mock_get.call_args.args[0].endswith(
            "/events?startDate=2026-08-05&endDate=2026-08-09"
        )

    @patch("events_calendar.requests.get")
    def test_get_events_invalid_timezone(self, mock_get):
        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            "Invalid/Timezone",
        ):
            result = get_events()

        assert result is None
        mock_get.assert_not_called()

    @pytest.mark.parametrize(
        "bad_tz",
        [
            pytest.param("", id="empty-string"),
            pytest.param(None, id="none"),
        ],
    )
    @patch("events_calendar.requests.get")
    def test_get_events_invalid_timezone_value_or_type(self, mock_get, bad_tz):
        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            bad_tz,
        ):
            result = get_events()

        assert result is None
        mock_get.assert_not_called()

    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_get_events_request_error(self, mock_get, mock_error, synthetic_keys):
        mock_get.side_effect = requests.exceptions.RequestException(
            "connection failed for https://api.teamup.com/unit-key-long/events"
        )

        assert get_events() is None
        _assert_redacted(mock_error)

    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_date_error_redacts_overlapping_keys(
        self, mock_get, mock_error, synthetic_keys
    ):
        mock_get.return_value.json.return_value = {
            "events": [
                {
                    "id": "7",
                    "start_dt": "bad-unit-key-long",
                    "end_dt": "2024-01-15T23:00:00",
                }
            ]
        }

        assert get_events() == []
        _assert_redacted(mock_error)


class TestSearchEvent:
    @patch("events_calendar.requests.get")
    def test_search_event_found(self, mock_get):
        """Test searching for an event that exists"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "events": [
                {
                    "id": "123",
                    "title": "Test Event",
                    "start_dt": "2024-01-15T20:00:00+00:00",
                    "end_dt": "2024-01-15T23:00:00+00:00",
                    "location": "Test Venue",
                    "custom": {"url": "https://example.com/event"},
                    "notes": "Test description",
                }
            ]
        }
        mock_get.return_value = mock_response

        result = search_event(event)

        assert result is not None
        assert "123" in result

    @patch("events_calendar.requests.get")
    def test_search_event_not_found(self, mock_get):
        """Test searching for an event that doesn't exist"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"events": []}
        mock_get.return_value = mock_response

        result = search_event(event)

        assert result is None

    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_search_event_http_error(self, mock_get, mock_error, synthetic_keys):
        """Test searching for an event with HTTP error"""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "500 https://api.teamup.com/unit-key-long/events"
        )
        mock_get.return_value = mock_response

        result = search_event(_sample_event())

        assert result is None
        mock_response.json.assert_not_called()
        _assert_redacted(mock_error)


class TestCreateCalendarEvent:
    @patch("events_calendar.requests.post")
    def test_create_calendar_event_success(self, mock_post):
        """Test successful event creation"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_post.return_value = mock_response

        result = create_calendar_event(event)

        assert result is True
        assert mock_post.called

    @patch("events_calendar.requests.post")
    def test_create_calendar_event_failure(self, mock_post):
        """Test failed event creation"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.text = "Bad request"
        mock_post.return_value = mock_response

        result = create_calendar_event(event)

        assert result is False

    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.post")
    def test_create_calendar_event_response_error(
        self, mock_post, mock_error, synthetic_keys
    ):
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.text = "Invalid token unit-key for calendar unit-key-long"
        mock_post.return_value = mock_response

        assert create_calendar_event(_sample_event()) is False
        _assert_redacted(mock_error)


class TestGetCalendarLink:
    def test_get_calendar_link(self):
        """Test getting calendar link"""
        result = get_calendar_link()

        assert result is not None
        assert isinstance(result, str)
