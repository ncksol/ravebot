import datetime
from typing import Literal, NamedTuple

import requests
import urllib.parse
from dateutil import parser
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from utils import cut_string, logger
from models import Event
from settings import CalendarConfiguration

# Teamup field limits; longer text is clipped before it is sent or stored.
MAX_TITLE_LENGTH = 255
MAX_LOCATION_LENGTH = 255
MAX_DESCRIPTION_LENGTH = 65535


def _quoted_variants(value: str) -> "set[str]":
    try:
        return {
            urllib.parse.quote(value, safe="", errors="surrogateescape"),
            urllib.parse.quote_plus(value, errors="surrogateescape"),
        }
    except UnicodeEncodeError:
        return set()


def _secret_variants(secret: object) -> "set[str]":
    """Return the forms a credential can take in exception and URL text."""
    if not isinstance(secret, str) or not secret.strip():
        return set()
    stripped = secret.strip()
    return {
        secret,
        stripped,
        repr(secret)[1:-1],
        secret.encode("unicode_escape").decode("ascii"),
        *_quoted_variants(secret),
        *_quoted_variants(stripped),
    }


def _redact_secrets(text: object) -> str:
    """Mask Teamup credentials in a diagnostic before it is logged."""
    text = str(text)
    secrets = _secret_variants(CalendarConfiguration.calendar_key)
    secrets |= _secret_variants(CalendarConfiguration.api_key)
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return text


def _request_failure(operation: str, error: Exception) -> str:
    """Describe a failed Teamup request without its URL, headers or body."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(error, requests.exceptions.HTTPError) and isinstance(status, int):
        return f"{operation}: {type(error).__name__} (HTTP {status})"
    return f"{operation}: {type(error).__name__}"


def get_calendar_date(
    now: datetime.datetime | None = None,
) -> datetime.date:
    """Return the date of an aware instant in the configured calendar timezone."""
    timezone = ZoneInfo(CalendarConfiguration.timezone)
    if now is None:
        return datetime.datetime.now(timezone).date()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(timezone).date()


def _get_current_week_range(
    now: datetime.datetime | None = None,
) -> tuple[datetime.date, datetime.date]:
    """Return the (today, this_sunday) date range using the configured timezone.

    The range is inclusive: start is the local date of *now* (or today when
    *now* is ``None``) and end is the following Sunday (or today when today is
    already Sunday).

    Raises:
        ValueError: if *now* is a naive datetime (no tzinfo / utcoffset).
        ZoneInfoNotFoundError, ValueError, TypeError: propagated from
            ``ZoneInfo()`` when the timezone key is invalid; callers should
            catch these and treat them as a configuration error.
    """
    local_date = get_calendar_date(now)
    sunday = local_date + datetime.timedelta(days=6 - local_date.weekday())
    return local_date, sunday


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _event_id(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, int) or (isinstance(value, str) and value):
        return str(value)
    return ""


def _parse_event(data: object) -> Event:
    """Parse a Teamup API event dict into an Event model."""
    if not isinstance(data, dict):
        raise ValueError("Event data is not an object")
    start_dt = data.get("start_dt")
    end_dt = data.get("end_dt")
    if not all(isinstance(value, str) and value for value in (start_dt, end_dt)):
        raise ValueError("Missing start_dt or end_dt in event data")
    start_time = (
        parser.parse(start_dt).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    )
    end_time = parser.parse(end_dt).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    custom_data = data.get("custom")
    if not isinstance(custom_data, dict):
        custom_data = {}
    return Event(
        event_id=_event_id(data.get("id")),
        title=_text(data.get("title")),
        start_time=start_time,
        end_time=end_time,
        location=_text(data.get("location")),
        url=_text(custom_data.get("url")),
        description=_text(data.get("notes")),
    )


def _parse_events_response(response_data: object) -> "list[Event] | None":
    """Parse a Teamup events body. Returns None when the envelope is invalid."""
    if not isinstance(response_data, dict) or not isinstance(
        response_data.get("events"), list
    ):
        logger.error("Calendar API response has no events list")
        return None

    events = []
    for data in response_data["events"]:
        if not isinstance(data, dict):
            logger.warning("Skipping calendar event that is not an object")
            continue
        try:
            events.append(_parse_event(data))
        except (KeyError, ValueError, TypeError, OverflowError) as e:
            logger.error(_redact_secrets(f"Failed to parse event data: {e}"))
    return events


def get_events() -> "list[Event] | None":
    """Fetch this week's events.

    Returns None on API failure or when every returned event is malformed, and []
    when the week has no events.
    """
    api_key = CalendarConfiguration.api_key
    headers = {"TeamUp-Token": api_key}

    try:
        start_date, end_date = _get_current_week_range()
    except (ZoneInfoNotFoundError, ValueError, TypeError) as e:
        logger.error(
            _redact_secrets(
                f"Invalid calendar timezone '{CalendarConfiguration.timezone}': {e}"
            )
        )
        return None

    api_url = (
        f"{CalendarConfiguration.api_url}/events?"
        f"startDate={start_date.strftime('%Y-%m-%d')}&"
        f"endDate={end_date.strftime('%Y-%m-%d')}"
    )

    try:
        r = requests.get(api_url, headers=headers, timeout=30)
        r.raise_for_status()
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.error(_request_failure("Failed to fetch events from calendar API", e))
        return None
    try:
        response_data = r.json()
    except (ValueError, RecursionError) as e:
        logger.error(
            _redact_secrets(f"Failed to parse JSON response from calendar API: {e}")
        )
        return None

    events = _parse_events_response(response_data)
    if events == [] and response_data["events"]:
        logger.error("Calendar API returned no valid events")
        return None
    return events


EVENT_TIME_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z")


def _local_date(start_time: str) -> str:
    """Return the wall-clock date of a local event time, with or without offset."""
    for time_format in EVENT_TIME_FORMATS:
        try:
            parsed = datetime.datetime.strptime(start_time, time_format)
        except ValueError:
            continue
        return parsed.strftime("%Y-%m-%d")
    raise ValueError("Unrecognised event start time")


class EventSearchResult(NamedTuple):
    status: Literal["found", "not_found", "error"]
    url: str | None = None


def search_event(event: Event) -> EventSearchResult:
    api_key = CalendarConfiguration.api_key
    headers = {"TeamUp-Token": api_key, "Content-Type": "application/json"}

    try:
        start_date = _local_date(event.start_time)
    except (TypeError, ValueError) as e:
        logger.error(
            f"Invalid event start time for duplicate search: {type(e).__name__}"
        )
        return EventSearchResult("error")

    params = {
        "startDate": start_date,
        "query": f'"{event.url}"',
    }
    encoded_params = urllib.parse.urlencode(params)
    api_url = f"{CalendarConfiguration.api_url}/events?{encoded_params}"
    try:
        r = requests.get(api_url, headers=headers, timeout=30)
        r.raise_for_status()
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.error(_request_failure("Failed to search event", e))
        return EventSearchResult("error")
    try:
        response_data = r.json()
    except (ValueError, RecursionError) as e:
        logger.error(_redact_secrets(f"Failed to parse JSON response: {e}"))
        return EventSearchResult("error")

    events = _parse_events_response(response_data)
    if events is None:
        return EventSearchResult("error")
    event_id = next((e.event_id for e in events if e.event_id), None)
    if event_id is not None:
        return EventSearchResult(
            "found", f"{CalendarConfiguration.reader_url}/events/{event_id}"
        )
    if response_data["events"]:
        logger.error("Calendar search returned no valid events")
        return EventSearchResult("error")
    logger.warning("No events found")
    return EventSearchResult("not_found")


def create_calendar_event(event: Event) -> bool:
    api_key = CalendarConfiguration.api_key
    headers = {"TeamUp-Token": api_key, "Content-Type": "application/json"}

    api_url = f"{CalendarConfiguration.api_url}/events"

    payload = {
        "subcalendar_ids": [CalendarConfiguration.subcalendar_id],
        "start_dt": f"{event.start_time}",
        "end_dt": f"{event.end_time}",
        "tz": CalendarConfiguration.timezone,
        "notes": f"{cut_string(event.description or '', MAX_DESCRIPTION_LENGTH)}",
        "title": f"{cut_string(event.title or '', MAX_TITLE_LENGTH)}",
        "location": f"{cut_string(event.location or '', MAX_LOCATION_LENGTH)}",
        "custom": {"url": f"{event.url or ''}"},
    }

    try:
        r = requests.post(api_url, headers=headers, json=payload, timeout=30)
        if r.status_code != 201:
            logger.error(f"Failed to create event: HTTP {r.status_code}")
            return False
        return True
    except (requests.exceptions.RequestException, ValueError) as e:
        logger.error(_request_failure("Failed to create event (network error)", e))
        return False


def get_calendar_link():
    return CalendarConfiguration.reader_url
