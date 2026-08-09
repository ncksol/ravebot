# Current-Week Event Loading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Limit Teamup event loading to today through Sunday in the configured calendar timezone.

**Architecture:** Add one private helper at the Teamup integration boundary to calculate an inclusive current-week date range. `get_events()` will consume that range while preserving its existing event parsing and `None`-on-failure cache contract.

**Tech Stack:** Python 3.11, standard-library `datetime` and `zoneinfo`, Requests, pytest, `unittest.mock`

## Global Constraints

- The requested range is inclusive from today through the current week's Sunday.
- Today is determined by `CALENDAR_TIMEZONE`, which defaults to `Europe/London`.
- Do not include earlier days from the current week or any date from the following week.
- Keep Teamup parsing, cache lifetime, announcement scheduling, and user-facing text unchanged.
- Preserve `None` for calendar/configuration failures and `[]` for a valid empty Teamup response.
- Do not add a configurable first day of the week or local post-fetch filtering.

---

## File Structure

- Modify `apps/bot/events_calendar.py`: own configured-timezone date-window calculation and use it in the Teamup request.
- Modify `apps/bot/tests/test_events_calendar.py`: verify date boundaries, timezone conversion, request parameters, and invalid-timezone behavior.
- No other runtime, configuration, dependency, or user-facing documentation
  files change.

### Task 1: Current-Week Teamup Query

**Files:**
- Modify: `apps/bot/events_calendar.py:1-51`
- Test: `apps/bot/tests/test_events_calendar.py:1-62`

**Interfaces:**
- Consumes: `CalendarConfiguration.timezone: str`, containing an IANA timezone name such as `Europe/London`.
- Produces: `_get_current_week_range(now: datetime.datetime | None = None) -> tuple[datetime.date, datetime.date]`.
- Preserves: `get_events() -> list[Event] | None`; `None` means the cache must retain its last good value, while `[]` means a successful empty response.

- [ ] **Step 1: Write failing date-window and request tests**

Add `_get_current_week_range` to the import from `events_calendar`:

```python
from events_calendar import (
    _get_current_week_range,
    get_events,
    search_event,
    create_calendar_event,
    get_calendar_link,
)
```

Insert this class before `TestGetEvents`:

```python
class TestCurrentWeekRange:
    @pytest.mark.parametrize(
        ("now", "expected_start", "expected_end"),
        [
            (
                datetime.datetime(
                    2026, 8, 3, 12, tzinfo=datetime.timezone.utc
                ),
                datetime.date(2026, 8, 3),
                datetime.date(2026, 8, 9),
            ),
            (
                datetime.datetime(
                    2026, 8, 5, 12, tzinfo=datetime.timezone.utc
                ),
                datetime.date(2026, 8, 5),
                datetime.date(2026, 8, 9),
            ),
            (
                datetime.datetime(
                    2026, 8, 9, 12, tzinfo=datetime.timezone.utc
                ),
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
        now = datetime.datetime(
            2026, 8, 9, 23, 30, tzinfo=datetime.timezone.utc
        )

        with patch(
            "events_calendar.CalendarConfiguration.timezone",
            "Europe/London",
        ):
            result = _get_current_week_range(now)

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
```

Add these methods to `TestGetEvents` without changing its existing success and
empty-response tests:

```python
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
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run from the repository root:

```powershell
Set-Location apps\bot
pytest tests\test_events_calendar.py -k "current_week_range or invalid_timezone" -v
```

Expected: collection fails with `ImportError: cannot import name
'_get_current_week_range' from 'events_calendar'`.

- [ ] **Step 3: Implement the configured-timezone date window**

Add this import near the top of `apps/bot/events_calendar.py`:

```python
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
```

Insert the helper after the existing imports and before `_parse_event`:

```python
def _get_current_week_range(
    now: datetime.datetime | None = None,
) -> tuple[datetime.date, datetime.date]:
    timezone = ZoneInfo(CalendarConfiguration.timezone)
    if now is None:
        local_date = datetime.datetime.now(timezone).date()
    else:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        local_date = now.astimezone(timezone).date()

    sunday = local_date + datetime.timedelta(days=6 - local_date.weekday())
    return local_date, sunday
```

Replace the opening of `get_events()`, through the current `api_url`
assignment, with:

```python
def get_events() -> "list[Event] | None":
    """Fetch this week's events. Returns None on API failure, [] if no events."""
    api_key = CalendarConfiguration.api_key
    headers = {"TeamUp-Token": api_key}

    try:
        start_date, end_date = _get_current_week_range()
    except ZoneInfoNotFoundError as e:
        logger.error(
            f"Invalid calendar timezone "
            f"'{CalendarConfiguration.timezone}': {e}"
        )
        return None
```

**User-approved change:** The original plan caught only `ZoneInfoNotFoundError`.
The final review found that `ZoneInfo()` also raises `ValueError` for an empty
or malformed key and `TypeError` for a non-string value. The user approved
broadening the clause to `except (ZoneInfoNotFoundError, ValueError, TypeError)`.
The implemented code uses that tuple; the code block above is retained for
historical reference.

    api_url = (
        f"{CalendarConfiguration.api_url}/events?"
        f"startDate={start_date.strftime('%Y-%m-%d')}&"
        f"endDate={end_date.strftime('%Y-%m-%d')}"
    )
```

Leave the existing Requests call, JSON handling, event parsing loop, and return
value below this block unchanged.

- [ ] **Step 4: Run the focused tests to verify the implementation passes**

Run:

```powershell
pytest tests\test_events_calendar.py -k "current_week_range or uses_current_week_range or invalid_timezone" -v
```

Expected: `9 passed`, including the three parameterized weekday cases and the
two new `invalid_timezone_value_or_type` parameterized cases.

- [ ] **Step 5: Run the complete calendar test module**

Run:

```powershell
pytest tests\test_events_calendar.py -v
```

Expected: `17 passed`.

- [ ] **Step 6: Verify the cache-preservation regression test**

Run:

```powershell
pytest tests\test_main.py::TestUpdateCache::test_update_cache_keeps_existing_cache_on_api_failure -v
```

Expected: `1 passed`.

- [ ] **Step 7: Run the full bot test suite**

Run:

```powershell
pytest -v --tb=short
```

Expected: all collected tests pass with no failures or errors.

- [ ] **Step 8: Check the final diff for whitespace errors and scope**

Return to the repository root and inspect only the intended files:

```powershell
Set-Location ..\..
git diff --check
git status --short
```

Expected: `git diff --check` produces no output; `git status --short` lists only
`apps/bot/events_calendar.py` and `apps/bot/tests/test_events_calendar.py` as
modified.

- [ ] **Step 9: Commit the implementation**

```powershell
git add apps\bot\events_calendar.py apps\bot\tests\test_events_calendar.py
git commit -m "fix: limit events to current week" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>"
```

Expected: one commit containing only the date-window implementation and its
tests.
