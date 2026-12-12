# Phase 3: calendar, duplicate-check, announcement and Dice.fm reliability (design)

- Date: 2026-12-12
- Repo: ncksol/ravebot. Base: `origin/main` at `709b2b4425c3bb1665d177b150be04f170251cf4`, which includes Phases 1 and 2.
- Status: approved (user authorized proceeding directly to planning and implementation)
- Revision 2: resolves every finding from the fact-check and builder-readiness review.
- Line numbers refer to `709b2b4`. They were checked by viewing the files and running `Select-String`. Source citations come from the pinned wheels installed locally:
  - `python-telegram-bot==20.6`, cited as `telegram/...`;
  - `requests==2.33.0`, cited as `requests/sessions.py`.
- The baseline at `709b2b4` was measured locally on Python 3.11.16 with the pinned `requirements.txt` (PTB 20.6, requests 2.33.0, httpx 0.25.2, bs4 4.12.3) plus CI's env block (`test.yml`):
  - `pytest`: **635 passed**
  - `black --check .`: clean (19 files)
  - `flake8 --select=E9,F63,F7,F82`: 0

## 1. Intent and why

Phase 3 closes every calendar, duplicate-check, announcement, URL/config validation and Dice.fm reliability gap that the audit found:

- **The duplicate check fails open.**
  - `search_event` returns `None` both for "no duplicate" and for "Teamup failed" (`events_calendar.py:191-222`).
  - On a search failure, `/createevent` goes on to **attempt** `create_calendar_event` (`main.py:259`, then `main.py:284`). That POST may itself succeed or fail, but nobody is told the duplicate check didn't run.
  - An invalid `start_time` raises out of `strptime` (`events_calendar.py:196-198`).
- **The duplicate buttons are global.**
  - The callback data is the constant `"duplicate_event_create"`/`"duplicate_event_skip"` (`main.py:270`, `main.py:274`).
  - The pending event lives in the *clicker's* `user_data["event"]` (`main.py:281`, `main.py:312`).
  - So any member can click someone else's prompt, a stale prompt acts on whatever the clicker last queued, and `query.message.text` may be `None` (`main.py:308`).
- **Announcements are stale and dishonest during outages.**
  - The hourly job only refetches when the calendar date changes (`_cache_needs_refresh`, `main.py:625-633`).
  - A cold-start fetch failure pins "А нигде мы не гуляем!" (`main.py:643-644`) and records `"success"`.
  - A non-`BadRequest` `TelegramError` on edit escapes `update_announcement` (`main.py:541`).
  - `clean_up_old_announcement` only catches `BadRequest` (`main.py:617`, `main.py:621`).
- **`/update` does a refresh outside the announcement path.**
  - It calls `update_cache` (`main.py:104`) and then `update_announcement`.
  - Normally the second step finds a fresh cache and doesn't fetch again. When the first fetch fails and the cache is stale or empty, it fetches a second time.
  - The hourly job never forces a fetch.
- **New events don't show until the next refresh.** After `/createevent`, only the invoking chat's cache is refreshed (`main.py:290`, `main.py:322`). The pinned announcement in the configured chat isn't refreshed.
- **There is no length guard.** A long week makes Telegram reject `/rave` and the pinned edit with `Message is too long`.
- **Dice.fm is broken.**
  - From a local (non-Azure) connection on 2026-12-12, `api.dice.fm/events/{id}/ticket_types` returned **403**. It wasn't tested from Azure egress IPs.
  - `dice.py` uses `urllib` with automatic, unvalidated redirects (`dice.py:25`).
  - It formats `%z` datetimes without converting them to the calendar timezone (`dice.py:89-90`).
  - It logs raw exception text (`dice.py:44`, `dice.py:105`).
- **URL validation keeps explicit ports.**
  - `validate_and_sanitize_url` rebuilds from `parsed.netloc` (`utils.py:175`), so `:443`, `:8080` and an empty `:` survive.
  - `https://@ra.co/...` passes, because `username == ""` is falsy (`utils.py:146`).
  - Non-`str` input only fails by accident (`AttributeError` from `.strip()`).
- **Settings accept nonsense.**
  - `TEAMUP_SUBCALENDAR_ID` is sent to Teamup as a string (`settings.py:36`, `:41` → `events_calendar.py:232`).
  - Interval and first-run values have no bounds (`settings.py:54-55`).

## 2. Goals, non-goals, anti-goals

### Goals

1. `search_event` returns an explicit three-state result. Only `status == "not_found"` leads to automatic creation, and any `"error"` **fails closed**.
2. Duplicate prompts are bound to a token and an owner, expire and are capped, and are stored as plain dicts in `chat_data`.
   - Each token is consumed at most once within the running process.
   - A repeat or late click never overwrites a prompt that has already been resolved.
3. Refresh behavior:
   - **Every** hourly tick fetches Teamup.
   - `/update` fetches exactly once.
   - A successful creation (direct, or through the duplicate button) triggers an immediate refresh of the pinned announcement, including the configured chat when the command ran elsewhere.
4. Outages are honest:
   - a failed refresh never pins "no events" and never records `success`;
   - any `TelegramError` on edit is caught and recorded;
   - `/rave` on a cold start says the calendar is unavailable;
   - `clean_up_old_announcement` stays best-effort: it catches `TelegramError`, logs a warning and leaves the recorded `success` status as it is.
5. `/rave` and announcements stay within Telegram's limits: 4096 Unicode code points of visible text **and** 32,768 raw UTF-8 bytes. Messages are truncated only when needed, on event boundaries, with a link to the calendar.
6. Dice.fm works again through the page's Schema.org JSON-LD over `requests==2.33.0`:
   - fetch and parse run in one worker thread;
   - redirects are bounded, re-validated and their bodies never read;
   - there is a wall-clock deadline and a 5 MiB body cap;
   - times are converted to the calendar timezone.
7. `validate_and_sanitize_url` rejects explicit ports, empty credentials and non-string input, and rebuilds the netloc from the hostname.
8. `settings.py` validates `TEAMUP_SUBCALENDAR_ID` (an `int > 0`), `ANNOUNCEMENT_INTERVAL_SECONDS > 0` and `ANNOUNCEMENT_FIRST_RUN_SECONDS >= 0` without echoing raw values. CI's dummy value becomes numeric.

### Non-goals (Phase 4 or later)

- Migrating to `httpx.AsyncClient` or upgrading `python-telegram-bot`.
- Replacing `PicklePersistence` with external storage. Changing `drop_pending_updates=True`.
- Redesigning `/rave` formatting beyond the length guard.
- Splitting `main.py`. Unifying `ruff`/`mypy` with `black`/`flake8`.
- Making duplicate confirmation crash-safe (see §6.B).
- Modifying `.github/workflows/azure-deploy.yml`, `apps/bot/onboarding.py`, `apps/bot/handler_utils.py`, `apps/bot/Dockerfile`, `apps/bot/requirements.txt` or `README.md`.
- Changing `ra.py`. Its regex `r"https://ra.co/events/(\d+)"` at `ra.py:53` stays, see §6.D.4.

### Anti-goals (must not happen)

- **No** admin checks or group allowlists on `/createevent`, `/update`, `/rave`, `/calendar` or `/help` in groups.
  - Phase 1's rule that private chats ignore non-admins stays exactly as is (`should_ignore_command`; the callback check at `main.py:303-307`).
- **No** break in `PicklePersistence("bot_data")` loading:
  - new `chat_data` keys hold only `dict`/`str`/`int`/`float`;
  - the attribute sets of `Event` (`models.py:10-27`) and `Cache` (`models.py:40-47`) stay unchanged;
  - `EventSearchResult` and the locks are never persisted.
- **No** new dependencies. `requirements.txt` stays unchanged.
- **No** leaks into logs of the Teamup API key, the calendar key, a Dice URL query or fragment, or raw settings values.
  - Keep `_request_failure` (`events_calendar.py:47`), `_redact_secrets` (`events_calendar.py:37`), `redact_url_for_log` (`utils.py:102`) and the formatters' URL stripping (`utils.py:15-25`).

## 3. Constraints

- Runtime: Python 3.11 (CI and `apps/bot/Dockerfile`).
- Libraries, unchanged from `requirements.txt`:
  - `python-telegram-bot[job-queue]==20.6`, whose wheel declares `Requires-Dist: httpx (~=0.25.0)`;
  - `requests==2.33.0`, `beautifulsoup4==4.12.3`, `python-dateutil`, `python-dotenv`;
  - for tests: pytest 8.3.4, pytest-asyncio 0.24.0 (`asyncio_mode = auto`) and pytest-mock.
- CI (`.github/workflows/test.yml`):
  - `flake8 --select=E9,F63,F7,F82` is a hard fail; the `--exit-zero --max-line-length=127` run is advisory;
  - `black --check` at 88 columns;
  - `pytest -v --tb=short` from `apps/bot`.
- **`test.yml:83` sets `TEAMUP_SUBCALENDAR_ID: dummy_subcalendar_id`. This PR must change it to `"12345"`**, or importing `settings` fails.
- PTB 20.6 facts this design relies on, verified in the wheel:
  - **`Application.mark_data_for_update_persistence(chat_ids=..., user_ids=...)`**: `_application.py:1464-1492`.
  - **`Application.chat_data`** is a `MappingProxyType` over a `defaultdict(dict)` (`_application.py:315-318`). `application.chat_data[cid]` creates the entry and returns the live dict; `.get(cid)` doesn't create one. Both were checked on 3.11.
  - **Auto-marking for persistence** covers only `update.effective_chat.id`/`effective_user.id` and `job.chat_id`/`job.user_id` (`_application.py:1449-1462`, `_jobqueue.py:906`).
    - `__update_persistence` deep-copies **only** the marked IDs and resets the set (`_application.py:1538-1576`, `1563-1564`).
    - It runs every `update_interval` (default 60 s, `_basepersistence.py:149`) and again on shutdown.
    - Consequence: **a write to `application.chat_data[other_chat]` from a DM handler is lost on restart unless that chat is marked.**
  - **`CallbackContext.chat_data`** is `application.chat_data[self._chat_id]` (`_callbackcontext.py:174`). `from_job` (`_callbackcontext.py:359`) uses `job.chat_id`.
  - **Concurrency:** updates are processed one at a time by default (`_applicationbuilder.py:202-203`, `max_concurrent_updates=1`), **but jobs run concurrently with handlers**.
  - **`CallbackQuery`:**
    - `CallbackQuery.data: Optional[str]` (`_callbackquery.py:122`, `:135`);
    - `answer(text=None, show_alert=None, ...)` (`_callbackquery.py:156`);
    - answer text is at most 200 characters (`constants.py:239`);
    - callback data is at most 64 bytes (`constants.py:683`).
  - **`MessageLimit.MAX_TEXT_LENGTH = 4096`** (`constants.py:1145`) is "characters". Telegram counts Unicode code points after entity parsing. Telegram also limits raw text to 32,768 UTF-8 bytes before HTML parsing; this comes from the review, and **PTB 20.6 has no constant for it** (checked by grep), so define `MAX_MESSAGE_HTML_BYTES = 32768` locally.
  - **Error classes:** `BadRequest` and `TimedOut` subclass `NetworkError`, which subclasses `TelegramError`; `Forbidden` and `RetryAfter` subclass `TelegramError` (`telegram/error.py:54-212`). `except BadRequest` must come **before** `except TelegramError`.
  - **`run_repeating(first=0)` does not run immediately** (`_jobqueue.py:333-340` note: APScheduler semantics). Production uses `first=60`, so the `>= 0` bound below only rejects negatives; it doesn't promise an immediate first run.
- requests 2.33.0 (verified):
  - Even with `allow_redirects=False`, `Session.send` calls `next(self.resolve_redirects(..., yield_requests=True))` (`sessions.py:740-745`).
  - `resolve_redirects` reads the redirect body (`resp.content`, `sessions.py:187`) before it yields.
  - That's why §6.D overrides `resolve_redirects`. `send` catches the resulting `StopIteration`.
- Stdlib on 3.11 (verified):
  - **`datetime.fromisoformat`** accepts `Z`, `+00:00`, `+0000` and fractional seconds.
  - **`urlparse` ports:** `urlparse("https://ra.co:/x").port is None` with a netloc ending in `":"`, and `.port` on `:99999` raises `ValueError`.
  - **`urlparse` credentials:** `urlparse("https://@ra.co/x").username == ""`.
  - **`urljoin`** raises `ValueError` on `"http://[::1"`, and resolves `"//evil.com/x"` off-domain, which re-validation must catch.
  - **`codecs.lookup`** of an unknown charset raises `LookupError`.
  - **`secrets.token_urlsafe(8)`** is 11 characters, so `"dup:create:<token>"` is 22 bytes.
- Production configuration, checked live on 2026-12-12 with `az resource show` on Azure Container App `ravebot`: `TEAMUP_SUBCALENDAR_ID`, `ANNOUNCEMENT_INTERVAL_SECONDS` and `ANNOUNCEMENT_FIRST_RUN_SECONDS` are all positive integers. `azure-deploy.yml:402-405` sets only the `ANNOUNCEMENT_*` variables (defaults `3600`/`60`). The subcalendar ID comes from the existing container configuration.

## 4. Approaches considered

**Approach A (selected; user-confirmed, "go aead"): standardize `dice.py` on `requests==2.33.0` in `asyncio.to_thread`.**

- It matches Teamup (`events_calendar.py`) and RA (`ra.py`).
- It leaves Phase 1's verified Teamup error handling (`_request_failure`: class and status only) untouched.
- It needs no dependency changes.
- Redirects are handled explicitly, so every hop is re-validated.

**Approach B (rejected for Phase 3): native async `httpx` across Teamup, RA and Dice.**

- PTB 20.6 pins `httpx~=0.25.0` (2023), which means building on a stale transitive version or upgrading PTB; that's Phase 4 work.
- It would rewrite Phase 1's tested Teamup error and redaction paths, and every `requests` mock.
- Deferred to Phase 4, after the PTB upgrade.

## 5. Confirmed user decisions and our calls

User-confirmed:

- "implement phase 3"; "anything that was identified as phase 3 should go there".
- "every": the hourly job refreshes from Teamup on **every** tick, and `/createevent` refreshes the pinned announcement immediately.
- "go aead": Approach A, with httpx deferred to Phase 4. Proceed straight through verification, planning, implementation, reviews, merge and live verification.
- Standing policy: group commands stay open to all members; private-chat commands are ignored except from `ADMIN_ID`.

Our calls:

- [our call] `EventSearchResult` is a `NamedTuple`.
  - A non-empty `events` list with no ID-bearing row is `"error"` (fail closed).
  - A `found` result with an empty or `None` `url` is treated as `"error"`.
- [our call] Duplicate prompts:
  - TTL **900 s**, where `age >= 900` counts as expired, and so does a negative age;
  - a cap of **50 per chat**, evicting the oldest;
  - the token is `secrets.token_urlsafe(8)`.
- [our call] The prompt owner **or `BotConfiguration.admin_id`** may click. Anyone else gets an alert, and nothing changes.
- [our call] A repeat or unknown-token click, or a legacy static callback, is answered with a toast only, never an edit. Only a token that is found but expired edits its own prompt.
- [our call] Confirming a duplicate doesn't search again: the user chose knowingly, so the POST goes straight through.
- [our call] When the calendar is down on a cold start, `/rave` shows the header plus `calendar_unavailable_message`. With a stale cache it keeps showing the cached events, as today.
- [our call] Per-chat `asyncio.Lock` keyed by `(id(running loop), chat_id)`, taken only inside `update_announcement`. Cache writes also use a freshness check (§6.C).
- [our call] The Dice `Event.url` is the final validated URL with query, params and fragment cleared. Naive JSON-LD datetimes are taken as calendar-local time; aware ones are converted.
- [our call] Dice transport limits:
  - at most 5 redirects;
  - 5 MiB of decoded body;
  - a 60 s wall-clock deadline, with each request's timeout set to `(min(10, remaining), remaining)`.
- [our call] `create_event_command` keeps `["ra.co", "dice.fm"]` (`main.py:224`). Inside `dice.py`, `["dice.fm", "www.dice.fm"]` are accepted, as the user's input and as redirect targets. `www.ra.co` stays unsupported.
- [our call] New Russian strings in `text.py` (§6.F).

## 6. Detailed design

### A. Fail-closed `search_event` and an integer subcalendar ID

In `apps/bot/events_calendar.py`:

```python
class EventSearchResult(NamedTuple):
    status: Literal["found", "not_found", "error"]
    url: str | None = None
```

`search_event(event: Event) -> EventSearchResult` replaces `events_calendar.py:191-222`:

1. Compute `startDate` from `strptime(event.start_time, "%Y-%m-%dT%H:%M:%S")` inside `try`. On `ValueError`/`TypeError`, log `"Invalid event start time for duplicate search: {type(e).__name__}"` and return `error`. No request is made.
2. On `requests.exceptions.RequestException`/`ValueError` from the GET or `raise_for_status`, log `_request_failure("Failed to search event", e)` (unchanged) and return `error`.
3. On a `ValueError` from `r.json()`, log `_redact_secrets(f"Failed to parse JSON response: {e}")` (unchanged) and return `error`.
4. If `_parse_events_response(response_data)` returns `None` (a bad envelope), return `error`.
5. If any row has a truthy `event_id`, return `found` with the URL `f"{CalendarConfiguration.reader_url}/events/{event_id}"`.
6. If `response_data["events"]` is non-empty but nothing usable came out of it, log `"Calendar search returned no valid events"` and return `error`.
7. Otherwise log `"No events found"` (wording unchanged) and return `not_found`.

`create_calendar_event` is unchanged. Its payload `"subcalendar_ids": [CalendarConfiguration.subcalendar_id]` (`events_calendar.py:232`) now sends an `int`, per §6.E.

In `apps/bot/main.py`, `create_event_command` (`main.py:259-293`):

```python
search = await asyncio.to_thread(search_event, event)
if search.status == "found" and not search.url:
    search = EventSearchResult("error")
if search.status == "error":
    logger.error("Duplicate check failed; event not created")
    await update.effective_message.reply_text(event_creation_error_message)
    return
if search.status == "found":
    ...  # store the pending prompt (§6.B), reply with the dup:create / dup:skip keyboard
    return
if search.status != "not_found":       # defensive; unreachable
    return
created = await asyncio.to_thread(create_calendar_event, event)
if not created:
    ...  # log, reply with event_creation_error_message (unchanged)
    return
logger.info(...)                        # unchanged success log
try:
    await update.effective_message.reply_text(event_created_message)
except TelegramError as e:
    logger.error(f"Failed to send event-created reply: {e.message}")
await refresh_after_event_created(context, update.effective_chat.id)   # always, once created
```

The fail-closed search governs the first `/createevent` lookup. A duplicate confirmed through the button (§6.B) deliberately posts without searching again.

### B. Owner- and token-bound duplicate buttons

Constants in `main.py`:

- `PENDING_DUPLICATES_KEY = "pending_duplicate_events"`
- `PENDING_DUPLICATE_TTL = 900.0`
- `MAX_PENDING_DUPLICATES = 50`
- `EVENT_FIELDS = ("title", "start_time", "end_time", "location", "url", "description")`

Storage shape: plain dicts and primitives only, safe to pickle.

```python
chat_data["pending_duplicate_events"] = {
    token: {"owner_user_id": int, "created_at": float,  # time.time(): survives restarts
            "event": {field: str for field in EVENT_FIELDS}},
}
```

Helpers (pure; unit-test each):

- `_pending_duplicates(chat_data) -> dict` returns the container. If the value is missing or isn't a `dict`, it's replaced with `{}`.
- `_valid_pending_entry(entry) -> bool`. An entry is valid when all of these hold:
  - it is a `dict`;
  - `owner_user_id` is an `int`, not a `bool`;
  - `created_at` is an `int`/`float`;
  - `event` is a `dict` and every `EVENT_FIELDS` key holds a `str`. Extra keys are allowed and ignored.
- `_pending_expired(entry, now) -> bool` is `not (0 <= now - entry["created_at"] < PENDING_DUPLICATE_TTL)`.
- `_prune_pending_duplicates(pending, now, keep=None)`:
  - deletes invalid and expired entries, except the `keep` token;
  - then, while `len(pending) > MAX_PENDING_DUPLICATES`, deletes the entry with the smallest `created_at`.
- `_store_pending_duplicate(chat_data, owner_user_id, event, now) -> str`:
  - prunes;
  - creates `token = secrets.token_urlsafe(8)`, regenerating on a collision;
  - stores `{"owner_user_id": owner_user_id, "created_at": now, "event": {f: str(getattr(event, f) or "") for f in EVENT_FIELDS}}`;
  - prunes again to enforce the cap, and returns `token`.
- `_event_from_pending(ev) -> Event` builds the event explicitly: `Event(title=ev["title"], start_time=ev["start_time"], end_time=ev["end_time"], location=ev["location"], url=ev["url"], description=ev["description"])`. **Never** `Event(**ev)`.
- `_safe_answer(query, text=None, show_alert=None)` awaits `query.answer(...)` inside `try/except TelegramError`, which logs a warning and continues. An old callback query raises `BadRequest` when answered; that must never stop cleanup or creation.
- `_safe_edit(query, text)` awaits `query.edit_message_text(text=text, disable_web_page_preview=True)` inside `try/except TelegramError`, which logs and continues. Leaving out `reply_markup` clears the inline keyboard.

`create_event_command`, on `found`:

- `token = _store_pending_duplicate(context.chat_data, user_id, event, time.time())`.
- The buttons carry `f"dup:create:{token}"` and `f"dup:skip:{token}"`.
- **Stop writing `context.user_data["event"]`.**

Parsing:

- `DUP_CALLBACK_RE = re.compile(r"^dup:(create|skip):([A-Za-z0-9_-]{1,32})$")`
- `LEGACY_DUP_CALLBACKS = {"duplicate_event_create", "duplicate_event_skip"}`

`button_click_handler` replaces `main.py:296-324`. Every path answers exactly once, through `_safe_answer`; the unconditional `query.answer()` at `main.py:300` is removed.

1. `query.message is None` → `_safe_answer(query)`; return.
2. `query.from_user is None` → `_safe_answer(query)`; return. This check comes **before** any `.id` access.
3. A private chat with `query.from_user.id != BotConfiguration.admin_id` → `_safe_answer(query)`; return. This is Phase 1's rule, unchanged.
4. `not isinstance(query.data, str)` → `_safe_answer(query)`; return.
5. `query.data in LEGACY_DUP_CALLBACKS` → `context.user_data.pop("event", None)`, then `_safe_answer(query, duplicate_event_expired_message)`; return. **No edit**, because the prompt may belong to someone else.
6. The data doesn't match `DUP_CALLBACK_RE` → `_safe_answer(query)`; return.
7. Look up `pending = _pending_duplicates(context.chat_data)` and `entry = pending.get(token)`.
   - `entry is None` (consumed by an earlier click, evicted, or never existed) → `_safe_answer(query, duplicate_event_expired_message)`; return. **No edit**, so a prompt already resolved to `event_created_message` is never overwritten.
   - The entry exists but is invalid or expired → `pending.pop(token, None)`, `_safe_answer(query, duplicate_event_expired_message)` and `_safe_edit(query, duplicate_event_expired_message)`; return. The prompt is this token's own, so editing it is safe.
8. Authorization: `query.from_user.id not in {entry["owner_user_id"], BotConfiguration.admin_id}` → `_safe_answer(query, duplicate_event_not_owner_message, show_alert=True)`; return. **No pop and no edit.**
9. `pending.pop(token)` **before any await**, then `_prune_pending_duplicates(pending, time.time())`, then `_safe_answer(query)`. Answering happens before the slow Teamup POST.
10. On **skip**:
    - if `query.message.text` is a `str` containing `duplicate_event_question_message`, replace that with `duplicate_event_message`;
    - otherwise (including `None`), use `duplicate_event_message`;
    - then `_safe_edit`.
11. On **create**:
    - `created = await asyncio.to_thread(create_calendar_event, _event_from_pending(entry["event"]))`;
    - on success: `_safe_edit(query, event_created_message)`, then `await refresh_after_event_created(context, query.message.chat_id)`;
    - on failure: `_safe_edit(query, event_creation_error_message)`.

Guarantee, stated precisely:

- Popping before the first await makes each token's action happen **at most once within the running process**, even with double clicks, because callbacks are processed one at a time and the pop is synchronous.
- It is **not crash-safe**. If the process dies after the Teamup POST but before the next pickle flush (at most 60 s, or on shutdown), the restored `bot_data` may still hold the token, and a later click could post again. Fixing that needs durable storage, which is out of scope (Phase 4).

### C. Refresh, announcements, outage honesty and length limits

**`update_cache(context, chat_data=None) -> bool`** replaces `main.py:652-662`:

```python
data = context.chat_data if chat_data is None else chat_data
started = datetime.datetime.now(datetime.timezone.utc)
events = await asyncio.to_thread(get_events)
if events is None:
    logger.warning("API failure, keeping existing cache")
    return False
cache = data.get("cache")
if cache is not None and _is_aware(cache.last_update) and cache.last_update > started:
    logger.info("Newer cache already stored; discarding older fetch")
    return True                              # a newer fetch already won
if cache is None:
    cache = Cache(datetime.datetime.now(datetime.timezone.utc), [])
cache.update(events)
data["cache"] = cache
return True
```

This freshness check is what makes `/rave` safe to run alongside a locked `update_announcement` without taking the lock itself: a slower, older response can never overwrite a newer one. `Cache.update` stamps `now()` at write time (`models.py:45-47`). `_is_aware` means the `tzinfo` and `utcoffset()` are not `None`, the same rule as `main.py:628`.

**Locks.** `_announcement_locks: dict[tuple[int, int], asyncio.Lock]` lives at module level and isn't persisted.

- `_announcement_lock(chat_id)` returns `_announcement_locks.setdefault((id(asyncio.get_running_loop()), chat_id), asyncio.Lock())`.
- Keying by the running loop means a test run with several loops never reuses a lock bound to a loop that has closed.
- The lock is taken **only** in `update_announcement` and is never re-entered. Nothing it calls takes the lock.

**Length limits.** `MAX_MESSAGE_HTML_BYTES = 32768`. The visible-text limit uses `MessageLimit.MAX_TEXT_LENGTH` from `telegram.constants`.

```python
def _visible_text(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))

def _fits_telegram(html_text: str) -> bool:
    return (len(_visible_text(html_text)) <= MessageLimit.MAX_TEXT_LENGTH       # code points
            and len(html_text.encode("utf-8")) <= MAX_MESSAGE_HTML_BYTES)        # raw bytes

def format_rave_message(events: list[Event]) -> str:
    if not events:
        return upcoming_events_header + no_upcoming_events_message
    lines = [str(event) + "\n" for event in events]
    full = upcoming_events_header + "".join(lines)
    if _fits_telegram(full):
        return full                                    # never truncate a message that fits
    link = html.escape(get_calendar_link(), quote=True)

    def footer(remaining: int) -> str:
        return events_truncated_message.format(count=remaining, url=link)

    shown = 0
    while shown < len(lines):
        candidate = upcoming_events_header + "".join(lines[: shown + 1])
        if not _fits_telegram(candidate + footer(len(lines) - shown - 1)):
            break
        shown += 1
    return upcoming_events_header + "".join(lines[:shown]) + footer(len(lines) - shown)
```

- The builder may make this incremental (linear instead of quadratic). The invariants are what matter:
  - (a) if the full message fits, it's returned byte-for-byte as today (`main.py:643-647`);
  - (b) otherwise the output keeps the longest prefix of whole event lines that fits **together with** a footer giving the exact remaining count, and the result fits both limits;
  - (c) if not even one line fits, the output is the header plus a footer counting all events.

**`get_rave_message(context)`** keeps its signature from `main.py:636`. It's used by `/rave` and doesn't take the lock.

- If `_cache_needs_refresh(cache)`: `await update_cache(context)`, then re-read the cache. The call is still `(context)`.
- If `cache is None`, which only happens after a failed cold-start refresh, return `upcoming_events_header + calendar_unavailable_message`.
- Otherwise return `format_rave_message(cache.events)`.

**`update_announcement(context, chat_id, force_refresh=False, chat_data=None)`** replaces `main.py:519-608`. The whole body runs under `async with _announcement_lock(chat_id):`.

```python
data = context.chat_data if chat_data is None else chat_data
cache = data.get("cache")
if force_refresh or _cache_needs_refresh(cache):
    if not await update_cache(context, chat_data=data):
        reason = ("calendar fetch failed" if cache is None
                  else "calendar fetch failed (kept cached events)")
        logger.error(f"Announcement not updated: {reason}")
        record_announcement_update_status(context, "failure", reason, chat_data=data)
        return                                   # no edit, send or pin
    cache = data.get("cache")
message = format_rave_message(cache.events)
```

- The edit, create, pin and cleanup flow is as today, but every `announcement_id` and status read or write goes through `data`.
- After the existing `except BadRequest as e:` block, whose "not modified" re-pin and `is_recoverable_announcement_edit_error` paths are unchanged, add `except TelegramError as e:`. It logs `f"Failed to edit announcement message: {e.message}"`, records `failure` with `f"edit failed: {e.message}"`, and returns.
- `record_announcement_update_status(context, outcome, reason, chat_data=None)` writes to `context.chat_data if chat_data is None else chat_data`. It still pops the legacy `bot_data` key.
- `clean_up_old_announcement` (`main.py:611-622`): both `except BadRequest` become `except TelegramError`, which log a warning (text unchanged). It's best-effort: it never records a status, so the `"success"` recorded just before it stays.

**Callers:**

- `update_announcement_timer` (`main.py:513-516`) → `await update_announcement(context, job.chat_id, force_refresh=True)`. This covers the configured job and the `/set` timers, so **every** tick fetches.
- `update_command` (`main.py:101-105`) → drop `await update_cache(context)` and call `await update_announcement(context, update.effective_chat.id, force_refresh=True)`, which fetches exactly once.

**`refresh_after_event_created(context, invoking_chat_id)`** is new. It's called after every successful `create_calendar_event`, in `create_event_command` and in the button `create` path, whether or not the success reply was delivered.

```python
targets = []
if AnnouncementConfiguration.chat_id is not None:
    targets.append(AnnouncementConfiguration.chat_id)
invoking = context.application.chat_data.get(invoking_chat_id) or {}
if invoking.get("announcement_id") is not None and invoking_chat_id not in targets:
    targets.append(invoking_chat_id)
for target in targets:
    try:
        data = (context.chat_data if target == invoking_chat_id
                else context.application.chat_data[target])
        await update_announcement(context, target, force_refresh=True, chat_data=data)
    except Exception as e:                      # never undo the user's success
        logger.error(f"Post-create announcement refresh failed: {type(e).__name__}")
    finally:
        context.application.mark_data_for_update_persistence(chat_ids={target})
if invoking_chat_id not in targets:
    try:
        await update_cache(context)
    except Exception as e:
        logger.error(f"Post-create cache refresh failed: {type(e).__name__}")
```

- **Target-chat-data rule.** When the target isn't the invoking chat (for example an admin's DM `/createevent` while an announcement chat is configured):
  - it reads and writes only `application.chat_data[target]`;
  - the DM's `announcement_id`, `last_announcement_update` and `cache` are left alone;
  - it's marked for persistence **after** the mutation finishes, in the `finally`, because PTB auto-marks only the invoking chat (§3).
- **Latency.** The refresh runs in the same handler, right after the reply. Its latency is one Teamup GET plus Telegram edit and pin calls, and it waits if an hourly tick holds the same chat's lock. No latency target is promised.

### D. Dice.fm on `requests` with JSON-LD, and URL hardening

**D.1 `utils.validate_and_sanitize_url`** (`utils.py:111-180`). The 4-tuple contract and the error texts that `main` maps are unchanged.

1. `not isinstance(url, str) or not url.strip()` → `(False, None, "Malformed URL", None)`. Main maps it to `malformed_url_message`.
2. Scheme check: unchanged.
3. Netloc check: unchanged.
4. `"@" in parsed.netloc or parsed.username is not None or parsed.password is not None` → the existing credentials error. This catches `https://@ra.co`.
5. Ports:
   - `try: port = parsed.port` / `except ValueError:` → `(False, None, "URLs with explicit ports are not allowed", None)`;
   - then, if `port is not None or parsed.netloc.endswith(":")`, return the same error.
   - The error text matches neither "HTTPS" nor "scheme", so main maps it to "malformed".
6. Hostname and exact-match allowlist: unchanged.
7. Rebuild with `netloc=hostname`: lowercase, no port, no userinfo. Path, params, query and fragment are kept.

**D.2 `apps/bot/dice.py`** is rewritten. It drops `urllib.request` and the `api.dice.fm` call.

```python
HEADERS = {...}   # existing Firefox User-Agent and Accept (dice.py:14,18) plus "Accept-Language": "en-US,en;q=0.5"
ALLOWED_DICE_DOMAINS = ["dice.fm", "www.dice.fm"]   # main.py's entry list stays ["ra.co", "dice.fm"]
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
FETCH_DEADLINE_SECONDS = 60.0
CONNECT_TIMEOUT_SECONDS = 10.0

class _NoRedirectSession(requests.Session):
    def resolve_redirects(self, *args, **kwargs):
        return iter(())
```

`_NoRedirectSession`: with `allow_redirects=False`, `Session.send` would otherwise call `resolve_redirects`, which reads the redirect body (`requests/sessions.py:187`, `:740-745`). An empty iterator raises `StopIteration`, which `send` already catches. That way a redirect body is never read or buffered.

**`fetch_dice_event_html(url: str) -> tuple[str, str] | None`** runs in the worker thread.

- Setup:
  - validate `url` with `ALLOWED_DICE_DOMAINS` and fail closed;
  - `current = sanitized`;
  - `deadline = time.monotonic() + FETCH_DEADLINE_SECONDS`;
  - the session is `with _NoRedirectSession() as session:`.
- The loop runs at most `MAX_REDIRECTS + 1` times:
  - `remaining = deadline - time.monotonic()`; if `remaining <= 0`, log `"Dice fetch deadline exceeded"` and return `None`;
  - log `f"Retrieving the URL: {redact_url_for_log(current)}"`;
  - request with `with session.get(current, headers=HEADERS, timeout=(min(CONNECT_TIMEOUT_SECONDS, remaining), remaining), allow_redirects=False, stream=True) as r:`
- **Redirect status:**
  - `location = r.headers.get("Location")`; if it's missing, fail;
  - `try: next_url = urljoin(current, location)` / `except ValueError:` fail;
  - re-validate with `ALLOWED_DICE_DOMAINS`. Off-domain, `http://`, credentials and ports fail closed with `"Dice redirect rejected: {err}"`; never log the target;
  - `current = sanitized_next`; continue. The body is never read.
- **200:**
  - read with `body = bytearray()` and `for chunk in r.iter_content(chunk_size=65536):`, adding each chunk;
  - fail if `len(body) > MAX_RESPONSE_BYTES` (decoded bytes; exactly 5 MiB passes) or if `time.monotonic() > deadline`;
  - `charset = r.encoding` only when the `Content-Type` header has an explicit `charset=`, otherwise `"utf-8"`;
  - `try: text = body.decode(charset, errors="replace")` / `except LookupError: text = body.decode("utf-8", errors="replace")`;
  - return `(text, current)`.
- **Any other status:** log `f"Failed to retrieve Dice page: HTTP {r.status_code}"` and return `None`.
- **Loop exhausted:** log `"Too many Dice redirects"` and return `None`.
- **`except requests.exceptions.RequestException as e`:** log `f"Failed to retrieve Dice page: {type(e).__name__}"` (class only) and return `None`.
- Honest limit: a blocked worker thread can't be killed. Cancelling `asyncio` stops waiting, but the thread runs on until its socket times out. The per-request `(connect, read)` timeouts and the deadline checks bound that.

**`parse_dice_json_ld(html: str, url: str) -> Event | None`** is pure.

- Validate the timezone first: `try: tz = ZoneInfo(CalendarConfiguration.timezone)` / `except (ZoneInfoNotFoundError, ValueError):` log `"Invalid calendar timezone"` and return `None`. This applies to both aware and naive inputs.
- Walk the JSON-LD:
  - for each `soup.find_all("script", attrs={"type": "application/ld+json"})`, run `json.loads(tag.string or tag.get_text())`, skipping blocks that raise `ValueError`;
  - walk depth-first in document order: lists recurse into their items; dicts are checked themselves first, then their `@graph` list (if any) is walked. A node can be an event **and** have `@graph`;
  - a node is a candidate when `@type` is `"MusicEvent"`/`"Event"`, or a list containing either;
  - a candidate is **usable** only if `name`, `startDate` and `endDate` are non-empty `str` values and both dates convert. An unusable candidate is skipped and the walk goes on;
  - the first usable candidate wins; if there's none, return `None`.
- Fields:
  - `description`: a `str`, otherwise `""`;
  - `location`: if it's a dict, use its non-empty `str` `name`; otherwise `address["streetAddress"]` when `address` is a dict **and** the value is a `str`; otherwise `address` when that's a `str`; otherwise `""`. A plain `str` location is used as is.
  - dates: `dt = datetime.fromisoformat(value)`. If it's aware, `dt = dt.astimezone(tz)` inside `try/except OverflowError` (unusable). Format with `"%Y-%m-%dT%H:%M:%S"`. A naive value is kept as calendar-local. A `ValueError` makes the candidate unusable.
- `Event.url = urlunparse(urlparse(final_url)._replace(params="", query="", fragment=""))`.

**`process_dice_event(url) -> Event | None`**:

- It does `return await asyncio.to_thread(_fetch_and_parse_dice_event, url)`.
- `_fetch_and_parse_dice_event` runs **both** `fetch_dice_event_html` and `parse_dice_json_ld` in the same worker, so parsing up to 5 MiB with BeautifulSoup never blocks the event loop.

`utils.format_event_date` stays (it's still tested in `test_utils.py`), but `dice.py` no longer imports it.

**D.3 Evidence and compatibility.**

- Verified live on 2026-12-12, from a local connection:
  - `https://dice.fm/event/<id>` returns **308** to `https://dice.fm/event/<slug>`, which returns **200**;
  - that page has `<script type="application/ld+json">` with `@type: "MusicEvent"`, `name`, `startDate` (`"2026-12-12T23:00:00+00:00"`), `endDate`, a `location` Place (`name` "MOTH Club", `address.streetAddress`) and `description`.
- The 403 from `api.dice.fm` was also seen locally, not from Azure egress IPs.
- Compatibility note: older Teamup rows created from Dice links stored the user's input URL, which may be the short ID form or include a query. New events store the canonical slug URL with no query.
  - `search_event` matches on the exact quoted URL (`events_calendar.py:199`), so a new paste of an event added under its old URL form may not be detected as a duplicate.
  - This is accepted. RA URLs are unaffected.

**D.4** `main.py:224` stays `["ra.co", "dice.fm"]`. So `www.dice.fm` links pasted by users are rejected at entry, as today. `www.dice.fm` is accepted only inside `dice.py`, mainly as a redirect target.

### E. Strict settings

In `apps/bot/settings.py`:

```python
def _parse_int_env(name: str, raw: str | None, *, min_value: int) -> int:
    try:
        value = int(raw)                       # TypeError for None, ValueError for junk
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer >= {min_value}") from None
    if value < min_value:
        raise ValueError(f"{name} must be an integer >= {min_value}")
    return value
```

- `CalendarConfiguration.subcalendar_id = _parse_int_env("TEAMUP_SUBCALENDAR_ID", config_env.get("TEAMUP_SUBCALENDAR_ID"), min_value=1)`. It moves out of the dev/prod branches; `settings.py:36` and `:41` read the same key.
  - A missing variable now raises this `ValueError` instead of a `KeyError`. Both fail at import.
- `AnnouncementConfiguration.interval_seconds = _parse_int_env("ANNOUNCEMENT_INTERVAL_SECONDS", config_env.get(..., "3600"), min_value=1)`.
- `AnnouncementConfiguration.first_run_seconds = _parse_int_env("ANNOUNCEMENT_FIRST_RUN_SECONDS", config_env.get(..., "60"), min_value=0)`. PTB's `first=0` caveat is in §3; `0` is allowed but means "next scheduler tick", not "immediately".
- Messages never include the raw value.
- The production values were checked live (§3) and pass.
- Other files:
  - `.github/workflows/test.yml:83` → `TEAMUP_SUBCALENDAR_ID: "12345"`;
  - `apps/bot/tests/test_settings.py:13` → `"12345"`, via a new `reload_settings(..., subcalendar_id="12345")` parameter;
  - `.env.example` (repo root): add a comment that `TEAMUP_SUBCALENDAR_ID` is the numeric Teamup subcalendar ID (a positive integer).

### F. New `text.py` strings (Russian, [our call])

```python
duplicate_event_expired_message = "Эта кнопка уже не работает. Отправь /createevent ещё раз."
duplicate_event_not_owner_message = "Эти кнопки только для того, кто добавлял ивент."
calendar_unavailable_message = "Календарь сейчас недоступен. Попробуй чуть позже."
events_truncated_message = '…и ещё {count}. Все ивенты в <a href="{url}">календаре</a>.'
```

All are under 200 characters, the alert limit.

## 7. Testing and validation plan

Run from `apps/bot` with CI's env (§3): `pytest -v --tb=short`, `black --check .` and `flake8 . --select=E9,F63,F7,F82`. CI (Python 3.11, PTB 20.6) is authoritative.

### `tests/test_events_calendar.py`

- Update `TestSearchEvent` (563-650) to `EventSearchResult`: `found` gives `("found", url)` and an empty list gives `("not_found", None)`.
  - The HTTP error test (≈622-634, currently `assert result is None`) becomes `.status == "error"`.
- **Update** the parametrized `test_search_skips_idless_matches` (636-650) **in place**; don't duplicate it:
  - `has_good_row=False` → `EventSearchResult("error")`;
  - `has_good_row=True` → `("found", "https://teamup.com/public/events/7")`.
- Add: an invalid `start_time` (`"bad"`, `None`) gives `error`, and `requests.get` isn't called.
- `TestRequestFailureLogs` (161-252): the search "failed" sentinel becomes `EventSearchResult("error")`. Log text is unchanged.
- `test_invalid_events_envelope` (≈536): search gives `error`.
- `TestCreateCalendarEvent` (653+): pin `patch("events_calendar.CalendarConfiguration.subcalendar_id", 12345)` and assert the posted `json["subcalendar_ids"] == [12345]`, an `int`.

### `tests/test_dice.py` (rewrite)

- Patch `dice._NoRedirectSession.get` (or `requests.Session.get`) with context-manager response mocks.
- **`_NoRedirectSession`:**
  - patch `requests.adapters.HTTPAdapter.send` to return a real 308 `requests.Response` whose `raw` is a `MagicMock` with a `Location` header,   then call `_NoRedirectSession().get(url, allow_redirects=False, stream=True)`. Assert `raw.stream` was never called and `response._content_consumed is False`;
    - control case: plain `requests.Session` under the same patch calls `raw.stream` and consumes the body (both verified in the 3.11 venv with requests 2.33.0);
  - `_NoRedirectSession().resolve_redirects(...)` yields nothing.
- **Happy path:** 308 → 200 JSON-LD gives the right `Event`.
  - In December, `23:00+00:00` stays `23:00`.
  - `2026-07-12T23:00:00+00:00` gives `2026-07-13T00:00:00` (BST).
  - `Event.url` is the slug URL with no query, params or fragment.
  - A relative `Location` is resolved.
- **Redirect rejection:** redirects to `evil.com`, `//evil.com`, `http://dice.fm`, a port, credentials, or `http://[::1` (the `urljoin` `ValueError`) give `None`, with no request to the target.
  - More than 5 redirects → `None`. A missing `Location` → `None`.
- **Status and errors:** 403/500 → `None`. A `RequestException` → `None`, and the log has the class name but not the message or the URL query.
- **Body cap:** exactly `MAX_RESPONSE_BYTES` passes; `MAX_RESPONSE_BYTES + 1` gives `None`. An empty body gives `None` from the parser.
- **Deadline:** with `time.monotonic` patched so time has run out before a hop or between chunks, the result is `None`. The `timeout` argument is `(min(10, remaining), remaining)`.
- **Charset:** an unknown charset in `Content-Type` falls back to UTF-8 without raising.
- **`parse_dice_json_ld`:**
  - `@graph`; a node that is both an event and has `@graph`; a list `@type`; a list root;
  - an invalid JSON block is skipped;
  - an incomplete first `MusicEvent` is skipped in favour of a later usable one; with none usable, the result is `None`;
  - location fallbacks, including a non-`str` `streetAddress` giving `""`;
  - `Z`, `+0000` and fractional seconds; naive times kept;
  - an invalid timezone gives `None` for both naive and aware input;
  - an `OverflowError` from `astimezone` (for example `datetime.max` with an offset) gives `None`.
- **Responsiveness:** reuse the heartbeat pattern of the current thread-offload test (`test_dice.py:104-150`) on `_fetch_and_parse_dice_event`. Make both the fetch and the parse slow (blocking `time.sleep` in patched `fetch_dice_event_html` and `BeautifulSoup`), and assert the loop heartbeat keeps ticking during **both**.

### `tests/test_utils.py`

Add `TestValidateAndSanitizeUrl`. It has no tests today.

- Accept `https://ra.co/events/1` and `https://DICE.fm/event/x?y=1#z` (lowercase host; query and fragment kept).
- Reject:
  - `http://`; no scheme;
  - `:443`, `:8080`, `:` and `:99999` (the port error);
  - `https://@ra.co/` and `https://u:p@ra.co/` (credentials);
  - `https://evil.ra.co/` and `https://ra.co.evil.com/` (unsupported);
  - `None`, `123`, `""` and `"   "` (malformed).

### `tests/test_settings.py`

- Add a `subcalendar_id="12345"` parameter to `reload_settings`; it replaces the literal at line 13.
- `"12345"` gives `12345`, an `int`.
- `"0"`, `"-1"` and `"abc"` raise `ValueError` whose message names the variable and doesn't contain the raw value.
- The interval cases `"0"`/`"-5"` raise; first-run `"-1"` raises and `"0"` is accepted.

### `tests/test_main.py`

**Announcements**

- **The 8 existing `TestUpdateAnnouncement` tests (134-354)** patch `main.get_rave_message` and seed no `cache`. Each must:
  - patch `main.update_cache` with an `AsyncMock` whose side effect stores a fresh `Cache` in the given `chat_data` and returns `True`, or seed a fresh `Cache`;
  - patch `main.format_rave_message` where the test asserted on message text.
- New tests:
  - **Refresh failures:** a cold-start refresh returning `False` gives no `send_message`/`edit_message_text`/pin and records `failure`/`"calendar fetch failed"`. A stale warm cache with a refresh returning `False` gives no edit and records `"calendar fetch failed (kept cached events)"`.
  - **Forced refresh:** `force_refresh=True` on a fresh cache still awaits `update_cache` once.
  - **Edit errors:** `Forbidden`/`TimedOut` on edit are recorded as `edit failed: …`, and nothing escapes.
  - **Explicit `chat_data=`:** writes go there; `context.chat_data` is untouched.
  - **Lock:** two concurrent cold calls for one chat give a single `send_message`. Locks from a closed loop aren't reused (run two `asyncio.run` calls in one test).
  - **Cleanup:** `clean_up_old_announcement` swallows `Forbidden` on unpin and delete, and the recorded status stays `success`.

**`TestUpdateCache` (357-464)**

- Returns `True` for `[]` and for a list, and `False` for `None` (cache unchanged).
- Writes go to `chat_data=`.
- Freshness: when a newer `cache.last_update` is stored during the fetch, the older result is discarded and `True` is returned.

**`TestGetRaveMessage` (467-657)**

- The `assert_awaited_once_with(context)` lines (570/583/634/657) stay.
- **`test_get_rave_message_refreshes_missing_cache` (563-570)** must also assert `calendar_unavailable_message in message`. Its `update_cache` mock leaves the cache empty, which simulates a cold-start failure.
- `format_rave_message`:
  - a 2-event message whose visible text is exactly 4096 code points comes back unchanged and untruncated;
  - 300 events give visible length ≤ 4096 and UTF-8 bytes ≤ 32768, with a footer count equal to the events left out;
  - a message under 4096 code points but over 32,768 raw bytes (many `&amp;`-heavy or Cyrillic titles plus long hrefs) is truncated to ≤ 32768 bytes;
  - `&amp;` counts as one code point;
  - a single oversized event gives the header plus a footer;
  - an emoji counts as one code point.

**Commands and timers**

- The timer awaits `update_announcement(context, chat_id, force_refresh=True)`.
- `test_public_group_commands_run` (1296-1313): `/update` awaits `update_announcement(context, GROUP_ID, force_refresh=True)` and **does not** await `update_cache`.

**`create_event_command`**

- A search `error`, or `found` with an empty `url`, gives an error reply and `create_calendar_event` isn't called.
- `found` gives keyboard data matching `^dup:(create|skip):[A-Za-z0-9_-]{11}$`, an owner-bound entry, and an untouched `user_data`.
- `not_found` plus a successful create gives the reply, then `refresh_after_event_created` is awaited.
- **If `reply_text` raises `TelegramError`, `refresh_after_event_created` is still awaited.**

**`refresh_after_event_created`**

- **Configured chat differs from the invoking DM:**
  - `update_announcement(context, CFG, force_refresh=True, chat_data=application.chat_data[CFG])` is awaited, and `mark_data_for_update_persistence(chat_ids={CFG})` is called;
  - the DM's `announcement_id` and `last_announcement_update` are unchanged;
  - with real (unpatched) `update_announcement` and a mocked bot, the configured chat's `cache`, `announcement_id` and `last_announcement_update` are updated;
  - `update_cache(context)` runs for the DM.
- **Configured chat is the invoking chat:** one `update_announcement` call and no extra `update_cache`.
- **No configured chat**, but the invoking chat has an `announcement_id`: the invoking chat is refreshed.
- **`update_announcement` raises:** the error is swallowed and the chat is still marked.
- **`PicklePersistence` round trip (real PTB):**
  - build `ApplicationBuilder().token("123:ABC").persistence(PicklePersistence(tmp_path / "bot_data")).updater(None).build()`, patch `telegram.ext.ExtBot.initialize`/`shutdown` with `AsyncMock`s (`Bot.initialize` calls `get_me`, `telegram/_bot.py:729`), then `await app.initialize()`;
  - write into `app.chat_data[CFG]` from a context whose chat is the DM, call `app.mark_data_for_update_persistence(chat_ids={CFG})`, then `await app.update_persistence()` and `await app.shutdown()`;
  - a new `PicklePersistence(same path).get_chat_data()` contains the write;
  - control case: without the mark, the write is absent.

**Pending-duplicate helpers**

- `age = 899.9` is valid; `age = 900.0` and a negative age are expired.
- The cap of 50 evicts the oldest entries.
- A corrupted container (`"x"`, a list) is replaced.
- Malformed entries are dropped: a non-`int` owner, a `bool` owner, a missing field, a non-`str` field.
- `_event_from_pending` ignores extra keys and doesn't raise `TypeError`.
- The stored values `pickle.loads(pickle.dumps(...))` round-trip.

**`button_click_handler`**

The routing helpers `_routing_context`/`_callback_update` (1231-1250) gain a `data=` parameter and a real `chat_data` dict.

- **`test_old_callback_ack_only` (1438):** keep it, using the legacy data. A private non-admin gets one answer and no edit, and `user_data["event"] is pending`; the Phase 1 check runs before legacy handling.
- **`test_allowed_callback` (1477):** rewrite it around a `dup:create:<token>` entry.
  - `create_calendar_event` is called with an `Event` carrying the stored fields.
  - The callback is answered once before the POST, the message is edited once, and `refresh_after_event_created` is awaited.
- New cases:
  - **Non-owner in a group:** `answer(text=not_owner, show_alert=True)`; the entry is kept and nothing is edited.
  - **Admin on someone else's entry:** allowed.
  - **Double click:** exactly one create; the second click gives **one answer with the expired toast and no `edit_message_text`**, so the message keeps `event_created_message`.
  - **Unknown token:** toast only, no edit.
  - **Found but expired token:** popped, answered with the toast, and edited to the expired text.
  - **Legacy data in a group:** `user_data["event"]` popped, toast only, no edit.
  - **Bad callback shape:** `query.data is None` gets a plain answer and nothing else; `query.from_user is None` (a `MagicMock` query) gets a plain answer and no `AttributeError`.
  - **`answer` raising `BadRequest`** (a stale query): creation still runs and the entry is still popped.
  - **Skip with `message.text is None`:** edited to `duplicate_event_message`.
  - **`create_calendar_event` returns `False`:** error edit and no refresh.
  - **Edit raising `TelegramError`:** swallowed.

**`TestCreateEventLogs.test_dice_url_reaches_scraper_but_not_logs` (1557)**

- Patch `dice._NoRedirectSession.get` instead of `dice.urllib.request.urlopen`.
- Assert `get.call_args.args[0] == url` (the full sanitized input, query included).
- Assert `"Retrieving the URL: {logged_url}"` is logged with the hidden parts absent, for both formatters.

**Gate:** `black --check` clean, flake8 hard-fail at 0, and all tests passing on CI (635 at baseline plus the new ones).

## 8. Left to the builder

- Exact helper names and where they sit in `main.py`, as long as the behavior and invariants above hold. `main.py` stays one module.
- Whether `format_rave_message` lives in `main.py` or `models.py`. It must not add attributes to `Event`/`Cache`.
- Log levels and wording for new messages, as long as no URL query, fragment, Teamup secret or raw settings value is logged.
- PR description:
  - note the at-most-once (not crash-safe) duplicate guarantee;
  - note the Dice URL-form compatibility point (§6.D.3);
  - note that production configuration values were checked on 2026-12-12.
- Live verification after merge:
  - `/createevent` with a real `https://dice.fm/event/<id>` link creates the event at the right local time;
  - user B can't confirm user A's duplicate prompt, and a double click creates once;
  - the pinned announcement refreshes as part of the `/createevent` handling;
  - `/status` shows the latest outcome.
- If Dice stops publishing JSON-LD, `process_dice_event` returns `None` and the user sees `event_creation_error_message`. A fallback scraper is out of scope.

## 9. Acceptance criteria

1. A Teamup search failure during `/createevent` never leads to a POST. The user sees `event_creation_error_message`. Only `not_found` creates automatically.
2. Duplicate prompts:
   - only the owner or the admin can act on one;
   - each acts at most once per process, and they expire after 900 s;
   - repeat, unknown and legacy clicks never overwrite a message;
   - nothing new is stored in `user_data`.
3. Every hourly tick and every `/update` fetches Teamup exactly once.
4. A successful creation refreshes the configured pinned announcement, even if the success reply failed. When invoked from a DM, the change is marked for persistence and survives a `PicklePersistence` reload.
5. A failed fetch never pins "no events" and never records `success`. No `TelegramError` escapes announcement editing or cleanup.
6. Messages that fit are never truncated. Truncated output is within 4096 code points of visible text and 32,768 raw UTF-8 bytes.
7. Dice.fm events are created from JSON-LD with correct local times. Redirect bodies are never read, hops are re-validated, the body is capped at 5 MiB and a 60 s deadline applies. Parsing runs off the event loop.
8. URLs with ports, empty credentials or non-string input are rejected. Sanitized URLs never carry a port.
9. Invalid subcalendar, interval or first-run settings fail fast with a `ValueError` that doesn't echo the value. CI uses `"12345"`.
10. No new dependencies, no state that breaks pickle loading, no admin gating of group commands, and no secret or query leaks in logs.
