# Task 1 Report: Share Configured-Timezone Date Conversion

## Implementation
- Added `get_calendar_date(now=None)` in `apps/bot/events_calendar.py`.
- Updated `_get_current_week_range()` to delegate to `get_calendar_date()`.
- Added a frozen production-clock regression test in `apps/bot/tests/test_events_calendar.py`.

## Files Changed
- `apps/bot/events_calendar.py`
- `apps/bot/tests/test_events_calendar.py`
- `.superpowers/sdd/task-1-report.md`

## TDD Evidence
### RED
Command:
```powershell
$env:ENVIRONMENT='dev'; $env:BOT_TOKEN='123456:TEST_TOKEN'; $env:BOT_TOKEN_DEV='123456:TEST_TOKEN'; $env:TEAMUP_API_KEY='test'; $env:TEAMUP_API_KEY_DEV='test'; $env:TEAMUP_CALENDAR_KEY='test'; $env:TEAMUP_CALENDAR_KEY_DEV='test'; $env:TEAMUP_CALENDAR_READER_KEY='test'; $env:TEAMUP_SUBCALENDAR_ID='1'; $env:ADMIN_ID='1'; $env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'; $env:CALENDAR_TIMEZONE='Europe/London'; python -m pytest tests\test_events_calendar.py::TestCurrentWeekRange::test_production_clock_uses_calendar_timezone -v
```
Relevant output:
`ImportError: cannot import name 'get_calendar_date' from 'events_calendar'`

### GREEN
Command:
```powershell
$env:ENVIRONMENT='dev'; $env:BOT_TOKEN='123456:TEST_TOKEN'; $env:BOT_TOKEN_DEV='123456:TEST_TOKEN'; $env:TEAMUP_API_KEY='test'; $env:TEAMUP_API_KEY_DEV='test'; $env:TEAMUP_CALENDAR_KEY='test'; $env:TEAMUP_CALENDAR_KEY_DEV='test'; $env:TEAMUP_CALENDAR_READER_KEY='test'; $env:TEAMUP_SUBCALENDAR_ID='1'; $env:ADMIN_ID='1'; $env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'; $env:CALENDAR_TIMEZONE='Europe/London'; python -m pytest tests\test_events_calendar.py -v
```
Result: `18 passed`

## Self-Review
- Scope stayed inside the task files only.
- Shared helper matches the approved design.
- Regression test covers the frozen UTC-to-Europe/London midnight rollover.

## Concerns
- None.
