import asyncio
import threading

import pytest
import requests
from requests.structures import CaseInsensitiveDict
from unittest.mock import patch, MagicMock
import json

import dice
from dice import get_dice_event_id, process_dice_event, get_event_details

DICE_URL = "https://dice.fm/event/test"
VALID_DICE_DETAILS = {
    "name": "Test Event",
    "description": "Test description",
    "start_date": "2024-01-15T20:00:00",
    "end_date": "2024-01-15T23:00:00",
    "venue_address": "Test Venue",
}


class FakeResponse:
    def __init__(self, status=200, chunks=(), headers=None, encoding=None):
        self.status_code = status
        self.headers = CaseInsensitiveDict(headers or {})
        self.encoding = encoding
        self._chunks = chunks
        self.chunk_size = None
        self.read_body = False
        self.closed = False

    def iter_content(self, chunk_size=1, decode_unicode=False):
        self.read_body = True
        self.chunk_size = chunk_size
        yield from self._chunks

    @property
    def content(self):
        self.read_body = True
        return b"".join(self._chunks)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.closed = True
        return False


def _redirect(location, status=308):
    headers = {} if location is None else {"Location": location}
    return FakeResponse(status, headers=headers)


def _page(body=b"<html></html>", content_type="text/html; charset=utf-8", **kw):
    headers = {"Content-Type": content_type} if content_type else {}
    return FakeResponse(200, chunks=[body], headers=headers, **kw)


class FakeClock:
    def __init__(self, now=0.0):
        self.now = now

    def monotonic(self):
        return self.now


def _fetch(responses, url=DICE_URL):
    with patch.object(
        dice._NoRedirectSession, "get", side_effect=list(responses)
    ) as get:
        return dice.fetch_dice_event_html(url), get


def _requested(get):
    return [c.args[0] for c in get.call_args_list]


def _real_redirect(request, **kwargs):
    response = requests.Response()
    response.status_code = 308
    response.headers["Location"] = "https://dice.fm/event/slug"
    response.url = request.url
    response.request = request
    response.raw = MagicMock()
    response.raw.stream.return_value = iter([b"x"])
    return response


class TestDiceTransport:
    @pytest.mark.parametrize(
        ("url", "final"),
        [
            ("https://dice.fm/event/x?code=1", "https://dice.fm/event/x?code=1"),
            ("https://WWW.dice.fm/event/x", "https://www.dice.fm/event/x"),
        ],
    )
    def test_valid_initial_url(self, url, final):
        page = _page(b"<p>ok</p>")

        result, get = _fetch([page], url)

        assert result == ("<p>ok</p>", final)
        assert _requested(get) == [final]
        kwargs = get.call_args.kwargs
        assert kwargs["headers"] == dice.HEADERS
        assert kwargs["allow_redirects"] is False and kwargs["stream"] is True
        assert page.chunk_size == 65536 and page.closed

    def test_headers_keep_existing_browser_identity(self):
        assert dice.HEADERS == {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:106.0) "
                "Gecko/20100101 Firefox/106.0"
            ),
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.5",
        }

    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.com/event/x",
            "http://dice.fm/event/x",
            "https://dice.fm:8443/event/x",
            "https://u:p@dice.fm/event/x",
            "https://sub.dice.fm/event/x",
            None,
        ],
    )
    def test_invalid_initial_url_makes_no_request(self, url):
        result, get = _fetch([], url)

        assert result is None
        get.assert_not_called()

    @pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
    def test_follows_each_redirect_status(self, status):
        hop = _redirect("/event/slug", status)

        result, get = _fetch([hop, _page()])

        assert result == ("<html></html>", "https://dice.fm/event/slug")
        assert _requested(get) == [DICE_URL, "https://dice.fm/event/slug"]
        assert not hop.read_body and hop.closed

    def test_allowed_www_hop(self):
        result, get = _fetch([_redirect("https://www.dice.fm/event/slug?x=1"), _page()])

        assert result == ("<html></html>", "https://www.dice.fm/event/slug?x=1")

    def test_five_redirects_then_page(self):
        hops = [_redirect(f"/event/hop{i}") for i in range(5)]

        result, get = _fetch(hops + [_page()])

        assert result == ("<html></html>", "https://dice.fm/event/hop4")
        assert get.call_count == 6
        assert not any(hop.read_body for hop in hops)

    @patch("dice.logger.error")
    def test_six_redirects_stop(self, error):
        hops = [_redirect(f"/event/hop{i}") for i in range(6)]

        result, get = _fetch(hops)

        assert result is None
        assert get.call_count == 6
        assert error.call_args.args[0] == "Too many Dice redirects"

    @pytest.mark.parametrize(
        "location",
        [
            None,
            "",
            "https://evil.com/event/x",
            "//evil.com/event/x",
            "http://dice.fm/event/x",
            "https://dice.fm:8443/event/x",
            "https://u:p@dice.fm/event/x",
            "http://[::1",
        ],
    )
    @patch("dice.logger.error")
    def test_rejected_redirect(self, error, location):
        hop = _redirect(location)

        result, get = _fetch([hop, _page()])

        assert result is None
        assert get.call_count == 1
        assert not hop.read_body and hop.closed
        logged = " ".join(str(c.args[0]) for c in error.call_args_list)
        assert logged.startswith("Dice redirect rejected: ")
        assert "evil" not in logged and "8443" not in logged and "::1" not in logged

    @pytest.mark.parametrize("status", [403, 500])
    @patch("dice.logger.error")
    def test_error_status(self, error, status):
        page = FakeResponse(status, chunks=[b"denied"])

        result, _ = _fetch([page])

        assert result is None
        assert not page.read_body and page.closed
        assert error.call_args.args[0] == f"Failed to retrieve Dice page: HTTP {status}"

    @patch("dice.logger.info")
    @patch("dice.logger.error")
    def test_request_exception_logs_class_only(self, error, info):
        url = "https://dice.fm/event/x?code=secret#frag"
        failure = requests.exceptions.ConnectionError(
            "private-marker https://evil.com/next"
        )

        result, _ = _fetch([failure], url)

        assert result is None
        assert error.call_args.args[0] == (
            "Failed to retrieve Dice page: ConnectionError"
        )
        logged = " ".join(
            str(c.args[0]) for c in error.call_args_list + info.call_args_list
        )
        assert "Retrieving the URL: https://dice.fm/event/x" in logged
        for hidden in ("private-marker", "code=secret", "frag", "evil"):
            assert hidden not in logged

    @pytest.mark.parametrize("extra", [0, 1])
    def test_body_cap(self, extra):
        chunks = [b"a" * 65536] * 80 + ([b"a"] if extra else [])
        page = FakeResponse(
            200,
            chunks=chunks,
            headers={"Content-Type": "text/html", "Content-Length": "10"},
        )

        result, _ = _fetch([page])

        if extra:
            assert result is None
        else:
            assert len(result[0]) == dice.MAX_RESPONSE_BYTES == 5 * 1024 * 1024

    @pytest.mark.parametrize(
        ("body", "content_type", "encoding", "expected"),
        [
            (
                "Привет".encode("cp1251"),
                "text/html; charset=windows-1251",
                "windows-1251",
                "Привет",
            ),
            ("Привет".encode("utf-8"), "text/html", "ISO-8859-1", "Привет"),
            ("Привет".encode("utf-8"), None, None, "Привет"),
            (
                b"caf\xc3\xa9 \xff",
                "text/html; charset=x-unknown",
                "x-unknown",
                "caf\u00e9 \ufffd",
            ),
        ],
        ids=["declared", "absent-latin1-guess", "no-header", "unknown"],
    )
    def test_charset(self, body, content_type, encoding, expected):
        result, _ = _fetch([_page(body, content_type, encoding=encoding)])

        assert result == (expected, DICE_URL)

    def test_timeouts_track_remaining_deadline(self):
        clock = FakeClock(100.0)
        responses = [_redirect("/event/slug"), _page()]
        timeouts = []

        def get(url, **kwargs):
            timeouts.append(kwargs["timeout"])
            clock.now = 156.0
            return responses.pop(0)

        with (
            patch("dice.time", clock),
            patch.object(dice._NoRedirectSession, "get", side_effect=get),
        ):
            result = dice.fetch_dice_event_html(DICE_URL)

        assert result == ("<html></html>", "https://dice.fm/event/slug")
        assert timeouts == [(10, 60), (4, 4)]

    @patch("dice.logger.error")
    def test_deadline_before_hop_makes_no_request(self, error):
        clock = FakeClock(0.0)

        def get(url, **kwargs):
            clock.now = 60.0
            return _redirect("/event/slug")

        with (
            patch("dice.time", clock),
            patch.object(dice._NoRedirectSession, "get", side_effect=get) as mock,
        ):
            assert dice.fetch_dice_event_html(DICE_URL) is None

        assert mock.call_count == 1
        assert error.call_args.args[0] == "Dice fetch deadline exceeded"

    def test_deadline_between_chunks(self):
        clock = FakeClock(0.0)

        def chunks():
            yield b"<html>"
            clock.now = 61.0
            yield b"</html>"

        with patch("dice.time", clock):
            result, _ = _fetch([FakeResponse(200, chunks=chunks())])

        assert result is None

    @pytest.mark.parametrize("good_chunks", [0, 1])
    def test_deadline_at_stream_eof(self, good_chunks):
        clock = FakeClock(0.0)

        def chunks():
            clock.now = 59.0
            if good_chunks:
                yield b"<html></html>"
            clock.now = 61.0

        with patch("dice.time", clock):
            result, _ = _fetch([FakeResponse(200, chunks=chunks())])

        assert result is None

    def test_no_redirect_session_leaves_redirect_body_unread(self):
        with patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=_real_redirect
        ):
            with dice._NoRedirectSession() as session:
                response = session.get(DICE_URL, allow_redirects=False, stream=True)

        assert response.status_code == 308
        response.raw.stream.assert_not_called()
        assert not response._content_consumed

    def test_plain_session_control_consumes_redirect_body(self):
        with patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=_real_redirect
        ):
            with requests.Session() as session:
                response = session.get(DICE_URL, allow_redirects=False, stream=True)

        response.raw.stream.assert_called()
        assert response._content_consumed

    def test_resolve_redirects_yields_nothing(self):
        with patch.object(
            requests.adapters.HTTPAdapter, "send", side_effect=_real_redirect
        ):
            with dice._NoRedirectSession() as session:
                response = session.get(DICE_URL, allow_redirects=False, stream=True)
                assert list(session.resolve_redirects(response, response.request)) == []

        response.raw.stream.assert_not_called()


DROP = object()
PAGE_URL = "https://www.dice.fm/event/slug;p?code=x#s"


def _ld_html(*blocks):
    scripts = "".join(
        '<script type="application/ld+json">'
        + (block if isinstance(block, str) else json.dumps(block))
        + "</script>"
        for block in blocks
    )
    return f"<html><head>{scripts}</head><body></body></html>"


def _ld_event(**fields):
    node = {
        "@type": "MusicEvent",
        "name": "Night",
        "startDate": "2026-12-12T20:00:00",
        "endDate": "2026-12-12T23:00:00",
        "description": "Desc",
        "location": {
            "@type": "Place",
            "name": "MOTH Club",
            "address": {"streetAddress": "Valette St"},
        },
    }
    node.update(fields)
    return {key: value for key, value in node.items() if value is not DROP}


def _parse(*blocks, url=PAGE_URL):
    return dice.parse_dice_json_ld(_ld_html(*blocks), url)


class TestParseDiceJsonLd:
    @pytest.fixture(autouse=True)
    def london(self):
        with patch.object(dice.CalendarConfiguration, "timezone", "Europe/London"):
            yield

    def test_first_usable_event_fields(self):
        event = _parse("{not json", [{"@type": "Organization"}, _ld_event()])

        assert (
            event.title,
            event.description,
            event.location,
            event.start_time,
            event.end_time,
            event.url,
            event.event_id,
        ) == (
            "Night",
            "Desc",
            "MOTH Club",
            "2026-12-12T20:00:00",
            "2026-12-12T23:00:00",
            "https://www.dice.fm/event/slug",
            None,
        )

    @pytest.mark.parametrize(
        "event_type", ["Event", "MusicEvent", ["Thing", "MusicEvent"], ["Event"]]
    )
    def test_event_types(self, event_type):
        assert _parse(_ld_event(**{"@type": event_type})).title == "Night"

    @pytest.mark.parametrize(
        "event_type", ["Organization", ["Thing"], "musicevent", 5, DROP]
    )
    def test_wrong_type_is_ignored(self, event_type):
        assert _parse(_ld_event(**{"@type": event_type})) is None

    def test_usable_parent_wins_over_graph_child(self):
        parent = _ld_event(name="Parent", **{"@graph": [_ld_event(name="Child")]})

        assert _parse(parent).title == "Parent"

    def test_graph_child_wins_when_parent_unusable(self):
        parent = _ld_event(name="", **{"@graph": [_ld_event(name="Child")]})

        assert _parse(parent).title == "Child"

    def test_graph_wrapper_without_type(self):
        wrapper = {"@context": "https://schema.org", "@graph": [_ld_event()]}

        assert _parse(wrapper).title == "Night"

    def test_document_order_is_depth_first(self):
        first = _ld_event(name="", **{"@graph": [[_ld_event(name="Nested")]]})

        assert _parse([first, _ld_event(name="Sibling")]).title == "Nested"

    def test_deeply_nested_json_is_skipped(self):
        depth = 100_000
        deep = "[" * depth + "]" * depth

        assert _parse(deep, _ld_event(name="Later")).title == "Later"

    @pytest.mark.parametrize("field", ["name", "startDate", "endDate"])
    @pytest.mark.parametrize("value", ["", None, 5, ["x"], DROP])
    def test_unusable_field_skips_to_later_candidate(self, field, value):
        bad = _ld_event(**{field: value})

        assert _parse(bad) is None
        assert _parse(bad, _ld_event(name="Later")).title == "Later"

    @pytest.mark.parametrize("field", ["startDate", "endDate"])
    def test_impossible_date_skips_to_later_candidate(self, field):
        bad = _ld_event(**{field: "2026-02-30T20:00:00"})

        assert _parse(bad) is None
        assert _parse([bad, _ld_event(name="Later")]).title == "Later"

    @pytest.mark.parametrize(
        "html",
        [
            "",
            "<html></html>",
            '<script type="application/ld+json"></script>',
            '<script type="application/ld+json">{oops</script>',
            '<script type="application/json">{"@type": "Event"}</script>',
        ],
    )
    def test_no_event(self, html):
        assert dice.parse_dice_json_ld(html, PAGE_URL) is None

    @pytest.mark.parametrize(
        ("location", "expected"),
        [
            ("Venue String", "Venue String"),
            ({"name": "Hall", "address": {"streetAddress": "1 St"}}, "Hall"),
            ({"name": "", "address": {"streetAddress": "1 St"}}, "1 St"),
            ({"address": {"streetAddress": "1 St"}}, "1 St"),
            ({"name": 5, "address": "2 Road"}, "2 Road"),
            ({"name": 5, "address": {"streetAddress": 7}}, ""),
            ({"name": None, "address": 5}, ""),
            ({}, ""),
            (5, ""),
            (DROP, ""),
        ],
    )
    def test_location(self, location, expected):
        assert _parse(_ld_event(location=location)).location == expected

    @pytest.mark.parametrize("description", [5, None, ["x"], DROP])
    def test_non_string_description_is_blank(self, description):
        assert _parse(_ld_event(description=description)).description == ""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("2026-12-12T23:00:00Z", "2026-12-12T23:00:00"),
            ("2026-07-12T23:00:00+00:00", "2026-07-13T00:00:00"),
            ("2026-07-12T23:00:00+0000", "2026-07-13T00:00:00"),
            ("2026-07-12T22:00:00.123456Z", "2026-07-12T23:00:00"),
            ("2026-07-12T23:00:00", "2026-07-12T23:00:00"),
        ],
    )
    @pytest.mark.parametrize(
        ("field", "attribute"), [("startDate", "start_time"), ("endDate", "end_time")]
    )
    def test_dates_in_calendar_time(self, field, attribute, value, expected):
        event = _parse(_ld_event(**{field: value}))

        assert getattr(event, attribute) == expected

    @pytest.mark.parametrize("zone", ["Not/AZone", "../etc", ""])
    @pytest.mark.parametrize(
        "start", ["2026-12-12T20:00:00", "2026-12-12T20:00:00+00:00"]
    )
    @patch("dice.logger.error")
    def test_invalid_timezone(self, error, start, zone):
        with patch.object(dice.CalendarConfiguration, "timezone", zone):
            assert _parse(_ld_event(startDate=start)) is None

        assert error.call_args.args[0] == "Invalid calendar timezone"

    @pytest.mark.parametrize("field", ["startDate", "endDate"])
    def test_conversion_overflow_skips_candidate(self, field):
        overflow = _ld_event(**{field: "9999-12-31T23:59:59-12:00"})

        with patch.object(dice.CalendarConfiguration, "timezone", "UTC"):
            assert _parse(overflow) is None
            assert _parse(overflow, _ld_event(name="Later")).title == "Later"


class TestGetDiceEventId:
    @patch("dice.urllib.request.urlopen")
    def test_get_dice_event_id_success(self, mock_urlopen):
        """Test successful dice event ID extraction"""
        html_content = b"""
        <html>
            <head>
                <meta property="product:retailer_item_id" content="12345" />
            </head>
        </html>
        """

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = html_content
        mock_urlopen.return_value = mock_response

        result = get_dice_event_id("https://dice.fm/event/test")

        assert result == "12345"

    @patch("dice.urllib.request.urlopen")
    def test_get_dice_event_id_no_meta_tag(self, mock_urlopen):
        """Test dice event ID extraction when meta tag is missing"""
        html_content = b"<html><head></head></html>"

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = html_content
        mock_urlopen.return_value = mock_response

        result = get_dice_event_id("https://dice.fm/event/test")

        assert result is None

    @patch("dice.urllib.request.urlopen")
    def test_get_dice_event_id_http_error(self, mock_urlopen):
        """Test dice event ID extraction with HTTP error"""
        mock_response = MagicMock()
        mock_response.status = 404
        mock_response.read.return_value = b""
        mock_urlopen.return_value = mock_response

        result = get_dice_event_id("https://dice.fm/event/test")

        assert result is None


class TestGetEventDetails:
    @patch("dice.urllib.request.urlopen")
    def test_get_event_details_success(self, mock_urlopen):
        """Test successful event details retrieval"""
        event_data = {
            "about": {"description": "Test description"},
            "name": "Test Event",
            "dates": {
                "event_start_date": "2024-01-15T20:00:00+0000",
                "event_end_date": "2024-01-15T23:00:00+0000",
            },
            "venues": [{"address": "Test Venue Address"}],
        }

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = json.dumps(event_data).encode()
        mock_urlopen.return_value = mock_response

        result = get_event_details("12345")

        assert result["name"] == "Test Event"
        assert result["description"] == "Test description"
        assert result["venue_address"] == "Test Venue Address"

    @patch("dice.urllib.request.urlopen")
    def test_get_event_details_http_error(self, mock_urlopen):
        """Test event details retrieval with HTTP error"""
        mock_response = MagicMock()
        mock_response.status = 404
        mock_urlopen.return_value = mock_response

        result = get_event_details("12345")

        assert result is None


class TestProcessDiceEvent:
    @pytest.mark.parametrize("blocking", ["id", "details"])
    @pytest.mark.asyncio
    async def test_dice_getter_allows_heartbeat(self, blocking):
        loop = asyncio.get_running_loop()
        loop_id = threading.get_ident()
        entered, release = asyncio.Event(), threading.Event()
        calls, threads, outcome = [], {}, []

        def fake(name, result):
            def getter(arg):
                calls.append((name, arg))
                threads[name] = threading.get_ident()
                if name == blocking:
                    loop.call_soon_threadsafe(entered.set)
                    outcome.append(release.wait(timeout=2.0))
                return result

            return getter

        async def heartbeat():
            await asyncio.wait_for(entered.wait(), 3)
            release.set()

        try:
            with (
                patch("dice.get_dice_event_id", side_effect=fake("id", "12345")),
                patch(
                    "dice.get_event_details",
                    side_effect=fake("details", VALID_DICE_DETAILS),
                ),
            ):
                event, _ = await asyncio.wait_for(
                    asyncio.gather(process_dice_event(DICE_URL), heartbeat()), 5
                )
        finally:
            release.set()

        assert calls == [("id", DICE_URL), ("details", "12345")]
        assert threads[blocking] != loop_id
        assert outcome == [True]
        assert event.title == "Test Event"
        assert event.url == DICE_URL
        assert event.description == "Test description"
        assert event.start_time == "2024-01-15T20:00:00"
        assert event.end_time == "2024-01-15T23:00:00"
        assert event.location == "Test Venue"

    @pytest.mark.asyncio
    async def test_process_dice_event_success(self):
        """Test successful dice event processing"""
        url = "https://dice.fm/event/test"

        with (
            patch("dice.get_dice_event_id") as mock_get_id,
            patch("dice.get_event_details") as mock_get_details,
        ):

            mock_get_id.return_value = "12345"
            mock_get_details.return_value = {
                "name": "Test Event",
                "description": "Test description",
                "start_date": "2024-01-15T20:00:00",
                "end_date": "2024-01-15T23:00:00",
                "venue_address": "Test Venue",
            }

            event = await process_dice_event(url)

            assert event is not None
            assert event.title == "Test Event"
            assert event.description == "Test description"
            assert event.location == "Test Venue"
            assert event.url == url

    @pytest.mark.asyncio
    async def test_process_dice_event_no_event_id(self):
        """Test dice event processing when event ID cannot be extracted"""
        url = "https://dice.fm/event/test"

        with patch("dice.get_dice_event_id") as mock_get_id:
            mock_get_id.return_value = None

            event = await process_dice_event(url)

            assert event is None

    @pytest.mark.asyncio
    async def test_process_dice_event_no_details(self):
        """Test dice event processing when details cannot be retrieved"""
        url = "https://dice.fm/event/test"

        with (
            patch("dice.get_dice_event_id") as mock_get_id,
            patch("dice.get_event_details") as mock_get_details,
        ):

            mock_get_id.return_value = "12345"
            mock_get_details.return_value = None

            event = await process_dice_event(url)

            assert event is None
