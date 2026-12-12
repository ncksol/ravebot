import asyncio
import datetime
import json
import socket
import threading
import time
from collections.abc import Iterator
from urllib.parse import urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from bs4 import BeautifulSoup, ParserRejectedMarkup
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers

from settings import CalendarConfiguration
from utils import (
    logger,
    redact_url_for_log,
    validate_and_sanitize_url,
)
from models import Event

ALLOWED_DICE_DOMAINS = ["dice.fm", "www.dice.fm"]
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
FETCH_DEADLINE_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 10.0
CHUNK_SIZE = 65536
HEADERS = {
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


class _NoRedirectSession(requests.Session):
    # requests prepares Response.next even with allow_redirects=False, and
    # doing so reads the redirect body. Yielding nothing skips that work.
    def resolve_redirects(
        self, *args, **kwargs
    ) -> Iterator[requests.Response | requests.PreparedRequest]:
        return iter(())


def _shutdown_socket(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Watchdog:
    """Shuts down a fetch's sockets when its wall-clock deadline passes.

    requests' read timeout only bounds each recv, so a server that drips one
    byte at a time could otherwise hold the worker thread indefinitely.

    Each TCP socket is tracked the moment it connects, through a duplicate
    descriptor the watchdog owns. Shutting that down ends the connection under
    every layer built on it: a proxy CONNECT, TLS (which detaches the original
    socket object) and a body http.client has handed to the response (which
    clears conn.sock). A socket that can't be duplicated is closed unused.

    DNS lookup (getaddrinfo) and the TCP connect come before there is a socket
    to shut down. No socket timeout bounds DNS, and the connect timeout bounds
    only the TCP connect to each address; process_dice_event's wait_for bounds
    the handler regardless.
    """

    def __init__(self, deadline: float):
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self.expired = False
        self._timer = threading.Timer(
            max(0.0, deadline - time.monotonic()), self._expire
        )
        self._timer.daemon = True

    def track(self, sock: socket.socket) -> None:
        # Raises OSError, e.g. when out of descriptors: the original object is
        # no substitute, as TLS detaches it.
        handle = sock.dup()
        with self._lock:
            self._sockets.append(handle)
            if self.expired:
                _shutdown_socket(handle)

    def release(self) -> None:
        """Closes the handles on connections that are no longer in use."""
        with self._lock:
            for sock in self._sockets:
                try:
                    sock.close()
                except OSError:
                    pass
            self._sockets.clear()

    def _expire(self) -> None:
        with self._lock:
            self.expired = True
            for sock in self._sockets:
                _shutdown_socket(sock)

    def watch(self, pool) -> None:
        base = pool.ConnectionCls
        if getattr(base, "_dice_watchdog", None) is self:
            return
        watchdog = self

        class WatchedConnection(base):
            _dice_watchdog = watchdog

            def _new_conn(self):
                # Runs before any proxy tunnel or TLS handshake.
                sock = super()._new_conn()
                try:
                    watchdog.track(sock)
                except OSError:
                    # Never use a socket the watchdog can't cut off.
                    sock.close()
                    raise
                return sock

        pool.ConnectionCls = WatchedConnection

    def __enter__(self) -> "_Watchdog":
        self._timer.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._timer.cancel()
        self._timer.join()
        self.release()


class _WithoutContentType:
    """A urllib3 response with its Content-Type header hidden."""

    def __init__(self, resp):
        self._resp = resp
        self.headers = CaseInsensitiveDict(resp.headers)
        del self.headers["Content-Type"]

    def __getattr__(self, name):
        return getattr(self._resp, name)


class _WatchedAdapter(HTTPAdapter):
    def __init__(self, watchdog: _Watchdog):
        self._watchdog = watchdog
        super().__init__()

    def get_connection_with_tls_context(self, *args, **kwargs):
        pool = super().get_connection_with_tls_context(*args, **kwargs)
        self._watchdog.watch(pool)
        return pool

    def build_response(self, req, resp):
        try:
            get_encoding_from_headers(CaseInsensitiveDict(resp.headers))
        except AttributeError:
            # requests' charset parse fails on a valueless "charset" parameter.
            # Build without Content-Type so the encoding stays unset and
            # _decode_body reads the page as UTF-8.
            response = super().build_response(req, _WithoutContentType(resp))
            response.raw = resp
            response.headers = CaseInsensitiveDict(resp.headers)
            return response
        return super().build_response(req, resp)


def _validate_dice_url(url: object) -> tuple[str | None, str | None]:
    is_valid, sanitized, error, _ = validate_and_sanitize_url(url, ALLOWED_DICE_DOMAINS)
    if not is_valid:
        return None, error
    return sanitized, None


def _declared_charset(response) -> str | None:
    content_type = response.headers.get("Content-Type") or ""
    for param in content_type.split(";")[1:]:
        key, _, value = param.partition("=")
        if key.strip().lower() == "charset":
            return value.strip().strip("'\"") or None
    return None


def _decode_body(response, body: bytes) -> str:
    charset = _declared_charset(response)
    encoding = (response.encoding or charset) if charset else "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except (LookupError, ValueError):
        return body.decode("utf-8", errors="replace")


def _past_deadline(watchdog: _Watchdog, deadline: float) -> bool:
    # A socket timeout set to the time left can beat the watchdog's timer.
    return watchdog.expired or time.monotonic() >= deadline


def _read_body(response, deadline: float, watchdog: _Watchdog) -> bytes | None:
    body = bytearray()
    for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
        body.extend(chunk)
        if len(body) > MAX_RESPONSE_BYTES:
            logger.error("Dice page exceeds the size limit")
            return None
        if _past_deadline(watchdog, deadline):
            logger.error("Dice fetch deadline exceeded")
            return None
    # The watchdog's shutdown reads as a normal end of a close-delimited body.
    if _past_deadline(watchdog, deadline):
        logger.error("Dice fetch deadline exceeded")
        return None
    return bytes(body)


def fetch_dice_event_html(url: str) -> tuple[str, str] | None:
    current, error = _validate_dice_url(url)
    if current is None:
        logger.error(f"Invalid Dice URL: {error}")
        return None

    deadline = time.monotonic() + FETCH_DEADLINE_SECONDS
    with _Watchdog(deadline) as watchdog, _NoRedirectSession() as session:
        adapter = _WatchedAdapter(watchdog)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        for hop in range(MAX_REDIRECTS + 1):
            if hop:
                # The last hop's response is closed. Empty the pool so every
                # later socket is new and tracked, then free the old handles.
                adapter.close()
                watchdog.release()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.error("Dice fetch deadline exceeded")
                return None

            logger.info(f"Retrieving the URL: {redact_url_for_log(current)}")
            try:
                with session.get(
                    current,
                    headers=HEADERS,
                    timeout=(min(CONNECT_TIMEOUT_SECONDS, remaining), remaining),
                    stream=True,
                    allow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status in REDIRECT_STATUSES:
                        try:
                            # Re-decodes the latin-1 header text as UTF-8.
                            location = session.get_redirect_target(response)
                        except UnicodeError:
                            logger.error("Dice redirect rejected: Malformed Location")
                            return None
                        if not location:
                            logger.error("Dice redirect rejected: missing Location")
                            return None
                        try:
                            target = urljoin(current, location)
                        except ValueError:
                            logger.error("Dice redirect rejected: Malformed URL")
                            return None
                        current, error = _validate_dice_url(target)
                        if current is None:
                            logger.error(f"Dice redirect rejected: {error}")
                            return None
                        continue

                    if status != 200:
                        logger.error(f"Failed to retrieve Dice page: HTTP {status}")
                        return None

                    body = _read_body(response, deadline, watchdog)
                    if body is None:
                        return None
                    return _decode_body(response, body), current
            except requests.exceptions.RequestException as e:
                if _past_deadline(watchdog, deadline):
                    logger.error("Dice fetch deadline exceeded")
                else:
                    logger.error(f"Failed to retrieve Dice page: {type(e).__name__}")
                return None
            except OSError:
                # A socket shut down by the watchdog can surface unwrapped.
                if not _past_deadline(watchdog, deadline):
                    raise
                logger.error("Dice fetch deadline exceeded")
                return None

    logger.error("Too many Dice redirects")
    return None


EVENT_TYPES = {"Event", "MusicEvent"}
EVENT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _json_ld_nodes(data) -> Iterator[dict]:
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(reversed(item))
        elif isinstance(item, dict):
            yield item
            graph = item.get("@graph")
            if isinstance(graph, list):
                stack.append(graph)


def _is_event_node(node: dict) -> bool:
    event_type = node.get("@type")
    if isinstance(event_type, str):
        return event_type in EVENT_TYPES
    if isinstance(event_type, list):
        return any(isinstance(t, str) and t in EVENT_TYPES for t in event_type)
    return False


def _calendar_time(value: str, tz: ZoneInfo) -> str | None:
    try:
        dt = datetime.datetime.fromisoformat(value)
        if dt.tzinfo is not None and dt.utcoffset() is not None:
            # Keep the offset: wall times repeat when the clocks go back.
            return dt.astimezone(tz).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        return None
    return dt.strftime(EVENT_TIME_FORMAT)


def _event_location(location) -> str:
    if isinstance(location, str):
        return location
    if not isinstance(location, dict):
        return ""
    name = location.get("name")
    if isinstance(name, str) and name:
        return name
    address = location.get("address")
    if isinstance(address, dict):
        street = address.get("streetAddress")
        return street if isinstance(street, str) else ""
    return address if isinstance(address, str) else ""


def _event_from_node(node: dict, url: str, tz: ZoneInfo) -> Event | None:
    name, start, end = (node.get(key) for key in ("name", "startDate", "endDate"))
    if not all(isinstance(value, str) and value for value in (name, start, end)):
        return None
    start_time = _calendar_time(start, tz)
    end_time = _calendar_time(end, tz)
    if start_time is None or end_time is None:
        return None
    description = node.get("description")
    return Event(
        title=name,
        start_time=start_time,
        end_time=end_time,
        location=_event_location(node.get("location")),
        url=url,
        description=description if isinstance(description, str) else "",
    )


def parse_dice_json_ld(html: str, url: str) -> Event | None:
    try:
        tz = ZoneInfo(CalendarConfiguration.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        logger.error("Invalid calendar timezone")
        return None

    event_url = urlunparse(urlparse(url)._replace(params="", query="", fragment=""))
    try:
        soup = BeautifulSoup(html, "html.parser")
    except ParserRejectedMarkup:
        logger.error("Dice page could not be parsed")
        return None
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text())
        except (ValueError, RecursionError):
            continue
        for node in _json_ld_nodes(data):
            if not _is_event_node(node):
                continue
            event = _event_from_node(node, event_url, tz)
            if event is not None:
                return event
    logger.error("No usable Dice JSON-LD event found")
    return None


def _fetch_and_parse_dice_event(url: str) -> Event | None:
    page = fetch_dice_event_html(url)
    if page is None:
        return None
    html, final_url = page
    return parse_dice_json_ld(html, final_url)


async def process_dice_event(url: str) -> Event | None:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_fetch_and_parse_dice_event, url),
            timeout=FETCH_DEADLINE_SECONDS,
        )
    except asyncio.TimeoutError:
        # The worker's own watchdog ends the request; stop waiting for it here.
        logger.warning("Dice event processing timed out")
        return None
