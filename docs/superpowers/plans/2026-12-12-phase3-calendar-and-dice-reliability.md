# Phase 3 Calendar and Dice Reliability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create events only after a trustworthy duplicate check or an authorized confirmation; keep `/rave` and pinned announcements accurate, bounded and responsive, including for Dice links.

**Architecture:** Keep Teamup’s existing request and redaction paths; distinguish lookup failure from an empty result. Store pending confirmations as per-chat primitive dictionaries, not `Event` objects. Use one bounded requests/JSON-LD worker per Dice scrape and one serialized announcement path per chat, with explicit target data and persistence marking for cross-chat writes.

**Tech Stack:** Python 3.11, `python-telegram-bot[job-queue]==20.6` (PTB), `requests==2.33.0`, `beautifulsoup4==4.12.3`, `python-dateutil==2.9.0`, `python-dotenv==1.0.1`, stdlib `asyncio`/`zoneinfo`, pytest 8.3.4, pytest-asyncio 0.24.0 and pytest-mock 3.14.0.

**Spec:** docs/superpowers/specs/2026-12-12-phase3-calendar-and-dice-reliability-design.md

## Global Constraints

- Python **3.11**, PTB **20.6**, **`requests==2.33.0`**. No new dependencies. Approach A only: no `httpx` migration (PTB pins `httpx~=0.25.0`); revisit after the Phase 4 upgrade.
- From `apps/bot`, CI runs `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics` (hard fail), `flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics` (advisory), `black --check --diff .` (88 columns), `pytest -v --tb=short` (asyncio auto). Use T14’s **numeric** dummy environment for every Python command.
- Group `/createevent`, `/update`, `/rave`, `/calendar` and `/help` stay open to all members. Preserve the existing command guard, rate limit, private non-admin silence, admin-only commands, callback precedence and handler registration. An unauthorized **public prompt click** is not a private command.
- Existing `PicklePersistence("bot_data")` must load with no migration. New persisted duplicate state uses only `dict`, `str`, `int`, `float`; no new `Event`/`Cache` pickled attributes, `EventSearchResult`, lock, coroutine or timestamp object in those entries. Keep `drop_pending_updates=True`. No durable exactly-once claim.
- Keep Teamup `_request_failure`/`_redact_secrets`, `redact_url_for_log`, and plain/JSON formatter URL stripping. Never log Teamup API/calendar keys, raw settings values, Dice query/fragment or exception text containing them. Preserve Russian UI copy and `ParseMode.HTML`; the only rendering change is the limit guard/outage distinction.
- **Do not modify:** `apps/bot/ra.py`, `apps/bot/onboarding.py`, `apps/bot/handler_utils.py`, `apps/bot/models.py`, `apps/bot/requirements.txt`, `apps/bot/Dockerfile`, `.github/workflows/azure-deploy.yml`, `README.md`. No `main.py` split, tooling overhaul, scraping fallback or deployment change.

## Review Focus

1. A user has two prompts and double-clicks the older one while its acknowledgement is in flight: create only the older event once, keep the newer token, never edit the resolved prompt on replay (`test_inflight_replay_preserves_other_prompt`, T13).
2. The configured chat and the invoking group both have pins, and the first refresh fails: mark that target **after** its attempt and still refresh and mark the second exactly once (`test_post_create_first_target_failure_does_not_skip_second`, T11).
3. A forced refresh arrives while another is creating the first pin: both must fetch, but only one may send a new message; the second edits the first ID with its own data (`test_two_forced_refreshes_share_one_pin`, T9).
4. A Dice 200 stream reaches EOF after the deadline without yielding a final chunk: reject the late result, even if the body is empty or the last nonempty chunk arrived on time (`test_deadline_at_stream_eof`, T4).
5. Entity-heavy URLs can exhaust Telegram’s raw-byte allowance before the visible-text limit: preserve a 32,768-byte message exactly; adding one byte must replace whole trailing rows with the correct linked footer (`test_raw_limit_exact_and_plus_one`, T7).

---

## File Structure

Baseline: fetched `origin/main` = `709b2b4425c3bb1665d177b150be04f170251cf4`. Anchors are **pre-change**; use their symbols after edits.

| Path | Change and responsibility |
|---|---|
| `docs/superpowers/specs/2026-12-12-phase3-calendar-and-dice-reliability-design.md` | Create: approved design, verbatim. |
| `docs/superpowers/plans/2026-12-12-phase3-calendar-and-dice-reliability.md` | Create: this plan, verbatim. |
| `.github/workflows/test.yml` | Modify only the dummy subcalendar value. |
| `.env.example` | Document the numeric subcalendar field. |
| `apps/bot/settings.py` | Parse the three bounded integers at import. |
| `apps/bot/utils.py` | Harden the existing four-field URL contract. |
| `apps/bot/events_calendar.py` | Typed search result; retain existing POST payload construction. |
| `apps/bot/dice.py` | Validated streaming requests, JSON-LD conversion, single worker. |
| `apps/bot/text.py` | Four new Russian strings, added with their consumers. |
| `apps/bot/main.py` | Search branching, prompt ownership, bounded rendering, refresh, persistence, error handling. |
| `apps/bot/tests/test_settings.py` | Import-time configuration bounds/defaults and safe diagnostics. |
| `apps/bot/tests/test_utils.py` | Accepted/rejected URLs, returned tuple and exact routing errors. |
| `apps/bot/tests/test_events_calendar.py` | Search sentinels, redaction, numeric POST payload. |
| `apps/bot/tests/test_dice.py` | Replace ID/ticket API tests with transport, parser, clock and worker tests. |
| `apps/bot/tests/test_main.py` | Command decisions, token lifecycle, HTML bounds, job races, real persistence, logging. |

**Execution conventions.** Use a clean implementation branch at the pinned base. Git commands run from repo root; test commands run from `apps\bot` under T14 Step 1. Patch where symbols are looked up. No real network, production pickle or system clock delays in unit tests. Keep all existing suites green at each commit: add isolated Dice helpers before switching the public processor; keep the confirmation producer and consumer on the same wire format at each revision.

**Interfaces notation.** `Ctx` = `ContextTypes.DEFAULT_TYPE`; `Data` = mutable PTB chat-data `dict`; `Pending` = token-to-entry `dict`; `Fields` = `dict[str, str]` containing the six event fields in T12. These are notation for ordinary dictionaries, not new persisted classes. `H` = `async (update: Update, context: Ctx) -> None`; async returns below are awaited values. A `Tn.name` reference consumes exactly the signature declared at Tn.

**Commit rule for every writing task, T0–T13:** Step 5 always means `git add -- <exact paths in this task's Files marked create/modify/test>` then `git commit -m "<Step 5 subject>" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>"`. Stage only the indicated paths, including changed tests, not read-only references. Stop on nonzero exit; no empty verification commit.

### T0: Commit the approved design and this plan first

**Files:** Create `docs/superpowers/specs/2026-12-12-phase3-calendar-and-dice-reliability-design.md` and `docs/superpowers/plans/2026-12-12-phase3-calendar-and-dice-reliability.md`; no code.

**Interfaces:**
- Consumes: two UTF-8 Markdown source files in the coordinator’s `files` directory. Approved design SHA-256 `1EF3B3356A38633177B0D744952D7B8B505C3EEA6A3C1044B4FDE450BC576C9B`.
- Produces: the two versioned files above with source-identical contents.

- [ ] **Step 1: Resolve inputs.** Set `PHASE3_ARTIFACTS` to the coordinator's handoff directory containing both source files; don't commit a personal machine/session path. In PowerShell from repo root:

  ```powershell
  $base = '709b2b4425c3bb1665d177b150be04f170251cf4'
  $src = (Resolve-Path -LiteralPath $env:PHASE3_ARTIFACTS -ErrorAction Stop).Path
  $stem = '2026-12-12-phase3-calendar-and-dice-reliability'
  $sourceSpec = Join-Path $src "$stem-design.md"
  $sourcePlan = Join-Path $src "$stem-plan.md"
  $design = "docs\superpowers\specs\$stem-design.md"
  $plan = "docs\superpowers\plans\$stem.md"
  ```

- [ ] **Step 2: Check red.** `git fetch origin main` must succeed; `git rev-parse HEAD origin/main` must print `$base` twice; `git status --short` empty. Both source files must exist; neither destination may exist. Stop on a mismatch.
- [ ] **Step 3: Copy verbatim.** `Copy-Item -LiteralPath $sourceSpec -Destination $design -ErrorAction Stop` and `Copy-Item -LiteralPath $sourcePlan -Destination $plan -ErrorAction Stop`. No reformatting or summaries.
- [ ] **Step 4: Check green.** Before staging, compare `(Get-FileHash $sourceSpec -Algorithm SHA256).Hash` with the approved digest **and** the destination hash; compare `(Get-FileHash $sourcePlan -Algorithm SHA256).Hash` with `(Get-FileHash $plan -Algorithm SHA256).Hash`. Require both pairs equal; this plan does not embed its own hash.
- [ ] **Step 5: Commit** `docs: record phase three calendar and Dice design and plan`. This is the first commit; only the two docs.

### T1: Validate settings before constructing services

**Files:** Modify `apps/bot/settings.py:10-11,26-44,51-56`, `.github/workflows/test.yml:83`, `.env.example` at `TEAMUP_SUBCALENDAR_ID`; test `apps/bot/tests/test_settings.py:4-70`.

**Interfaces:**
- Consumes: `config_env` (dotenv followed by environment overrides); `reload_settings(monkeypatch, announcement_chat_id=None, interval=None, first_run=None)` test helper.
- Produces: `_parse_int_env(name: str, raw: str | None, *, min_value: int) -> int`; `CalendarConfiguration.subcalendar_id: int`, `AnnouncementConfiguration.interval_seconds: int`, `AnnouncementConfiguration.first_run_seconds: int`.

- [ ] **Step 1: Pin import behavior.** Extend `reload_settings(..., subcalendar_id="12345")`: set the parameter instead of the old literal, or delete the variable for `None`; patch `dotenv.dotenv_values` to `{}` for the missing case. In `test_subcalendar_id_is_positive_integer`, try dev and prod: `assert type(id_value) is int and id_value == 12345`. In `test_invalid_bounded_env`, parameterize ID `[None,"0","-1","abc"]`, interval `["0","-5","private-junk"]`, first run `["-1","private-junk"]`; `assert str(exc.value) == f"{name} must be an integer >= {minimum}"`. Keep defaults `3600/60`, accept interval `"1"` and first `"0"`, preserve optional chat ID parsing.
- [ ] **Step 2: Red.** `pytest -q tests\test_settings.py` → ID is a string; invalid bounds accepted or wrong diagnostic.
- [ ] **Step 3: Implement.** Use `int(raw)` and the lower bound. On `TypeError`/`ValueError` raise the specified `ValueError` **from None**; never echo `raw`. Read `TEAMUP_SUBCALENDAR_ID` via `.get` once outside dev/prod branches (minimum 1); interval/first via `.get(..., "3600"/"60")` (minimum 1/0). `first=0` is legal, not a promise of immediate execution. Set `TEAMUP_SUBCALENDAR_ID: "12345"` in CI; annotate the example as a positive numeric Teamup subcalendar ID.
- [ ] **Step 4: Green.** Repeat Step 2 → pass. With T14 environment run `python -c "from settings import CalendarConfiguration as C; assert type(C.subcalendar_id) is int and C.subcalendar_id == 12345"` → exit 0.
- [ ] **Step 5: Commit** `fix: validate numeric Teamup and announcement settings`.

### T2: Enforce URL authority boundaries without stripping valid input

**Files:** Modify `apps/bot/utils.py:111-180`; test `apps/bot/tests/test_utils.py` beside `TestRedactUrlForLog:134`.

**Interfaces:**
- Consumes: stdlib `urlparse`/`urlunparse`; the ordered `allowed_domains` list from the caller.
- Produces: `validate_and_sanitize_url(url: object, allowed_domains: list[str]) -> tuple[bool, str | None, str | None, str | None]`; existing handler dispatch and error mapping remain compatible.

- [ ] **Step 1: Add `TestValidateAndSanitizeUrl`.** With `["ra.co","dice.fm"]`, compare the **full tuple** in parametrized `test_accepts`/`test_rejects`. Accept `https://ra.co/events/1`, `https://DICE.fm/event/x?y=1#z` and its `x;p?y=1#z` variant → `(True, normalized_url, None, lower_host)`; trim outer whitespace, preserve path/params/query/fragment. For `None`, `123`, `""`, `"   "` and malformed bracket syntax expect `(False,None,"Malformed URL",None)`; for no scheme, HTTP and missing domain expect `"URL must include a scheme (https://)"`, `"Only HTTPS URLs are allowed for security reasons"` and `"Invalid URL: missing domain"`, respectively. For `:443`, `:8080`, `:`, `:99999` and a nonnumeric port expect `"URLs with explicit ports are not allowed"`; `@ra.co` and `u:p@ra.co` get `"URLs with authentication credentials are not allowed"`. `evil.ra.co`, `ra.co.evil.com`, `www.ra.co`, `www.dice.fm` at command entry get `"Unsupported domain. Only ra.co, dice.fm are supported"` with the rejected hostname as the fourth value; other failures use `None` there.
- [ ] **Step 2: Red.** `pytest -q tests\test_utils.py::TestValidateAndSanitizeUrl` → explicit ports/empty credentials accepted; blank input has wrong error.
- [ ] **Step 3: Implement.** Reject non-strings/blank before `.strip()`. After scheme/netloc checks reject `"@" in parsed.netloc` or either userinfo field `is not None`; catch `ValueError` reading `.port`; reject any non-`None` port or trailing `:`. Exact-match the lowercase hostname; rebuild netloc from **hostname**, never `parsed.netloc`. Parse failures stay malformed; diagnostics must not echo the original URL. Do not alter `redact_url_for_log`, `format_event_date`, the public entry allowlist or RA regex.
- [ ] **Step 4: Green.** `pytest -q tests\test_utils.py` → validator, logging and date utility tests pass.
- [ ] **Step 5: Commit** `fix: reject explicit ports and empty URL credentials`.

### T3: Fail closed from Teamup search through the create command

**Files:** Modify `apps/bot/events_calendar.py:191-222` and `apps/bot/main.py:43-50,259-293`; test `apps/bot/tests/test_events_calendar.py:148-252,532-541,563-676` and `apps/bot/tests/test_main.py` beside `TestCreateEventLogs:1505`. Read existing POST at `events_calendar.py:225-254`.

**Interfaces:**
- Consumes: T1 `CalendarConfiguration.subcalendar_id: int`; `_parse_events_response(response_data: object) -> list[Event] | None`, `_request_failure(operation: str, error: Exception) -> str`, `_redact_secrets(text: object) -> str`, `create_calendar_event(event: Event) -> bool`.
- Produces: `EventSearchResult(NamedTuple)` with `status: Literal["found","not_found","error"]`, `url: str | None = None`; `search_event(event: Event) -> EventSearchResult`; `create_event_command: H` consumes that result.

- [ ] **Step 1: Pin service and caller decisions.** In `TestSearchEvent`, expect `("found", reader_url+"/events/123")` and `("not_found", None)` for real hit/empty list. Update `test_search_skips_idless_matches` **in place**: `False → EventSearchResult("error")`, `True → ("found","https://teamup.com/public/events/7")`; add all-malformed nonempty rows and bad start times `["bad",None]` (no GET on date failure). Convert search expectations in **all three** `TestRequestFailureLogs` methods, the HTTP case and `test_invalid_events_envelope`; compare tuple values with `==`, not `is`, retaining exact redaction expectations and other functions’ sentinels. Patch subcalendar ID `12345` in `TestCreateCalendarEvent.test_create_calendar_event_success`; inspect `mock_post.call_args.kwargs["json"]["subcalendar_ids"] == [12345]` and item type `int`. Add `TestCreateEventSearch`: real group command fixture, patched scraper + search; `error` or `found` with `None`/`""` → error reply, zero POST; valid `found` → prompt contains the known URL, zero POST; `not_found` → one POST, correct success/error reply. Stub cache refresh in these tests (switch success mock to T11’s helper at T11).
- [ ] **Step 2: Red.** `pytest -q tests\test_events_calendar.py tests\test_main.py -k "SearchEvent or CreateEventSearch or RequestFailureLogs or invalid_events_envelope or CreateCalendarEvent"` → missing result type/ambiguous `None`/caller branching.
- [ ] **Step 3: Implement producer and consumer in one commit.** Parse `startDate` with `strptime(...,"%Y-%m-%dT%H:%M:%S")` under `TypeError`/`ValueError`; log `Invalid event start time for duplicate search: <class>` only. Keep quoted exact-URL query, GET headers/30 s timeout, `raise_for_status`, `_request_failure("Failed to search event", e)` for transport/`ValueError`, separately `_redact_secrets(f"Failed to parse JSON response: {e}")` for JSON errors. Bad envelope → `error`; first parsed truthy ID → `found` with reader URL; **nonempty raw list without usable ID** → log `Calendar search returned no valid events`, `error`; genuinely empty → `No events found`, `not_found`. Do not change the POST. In `main` offload search, normalize `found` without URL to `error`; log `Duplicate check failed; event not created`, reply with `event_creation_error_message`, return on error. Use `search.url` for a valid hit; do not create unless status is explicitly `not_found`. Keep current confirmation producer/consumer together until T13.
- [ ] **Step 4: Green.** Repeat Step 2 → pass; `pytest -q tests\test_events_calendar.py` → existing GET/POST logging coverage remains green.
- [ ] **Step 5: Commit** `fix: prevent automatic creation when duplicate lookup fails`.

### T4: Fetch Dice pages without consuming redirect bodies

**Files:** Modify `apps/bot/dice.py` alongside the imports/getters at `1-49`; test `apps/bot/tests/test_dice.py` alongside existing classes. Leave old processor and tests in service until T6.

**Interfaces:**
- Consumes: T2 `validate_and_sanitize_url`, `redact_url_for_log(url: str) -> str`, `requests.Session.get`, `time.monotonic() -> float`.
- Produces: `_NoRedirectSession(requests.Session)` overriding `resolve_redirects(self, *args, **kwargs) -> Iterator[requests.Response | requests.PreparedRequest]`; `fetch_dice_event_html(url: str) -> tuple[str, str] | None` (decoded HTML, final **validated** full URL).

- [ ] **Step 1: Pin transport with `TestDiceTransport`.** Patch `dice._NoRedirectSession.get` with context-manager responses (`__enter__` returns the response; `iter_content` supplies decoded chunks). Verify valid initial `dice.fm`/`www.dice.fm`, invalid initial URL makes zero calls, all five redirect statuses, relative slug and allowed `www` hop, five redirects plus 200 succeeds; six redirects stop at six GETs. Missing `Location`, absolute/protocol-relative off-domain, HTTP, explicit port, credentials and malformed `http://[::1` → `None`, no target GET. Assert redirect bodies untouched and responses closed. Separately patch `requests.adapters.HTTPAdapter.send` with a **fresh real 308 `requests.Response` per case** (`Location` header, URL, `raw=MagicMock()`, `raw.stream.return_value=iter([b"x"])`). Calling `get(..., allow_redirects=False, stream=True)` on `_NoRedirectSession`: `raw.stream.assert_not_called(); assert not r._content_consumed`; plain `requests.Session` control: stream called and consumed. `list(session.resolve_redirects(r, r.request)) == []` for the override.

  In the same class assert 403/500 → `None`; `RequestException("private-marker")` logs class, not message, query, fragment or redirect target. Exactly `5*1024*1024` decoded bytes passes; one extra byte fails regardless of `Content-Length`. Explicit declared charset decodes correctly, absent charset defaults to UTF-8 even if requests inferred Latin-1, unknown charset falls back to UTF-8 with replacement. Patch the clock in **Dice’s namespace**; before-hop exhaustion makes no request; advance between chunks for an in-stream failure. Record timeouts for 60 then 4 seconds remaining: `(10,60)` then `(4,4)`. **`test_deadline_at_stream_eof`:** an iterator advances the fake clock from 59 to 61 just before `StopIteration`, with zero or one previously good chunk; `assert fetch_dice_event_html(url) is None`.
- [ ] **Step 2: Red.** `pytest -q tests\test_dice.py::TestDiceTransport` → missing session/fetcher. Mocks must not open sockets.
- [ ] **Step 3: Implement.** `ALLOWED_DICE_DOMAINS=["dice.fm","www.dice.fm"]`, `REDIRECT_STATUSES={301,302,303,307,308}`, `MAX_REDIRECTS=5`, `MAX_RESPONSE_BYTES=5*1024*1024`, `FETCH_DEADLINE_SECONDS=60.0`, `CONNECT_TIMEOUT_SECONDS=10.0`. Preserve existing Firefox UA/Accept and `Accept-Language: en-US,en;q=0.5` in `HEADERS`. `_NoRedirectSession.resolve_redirects` returns `iter(())`: requests 2.33.0’s ordinary `allow_redirects=False` still prepares `.next` **and drains the body**. Use nested session/response `with` blocks. Validate initial URL and each `urljoin(current, location)` (catch `ValueError`); reject missing/invalid `Location` without reading a redirect body, logging the target, or following it. Set `deadline=time.monotonic()+FETCH_DEADLINE_SECONDS` **once**; before each of at most six GETs require `remaining=deadline-time.monotonic()` > 0. Log `Retrieving the URL: {redact_url_for_log(current)}`; send `headers=HEADERS`, `timeout=(min(10,remaining),remaining)`, `stream=True`, `allow_redirects=False`. Only 200 reads `iter_content(chunk_size=65536)` into a bounded bytearray. Reject a byte count above the cap or `time.monotonic() > deadline` after a yield **or at EOF**. Use `r.encoding` only for explicit `charset=`, else UTF-8; `errors="replace"` and UTF-8 fallback on `LookupError`. Other status → `Failed to retrieve Dice page: HTTP <status>`; `RequestException` → `Failed to retrieve Dice page: <class>`; rejected redirect → static validator reason; exhausted deadline/count → `Dice fetch deadline exceeded`/`Too many Dice redirects` and `None`. Never log exception bodies, rejected URL or raw location.
- [ ] **Step 4: Green.** Repeat Step 2 → pass including the **ordinary Session control**. Existing processor still runs the old code at this intermediate commit.
- [ ] **Step 5: Commit** `feat: add bounded validated Dice page transport`.

### T5: Parse the first usable JSON-LD event in calendar time

**Files:** Modify `apps/bot/dice.py`; test `apps/bot/tests/test_dice.py` next to T4’s transport cases.

**Interfaces:**
- Consumes: `BeautifulSoup(markup, "html.parser")`, `CalendarConfiguration.timezone: str`, `models.Event(title, start_time, end_time, location, url, description, event_id=None)`.
- Produces: `parse_dice_json_ld(html: str, url: str) -> Event | None`; `url` is the final validated URL supplied by T4, not a link read from the HTML.

- [ ] **Step 1: Add `TestParseDiceJsonLd`.** Build offline script tags with `json.dumps`; include invalid JSON before valid blocks, list root, string/list `@type`, node that is both event and `@graph` (parent wins if usable, child wins if parent invalid), wrong type, empty/missing/wrong-type name/dates, impossible date and later usable candidate, no script/empty body → `None`. Assert exact title, optional description, location and URL: e.g. `https://www.dice.fm/event/slug;p?code=x#s` → `https://www.dice.fm/event/slug`. Location matrix: string; dict name preferred; dict address `streetAddress` string; string address; non-string street/name or missing location → `""` when no fallback. With `Europe/London`: `2026-12-12T23:00:00Z` → `2026-12-12T23:00:00`, `2026-07-12T23:00:00+00:00` → `2026-07-13T00:00:00`; cover `+0000`, fractional seconds, naive local unchanged. Test both start **and** end. Invalid zone → `None` for naive and aware dates; `9999-12-31T23:59:59-12:00` in UTC → conversion overflow, skip candidate (return `None` if last).
- [ ] **Step 2: Red.** `pytest -q tests\test_dice.py::TestParseDiceJsonLd` → no parser.
- [ ] **Step 3: Implement.** Resolve `ZoneInfo(CalendarConfiguration.timezone)` **before** choosing candidates; catch `ZoneInfoNotFoundError`/`ValueError`, log `Invalid calendar timezone` without the value. Read all `script[type="application/ld+json"]` in document order; `json.loads(tag.string or tag.get_text())`, skip invalid JSON. Walk lists in order and dict itself before its `@graph` list. Match exactly `Event`/`MusicEvent` incl. a list containing either; require nonempty strings for `name/startDate/endDate`. Parse `datetime.fromisoformat`; aware → `astimezone(tz)`, naive stays local; format both `%Y-%m-%dT%H:%M:%S`. On `ValueError`/conversion `OverflowError`, keep looking. Only string descriptions; location per Step 1; create the first usable `Event`, removing params/query/fragment with `urlparse`/`urlunparse`; otherwise `None`. No network or fallback here.
- [ ] **Step 4: Green.** Repeat Step 2 → pass incl. winter/summer rollover and overflow recovery.
- [ ] **Step 5: Commit** `feat: parse Dice JSON-LD events in the calendar timezone`.

### T6: Switch Dice processing to one worker and retire the ticket API

**Files:** Modify `apps/bot/dice.py:1-107`, `apps/bot/tests/test_dice.py:1-206`, `apps/bot/tests/test_main.py:1530-1580` (`TestCreateEventLogs.test_dice_url_reaches_scraper_but_not_logs`).

**Interfaces:**
- Consumes: T4 `fetch_dice_event_html(url: str) -> tuple[str, str] | None`; T5 `parse_dice_json_ld(html: str, url: str) -> Event | None`.
- Produces: `_fetch_and_parse_dice_event(url: str) -> Event | None`; `async process_dice_event(url: str) -> Event | None` (existing main import).

- [ ] **Step 1: Replace obsolete tests at cutover.** Keep T4/T5 suites. Rewrite `TestProcessDiceEvent`: mocked 308 to relative slug → 200 JSON-LD → `assert (event.title,event.start_time,event.url) == ("Night","2026-07-13T00:00:00","https://dice.fm/event/night")`; failed fetch skips parser, unusable/empty page yields `None`. Spy on `asyncio.to_thread` with a wrapping `AsyncMock` to assert **one** submission of `_fetch_and_parse_dice_event, url`. Adapt the existing heartbeat: instrument `dice.fetch_dice_event_html` **and** `dice.BeautifulSoup` (wrapping the real parser); on each entry signal the loop and wait on that phase’s own bounded `threading.Event`. The heartbeat releases each phase only **after** its entry (`finally` release both). Assert both releases were observed, `fetch_tid == parse_tid != loop_tid`, and the parsed fields. Update the main log test: patch `dice._NoRedirectSession.get`, return a context-manager 200 with `<html></html>`; `assert get.call_args.args[0] == url`; retain both formatters, all three full input URLs, expected `Retrieving the URL: {logged_url}` and hidden-part assertions.
- [ ] **Step 2: Red.** `pytest -q tests\test_dice.py tests\test_main.py -k "TestProcessDiceEvent or dice_url_reaches_scraper_but_not_logs"` → old processor uses wrong seam. Keep the red run offline: while the old processor exists, intercept `urllib.request.urlopen` with a fail-fast test stand-in; remove the stand-in at cutover.
- [ ] **Step 3: Implement.** `return await asyncio.to_thread(_fetch_and_parse_dice_event, url)` is the entire async boundary. Worker fetches once and, only on success, passes the unpacked `(html, final_url)` to T5. Remove `get_dice_event_id`, `get_event_details`, `urllib.request`, ticket_types calls and Dice’s `format_event_date` import. Remove legacy getter-only tests/imports, not their replacement behavioral coverage. Keep the url utility and RA unchanged. Missing JSON-LD flows into the existing command error reply.
- [ ] **Step 4: Green.** `pytest -q tests\test_dice.py tests\test_main.py::TestCreateEventLogs` → all pass; neither parsing nor network I/O runs on the event loop. Cancellation stops waiting, not an already-blocked worker; no claim that a thread can be killed at 60 s.
- [ ] **Step 5: Commit** `fix: process Dice event pages in a single worker`.

### T7: Fit whole event lines inside both Telegram limits

**Files:** Modify `apps/bot/main.py:21-22,636-649`, `apps/bot/text.py` beside `upcoming_events_header`/`no_upcoming_events_message`; test `apps/bot/tests/test_main.py` beside `TestGetRaveMessage:467-657`. Read `apps/bot/models.py:29-37`; **do not edit it**.

**Interfaces:**
- Consumes: `str(event: Event) -> str` (already escaped HTML), `get_calendar_link() -> str`, `MessageLimit.MAX_TEXT_LENGTH` (4096).
- Produces: `MAX_MESSAGE_HTML_BYTES=32768`, `_visible_text(html_text: str) -> str`, `_fits_telegram(html_text: str) -> bool`, `format_rave_message(events: list[Event]) -> str`, `events_truncated_message: str`. Both rendering paths ultimately call this formatter.

- [ ] **Step 1: Add `TestFormatRaveMessage`.** Compute independent visible lengths with stdlib `HTMLParser(convert_charrefs=True)` collecting data; raw length is `len(output.encode("utf-8"))`. No events → original header + empty-week message. Two real events, pad title to **exactly 4096 visible code points** using emoji; `assert result == header + "".join(lines)` incl. final newline. `&amp;` counts once; `&lt;b&gt;` is visible text, not markup. For 300 distinct rows assert both limits, exact longest prefix and exact omitted count: enumerate candidate prefixes with the correctly counted footer as an independent oracle. Patch reader URL containing `&` and `"`; require escaped `href`. Single oversized first line → header + footer counting all; never a sliced tag or event.

  **`test_raw_limit_exact_and_plus_one`:** use two genuine `Event`s, first short. Measure baseline HTML bytes, append `(32768 - baseline_bytes) // 10` literal ampersands to the second URL (escaped as `&amp;` in **both** href and link text), then pad its ASCII title by the remaining 0–9 bytes. Assert fixture raw length `== 32768` and visible length `< 4096`, output byte-for-byte unchanged. Append `"x"` to that title, assert input raw length `== 32769` and still `< 4096` visible; expect **exactly** header + first whole line + escaped footer for `count=1`.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py::TestFormatRaveMessage` → no bounded formatter.
- [ ] **Step 3: Implement.** In `text.py` set `events_truncated_message = '…и ещё {count}. Все ивенты в <a href="{url}">календаре</a>.'`. `_visible_text` strips actual tags with `re.sub(r"<[^>]+>", "", html_text)` **before** `html.unescape`. `_fits_telegram` applies inclusive code-point and UTF-8 byte bounds (not UTF-16 units or bytes of visible text). Assemble each `str(event) + "\n"` once. Return original full text if it fits **without** reserving footer room. Otherwise select the longest whole prefix that fits **with its actual remaining-count footer** and `html.escape(get_calendar_link(), quote=True)`; permit zero rows. Running prefix lengths avoid quadratic concatenation. Replace the old event loop in `get_rave_message` with this formatter; T8 distinguishes cold failure from an empty successful list.
- [ ] **Step 4: Green.** `pytest -q tests\test_main.py -k "FormatRaveMessage or GetRaveMessage"` → all pass incl. old formatting/legacy fields; both measured boundaries hold.
- [ ] **Step 5: Commit** `fix: bound calendar messages by visible characters and raw HTML bytes`.

### T8: Preserve the freshest cache and distinguish an outage from an empty week

**Files:** Modify `apps/bot/main.py:625-663`, `apps/bot/text.py` beside `no_upcoming_events_message`; test `apps/bot/tests/test_main.py:357-657`.

**Interfaces:**
- Consumes: `get_events() -> list[Event] | None`, `Cache.update(events: list[Event]) -> None`, T7 `format_rave_message(events: list[Event]) -> str`.
- Produces: `async update_cache(context: Ctx, chat_data: Data | None = None) -> bool`, `_is_aware(value: datetime.datetime) -> bool`, `_cache_needs_refresh(cache: Cache | None) -> bool`, `async get_rave_message(context: Ctx) -> str`, `calendar_unavailable_message: str`.

- [ ] **Step 1: Extend existing tests.** In `TestUpdateCache`, assert `True` on `[]`/list, `False` on `None`; preserve previous cache identity/timestamp/events on failure and accept a legacy naive timestamp. Pass an **empty** target dict as `chat_data=` and assert the context cache is untouched. In `test_older_fetch_cannot_replace_newer_cache`, arrange a newer **aware** cache write after fetch starts but before its result is applied (controlled UTC clock/barrier); `assert await update_cache(...) is True`, newer object/events/timestamp unchanged. Preserve genuine-empty vs malformed-envelope tests. In `TestGetRaveMessage.test_get_rave_message_refreshes_missing_cache` make refresh return `False` without inserting data; assert exactly header + unavailable text, **not** no-events. Warm stale + `False` → original events; successful cold `[]` → original no-events copy. Keep the four `assert_awaited_once_with(context)` calls and fresh same-day/naive/local-midnight cases.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py -k "UpdateCache or GetRaveMessage"` → old return is `None`, no target override, cold error appears empty.
- [ ] **Step 3: Implement.** In `text.py`: `calendar_unavailable_message = "Календарь сейчас недоступен. Попробуй чуть позже."`. In `update_cache` select data with `context.chat_data if chat_data is None else chat_data` (never `or`); capture aware UTC `started` **before** `await asyncio.to_thread(get_events)`. `None` → warning and `False`, no write. Re-read target cache **after** the await; if aware `last_update > started` log that a newer write won, return `True` without changing it. Awareness requires both `tzinfo` and `utcoffset()` non-`None`. Else create `Cache` only if missing, call existing `cache.update(events)`, store, log and return `True`. Do not change `Cache` or add persisted sequencing metadata. `/rave` consults `_cache_needs_refresh`, calls `await update_cache(context)` if stale, then re-reads. No cache → unavailable; otherwise format `cache.events`, even if the latest attempt failed. Do not lock `/rave`.
- [ ] **Step 4: Green.** Repeat Step 2 → pass incl. actual calendar-date rollover and stale writes.
- [ ] **Step 5: Commit** `fix: preserve newer calendar data and report cold-start outages`.

### T9: Serialize and isolate announcement updates, including failure paths

**Files:** Modify `apps/bot/main.py:500-633`; test `apps/bot/tests/test_main.py:134-354` (`TestUpdateAnnouncement`).

**Interfaces:**
- Consumes: T7 `format_rave_message`, T8 `_cache_needs_refresh`, T8 `update_cache`, existing `is_recoverable_announcement_edit_error(error_message: str) -> bool`.
- Produces: `_announcement_locks: dict[tuple[int,int], asyncio.Lock]`, `_announcement_lock(chat_id: int) -> asyncio.Lock`, `async update_announcement(context: Ctx, chat_id: int, force_refresh: bool = False, chat_data: Data | None = None) -> None`, `record_announcement_update_status(context: Ctx, outcome: str, reason: str, chat_data: Data | None = None) -> None`, `async clean_up_old_announcement(context: Ctx, chat_id: int, message_id: int) -> None`.

- [ ] **Step 1: Rebase all eight existing tests onto the real announcement path.** Remove their `main.get_rave_message` patches; seed `Cache(aware_now, [])` or mock `main.update_cache` with an async side effect **writing a fresh `Cache` into the actual `chat_data` and returning `True`**. For fixed message expectations patch `main.format_rave_message` synchronously. Preserve edit, unchanged/re-pin, failed re-pin, stale-ID replacement/cleanup, bad HTML, send/pin failure and legacy status assertions. New cases: cold and warm failed refresh → zero send/edit/pin/cleanup, `outcome=="failure"` with exact reason from Step 3; explicit empty target receives cache/ID/status while context dict unchanged; `Forbidden` and `TimedOut` on edit produce `edit failed: {e.message}`, no replacement. Make unpin **and** delete throw `Forbidden` during recovery; both attempted, warnings only, success retained. Assert `force_refresh=True` on a fresh cache calls `update_cache` once. Two non-forced concurrent cold calls in one chat send **once**; two `asyncio.run` calls in a sync test return distinct locks for the same chat (retain references to both loops; same live loop/chat returns same lock).

  **`test_two_forced_refreshes_share_one_pin`:** first real `update_announcement(..., force_refresh=True)` fetches week A then pauses inside mocked `send_message`; start a second forced update for the same chat, signal it has entered the task, observe no second fetch/send while blocked. Release the first send with message ID 77; await both with a bounded timeout. Assert two fetches (A then B), one send, one edit of ID 77 containing week B, success and same stored ID. Use events, not timing guesses.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py::TestUpdateAnnouncement` → no forced/target API or lock; outage or non-`BadRequest` path wrong.
- [ ] **Step 3: Implement.** Lock only inside `update_announcement`, around the **entire** read/fetch/edit-or-create/pin/cleanup sequence. `_announcement_lock` uses module-level `.setdefault((id(asyncio.get_running_loop()),chat_id), asyncio.Lock())`; never persist/re-enter it. Select the explicit dict by `is None`. If forced or stale, call `await update_cache(context, chat_data=data)` once; on `False`, log and record `failure`, reason `calendar fetch failed` (cold) or `calendar fetch failed (kept cached events)` (warm), return **without publishing**. On success re-read the target cache; use `format_rave_message(cache.events)` directly. Every announcement ID and per-chat status access uses `data`, every status call passes `chat_data=data`, still pop only the legacy status in `bot_data`. Keep stale-ID replacement, unchanged re-pin, other `BadRequest` failure, ID stored before pin, and existing timestamp/reason semantics. Place `except TelegramError` **after** `except BadRequest` on edit; log, record `failure` / `edit failed: {e.message}` and return. Both old-message cleanup operations separately catch/log `TelegramError`; never replace a previously recorded success.
- [ ] **Step 4: Green.** Repeat Step 2 → pass, including old-message recovery, cold/warm failures and both concurrency tests.
- [ ] **Step 5: Commit** `fix: serialize target-chat announcement updates and record outages`.

### T10: Fetch Teamup once on every tick and every `/update`

**Files:** Modify `apps/bot/main.py:101-105,513-516`; test `apps/bot/tests/test_main.py:86-132,1296-1314`.

**Interfaces:**
- Consumes: T9 `async update_announcement(context: Ctx, chat_id: int, force_refresh: bool = False, chat_data: Data | None = None) -> None`, `context.job.chat_id: int`.
- Produces: `async update_announcement_timer(context: Ctx) -> None` and `update_command: H`; both delegate exactly once with `force_refresh=True`.

- [ ] **Step 1: Pin callers and real fetch count.** Add `test_timer_forces_announcement_refresh`, assert `update_announcement.assert_awaited_once_with(context, job.chat_id, force_refresh=True)`. In `TestHandlerRouting.test_public_group_commands_run`, replace the direct cache assertion with `update_cache.assert_not_awaited()` and force the single announcement await; keep its public `/createevent` case. Add `test_refresh_trigger_fetches_once` using a fresh existing cache, real refresh functions, mocked Teamup boundary and mocked Telegram methods: run two timer ticks on the same calendar day → two GETs; run a group `/update` with a failed fetch (cold or stale) → exactly one GET, zero send/edit/pin and failure status. Exercise job names for configured and `/set` manual timers without altering scheduling intervals.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py -k "timer_forces_announcement_refresh or public_group_commands_run or refresh_trigger_fetches_once"` → forced flag missing, cached tick skips GET or command fetches twice.
- [ ] **Step 3: Implement.** Timer: `await update_announcement(context, context.job.chat_id, force_refresh=True)`. `/update`: leave `should_ignore_command` first; remove standalone `await update_cache(context)`, call `await update_announcement(context, update.effective_chat.id, force_refresh=True)`. No admin gate or schedule changes.
- [ ] **Step 4: Green.** Repeat Step 2 → both job types and `/update` fetch once per invocation irrespective of cache age.
- [ ] **Step 5: Commit** `fix: refresh Teamup on every announcement tick and update command`.

### T11: Refresh and persist the right chat immediately after creation

**Files:** Modify `apps/bot/main.py:284-293` and add a helper beside `update_announcement`; test `apps/bot/tests/test_main.py` beside `TestUpdateAnnouncement:134`, `TestCreateEventSearch` (T3). T13 wires the same helper into the token-confirmation path.

**Interfaces:**
- Consumes: T8 `update_cache`, T9 `update_announcement`, `AnnouncementConfiguration.chat_id: int | None`, `application.chat_data` (live per-ID dicts), `application.mark_data_for_update_persistence(chat_ids={target})` (synchronous).
- Produces: `async refresh_after_event_created(context: Ctx, invoking_chat_id: int) -> None`; direct `create_event_command: H` always awaits it once **after** successful creation, not after failed POST.

- [ ] **Step 1: Add `TestPostCreateRefresh` and update T3’s success seam.** In `TestCreateEventSearch`, capture order `POST, reply, refresh`; parameterize `reply_text` success/`TelegramError`: exactly one refresh with invoking ID for both, no refresh for failed POST/search error. Use distinct real dicts (app mapping backed by `defaultdict(dict)`, context dict identical to invoking entry). Cases: configured == invoking → one announcement, no cache-only fetch; no config + invoking pin → refresh invoking; neither → only `update_cache(context)`; configured != DM without pin → forced announcement on **the exact configured dict**, mark `{CFG}`, then cache-only DM refresh; DM status and ID unchanged. Isolate that last fallback in one assertion: if real, it may update **only the DM cache**, never copy configured data. With real `update_announcement`, mocked Teamup and mocked Telegram, verify only configured target gets its own fetched cache, pin ID and status during its update. Cover raised cache fallback (log class only, no rethrow).

  **`test_post_create_first_target_failure_does_not_skip_second`:** configured chat A, invoking group B **with** its own pin. First awaited refresh mutates A, then raises `RuntimeError("private-marker")`; second succeeds on B. In synchronous `mark` side effect inspect the corresponding post-attempt state. `assert trace == [("refresh",A),("mark",A),("refresh",B),("mark",B)]`; assert correct dict identities, no cache-only call, log contains class but not marker.

  Add `test_post_create_pickle_round_trip` (parameterize marking enabled/disabled, fresh `tmp_path` per case). Use real `ApplicationBuilder().token("123:ABC").persistence(PicklePersistence(tmp_path/"bot_data")).updater(None).build()`, patch `ExtBot.initialize`/`shutdown` with `AsyncMock`, `await app.initialize()`. Build an actual `CallbackContext(app, chat_id=DM)`; exercise **the helper**, not an unrelated direct persistence write. Use offline mocked bot/Teamup or a target refresh side effect that writes a known primitive into the supplied dict. Let the real mark run; in the control, suppress **only** `Application.mark_data_for_update_persistence`. After `await app.update_persistence(); await app.shutdown()`, bind a new `PicklePersistence` reader for the same path to the fake bot (`reader.set_bot(app.bot)`); `(await reader.get_chat_data())` contains that configured-chat write **only** with marking. Don’t manually mark it in the positive test: that would mask the regression.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py -k "PostCreateRefresh or CreateEventSearch"` → missing helper; direct reply failure currently skips refresh.
- [ ] **Step 3: Implement.** Build an ordered list: configured chat if non-`None`, then invoking chat if `(application.chat_data.get(invoking_chat_id) or {}).get("announcement_id") is not None` and not already targeted. For each, inside `try`, pass `context.chat_data` when target == invoking; otherwise use **`application.chat_data[target]`**, not `.get(target,{})`: PTB’s mapping proxy over a defaultdict returns the live dict even for a missing ID. `await update_announcement(context, target, force_refresh=True, chat_data=data)`. Catch `Exception` **only at this post-success boundary**, log `Post-create announcement refresh failed: <class>` and continue. In per-target `finally`, call `context.application.mark_data_for_update_persistence(chat_ids={target})` **after** the attempt: normal update/job marking would miss a remote chat. If invoking ID is not a target, separately `await update_cache(context)`; catch/log `Post-create cache refresh failed: <class>` without rolling back success. On direct create, keep success log; wrap only success `reply_text` in `except TelegramError` (log `Failed to send event-created reply: {e.message}`), then always await the helper. No fire-and-forget task or latency promise.
- [ ] **Step 4: Green.** Repeat Step 2 → all pass, including positive/negative real PTB reload; do not infer durability from a mock call alone.
- [ ] **Step 5: Commit** `fix: refresh and persist the pinned announcement after event creation`.

### T12: Add pickle-compatible pending confirmation storage

**Files:** Modify `apps/bot/main.py` beside the module constants at `78-85` and before `create_event_command:195`; test `apps/bot/tests/test_main.py` beside the callback fixtures at `1231-1250`. No live button cutover in this task.

**Interfaces:**
- Consumes: `models.Event`, `secrets.token_urlsafe(8) -> str`, caller-provided wall-clock epoch seconds.
- Produces: `PENDING_DUPLICATES_KEY="pending_duplicate_events"`, `PENDING_DUPLICATE_TTL=900.0`, `MAX_PENDING_DUPLICATES=50`, `EVENT_FIELDS=("title","start_time","end_time","location","url","description")`; `_pending_duplicates(chat_data: Data) -> Pending`, `_valid_pending_entry(entry: object) -> bool`, `_pending_expired(entry: dict, now: float) -> bool`, `_prune_pending_duplicates(pending: Pending, now: float, keep: str | None = None) -> None`, `_store_pending_duplicate(chat_data: Data, owner_user_id: int, event: Event, now: float) -> str`, `_event_from_pending(ev: Fields) -> Event`.

- [ ] **Step 1: Add `TestPendingDuplicates`.** Missing/string/list container becomes the stored empty dict; an existing dict is returned by identity. Invalid entries (not dict, owner `"7"` or `True`, bad timestamp type, missing event key, non-string field) are pruned. `age=899.9` valid, `age=900.0` and negative age expired; optional `keep` retains the addressed entry during expiry pruning. Store 51 with increasing timestamps within TTL → exactly 50 survivors, oldest gone, another chat unaffected. Force a token collision then fresh value (`token_urlsafe` called with `8` each time); old entry intact. For a real event with a `None` field expect `entry == {"owner_user_id":7,"created_at":now,"event":{...six string fields...}}` (`None` → `""`); verify recursively primitive values and `pickle.loads(pickle.dumps(chat_data)) == chat_data`. `_event_from_pending` with extra fields (including `event_id`) reconstructs only six fields; `assert rebuilt.event_id is None`.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py::TestPendingDuplicates` → no helpers.
- [ ] **Step 3: Implement the synchronous helpers.** Repair only this key, not unrelated `chat_data`; validate integer owner excluding bool, numeric `created_at`, every named field present and `str`, ignore extras. Expiry is `not (0 <= now-entry["created_at"] < 900.0)`; prune invalid/expired except `keep`, then evict by smallest `created_at` until at most 50 remain. Prune before insertion, regenerate collisions, store `{f: str(getattr(event,f) or "") for f in EVENT_FIELDS}`, prune again. Rebuild with **explicit** `Event(title=..., start_time=..., end_time=..., location=..., url=..., description=...)`, never `Event(**ev)`. Use wall time from `time.time()` at handler call sites, not monotonic time across restarts. No new `user_data` state.
- [ ] **Step 4: Green.** Repeat Step 2 → pass including eviction, collision, malformed/extra fields and pickle round trip.
- [ ] **Step 5: Commit** `feat: add expiring per-chat duplicate confirmation records`.

### T13: Issue and consume owner-bound buttons without overwriting resolved prompts

**Files:** Modify `apps/bot/main.py:259-324`, `apps/bot/text.py` by duplicate prompt copy; test `apps/bot/tests/test_main.py:1231-1250,1438-1502` and T3’s `TestCreateEventSearch`.

**Interfaces:**
- Consumes: T3 `EventSearchResult` and `create_calendar_event(event: Event) -> bool`; T12 pending helpers; T11 `refresh_after_event_created(context: Ctx, invoking_chat_id: int) -> None` (async); `BotConfiguration.admin_id: int`.
- Produces: `create_event_command: H`, `button_click_handler: H`, `async _safe_answer(query: CallbackQuery, text: str | None = None, show_alert: bool | None = None) -> None`, `async _safe_edit(query: CallbackQuery, text: str) -> None`; `DUP_CALLBACK_RE=re.compile(r"^dup:(create|skip):([A-Za-z0-9_-]{1,32})$")`, `LEGACY_DUP_CALLBACKS={"duplicate_event_create","duplicate_event_skip"}`; `duplicate_event_expired_message: str`, `duplicate_event_not_owner_message: str`.

- [ ] **Step 1: Pin issuing/consuming together.** On a found duplicate, inspect `reply_markup.inline_keyboard[0]`: both values match `^dup:(create|skip):[A-Za-z0-9_-]{11}$`, token identical, within 64 UTF-8 bytes; stored owner and fields match event, unrelated `user_data` unchanged. Give `_routing_context` a real `chat_data` dict (preserve legacy `pending` in `user_data` for old-callback tests); add `data=` to `_callback_update` so `None` and both wire formats are expressible. Keep `test_old_callback_ack_only`: private non-admin/inline-only legacy answer once, old user state unchanged. Rewrite `test_allowed_callback` for real tokens in group and admin DM: capture order `answer, POST, edit, refresh`; compare the reconstructed six fields, not object identity; no second search. Add `TestDuplicateCallback` cases:

  | Click | Required assertion beyond **one** answer per click |
  |---|---|
  | No message, missing `from_user` (mock query), non-string data, malformed action/token | Plain answer, no edit/POST; guard before accessing `.id`. |
  | Legacy create/skip in group | Pop clicker’s old `user_data["event"]`; expired toast only, never edit. |
  | Group non-owner / admin on another owner’s entry | Non-owner: exact not-owner text, `show_alert=True`, entry retained, no edit/POST. Admin: may act. |
  | Unknown/evicted/replayed token vs present expired/invalid entry | Former: expired toast, **no edit**. Latter: pop, expired toast **and edit its own prompt**. |
  | Skip with question plus URL, unrelated text, or `None` | Replace only the question, retaining URL when present; otherwise exact `duplicate_event_message`, no create/refresh. |
  | Create POST `False`; `query.answer` raises stale `BadRequest`; edit raises `TelegramError` | Failed POST: error edit, no refresh. Stale answer: still consumed and acted on. Edit failure after success: refresh still awaited. |

  **`test_inflight_replay_preserves_other_prompt`:** store older A and newer B for the **same owner/chat**. Suspend A’s first `_safe_answer` via its `query.answer` side effect (bounded events); click A again before releasing. Assert A already popped, B remains; second query gets only `duplicate_event_expired_message` and no edit. Release and finish: one POST with A’s fields, one success edit and refresh. Click A once more **after** resolution: still only a toast, no edit overwriting `event_created_message`.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py -k "CreateEventSearch or DuplicateCallback or old_callback_ack_only or allowed_callback"` → static buttons, wrong owner/state or replay edits.
- [ ] **Step 3: Implement.** Add exact copy in `text.py`:

  ```python
  duplicate_event_expired_message = "Эта кнопка уже не работает. Отправь /createevent ещё раз."
  duplicate_event_not_owner_message = "Эти кнопки только для того, кто добавлял ивент."
  ```

  On `found`, store with `time.time()` and the effective user ID, issue `dup:create:{token}` / `dup:skip:{token}`, keep question + duplicate URL, stop writing `context.user_data["event"]`. Handler guards **in order**: missing message → missing user → private non-admin → non-string data → legacy → regex mismatch → token lookup. Use plain answers for non-actions, legacy/unknown toast without edits; a present malformed/expired record is removed and its own prompt expired. Check owner/admin **before** removing a live entry. For an authorized action `pending.pop(token)` **before the first await**, prune other records, then answer **before** slow work. Skip uses `isinstance(query.message.text,str)` and substring check; create goes straight to `await asyncio.to_thread(create_calendar_event, _event_from_pending(entry["event"]))`. Safe-edit to success/failure; on success always `await refresh_after_event_created(context, query.message.chat_id)`. `_safe_answer`/`_safe_edit` catch and log `TelegramError`; edit with `text=text, disable_web_page_preview=True`, no keyboard. Callback notices <200 characters. No unconditional early `query.answer`, re-search, new global callback handler or user event storage.
- [ ] **Step 4: Green.** Repeat Step 2 and run `pytest -q tests\test_main.py` → pass; both success paths refresh, all guards/registration and existing moderation behavior remain intact.
- [ ] **Step 5: Commit** `fix: bind duplicate confirmations to their owner and token`.

### T14: Verify CI parity, persistence compatibility and the change boundary

**Files:** Verify exactly the **15** paths in File Structure; read `.github/workflows/test.yml:25-48,58-85`, `apps/bot/requirements.txt:1-8` and the protected-file list. **Modify none** in this gate.

**Interfaces:**
- Consumes: T0’s docs, T1–T13’s exact interfaces and tests, including the unchanged real legacy pickle reader in `apps/bot/tests/test_models.py::TestEvent::test_legacy_pickle_renders_null_fields`.
- Produces: full-head SHA, full test count, CI-parity and scope results; handoff notes for the PR and post-merge verification. No code or deployment interface.

- [ ] **Step 1: Verify runtime and CI environment.** From repo root in a Python 3.11 shell with the pinned requirements and CI’s `flake8`/`black`:

  ```powershell
  Set-Location apps\bot
  $env:ENVIRONMENT='dev'; $env:BOT_TOKEN='dummy_token'; $env:BOT_TOKEN_DEV='dummy_dev_token'
  $env:TEAMUP_API_KEY='dummy_api_key'; $env:TEAMUP_API_KEY_DEV='dummy_dev_api_key'
  $env:TEAMUP_CALENDAR_KEY='dummy_calendar_key'; $env:TEAMUP_CALENDAR_KEY_DEV='dummy_dev_calendar_key'
  $env:TEAMUP_CALENDAR_READER_KEY='dummy_reader_key'; $env:TEAMUP_SUBCALENDAR_ID='12345'
  $env:ADMIN_ID='123456'; $env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'
  python -c "import sys,telegram,requests,bs4; assert sys.version_info[:2]==(3,11) and telegram.__version__=='20.6' and requests.__version__=='2.33.0' and bs4.__version__=='4.12.3'"
  ```

  Use a clean test environment without a real `.env`, secrets or production `bot_data`. Stop on every nonzero exit; install missing dependencies only if a command reports them missing. The spec’s **635 passed** is a baseline, not a result for the implementation.
- [ ] **Step 2: Run the CI lint and formatting commands.** Run each of the two exact `flake8` commands and `black --check --diff .` in Global Constraints. Expected hard count 0, advisory exit 0, Black clean at 88. No new suppressions or tooling changes.
- [ ] **Step 3: Exercise all tests and compile.** From `apps\bot`: `pytest -v --tb=short` → all pass, including offline real PTB persistence/control and unchanged old-pickle test. `python -m py_compile settings.py utils.py events_calendar.py dice.py text.py main.py tests\test_settings.py tests\test_utils.py tests\test_events_calendar.py tests\test_dice.py tests\test_main.py` → exit 0. `python -c "import main, settings; assert type(settings.CalendarConfiguration.subcalendar_id) is int"` → exit 0.
- [ ] **Step 4: Check the entire net diff.** From repo root:

  ```powershell
  $base = '709b2b4425c3bb1665d177b150be04f170251cf4'
  git --no-pager diff --exit-code $base -- apps\bot\ra.py apps\bot\onboarding.py apps\bot\handler_utils.py apps\bot\models.py apps\bot\requirements.txt apps\bot\Dockerfile .github\workflows\azure-deploy.yml README.md
  git --no-pager diff --name-status $base
  git --no-pager diff $base -- .github\workflows\test.yml
  git --no-pager diff --check $base
  git status --porcelain --untracked-files=all
  ```

  Protected diff empty, exit 0; names exactly the 15 mapped files (two added docs, thirteen modifications); single numeric CI env change; diff check clean, no local/untracked changes.
- [ ] **Step 5: Record verified revision; no empty commit.** `git rev-parse HEAD` and `git --no-pager log --reverse --format="%s%n%(trailers:key=Co-authored-by)" "$base..HEAD"` → docs first, every writing commit ends with `Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>`. Record results at that SHA; repair failures in their owning tasks with the same trailer and rerun T14. In the PR handoff note: confirmation is at-most-once **in-process**, not crash-safe before the next pickle flush (default 60 s/shutdown); canonical Dice slug without params/query/fragment may miss older exact-URL Teamup rows, RA unaffected; production integer settings were checked **2026-12-12** per spec, not newly verified here. After merge/deployment, have the authorized operator verify a real Dice short link creates the right calendar-local time, user B cannot confirm A’s prompt, a double-click creates once, the configured pin refreshes during creation and `/status` reports the latest result. Keep live evidence separate from CI; do not assert Azure reproduced the locally observed Dice API 403.

## Self-Review

| Approved design | Owning implementation and evidence |
|---|---|
| §§1–5: scope, rationale, selected approach, constraints, user decisions | Global Constraints, T0, T1, T2, T6, T10–T14. No httpx/PTB upgrade, private/group policy change, third-party scraper or persistence migration. |
| §6.A / acceptance 1, 9 | T1 numeric payload source; T3 three-state service and sole automatic POST decision, including error logs, invalid IDs/dates and missing found URL. |
| §6.B / acceptance 2, 10 | T12 schema/expiry/cap/pickle; T13 token producer and consumer, replay/legacy toast, owner/admin, stale Telegram queries and process-only guarantee. |
| §6.C / acceptance 3–6 | T7 exact plain/HTML limits; T8 stale-write fence and cold/warm `/rave`; T9 locks, status/error/cleanup; T10 every tick/command; T11 both target dictionaries, post-mutation marks and real restart control; T13 button success wiring. |
| §6.D.1–4 / acceptance 7–8 | T2 authority and input matrix; T4 requests override, hops, decoded cap, deadline, charset; T5 first usable JSON-LD/dates; T6 single-worker responsiveness and safe logs. Entry hostname restrictions preserved. |
| §6.E–F / acceptance 9–10 | T1 strict config/CI/example; T7, T8, T13 all four exact Russian texts with their owning behaviors. |
| §§7–9: existing-test migrations, remaining decisions, rollout | T1–T13’s red/green gates cover all five test files. T14 covers full CI/compile/protected paths, PR compatibility notes and distinct live checks. |

All five Review Focus tests are named in their owning red steps. The typed service interfaces are defined before use; each protocol switch updates its consumer in the same commit. This is the implementation plan, not a claim that the future tests or post-merge checks have run.
