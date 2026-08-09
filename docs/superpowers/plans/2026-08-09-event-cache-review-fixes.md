# Event Cache Review Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align event-cache freshness with the configured calendar timezone, preserve successful empty results, and directly test the production clock path.

**Architecture:** Centralize configured-timezone date conversion in `events_calendar.py`, store successful cache refresh timestamps as aware UTC values, and make `get_rave_message()` distinguish an absent cache from a fresh empty cache. Legacy naive timestamps are treated as stale and naturally migrate after the next successful refresh.

**Tech Stack:** Python 3.11, standard-library `datetime` and `zoneinfo`, python-telegram-bot 20.6, PicklePersistence, pytest, pytest-asyncio, `unittest.mock`

## Global Constraints

- Keep the Monday-to-Sunday Teamup event range unchanged.
- Use `CalendarConfiguration.timezone` for both Teamup range selection and cache freshness.
- Store new cache timestamps as timezone-aware UTC datetimes.
- Treat legacy naive persisted timestamps as stale; do not guess their timezone.
- Preserve `None` for API/configuration failures and `[]` for a successful empty response.
- Do not change the persisted `Cache` object schema.
- Do not add dependencies or change user-facing text.
- Keep the existing log-and-continue behavior for invalid timezone and Teamup failures.

---

## File Structure

- Modify `apps/bot/events_calendar.py`: own configured-timezone date conversion and reuse it for current-week boundaries.
- Modify `apps/bot/tests/test_events_calendar.py`: freeze the module clock and exercise the no-argument production path.
- Modify `apps/bot/models.py`: record successful cache updates with aware UTC timestamps.
- Modify `apps/bot/tests/test_models.py`: assert that cache updates produce aware UTC timestamps.
- Modify `apps/bot/main.py`: own cache-state and freshness decisions while consuming the shared calendar-date helper.
- Modify `apps/bot/tests/test_main.py`: cover timezone rollover, naive-cache migration, empty-cache reuse, and absent-cache refresh.

### Task 1: Share Configured-Timezone Date Conversion

**Files:**
- Modify: `apps/bot/events_calendar.py:12-36`
- Test: `apps/bot/tests/test_events_calendar.py:1-70`

**Interfaces:**
- Consumes: `CalendarConfiguration.timezone: str`
- Produces: `get_calendar_date(now: datetime.datetime | None = None) -> datetime.date`
- Preserves: `_get_current_week_range(now: datetime.datetime | None = None) -> tuple[datetime.date, datetime.date]`

- [ ] **Step 1: Write the production-clock regression test**

Add `get_calendar_date` to the import list and add this test to
`TestCurrentWeekRange`:

```python
from events_calendar import (
    _get_current_week_range,
    get_calendar_date,
    get_events,
    search_event,
    create_calendar_event,
    get_calendar_link,
)


class TestCurrentWeekRange:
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
```

- [ ] **Step 2: Run the test to verify it fails**

Run from `apps\bot`:

```powershell
pytest tests\test_events_calendar.py::TestCurrentWeekRange::test_production_clock_uses_calendar_timezone -v
```

Expected: collection fails because `get_calendar_date` does not exist.

- [ ] **Step 3: Extract the shared calendar-date helper**

Replace the date-resolution portion of `events_calendar.py` with:

```python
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
```

- [ ] **Step 4: Run the focused calendar tests**

Run:

```powershell
pytest tests\test_events_calendar.py -k "current_week_range or production_clock" -v
```

Expected: all selected tests pass.

- [ ] **Step 5: Run the complete calendar test module**

Run:

```powershell
pytest tests\test_events_calendar.py -v
```

Expected: all calendar tests pass.

- [ ] **Step 6: Commit the shared clock helper**

```powershell
git add apps\bot\events_calendar.py apps\bot\tests\test_events_calendar.py
git commit -m "test: cover production calendar clock" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>" -m "Copilot-Session: 57864a95-c00b-4bb3-a0ec-cd4723d9ce6d"
```

### Task 2: Store Cache Refreshes as Aware UTC

**Files:**
- Modify: `apps/bot/models.py:27-34`
- Test: `apps/bot/tests/test_models.py:58-87`

**Interfaces:**
- Consumes: `Cache.update(events: list[Event])`
- Produces: `Cache.last_update` as an aware UTC `datetime.datetime` after every successful update

- [ ] **Step 1: Strengthen the cache timestamp test**

Replace `TestCache.test_cache_update` with:

```python
def test_cache_update(self):
    """Test Cache update method."""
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
```

- [ ] **Step 2: Run the test to verify it fails**

Run:

```powershell
pytest tests\test_models.py::TestCache::test_cache_update -v
```

Expected: failure because the current timestamp is naive, either at the
aware/naive comparison or the UTC assertion.

- [ ] **Step 3: Record cache updates in UTC**

Change `Cache.update` in `models.py` to:

```python
def update(self, events: list[Event]):
    self.last_update = datetime.datetime.now(datetime.timezone.utc)
    self.events = events
```

- [ ] **Step 4: Run the cache model tests**

Run:

```powershell
pytest tests\test_models.py -v
```

Expected: all model tests pass.

- [ ] **Step 5: Commit aware cache timestamps**

```powershell
git add apps\bot\models.py apps\bot\tests\test_models.py
git commit -m "fix: timestamp event cache in UTC" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>" -m "Copilot-Session: 57864a95-c00b-4bb3-a0ec-cd4723d9ce6d"
```

### Task 3: Align Cache Freshness and Preserve Empty Results

**Files:**
- Modify: `apps/bot/main.py:1-33,746-773`
- Test: `apps/bot/tests/test_main.py:297-427`

**Interfaces:**
- Consumes: `get_calendar_date(now: datetime.datetime | None = None) -> datetime.date`
- Produces: `_cache_needs_refresh(cache: Cache | None) -> bool`
- Preserves: `get_rave_message(context) -> str`
- Preserves: `update_cache(context) -> None`

- [ ] **Step 1: Write failing cache-freshness regression tests**

Keep the existing event-rendering assertion and replace the
`TestGetRaveMessage` cache-refresh cases with:

```python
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

        assert message is not None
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
```

- [ ] **Step 2: Run the message tests to verify they fail**

Run:

```powershell
pytest tests\test_main.py::TestGetRaveMessage -v
```

Expected: failures for the fresh empty cache, legacy naive cache, and
Sunday-to-Monday configured-timezone rollover.

- [ ] **Step 3: Import the shared date helper and timezone exception**

Add the exception import near the standard-library imports:

```python
from zoneinfo import ZoneInfoNotFoundError
```

Add `get_calendar_date` to the `events_calendar` imports:

```python
from events_calendar import (
    get_calendar_date,
    get_calendar_link,
    get_events,
    create_calendar_event,
    search_event,
)
```

- [ ] **Step 4: Implement cache-state and freshness decisions**

Replace the cache functions in `main.py` with:

```python
def _cache_needs_refresh(cache: Cache | None) -> bool:
    if cache is None:
        return True
    if cache.last_update.tzinfo is None or cache.last_update.utcoffset() is None:
        return True
    try:
        return get_calendar_date(cache.last_update) != get_calendar_date()
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return True


async def get_rave_message(context: ContextTypes.DEFAULT_TYPE):
    cache = context.chat_data.get("cache")
    if _cache_needs_refresh(cache):
        await update_cache(context)
        cache = context.chat_data.get("cache", cache)

    message = upcoming_events_header
    if cache is None or not cache.events:
        message += no_upcoming_events_message
    else:
        for event in cache.events:
            message += str(event) + "\n"

    return message


async def update_cache(context: ContextTypes.DEFAULT_TYPE):
    events = await asyncio.to_thread(get_events)
    if events is None:
        logger.warning("API failure, keeping existing cache")
        return
    cache = context.chat_data.get("cache")
    if cache is None:
        cache = Cache(datetime.datetime.now(datetime.timezone.utc), [])
    cache.update(events)
    context.chat_data["cache"] = cache
    logger.info(f"Cache updated with {len(events)} events")
```

- [ ] **Step 5: Update the empty-response timestamp assertion**

In
`TestUpdateCache.test_update_cache_accepts_empty_calendar_response`, replace
the naive date assertion with:

```python
assert context.chat_data["cache"].last_update.tzinfo is datetime.timezone.utc
```

- [ ] **Step 6: Run focused cache and message tests**

Run:

```powershell
pytest tests\test_main.py::TestUpdateCache tests\test_main.py::TestGetRaveMessage -v
```

Expected: all selected tests pass.

- [ ] **Step 7: Run all main-module tests**

Run:

```powershell
pytest tests\test_main.py -v
```

Expected: all main-module tests pass.

- [ ] **Step 8: Commit cache freshness and empty-result handling**

```powershell
git add apps\bot\main.py apps\bot\tests\test_main.py
git commit -m "fix: align event cache freshness" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>" -m "Copilot-Session: 57864a95-c00b-4bb3-a0ec-cd4723d9ce6d"
```

### Task 4: Validate and Request Rereview

**Files:**
- Verify: `apps/bot/events_calendar.py`
- Verify: `apps/bot/models.py`
- Verify: `apps/bot/main.py`
- Verify: `apps/bot/tests/test_events_calendar.py`
- Verify: `apps/bot/tests/test_models.py`
- Verify: `apps/bot/tests/test_main.py`

**Interfaces:**
- Consumes: completed Tasks 1-3
- Produces: validated branch `ncksol-fix-current-week-feedback` and rereview request

- [ ] **Step 1: Run the full bot test suite**

Run from `apps\bot`:

```powershell
pytest -v --tb=short
```

Expected: all collected tests pass.

- [ ] **Step 2: Check formatting and patch integrity**

Run from the repository root:

```powershell
git diff --check main...HEAD
git status --short
```

Expected: `git diff --check` emits no output and the working tree is clean.

- [ ] **Step 3: Inspect the final branch delta**

Run:

```powershell
git --no-pager diff --stat main...HEAD
git --no-pager log --oneline main..HEAD
```

Expected: the branch contains the original current-week implementation, the
review-fix design and plan, and the three focused implementation commits.

- [ ] **Step 4: Send the rereview request**

Send this message to the existing Dual model review session:

```text
Please rereview ncksol-fix-current-week-feedback against main. All three retained findings were addressed: cache freshness now uses CalendarConfiguration.timezone with aware UTC timestamps and stale-once handling for legacy naive pickles; the no-argument production clock path has direct frozen-clock coverage; and a successful empty event list remains cached until the configured calendar date changes. Review the new commits and report any remaining blockers. Do not modify code.
```

Expected: the Dual model review session acknowledges the request and begins a
fresh review of the updated branch.
