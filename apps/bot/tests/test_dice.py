import asyncio
import errno
import socket
import threading
import time
import types

import bs4
import pytest
import requests
from requests.structures import CaseInsensitiveDict
from unittest.mock import AsyncMock, patch, MagicMock
import json

import dice
import events_calendar
from dice import process_dice_event

DICE_URL = "https://dice.fm/event/test"


class FakeResponse:
    is_redirect = requests.Response.is_redirect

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

    def test_utf8_location_is_encoded_once(self):
        # http.client hands header bytes over decoded as latin-1.
        raw_location = "/event/Caf\u00e9".encode("utf-8").decode("latin-1")
        hop = _redirect(raw_location)

        result, get = _fetch([hop, _page()])

        assert result == ("<html></html>", "https://dice.fm/event/Caf\u00e9")
        prepared = requests.Request("GET", _requested(get)[1]).prepare()
        assert prepared.url == "https://dice.fm/event/Caf%C3%A9"
        assert not hop.read_body and hop.closed

    @pytest.mark.parametrize("location", ["/event/Caf\u00e9", "/event/\u20ac"])
    @patch("dice.logger.error")
    def test_undecodable_location_is_rejected(self, error, location):
        hop = _redirect(location)

        result, get = _fetch([hop, _page()])

        assert result is None
        assert get.call_count == 1
        assert not hop.read_body and hop.closed
        assert error.call_args.args[0] == "Dice redirect rejected: Malformed Location"
        assert "/event" not in str(error.call_args_list)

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
            (
                b"caf\xc3\xa9 \xff",
                "text/html; charset=idna",
                "idna",
                "caf\u00e9 \ufffd",
            ),
            (
                b"caf\xc3\xa9 \xff",
                "text/html; charset=utf-8\x00bad",
                "utf-8\x00bad",
                "caf\u00e9 \ufffd",
            ),
        ],
        ids=["declared", "absent-latin1-guess", "no-header", "unknown", "idna", "nul"],
    )
    def test_charset(self, body, content_type, encoding, expected):
        result, _ = _fetch([_page(body, content_type, encoding=encoding)])

        assert result == (expected, DICE_URL)

    def test_valueless_charset_reads_as_utf8(self, serve):
        body = "Привет".encode("utf-8")
        server = serve(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset\r\n"
            b"Set-Cookie: seen=1\r\nContent-Length: %d\r\n"
            b"Connection: close\r\n\r\n%s" % (len(body), body),
            drip=b"",
        )

        assert dice.fetch_dice_event_html(server.url) == ("Привет", server.url)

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

    # A socket timeout set to the time left can beat the watchdog's timer.
    @pytest.mark.parametrize(
        "failure",
        [requests.exceptions.ConnectTimeout("x"), requests.exceptions.SSLError("x")],
        ids=["connect-timeout", "ssl-error"],
    )
    @patch("dice.logger.error")
    def test_failure_at_the_deadline_is_a_missed_deadline(self, error, failure):
        clock = FakeClock(0.0)

        def get(url, **kwargs):
            clock.now = 60.0
            raise failure

        with (
            patch("dice.time", clock),
            patch.object(dice._NoRedirectSession, "get", side_effect=get),
        ):
            assert dice.fetch_dice_event_html(DICE_URL) is None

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


class _DripServer:
    """Answers each request with `head`, then one more byte every 50 ms."""

    def __init__(self, head, drip=b"a"):
        self.head, self.drip = head, drip
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.05)
        port = self.listener.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/event/slow?code=secret"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(1.0)
                try:
                    conn.recv(65536)
                    conn.sendall(self.head)
                    while self.drip and not self.stop.wait(0.05):
                        conn.sendall(self.drip)
                except OSError:
                    pass

    def close(self):
        self.stop.set()
        self.thread.join(5)
        self.listener.close()


SLOW_HEADER = b"HTTP/1.1 200 OK\r\nX-Slow: "
SLOW_BODY = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
    b"Content-Length: 1000000\r\n\r\n<html>"
)
# With Connection: close or HTTP/1.0, http.client hands the socket to the
# response and clears conn.sock once the headers are read.
SLOW_CLOSE_BODY = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
    b"Content-Length: 1000000\r\nConnection: close\r\n\r\n<html>"
)
SLOW_UNSIZED_BODY = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n<html>"
)
SLOW_HTTP10_BODY = b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n\r\n<html>"
# A TLS handshake record announcing 16 KiB, then one byte at a time.
SLOW_TLS_HANDSHAKE = b"\x16\x03\x03\x40\x00"
SLOW_PROXY_CONNECT = b"HTTP/1.1 200 Connection established\r\nX-Slow: "
QUICK_PAGE = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
    b"Content-Length: 9\r\nConnection: close\r\n\r\n<p>ok</p>"
)
QUICK_UNSIZED_PAGE = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
    b"Connection: close\r\n\r\n<p>ok</p>"
)
QUICK_HTTP10_PAGE = (
    b"HTTP/1.0 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>ok</p>"
)


@pytest.fixture
def serve(monkeypatch):
    servers = []
    # Linux and macOS read lowercase no_proxy first.
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")
    monkeypatch.setattr(dice, "_validate_dice_url", lambda url: (url, None))

    def start(head, drip=b"a"):
        server = _DripServer(head, drip)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


@pytest.fixture
def short_deadline(monkeypatch):
    monkeypatch.setattr(dice, "FETCH_DEADLINE_SECONDS", 0.5)


@pytest.fixture
def watchdogs(monkeypatch):
    made = []

    class RecordingWatchdog(dice._Watchdog):
        def __init__(self, deadline):
            super().__init__(deadline)
            self.handles = []
            self.open_at_track = []
            made.append(self)

        def track(self, sock):
            self.open_at_track.append([h.fileno() != -1 for h in self.handles])
            super().track(sock)
            self.handles.append(self._sockets[-1])

    monkeypatch.setattr(dice, "_Watchdog", RecordingWatchdog)
    return made


def _assert_released(watchdogs):
    (watchdog,) = watchdogs
    assert not watchdog._timer.is_alive()
    assert watchdog.handles
    assert all(handle.fileno() == -1 for handle in watchdog.handles)


class TestDiceWatchdog:
    @staticmethod
    def _fetch_in_thread(url):
        result = {}
        worker = threading.Thread(
            target=lambda: result.update(page=dice.fetch_dice_event_html(url)),
            daemon=True,
        )
        started = time.monotonic()
        worker.start()
        worker.join(5)
        return worker, result, time.monotonic() - started

    def _assert_cut_off(self, url, watchdogs):
        with patch("dice.logger.error") as error:
            worker, result, elapsed = self._fetch_in_thread(url)
            assert not worker.is_alive()

        assert result == {"page": None}
        assert 0.4 <= elapsed < 2.5
        assert error.call_args.args[0] == "Dice fetch deadline exceeded"
        assert "secret" not in str(error.call_args_list)
        _assert_released(watchdogs)

    @pytest.mark.parametrize(
        "head",
        [SLOW_HEADER, SLOW_BODY, SLOW_CLOSE_BODY, SLOW_UNSIZED_BODY, SLOW_HTTP10_BODY],
        ids=["slow-header", "slow-body", "close-body", "unsized-body", "http10-body"],
    )
    @pytest.mark.usefixtures("short_deadline")
    def test_dripping_response_is_cut_off_at_the_deadline(self, serve, watchdogs, head):
        server = serve(head)

        self._assert_cut_off(server.url, watchdogs)

    # CPython bounds a whole TLS handshake by the connect timeout, which never
    # exceeds the time left; the watchdog is a second guard here.
    @pytest.mark.usefixtures("short_deadline")
    def test_dripping_tls_handshake_is_cut_off(self, serve, watchdogs):
        server = serve(SLOW_TLS_HANDSHAKE, drip=b"\x00")

        self._assert_cut_off(server.url.replace("http://", "https://"), watchdogs)

    @pytest.mark.usefixtures("short_deadline")
    def test_dripping_proxy_connect_is_cut_off(self, serve, watchdogs, monkeypatch):
        server = serve(SLOW_PROXY_CONNECT)
        proxy = server.url.split("/event/")[0]
        for name in ("HTTPS_PROXY", "https_proxy"):
            monkeypatch.setenv(name, proxy)

        self._assert_cut_off("https://dice.example/event/slow?code=secret", watchdogs)

    @pytest.mark.parametrize(
        "head",
        [QUICK_PAGE, QUICK_UNSIZED_PAGE, QUICK_HTTP10_PAGE],
        ids=["close", "unsized", "http10"],
    )
    def test_quick_page_is_unaffected_and_timer_cancelled(self, serve, watchdogs, head):
        server = serve(head, drip=b"")

        worker, result, _ = self._fetch_in_thread(server.url)

        assert not worker.is_alive()
        assert result == {"page": ("<p>ok</p>", server.url)}
        assert not watchdogs[0].expired
        _assert_released(watchdogs)

    def test_redirect_hop_handles_are_released_before_the_next_hop(
        self, serve, watchdogs
    ):
        final = serve(QUICK_PAGE, drip=b"")
        first = serve(
            b"HTTP/1.1 302 Found\r\nLocation: %s\r\nContent-Length: 0\r\n\r\n"
            % final.url.encode(),
            drip=b"",
        )

        assert dice.fetch_dice_event_html(first.url) == ("<p>ok</p>", final.url)
        assert watchdogs[0].open_at_track == [[], [False]]
        _assert_released(watchdogs)

    @pytest.mark.parametrize("scheme", ["http", "https"])
    def test_socket_the_watchdog_cannot_hold_is_never_used(
        self, serve, watchdogs, monkeypatch, scheme
    ):
        server = serve(QUICK_PAGE, drip=b"")
        refused = []

        def dup(sock):
            refused.append(sock)
            raise OSError(errno.EMFILE, "Too many open files")

        monkeypatch.setattr(socket.socket, "dup", dup)
        with patch("dice.logger.error") as error:
            result = dice.fetch_dice_event_html(
                server.url.replace("http://", f"{scheme}://")
            )

        assert result is None
        assert [sock.fileno() for sock in refused] == [-1]
        assert error.call_args.args[0] == (
            "Failed to retrieve Dice page: ConnectionError"
        )
        assert watchdogs[0].handles == []
        assert not watchdogs[0]._timer.is_alive()

    def test_body_ended_by_the_watchdog_is_not_a_page(self):
        response = FakeResponse(200, chunks=[b"<html>"])
        watchdog = types.SimpleNamespace(expired=True)

        with patch("dice.logger.error") as error:
            body = dice._read_body(response, time.monotonic() + 60, watchdog)

        assert body is None
        assert error.call_args.args[0] == "Dice fetch deadline exceeded"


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
            ("2026-12-12T23:00:00Z", "2026-12-12T23:00:00+00:00"),
            ("2026-07-12T23:00:00+00:00", "2026-07-13T00:00:00+01:00"),
            ("2026-07-12T23:00:00+0000", "2026-07-13T00:00:00+01:00"),
            ("2026-07-12T22:00:00.123456Z", "2026-07-12T23:00:00+01:00"),
            ("2026-07-12T20:00:00-02:00", "2026-07-12T23:00:00+01:00"),
            ("2026-07-12T23:00:00", "2026-07-12T23:00:00"),
        ],
    )
    @pytest.mark.parametrize(
        ("field", "attribute"), [("startDate", "start_time"), ("endDate", "end_time")]
    )
    def test_dates_in_calendar_time(self, field, attribute, value, expected):
        event = _parse(_ld_event(**{field: value}))

        assert getattr(event, attribute) == expected

    @patch("events_calendar.requests.post")
    @patch("events_calendar.requests.get")
    def test_fall_back_night_reaches_teamup_unambiguous(self, get, post):
        event = _parse(
            _ld_event(startDate="2026-10-25T00:45:00Z", endDate="2026-10-25T01:15:00Z")
        )
        get.return_value.json.return_value = {"events": []}
        post.return_value.status_code = 201

        assert events_calendar.search_event(event).status == "not_found"
        assert events_calendar.create_calendar_event(event) is True

        assert "startDate=2026-10-25&" in get.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        assert (payload["start_dt"], payload["end_dt"], payload["tz"]) == (
            "2026-10-25T01:45:00+01:00",
            "2026-10-25T01:15:00+00:00",
            "Europe/London",
        )

    @pytest.mark.parametrize("zone", ["Not/AZone", "../etc", "", None])
    @pytest.mark.parametrize(
        "start", ["2026-12-12T20:00:00", "2026-12-12T20:00:00+00:00"]
    )
    @patch("dice.logger.error")
    def test_invalid_timezone(self, error, start, zone):
        with patch.object(dice.CalendarConfiguration, "timezone", zone):
            assert _parse(_ld_event(startDate=start)) is None

        assert error.call_args.args[0] == "Invalid calendar timezone"

    @patch("dice.logger.error")
    def test_rejected_markup_returns_none(self, error):
        rejected = bs4.ParserRejectedMarkup("private-marker")

        with patch("dice.BeautifulSoup", side_effect=rejected):
            assert _parse(_ld_event()) is None

        assert error.call_args.args[0] == "Dice page could not be parsed"
        assert "private-marker" not in str(error.call_args_list)

    @pytest.mark.parametrize("field", ["startDate", "endDate"])
    def test_conversion_overflow_skips_candidate(self, field):
        overflow = _ld_event(**{field: "9999-12-31T23:59:59-12:00"})

        with patch.object(dice.CalendarConfiguration, "timezone", "UTC"):
            assert _parse(overflow) is None
            assert _parse(overflow, _ld_event(name="Later")).title == "Later"


class TestProcessDiceEvent:
    @pytest.fixture(autouse=True)
    def london(self):
        with patch.object(dice.CalendarConfiguration, "timezone", "Europe/London"):
            yield

    @pytest.mark.asyncio
    async def test_redirect_to_slug_then_json_ld(self):
        page = _ld_html(
            _ld_event(
                startDate="2026-07-12T23:00:00+00:00",
                endDate="2026-07-13T03:00:00+00:00",
            )
        )
        responses = [_redirect("/event/night"), _page(page.encode())]

        with patch.object(dice._NoRedirectSession, "get", side_effect=responses) as get:
            event = await process_dice_event("https://dice.fm/event/abc123")

        assert (event.title, event.start_time, event.url) == (
            "Night",
            "2026-07-13T00:00:00+01:00",
            "https://dice.fm/event/night",
        )
        assert _requested(get) == [
            "https://dice.fm/event/abc123",
            "https://dice.fm/event/night",
        ]

    @pytest.mark.asyncio
    async def test_failed_fetch_skips_parser(self):
        with (
            patch("dice.fetch_dice_event_html", return_value=None) as fetch,
            patch("dice.parse_dice_json_ld") as parse,
        ):
            assert await process_dice_event(DICE_URL) is None

        fetch.assert_called_once_with(DICE_URL)
        parse.assert_not_called()

    @pytest.mark.parametrize("html", ["", "<html></html>"])
    @pytest.mark.asyncio
    async def test_unusable_page_returns_none(self, html):
        with patch("dice.fetch_dice_event_html", return_value=(html, DICE_URL)):
            assert await process_dice_event(DICE_URL) is None

    @pytest.mark.asyncio
    async def test_one_worker_submission(self):
        html = _ld_html(_ld_event())
        spy = AsyncMock(wraps=asyncio.to_thread)

        with (
            patch("dice.fetch_dice_event_html", return_value=(html, DICE_URL)),
            patch("dice.asyncio.to_thread", spy),
        ):
            event = await process_dice_event(DICE_URL)

        spy.assert_awaited_once_with(dice._fetch_and_parse_dice_event, DICE_URL)
        assert event.title == "Night"

    @pytest.mark.asyncio
    async def test_caller_stops_waiting_at_the_deadline(self):
        release = threading.Event()

        def stuck(url):
            release.wait(5)
            return MagicMock()

        try:
            with (
                patch.object(dice, "FETCH_DEADLINE_SECONDS", 0.2),
                patch("dice._fetch_and_parse_dice_event", side_effect=stuck),
                patch("dice.logger.warning") as warning,
            ):
                started = time.monotonic()
                event = await process_dice_event(DICE_URL + "?code=secret")
                elapsed = time.monotonic() - started
        finally:
            release.set()

        assert event is None
        assert 0.15 <= elapsed < 1.0
        assert warning.call_args.args[0] == "Dice event processing timed out"
        assert "secret" not in str(warning.call_args_list)

    @pytest.mark.asyncio
    async def test_fetch_and_parse_allow_heartbeat(self):
        loop = asyncio.get_running_loop()
        loop_tid = threading.get_ident()
        phases = {
            name: (asyncio.Event(), threading.Event()) for name in ("fetch", "parse")
        }
        tids, released = {}, []
        real_soup = dice.BeautifulSoup
        html = _ld_html(_ld_event(startDate="2026-07-12T23:00:00Z"))

        def block(name):
            entered, release = phases[name]
            tids[name] = threading.get_ident()
            loop.call_soon_threadsafe(entered.set)
            released.append((name, release.wait(timeout=2.0)))

        def fetch(url):
            block("fetch")
            return html, "https://dice.fm/event/night"

        def soup(*args, **kwargs):
            block("parse")
            return real_soup(*args, **kwargs)

        async def heartbeat():
            for name in ("fetch", "parse"):
                entered, release = phases[name]
                await asyncio.wait_for(entered.wait(), 3)
                release.set()

        try:
            with (
                patch("dice.fetch_dice_event_html", side_effect=fetch),
                patch("dice.BeautifulSoup", side_effect=soup),
            ):
                event, _ = await asyncio.wait_for(
                    asyncio.gather(process_dice_event(DICE_URL), heartbeat()), 5
                )
        finally:
            for _, release in phases.values():
                release.set()

        assert released == [("fetch", True), ("parse", True)]
        assert tids["fetch"] == tids["parse"] != loop_tid
        assert (event.title, event.start_time, event.url) == (
            "Night",
            "2026-07-13T00:00:00+01:00",
            "https://dice.fm/event/night",
        )
