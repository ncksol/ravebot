import base64
import datetime
import json
import os
import pickle
import subprocess
import sys
import pytest
from telegram.ext import ExtBot, PicklePersistence
import models
from models import Event, Cache

BOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bare_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ}


def _event(start_time, title="Night", location="Club", url="https://ra.co/e/1"):
    return Event(
        title=title,
        start_time=start_time,
        end_time="2026-12-20T06:00:00",
        location=location,
        url=url,
        description="",
    )


# Synthetic persistence file pickled from the pre-escaping Event and Cache classes:
# one Event with None title, location and url, plus a legacy bot_data record.
LEGACY_PICKLE = (
    "gASVgAEAAAAAAAB9lCiMCWNoYXRfZGF0YZR9lEr/////fZSMBWNhY2hllIwGbW9kZWxzlIwFQ2Fj"
    "aGWUk5QpgZR9lCiMC2xhc3RfdXBkYXRllIwIZGF0ZXRpbWWUjAhkYXRldGltZZSTlEMKB+gBAQAA"
    "AAAAAJSFlFKUjAZldmVudHOUXZRoBYwFRXZlbnSUk5QpgZR9lCiMCGV2ZW50X2lklE6MBXRpdGxl"
    "lE6MCnN0YXJ0X3RpbWWUjBMyMDI0LTAxLTE1VDIwOjAwOjAwlIwIZW5kX3RpbWWUjBMyMDI0LTAx"
    "LTE1VDIzOjAwOjAwlIwIbG9jYXRpb26UTowDdXJslE6MC2Rlc2NyaXB0aW9ulIwAlHViYXVic3OM"
    "CXVzZXJfZGF0YZR9lIwIYm90X2RhdGGUfZSMGGxhc3RfYW5ub3VuY2VtZW50X3VwZGF0ZZR9lIwH"
    "b3V0Y29tZZSMA29sZJRzc4wNY29udmVyc2F0aW9uc5R9lIwNY2FsbGJhY2tfZGF0YZROdS4="
)


class TestEvent:
    def test_event_initialization(self):
        """Test Event model initialization"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
            event_id="123",
        )

        assert event.title == "Test Event"
        assert event.start_time == "2024-01-15T20:00:00"
        assert event.end_time == "2024-01-15T23:00:00"
        assert event.location == "Test Venue"
        assert event.url == "https://example.com/event"
        assert event.description == "Test description"
        assert event.event_id == "123"

    def test_event_without_event_id(self):
        """Test Event model initialization without event_id"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        assert event.event_id is None

    def test_event_str_representation(self):
        """Test Event string representation"""
        event = Event(
            title="Test Event",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Test Venue",
            url="https://example.com/event",
            description="Test description",
        )

        result = str(event)
        assert "15.01" in result
        assert "Test Event" in result
        assert "Test Venue" in result
        assert "https://example.com/event" in result

    def test_event_escapes_text_and_href(self):
        event = Event(
            title='<3 & "T"',
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="A > 'B'",
            url='https://ra.co/events/7?q="x"&p=1',
            description="",
        )

        url_text = "https://ra.co/events/7?q=&quot;x&quot;&amp;p=1"
        assert str(event) == (
            "<b>15.01</b> - &lt;3 &amp; &quot;T&quot; @ A &gt; &#x27;B&#x27; - "
            f'<a href="{url_text}">{url_text}</a>'
        )

    @pytest.mark.asyncio
    async def test_legacy_pickle_renders_null_fields(self, tmp_path):
        path = tmp_path / "bot_data"
        path.write_bytes(base64.b64decode(LEGACY_PICKLE))
        persistence = PicklePersistence(filepath=path)
        persistence.set_bot(ExtBot("123:offline"))

        cache = (await persistence.get_chat_data())[-1]["cache"]

        assert str(cache.events[0]) == '<b>15.01</b> -  @  - <a href=""></a>'
        assert set(vars(cache)) == {"last_update", "events"}

    async def test_json_cache_with_null_fields_renders_blanks(self, tmp_path):
        from persistence import JsonPersistence

        path = tmp_path / "bot_state.json"
        event = {
            "event_id": "7",
            "title": None,
            "start_time": "2024-01-15T20:00:00",
            "end_time": "2024-01-15T23:00:00",
            "location": None,
            "url": None,
            "description": "",
        }
        path.write_text(
            '{"schema_version":1,"bot_data":{},"chat_data":{"-1":{"cache":'
            '{"last_update":"2024-01-15T12:00:00+00:00","events":['
            + json.dumps(event)
            + ']}}},"user_data":{}}',
            encoding="ascii",
        )

        cache = (await JsonPersistence(path).get_chat_data())[-1]["cache"]

        assert str(cache.events[0]) == '<b>15.01</b> -  @  - <a href=""></a>'
        assert set(vars(cache)) == {"last_update", "events"}

    @pytest.mark.parametrize(
        ("field", "value"),
        [("title", 2026), ("location", 123), ("url", ["https://ra.co/events/7"])],
    )
    def test_legacy_non_string_field_renders_blank(self, field, value):
        event = Event(
            title="Night",
            start_time="2024-01-15T20:00:00",
            end_time="2024-01-15T23:00:00",
            location="Club",
            url="https://ra.co/events/7",
            description="",
        )
        setattr(event, field, value)

        rendered = str(pickle.loads(pickle.dumps(event)))

        shown = {"title": "Night", "location": "Club", "url": "https://ra.co/events/7"}
        shown[field] = ""
        assert rendered == (
            f"<b>15.01</b> - {shown['title']} @ {shown['location']} - "
            f'<a href="{shown["url"]}">{shown["url"]}</a>'
        )

    @pytest.mark.parametrize(
        ("start_time", "expected"),
        [
            ("2026-12-19T23:00:00", "19.12"),
            ("2026-03-29T00:30:00+01:00", "29.03"),
            ("2026-10-25T01:30:00+00:00", "25.10"),
            ("2026-10-25T23:30:00-07:00", "25.10"),
            ("2026-12-19T22:00:00Z", "19.12"),
            ("2026-12-19T23:00:00+0100", "19.12"),
            ("2026-12-19", "19.12"),
            ("2026-1-5T10:00:00", "05.01"),
        ],
        ids=[
            "naive",
            "dst-start-offset",
            "utc-offset",
            "negative-offset",
            "zulu",
            "compact-offset",
            "date-only",
            "unpadded",
        ],
    )
    def test_str_accepts_iso_variants(self, start_time, expected):
        assert str(_event(start_time)).startswith(f"<b>{expected}</b> - ")

    @pytest.mark.parametrize(
        "value",
        ["garbage", "", "2026-13-40T00:00:00", None, 123],
        ids=["garbage", "empty", "out-of-range", "none", "int"],
    )
    def test_str_degrades_on_bad_start_time(self, mocker, value):
        logger = mocker.patch.object(models, "logger")
        event = _event(
            value, title="A & B", location="<Club>", url="https://x/?a=1&b=2"
        )

        rendered = str(event)

        assert rendered.startswith("<b>--.--</b> - ")
        assert "A &amp; B" in rendered
        assert "&lt;Club&gt;" in rendered
        assert 'href="https://x/?a=1&amp;b=2"' in rendered
        logger.warning.assert_called_once_with(
            "Event has unparseable start_time (%s)", type(value).__name__
        )
        call = logger.warning.call_args
        if value not in (None, ""):
            assert all(str(value) not in str(arg) for arg in call.args)
            assert str(value) not in str(call.kwargs)

    def test_format_rave_message_survives_one_bad_event(self, mocker):
        from main import format_rave_message

        mocker.patch.object(models, "logger")
        events = [
            _event("2026-12-18T22:00:00", title="First"),
            _event("garbage", title="Middle"),
            _event("2026-12-20T22:00:00", title="Last"),
        ]

        message = format_rave_message(events)

        assert "First" in message and "Middle" in message and "Last" in message
        assert message.count("--.--") == 1

    def test_models_imports_without_settings(self):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import models, sys; "
                "assert 'settings' not in sys.modules and 'utils' not in sys.modules",
            ],
            cwd=BOT_DIR,
            env=_bare_env(),
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


class TestCache:
    def test_cache_initialization(self):
        """Test Cache model initialization"""
        now = datetime.datetime.now()
        events = []
        cache = Cache(now, events)

        assert cache.last_update == now
        assert cache.events == events

    def test_cache_update(self):
        """Test Cache update method"""
        old_time = datetime.datetime(
            2024,
            1,
            1,
            12,
            0,
            0,
            tzinfo=datetime.timezone.utc,
        )
        cache = Cache(old_time, [])

        new_events = [
            Event(
                title="Event 1",
                start_time="2024-01-15T20:00:00",
                end_time="2024-01-15T23:00:00",
                location="Venue 1",
                url="https://example.com/1",
                description="Description 1",
            )
        ]

        cache.update(new_events)

        assert cache.events == new_events
        assert cache.last_update > old_time
        assert cache.last_update.tzinfo is datetime.timezone.utc
