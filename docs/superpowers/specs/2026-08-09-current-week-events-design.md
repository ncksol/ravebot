# Current-Week Event Loading Design

## Context

Ravebot's `/rave` message and pinned announcement load events through
`get_events()` in `apps/bot/events_calendar.py`. The function currently asks
Teamup for an inclusive rolling range from today through six days later. When
called after Monday, that range includes events from the following calendar
week.

The bot should instead show only upcoming events remaining in the current
Monday-to-Sunday week.

## Goals

- Request events from today through the current week's Sunday.
- Determine today using `CALENDAR_TIMEZONE`, which defaults to
  `Europe/London`.
- Keep the existing Teamup parsing, cache refresh, `/rave`, and announcement
  behavior unchanged.
- Make date-boundary behavior deterministic and directly testable.

## Non-goals

- Showing events from earlier days in the current week.
- Changing event creation, duplicate detection, or Teamup parsing.
- Changing cache lifetime, announcement scheduling, or user-facing text.
- Adding a configurable first day of the week.

## Selected approach

Add a private date-window helper in `events_calendar.py`.

The helper accepts an optional timezone-aware instant for deterministic tests.
When no instant is supplied, it reads the current time in
`CalendarConfiguration.timezone`. It converts a supplied instant to that same
timezone, obtains the local date, and returns an inclusive `(start_date,
end_date)` tuple:

- `start_date` is the local current date.
- `end_date` is `start_date + (6 - start_date.weekday())` days.

Python's `date.weekday()` treats Monday as `0` and Sunday as `6`, so the
calculation yields:

- Monday: Monday through Sunday.
- Midweek: the current date through Sunday.
- Sunday: Sunday through Sunday.

An injected naive instant is invalid and should raise `ValueError`; production
calls do not inject an instant.

`get_events()` will use the returned dates as Teamup's inclusive `startDate`
and `endDate` query parameters. No local post-fetch filtering is needed.

## Alternatives considered

### Calculate the boundary inline

This would produce the smallest line-count change, but it would mix timezone
and week-boundary policy into the Teamup request function and make deterministic
boundary tests more awkward.

### Fetch seven days and filter locally

This would preserve the current request but still load next-week events from
Teamup, contrary to the requirement. It would also duplicate date filtering
that Teamup already supports.

## Components and data flow

1. `get_events()` asks the private helper for the current date range.
2. The helper resolves the configured calendar timezone and returns today
   through Sunday.
3. `get_events()` sends those dates to Teamup.
4. The existing parser converts valid Teamup records to `Event` objects.
5. `update_cache()` stores the returned list, and `/rave` and the pinned
   announcement render it as they do today.

The cache remains unaware of week calculations. This keeps date selection at
the calendar integration boundary and avoids changes to downstream consumers.

## Error handling

- Teamup request and JSON failures keep returning `None`, preserving the last
  good cache.
- An invalid `CALENDAR_TIMEZONE` causes `ZoneInfo()` to raise one of:
  - `ZoneInfoNotFoundError` for an unknown timezone key.
  - `ValueError` for an empty or malformed key.
  - `TypeError` for a non-string value (e.g. `None`).

  `get_events()` catches all three, logs the invalid configuration, returns
  `None`, and does not call Teamup.
- A valid empty Teamup response remains `[]`, allowing the cache to represent
  a week with no remaining events.
- Individual malformed events continue to be logged and skipped.

## Testing

Add focused tests in `apps/bot/tests/test_events_calendar.py` for:

- Monday returning Monday through Sunday.
- A midweek date returning that date through Sunday.
- Sunday returning Sunday for both boundaries.
- A UTC instant that falls on the next date in `Europe/London`, proving that
  the configured timezone controls the window.
- `get_events()` sending the helper's inclusive start and end dates to Teamup.
- An invalid calendar timezone (`"Invalid/Timezone"`) returning `None` without
  making an HTTP request.
- An empty-string timezone and a `None` timezone (parameterized) each
  returning `None` without making an HTTP request, exercising `ValueError` and
  `TypeError` respectively.

Existing calendar and cache tests should continue to pass unchanged except for
any request assertion updated to reflect the new range.

## Acceptance criteria

- At any time from Monday through Saturday, Teamup is queried from the current
  local date through the immediately upcoming Sunday.
- On Sunday, Teamup is queried for Sunday only.
- Events dated in the following week are not requested before Monday begins in
  `CALENDAR_TIMEZONE`.
- Teamup or timezone-configuration failures do not erase a previously valid
  cache.
- No unrelated bot behavior or user-facing messages change.
