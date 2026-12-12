import logging

import pytest
import requests
from unittest.mock import patch, MagicMock
import datetime
from events_calendar import (
    EventSearchResult,
    _get_current_week_range,
    _parse_event,
    _redact_secrets,
    get_calendar_date,
    get_events,
    search_event,
    create_calendar_event,
    get_calendar_link,
)
from models import Event

ROW = {"id": "7", "start_dt": "2024-01-15T20:00:00", "end_dt": "2024-01-15T23:00:00"}
MISSING = object()
INVALID_ENVELOPES = [None, [], {}, {"events": None}, {"events": {}}]


def _row(**changes):
    row = dict(ROW)
    for key, value in changes.items():
        if value is MISSING:
            row.pop(key, None)
        else:
            row[key] = value
    return row


@pytest.fixture
def synthetic_keys():
    with patch.multiple(
        "events_calendar.CalendarConfiguration",
        calendar_key="unit-key-long",
        api_key="unit-key",
        calendar_reader_key="public-reader",
    ):
        yield


@pytest.fixture
def newline_keys():
    with patch.multiple(
        "events_calendar.CalendarConfiguration",
        calendar_key="cal-secret-long\n",
        api_key="api-secret\n",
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

    @pytest.mark.parametrize(
        "shown",
        [
            "cal secret\n",
            "cal secret",
            "cal%20secret%0A",
            "cal%20secret",
            "cal+secret%0A",
            "cal secret\\n",
        ],
    )
    def test_redacts_key_representations(self, shown):
        with patch.multiple(
            "events_calendar.CalendarConfiguration",
            calendar_key="cal secret\n",
            api_key=None,
        ):
            assert _redact_secrets(f"<{shown}>") == "<[REDACTED]>"

    @pytest.mark.parametrize(
        ("key", "shown"),
        [
            (b"cal\xffkey".decode("utf-8", "surrogateescape"), "cal%FFkey"),
            ("cal\ud800key", "cal\\ud800key"),
        ],
    )
    def test_undecodable_key_does_not_break_logging(self, key, shown):
        with patch.multiple(
            "events_calendar.CalendarConfiguration", calendar_key=key, api_key=None
        ):
            assert _redact_secrets(f"<{key}> <{shown}>") == (
                "<[REDACTED]> <[REDACTED]>"
            )

    def test_whitespace_only_key_leaves_text_alone(self):
        with patch.multiple(
            "events_calendar.CalendarConfiguration", calendar_key=" ", api_key="\n"
        ):
            assert _redact_secrets("a b+c%20d") == "a b+c%20d"


def _search():
    return search_event(_sample_event())


def _create():
    return create_calendar_event(_sample_event())


FETCH_FAILED = "Failed to fetch events from calendar API"
SEARCH_FAILED = "Failed to search event"
CREATE_FAILED = "Failed to create event (network error)"
SEARCH_ERROR = EventSearchResult("error")


class TestRequestFailureLogs:
    @pytest.mark.parametrize(
        "error",
        [
            ValueError("Invalid header value b'api-secret\\n'"),
            requests.exceptions.ConnectionError(
                "Max retries exceeded with url: /cal-secret-long%0A/events"
            ),
        ],
        ids=["invalid-header", "connection"],
    )
    @pytest.mark.parametrize(
        ("call", "failed", "operation"),
        [
            pytest.param(get_events, None, FETCH_FAILED, id="get_events"),
            pytest.param(_search, SEARCH_ERROR, SEARCH_FAILED, id="search"),
            pytest.param(_create, False, CREATE_FAILED, id="create"),
        ],
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.post")
    @patch("events_calendar.requests.get")
    def test_request_error_logs_class_only(
        self,
        mock_get,
        mock_post,
        mock_error,
        call,
        failed,
        operation,
        error,
        newline_keys,
    ):
        mock_get.side_effect = error
        mock_post.side_effect = error

        result = call()
        assert result == failed and type(result) is type(failed)
        assert _rendered(mock_error) == f"{operation}: {type(error).__name__}"

    @pytest.mark.parametrize(
        ("call", "failed", "operation"),
        [
            pytest.param(get_events, None, FETCH_FAILED, id="get_events"),
            pytest.param(_search, SEARCH_ERROR, SEARCH_FAILED, id="search"),
        ],
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_http_error_logs_status_only(
        self, mock_get, mock_error, call, failed, operation
    ):
        mock_get.return_value.raise_for_status.side_effect = (
            requests.exceptions.HTTPError(
                "404 Client Error: Not Found for url: "
                "https://api.teamup.com/key%20with$space/events",
                response=MagicMock(status_code=404),
            )
        )

        with patch.multiple(
            "events_calendar.CalendarConfiguration",
            calendar_key="key with$space",
            api_key="api-secret",
        ):
            assert call() == failed

        assert _rendered(mock_error) == f"{operation}: HTTPError (HTTP 404)"

    @pytest.mark.parametrize(
        ("call", "failed", "message"),
        [
            pytest.param(
                get_events,
                None,
                "Failed to parse JSON response from calendar API: "
                "Expecting value: line 1 column 1 (char 0)",
                id="get_events",
            ),
            pytest.param(
                _search,
                SEARCH_ERROR,
                "Failed to parse JSON response: "
                "Expecting value: line 1 column 1 (char 0)",
                id="search",
            ),
        ],
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_json_error_is_a_parse_failure(
        self, mock_get, mock_error, call, failed, message
    ):
        mock_get.return_value.json.side_effect = requests.exceptions.JSONDecodeError(
            "Expecting value", "", 0
        )

        assert call() == failed
        assert _rendered(mock_error) == message

    @pytest.mark.parametrize(
        ("call", "failed", "prefix"),
        [
            pytest.param(
                get_events,
                None,
                "Failed to parse JSON response from calendar API: ",
                id="get_events",
            ),
            pytest.param(
                _search, SEARCH_ERROR, "Failed to parse JSON response: ", id="search"
            ),
        ],
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_deeply_nested_json_is_a_parse_failure(
        self, mock_get, mock_error, call, failed, prefix
    ):
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"events": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
        mock_get.return_value = response

        assert call() == failed
        logged = _rendered(mock_error)
        assert logged.startswith(prefix)
        assert "[" not in logged and len(logged) < 200


class TestParseEvent:
    @pytest.mark.parametrize("text", [None, 7])
    @pytest.mark.parametrize("custom", [None, ["x"], {"url": ["x"]}])
    def test_parse_event_nullable_text(self, custom, text):
        parsed = _parse_event(
            _row(custom=custom, title=text, location=text, notes=text)
        )

        assert (parsed.title, parsed.location, parsed.description, parsed.url) == (
            "",
            "",
            "",
            "",
        )

    @pytest.mark.parametrize(
        "bad_row",
        [
            None,
            "row",
            [ROW],
            _row(start_dt=MISSING),
            _row(end_dt=MISSING),
            _row(start_dt=""),
            _row(end_dt=""),
            _row(start_dt=None),
            _row(end_dt=None),
            _row(start_dt=7),
            _row(end_dt=7),
        ],
    )
    def test_parse_event_invalid_dates(self, bad_row):
        with pytest.raises(ValueError):
            _parse_event(bad_row)

    @pytest.mark.parametrize(
        ("raw_id", "expected"),
        [
            (MISSING, ""),
            (None, ""),
            ("", ""),
            (True, ""),
            ([], ""),
            (0, "0"),
            (7, "7"),
            ("007", "007"),
        ],
    )
    def test_parse_event_id_types(self, raw_id, expected):
        parsed = _parse_event(_row(id=raw_id))

        assert parsed.event_id == expected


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
        assert _rendered(mock_error) == f"{FETCH_FAILED}: RequestException"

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

        assert get_events() is None
        _assert_redacted(mock_error)

    @pytest.mark.parametrize(
        "rows", [[None], [{"start_dt": "bad"}], [None, _row(end_dt="invalid")]]
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_all_malformed_events_fail(self, mock_get, mock_error, rows):
        mock_get.return_value.json.return_value = {"events": rows}

        assert get_events() is None
        assert "Calendar API returned no valid events" in _rendered(mock_error)

    @pytest.mark.parametrize("body", INVALID_ENVELOPES)
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_invalid_events_envelope(self, mock_get, mock_error, body):
        mock_get.return_value.json.return_value = body

        assert get_events() is None
        mock_error.assert_called()
        assert search_event(_sample_event()) == SEARCH_ERROR

    @patch("events_calendar.logger.warning")
    @patch("events_calendar.requests.get")
    def test_skips_bad_items(self, mock_get, mock_warning):
        mock_get.return_value.json.return_value = {
            "events": [None, _row(start_dt=7), _row(end_dt="invalid"), ROW]
        }

        assert [e.event_id for e in get_events()] == ["7"]
        mock_warning.assert_called()

    @patch("events_calendar._parse_event")
    @patch("events_calendar.requests.get")
    def test_skips_date_overflow(self, mock_get, mock_parse_event):
        event = _sample_event()
        mock_parse_event.side_effect = [OverflowError("date overflow"), event]
        mock_get.return_value.json.return_value = {"events": [ROW, ROW]}

        assert get_events() == [event]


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

        with patch(
            "events_calendar.CalendarConfiguration.reader_url",
            "https://teamup.com/public",
        ):
            result = search_event(event)

        assert result == ("found", "https://teamup.com/public/events/123")
        assert type(result) is EventSearchResult

    @patch("events_calendar.logger.warning")
    @patch("events_calendar.requests.get")
    def test_search_event_not_found(self, mock_get, mock_warning):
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

        assert result == ("not_found", None)
        assert _rendered(mock_warning) == "No events found"

    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_search_event_http_error(self, mock_get, mock_error, synthetic_keys):
        """Test searching for an event with HTTP error"""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "500 https://api.teamup.com/unit-key-long/events", response=mock_response
        )
        mock_get.return_value = mock_response

        result = search_event(_sample_event())

        assert result.status == "error" and result.url is None
        mock_response.json.assert_not_called()
        assert _rendered(mock_error) == f"{SEARCH_FAILED}: HTTPError (HTTP 500)"

    @pytest.mark.parametrize("has_good_row", [False, True])
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_search_skips_idless_matches(self, mock_get, mock_error, has_good_row):
        rows = [_row(id=MISSING)] + ([ROW] if has_good_row else [])
        mock_get.return_value.json.return_value = {"events": rows}

        with patch(
            "events_calendar.CalendarConfiguration.reader_url",
            "https://teamup.com/public",
        ):
            result = search_event(_sample_event())

        assert result == (
            ("found", "https://teamup.com/public/events/7")
            if has_good_row
            else EventSearchResult("error")
        )
        assert (
            "Calendar search returned no valid events" in _rendered(mock_error)
        ) is not has_good_row

    @pytest.mark.parametrize(
        "rows", [[None], [{"start_dt": "bad"}], [None, _row(end_dt="invalid")]]
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_all_malformed_matches_are_an_error(self, mock_get, mock_error, rows):
        mock_get.return_value.json.return_value = {"events": rows}

        assert search_event(_sample_event()) == SEARCH_ERROR
        assert "Calendar search returned no valid events" in _rendered(mock_error)

    @pytest.mark.parametrize(
        ("start_time", "date"),
        [
            ("2024-01-15T20:00:00", "2024-01-15"),
            ("2026-10-25T01:45:00+01:00", "2026-10-25"),
            ("2026-10-25T23:30:00-05:00", "2026-10-25"),
            ("2026-10-25T00:30:00+00:00", "2026-10-25"),
        ],
    )
    @patch("events_calendar.requests.get")
    def test_searches_from_the_local_start_date(self, mock_get, start_time, date):
        event = _sample_event()
        event.start_time = start_time
        mock_get.return_value.json.return_value = {"events": []}

        assert search_event(event).status == "not_found"
        assert f"startDate={date}&" in mock_get.call_args.args[0]

    @pytest.mark.parametrize(
        "start_time", ["bad", None, "2026-10-25", "2026-10-25T01:45:00+01:00 x"]
    )
    @patch("events_calendar.logger.error")
    @patch("events_calendar.requests.get")
    def test_invalid_start_time_is_an_error(self, mock_get, mock_error, start_time):
        event = _sample_event()
        event.start_time = start_time

        assert search_event(event) == SEARCH_ERROR
        mock_get.assert_not_called()
        expected = "TypeError" if start_time is None else "ValueError"
        assert _rendered(mock_error) == (
            f"Invalid event start time for duplicate search: {expected}"
        )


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

        with patch("events_calendar.CalendarConfiguration.subcalendar_id", 12345):
            result = create_calendar_event(event)

        assert result is True
        assert mock_post.called
        subcalendar_ids = mock_post.call_args.kwargs["json"]["subcalendar_ids"]
        assert subcalendar_ids == [12345] and type(subcalendar_ids[0]) is int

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
        assert _rendered(mock_error) == "Failed to create event: HTTP 400"

    @patch("events_calendar.requests.post")
    def test_create_calendar_event_null_text(self, mock_post):
        event = Event(
            title=None,
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location=None,
            url=None,
            description=None,
        )
        mock_post.return_value.status_code = 201

        assert create_calendar_event(event) is True
        payload = mock_post.call_args.kwargs["json"]
        assert [payload[k] for k in ("title", "location", "notes")] == ["", "", ""]
        assert payload["custom"] == {"url": ""}


class TestGetCalendarLink:
    def test_get_calendar_link(self):
        """Test getting calendar link"""
        result = get_calendar_link()

        assert result is not None
        assert isinstance(result, str)
