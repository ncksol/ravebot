# Event Cache Review Fixes Design

## Context

The current-week event branch calculates Teamup request boundaries in
`CalendarConfiguration.timezone`, but cache timestamps and freshness checks
still use naive host-local datetimes. This can keep a Sunday cache active after
the configured calendar timezone has entered Monday.

The cache also treats an empty event list as uninitialized. A successful empty
Teamup response therefore causes every subsequent `/rave` request or
announcement update to call Teamup again. Finally, existing tests inject a
clock or mock the range helper, so they do not exercise the production
no-argument timezone path.

## Goals

- Use one configured-timezone date policy for Teamup ranges and cache expiry.
- Store successful cache refresh times as timezone-aware UTC datetimes.
- Safely handle legacy persisted caches with naive timestamps.
- Treat a successfully loaded empty event list as a valid fresh cache.
- Exercise the production no-argument clock path in tests.
- Preserve existing API-failure and invalid-timezone behavior.

## Non-goals

- Changing the Monday-to-Sunday event range.
- Changing announcement frequency or user-facing text.
- Changing the persisted `Cache` object schema.
- Adding dependencies or replacing `PicklePersistence`.
- Migrating pickle files outside the normal cache refresh path.

## Selected approach

Add a shared calendar-date helper to `events_calendar.py`. It accepts an
optional timezone-aware instant, converts it to
`CalendarConfiguration.timezone`, and returns the corresponding local date.
When no instant is supplied, it reads the current time directly in the
configured timezone. `_get_current_week_range()` delegates to this helper.

Successful cache updates store `datetime.now(datetime.timezone.utc)`. Cache
freshness compares the configured local date of that timestamp with the
configured local date now.

`get_rave_message()` distinguishes cache state by key presence:

- No cache object means no successful load has occurred and triggers a refresh.
- A cache with an aware timestamp refreshes only after the configured local
  date changes.
- A cache with a legacy naive timestamp is treated as stale and triggers one
  refresh.
- A fresh cache whose event list is empty is valid and does not trigger another
  refresh.

No new persisted field is required. Once a legacy cache refresh succeeds, its
timestamp is replaced with aware UTC. If refresh fails, the last good events
remain available and the bot retries on a later request.

## Alternatives considered

### Add explicit initialized and stale fields to `Cache`

This makes cache states explicit but changes the pickled object shape and
requires more migration behavior than the three findings need.

### Store freshness metadata beside the cache in `chat_data`

This avoids changing `Cache`, but splits one cache concept across multiple
persisted keys and creates consistency risks.

### Interpret legacy naive timestamps as UTC

Production containers commonly use UTC, but persisted development caches may
have been written in another host timezone. Treating naive values as stale is
safer and costs only one successful refresh.

## Components and data flow

1. `get_events()` asks `_get_current_week_range()` for today through Sunday.
2. `_get_current_week_range()` obtains today from the shared calendar-date
   helper.
3. `update_cache()` stores successful results, including `[]`, and records an
   aware UTC timestamp.
4. `get_rave_message()` refreshes only when the cache is absent, legacy-naive,
   or from a previous configured calendar date.
5. Rendering continues to show the existing no-events message for an empty
   cache.

## Error handling and compatibility

- Teamup request or JSON failures continue returning `None`; `update_cache()`
  keeps the existing cache.
- Invalid timezone configuration continues being logged by `get_events()` and
  does not erase cached events.
- An absent cache combined with a failed refresh renders the existing no-events
  message and retries later.
- Legacy naive timestamps are not guessed or rewritten until a successful
  refresh occurs.
- Existing aware timestamps in other timezones remain valid because they are
  converted to the configured calendar timezone before date comparison.

## Testing

Add focused tests for:

- `_get_current_week_range()` without an injected `now`, using a frozen module
  clock at the Sunday-to-Monday London boundary.
- A non-empty Sunday cache refreshing after London enters Monday while UTC is
  still Sunday.
- A legacy naive cache timestamp triggering refresh.
- A fresh successful empty cache not triggering refresh.
- A missing cache triggering refresh.
- `Cache.update()` recording an aware UTC timestamp.
- Existing API-failure cache preservation.

Run the focused calendar, cache model, and message tests, followed by the full
bot suite.

## Rereview handoff

After implementation and validation, send the commit and a concise summary of
the three fixes to the existing Dual model review session and request a
rereview of `ncksol-fix-current-week-feedback` against `main`.

## Acceptance criteria

- Cache freshness changes at midnight in `CALENDAR_TIMEZONE`, not host-local
  midnight.
- A legacy naive cache attempts one refresh and becomes aware UTC after
  success.
- A successful empty response is cached until the next configured calendar
  day.
- The production no-argument timezone path is covered by a regression test.
- Existing event parsing, failure preservation, announcements, and messages
  remain unchanged.
- The Dual model review session receives a rereview request after validation.
