import base64
import datetime
import pytest
from telegram.ext import ExtBot, PicklePersistence
from models import Event, Cache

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
