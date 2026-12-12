# Phase 2: Onboarding, Moderation and Responsiveness Design

Date: 2026-12-12
Repository: `ncksol/ravebot` (base `main` at `db4200be4a7703796b184d7bb66b70ef1700b394`,
which includes Phase 1, PR #41)
Status: approved (user authorized proceeding directly to planning and implementation)

Line numbers refer to `db4200b` unless a file is named as library source.
Repository ranges come from `ast` (start–end of each function). Library citations come
from the `python_telegram_bot-20.6` and `APScheduler-3.10.4` wheels.

**Review amendment (PR #42).** Supersedes the matching parts of §2 (goals 5–6), §6A,
§6B, §6D, §6E, §7 and §9 wherever they differ:

- **No unban.** `_remove_member` never calls `unban_chat_member`. A supergroup ban
  carries `until_date = now(UTC) + BAN_WINDOW` (2 minutes) and lapses by itself, so the
  bot can't lift a ban that an admin or another bot placed. Basic groups keep a plain
  ban.
- **`kick_idle` checks before it bans.** After `_entry_matches`:
  1. If `application.update_queue` isn't empty (for example, a `#whois` waiting behind
     a slow `/createevent`), reschedule `kick_idle` in `KICK_QUEUE_DEFER_SECONDS`
     (10 s) with the same data plus `queue_deferrals + 1`. This happens at most
     `KICK_QUEUE_MAX_DEFERRALS` (6) times, then the kick proceeds.
  2. The claim rule is unchanged.
  3. `await get_chat_member`. On a `TelegramError` it fails closed: it keeps the entry,
     with no ban, notice or retry.
  4. Re-run `_entry_matches`, because a `#whois`, rejoin or `/guestlist` may have run
     during the lookup. If the member would be banned, repeat the step 1 queue check
     (a `#whois` may have queued during the lookup), sharing the same deferral count.
  5. Pop the entry, then branch on the live status:
     - owner or admin: finish silently, with no deletes;
     - left, banned or restricted non-member: release like a departure (delete the
       welcome and warning, keep the join message, forget the member), with no ban or
       notice;
     - otherwise ban, post the notice, then delete.
- **Two-pass enrollment.** `new_member_welcome_command` first enrolls every human in the
  batch with no `await`: remember, snapshot the old pending ids, install the new entry,
  cancel the old job and schedule `warn_idle`. Only then does it delete the old ids and
  send the welcomes. When there was no previous pending entry, legacy keys are dropped
  but their messages aren't deleted, so a returning established member keeps their
  historical welcome.
- **Strict targets.**
  - The reply is used only when the command has no argument text. Arguments with no
    resolvable mention → `NOT_FOUND`.
  - With several mentions, checked in order: any ambiguous mention → `AMBIGUOUS`; any
    unresolved mention → `NOT_FOUND` (for example `/kick @guest @nobody`); mentions
    that resolve to different users → `AMBIGUOUS`.
  - A mention plus a reply that resolves to a different user → `AMBIGUOUS`.
  - A reply to a `left_chat_member` service message → `NOT_FOUND`.
- **Stale handle.** `/kick` live-checks every handle named by any mention, in any
  order. After a successful lookup, each handle that differs from the live username
  loses every alias: the `known_members` key, the pending entry's `username` (set to
  the live one, or cleared if the target has left) and matching legacy `@handle`
  keys. Every other user's claim on the live username (its `known_members` key, their
  pending `username` and legacy `@handle` keys) is released too, because Telegram
  usernames are unique. Both happen on every outcome, including the absent and
  privileged refusals and bot targets. Only a non-bot target still in the chat is
  then re-indexed under their live username. The replies are checked in order:
  absent, privileged, stale handle. The enrollment itself stays.
- **Notice names.** The kick notice uses the stored pending name, then the live name,
  then the resolved name, then the user id, so it never shows an empty mention.
  `/guestlist` falls back from the stored name to the resolved name, then the user id.
- **Join ownership.** A removal takes `joined_msg_id` only when no other pending entry
  still references it. This is checked synchronously after the pop, so overlapping
  removals never both delete it. The pre-delete recheck stays.
- **Corrupt index.** `_remember_member` replaces a non-dict `known_members` with `{}`,
  and a known record with no string `name` resolves with name `""`.
- **Handler order.** The `guestlist` and `kick` `CommandHandler`s are registered before
  the whois handler, so `/kick @spammer no #whois` reaches `/kick`.

## 1. Intent and why

Phase 2 makes member onboarding (`#whois`) and moderation (`/guestlist`, `/kick`,
`warn_idle`, `kick_idle`) correct and reliable. It also makes three structural changes:

- `/kick` works on any group member.
- Onboarding moves into `apps/bot/onboarding.py`.
- RA/Dice HTTP calls stop blocking the asyncio event loop. While the loop is blocked,
  APScheduler skips the moderation jobs that are due.

Bugs on `db4200b`:

1. **Invited members are kicked even after posting `#whois`.**
   - `new_member_welcome_command` (`main.py:126-160`) sets
     `context.user_data["new_member"] = True`.
   - PTB keys `user_data` on `update.effective_user`, the sender of the join
     message. When an existing member adds someone, that sender is the inviter, so the
     flag lands on the inviter.
   - The invitee's `#whois` then finds no flag in `whois_reply_command`
     (`main.py:163-177`) and is ignored. The 2-hour timer keeps running, and the invitee
     is warned and kicked.
2. **A bot in a join batch stops welcomes for everyone after it.**
   `if member.is_bot: return` inside the loop (`main.py:129-131`) exits the handler.
3. **State leaks across groups.**
   - `user_data` is global per user.
   - Job names are `str(user_id)`. Joining group B cancels group A's timer, and a
     `#whois` in either group clears the flag.
4. **`@None` keys.** `chat_data[f"@{member.username}"]` stores `"@None"` for
   members without a username.
5. **Missed `#whois`.** The filter `filters.Regex(r"(?i)(^|\s+)#whois($|\s+)")`
   (`main.py:980-984`) has two gaps:
   - It needs whitespace or a string edge on both sides, so it misses `#whois:`,
     `#whois,`, `#whois!` and `(#whois)`. (`#whois\nhello` already matches, because
     `\n` is whitespace.)
   - PTB 20.6 `filters.Regex` searches only `message.text`
     (`telegram/ext/filters.py:1598-1601`), so photo and media captions never match.
6. **Private API.** `whois_reply_command` reads `context._user_id`.
7. **A `#whois` posted while the warning is being sent is lost.**
   - PTB 20.6 processes updates one at a time by default
     (`SimpleUpdateProcessor(max_concurrent_updates=1)`,
     `_applicationbuilder.py:202-204`).
   - Jobs run as separate asyncio tasks and interleave with handlers at every `await`.
   - `JobQueue.get_jobs_by_name` returns only scheduled jobs (`_jobqueue.py:668-674`).
   - While `warn_idle` (`main.py:812-830`) awaits `send_message`, its own job is no
     longer scheduled and `kick_idle` isn't scheduled yet.
   - A `#whois` in that window clears the flag but finds no job, so the user gets no
     thank-you. `warn_idle` then schedules `kick_idle`, and the member is kicked 30
     minutes later.
8. **`kick_idle` (`main.py:833-861`) announces before it acts.**
   - It posts `kick_message` first, then calls `ban_chat_member` with no `until_date`
     (permanent in a supergroup until unbanned), then `unban_chat_member`.
   - If the ban fails, the job aborts after the notice is already posted.
   - If the unban fails, the supergroup ban stays.
   - `clean_up_*` (`main.py:864-904`) and `delete_kick_message` (`main.py:907-914`)
     catch only `BadRequest`. `Forbidden`, `TimedOut` or `NetworkError` abort the rest of
     the cleanup.
9. **`/kick` (`main.py:428-462`) only works for queued members, and only by
   `@username`.**
   - It does nothing unless a job named `str(user_id)` exists.
   - It posts the notice before banning.
   - It uses a naive local `datetime.datetime.now()` for `until_date`.
   - It doesn't handle ban failures.
10. **`/guestlist` (`main.py:391-425`) silently does nothing** when no job exists.
11. **`member_left_command` (`main.py:111-123`) reads `member.is_bot` before
    checking for `None`.**
12. **RA and Dice block the event loop.**
    - `process_ra_event` (`ra.py:51-91`) calls `get_ra_event` (`ra.py:58`), which
      makes a blocking `requests.post(..., timeout=30)`.
    - `process_dice_event` (`dice.py:47-65`) calls `get_dice_event_id` (`dice.py:48`)
      and `get_event_details` (`dice.py:52`). Each makes a blocking
      `urllib.request.urlopen(..., timeout=30)`.
    - While these block the asyncio event loop, no coroutine runs: no job, no outgoing
      reply, no network I/O.
    - PTB 20.6 builds its `AsyncIOScheduler` with no `job_defaults`
      (`_jobqueue.py:96-98`), so APScheduler's default `misfire_grace_time` of 1 second
      applies (`apscheduler/schedulers/base.py:717`).
    - For coroutine jobs, `run_coroutine_job` skips a run only when the actual lateness
      is strictly greater than `misfire_grace_time`
      (`apscheduler/executors/base_py3.py:19-26`, via `executors/asyncio.py:44-45`).
      It logs "Run time of job … was missed by".
    - A skipped `warn_idle` means that member is never warned or kicked. A skipped
      `delete_kick_message` leaves the kick notice up for good.

## 2. Goals, non-goals and anti-goals

### Goals

1. **One authoritative onboarding record per chat.** Each pending member has one
   record in `chat_data["pending_onboarding"]`, keyed by user id and carrying a unique
   `generation` token. No onboarding decision reads `user_data`.
2. **Correct and independent onboarding.** Invited members, members joining alongside
   bots, members rejoining, and members of several groups are each handled correctly
   and independently.
3. **`#whois` detection in groups.** Text and media captions both count. Surrounding
   punctuation is allowed, and matching is case-insensitive.
4. **No stale or racing actions.**
   - A stale job can never act on a newer enrollment.
   - `#whois`, `/guestlist`, `/kick`, member-left and the two jobs can't race into a
     wrong kick, a lost thank-you, a double ban or a duplicate notice.
5. **Removal before announcement.** Kicks remove the member first and announce only
   after the removal succeeds. The ban/unban contract depends on the chat type
   (section 6D).
6. **Fault-tolerant Telegram calls.** A failed send, delete or unban is logged, and
   the flow continues.
7. **`/kick` works on any member.** Targets can be named by reply, text mention or
   case-insensitive `@username`. Before banning, the bot verifies the target live with
   `get_chat_member`.
8. **`/guestlist` targets by reply or mention.** It says so when the member isn't
   pending instead of doing nothing.
9. **Separate module.** Onboarding lives in `apps/bot/onboarding.py`. Every name
   tests import or patch from `main` today stays available from `main`.
10. **Responsive event loop.** RA and Dice HTTP calls run in worker threads
    (`asyncio.to_thread`), so the event loop, `JobQueue` timers and other coroutines
    keep running during `/createevent`.
11. **Misfire tolerance.** Onboarding one-shot jobs tolerate up to 300 s of lateness
    instead of 1 s.

### Non-goals (deferred to Phases 3–4)

- `httpx.AsyncClient` unification across Teamup/RA/Dice.
- Dice 403 investigation or replacement.
- Fail-closed `search_event`.
- Ownership of the duplicate-event inline buttons.
- Replacing `PicklePersistence`, or rescheduling `#whois` timers after a container
  restart.
- `drop_pending_updates=False`.
- `ruff`/`mypy` versus `black`/`flake8` unification.
- New dependencies.
- Changes to `.github/workflows/*`.
- Following chat migration from a basic group to a supergroup. Jobs keep the old
  chat id, so their bans fail and are logged.

### Anti-goals (must not happen)

- Do **not** delete the welcome message when a newcomer completes `#whois`. Today
  `whois_reply_command` only replies with `success_message`, and that stays.
  - Only internal tracking keys are cleaned up.
  - There is one intentional exception (section 6C/6D). A warning that `warn_idle`
    was sending at the moment `#whois` arrived is deleted on a best-effort basis, so the
    newcomer isn't left with a warning that arrives after their thank-you.
- `/guestlist`, member-left (for pending members), `/kick` and `kick_idle` keep
  deleting welcome and warning messages as today. `/kick` and `kick_idle` also delete
  the join message.
- Do **not** add admin checks or allowlists to public group commands. Keep Phase 1's
  rule: private-chat commands from anyone but `ADMIN_ID` are ignored.
- Do **not** change HTTP requests, headers, timeouts or parsing in `ra.py` or
  `dice.py`.
- Do **not** break loading of existing `bot_data` pickles. New state uses only
  `dict`, `int`, `str` and `None`, with no new pickled classes.

## 3. Constraints

### Runtime

- Python 3.11 (Dockerfile `python:3.11-slim`; CI `python-version: '3.11'`).

### Dependencies

- `requirements.txt` pins `python-telegram-bot[job-queue]==20.6`.
- PTB 20.6 declares `httpx (~=0.25.0)` as a hard dependency (wheel `METADATA`), so
  `httpx` is already installed transitively. It isn't declared in `requirements.txt`,
  and Phase 2 doesn't import it.
- The `job-queue` extra requires `APScheduler (~=3.10.4)`, a compatible-release range
  (≥3.10.4, <3.11). The wheel inspected is 3.10.4.
- No new dependencies. `uuid`, `asyncio`, `re` and `datetime` are stdlib.

### PTB 20.6 APIs used (verified in wheel source)

**Jobs**
- `JobQueue.run_once(callback, when, data=None, name=None, chat_id=None,
  user_id=None, job_kwargs=None)` passes `job_kwargs` to `scheduler.add_job`
  (`_jobqueue.py:199-282`).
- `CallbackContext.from_job` uses `chat_id=job.chat_id, user_id=job.user_id`
  (`_callbackcontext.py:359-380`). `Job._run` marks persistence for update in its
  `finally` block (`_jobqueue.py:892-906`).
- `Job.schedule_removal()` is synchronous. `remove_job_if_exists` therefore takes
  effect before the handler's next `await`.

**Bans and members**
- `Bot.ban_chat_member(chat_id, user_id, until_date=None, revoke_messages=None)`
  (`_bot.py:2958-3000`):
  - `until_date` is "applied for supergroups and channels only".
  - A ban shorter than 30 s or longer than 366 days is permanent.
  - A naive `datetime` is read as UTC (no `Defaults` are set).
  - In supergroups and channels, a banned user can't rejoin "unless unbanned first".
- `Bot.unban_chat_member(chat_id, user_id, only_if_banned=None)` (`_bot.py:3066-3095`)
  is documented as "in a supergroup or channel".
- `Bot.get_chat_member(chat_id, user_id)` (`_bot.py:3896-3920`) is only guaranteed to
  work when the bot is an admin.
- `ChatMemberStatus` values (`telegram/constants.py:381-400`): `"creator"`,
  `"administrator"`, `"member"`, `"restricted"`, `"left"`, `"kicked"`.

**Filters**
- `filters.Regex` searches `message.text` (`filters.py:1598-1601`).
- `filters.CaptionRegex` searches `message.caption` (`filters.py:602-605`).
- `filters.ChatType.GROUPS` matches group and supergroup (`filters.py:873-879`).
- `filters.StatusUpdate.ALL` (`filters.py:1767`) covers every service message,
  including `NEW_CHAT_MEMBERS` (`:1930`) and `LEFT_CHAT_MEMBER` (`:1897`).
- `filters.UpdateType.MESSAGE` (`filters.py:2286-2292`).

**Handler groups**
- `Application.process_update` checks groups in ascending order and runs at most one
  handler per group (`_application.py:1146-1210`).
- `add_handler(handler, group=0)` is at `_application.py:1215`.

**Message fields**
- `Message.reply_to_message`, `sender_chat`, `new_chat_members` (tuple),
  `is_topic_message`, `message_thread_id` and `forum_topic_created`
  (`_message.py:767-832`).
- `parse_entities(types)` is at `_message.py:3214`.
- `MessageEntity.TEXT_MENTION` carries `.user`. `MENTION` is `@username`.

### Telegram Bot API (documented, not live-tested here)

- `deleteMessage` is best-effort. It's subject to Telegram's age limit (messages older
  than 48 hours) and the bot's admin rights.
- A ban call that times out has an **unknown remote outcome**.

### CI and conventions

- CI (`.github/workflows/test.yml`, run from `apps/bot`):
  - `flake8 --select=E9,F63,F7,F82` (hard fail)
  - `flake8 --exit-zero --max-line-length=127`
  - `black --check --diff .` (88 columns)
  - `pytest -v --tb=short` with dummy env vars (`ADMIN_ID: 123456`)
- User-facing text lives in `text.py` and is mostly Russian. HTML messages use
  `ParseMode.HTML`, and untrusted names go through `utils.get_mention()`.
- The Dockerfile `COPY . .` ships new modules. Its health check imports `main`.

### Persisted state on `db4200b` (`PicklePersistence("bot_data")`)

- `chat_data[chat_id]` holds onboarding keys:
  - `welcome_<id>`, `warn_<id>`, `joined_<id>` (message ids)
  - `"<id>"` (display name)
  - `"@<username>"` (user id, including `"@None"`)
- `user_data[user_id]["new_member"]`.
- These keys are never removed except by `kick_idle`. Members who completed `#whois`
  before Phase 2 therefore still have `welcome_<id>`, `joined_<id>` and `@username`.
- `chat_data` also holds a `models.Cache` under `"cache"`.
- Jobs are not persisted.

## 4. Approaches considered

**A — keep everything in `main.py` and add `asyncio.to_thread`.**
- Smallest diff.
- `main.py` (1,058 lines) keeps onboarding tangled with announcements and event
  creation.

**B (full) — extract `onboarding.py` and rewrite RA/Dice on `httpx.AsyncClient`.**
- One async HTTP stack.
- Changes RA/Dice wire behavior while Dice already returns 403s.
- Rewrites the `test_ra`/`test_dice` mocks.
- Duplicates the Phase 3 HTTP work.

**Hybrid B (selected) — extract `onboarding.py` and use `asyncio.to_thread` for
RA/Dice.**
- Onboarding gets a clean, separately testable module.
- The event loop is unblocked with three call-site changes and no change to wire
  behavior.
- Existing scraper tests keep working, because `patch("ra.get_ra_event")` replaces the
  module global that is passed to `to_thread`.
- Cost: worker threads can't be cancelled, so a hung request holds a thread until its
  30 s timeout.

User: "if code is cheap would B be better?" / "what would you do? if code is
cheap" / "yes".

## 5. Confirmed user decisions vs our calls

### User-confirmed

- "start working on phase 2".
- `/kick` works on **any** group member: "any member".
- `#whois` keeps the welcome message. `/guestlist`, leave and kick delete the welcome
  and warning messages as today ("why should we delete the welcome message?", "i think
  you have missed how welcoming works", "why do you ask me? read the code").
- Hybrid B ("yes"). `httpx` is deferred to Phase 3.
- Standing policy: group commands are open to all members. Private-chat commands are
  ignored except from `ADMIN_ID`.
- Proceed directly to planning and implementation.

### Our calls

**Structure and timing**
- **[our call]** `handler_utils.py` holds the shared helpers, so there are no import
  cycles (6A).
- **[our call]** Timers are unchanged: warn at 90 min, kick 30 min later, notice
  deleted after 5 min.
- **[our call]** `misfire_grace_time=300` applies only to `warn_idle`, `kick_idle` and
  `delete_kick_message`.

**Enrollment and jobs**
- **[our call]** A `generation` token (`uuid.uuid4().hex`) on every enrollment, passed
  in `job.data`.
- **[our call]** An in-process removal claim `_active_removals`. If `kick_idle` finds
  its target claimed by an in-flight `/kick`, it reschedules itself 60 s later with the
  same generation instead of being lost.
- **[our call]** If the welcome fails to send, the member is still tracked and timed.
  If the warning fails to send, `kick_idle` is still scheduled.
- **[our call]** `kick_idle` drops the pending record before banning. If the ban
  fails, it logs at `ERROR`, posts no notice and doesn't retry.

**`/kick`**
- **[our call]** Ban first. Change onboarding state only after the ban succeeds.
- **[our call]** `/kick` fails closed when `get_chat_member` errors.
- **[our call]** `/kick` on a non-pending established member removes them and posts
  the notice. It pops their legacy keys but doesn't delete their old welcome or join
  messages, which are chat history.
- **[our call]** If the target is already being removed (claimed), `/kick` logs and
  returns silently. The in-flight removal posts the notice.

**Target resolution**
- **[our call]** Resolution order is text mention, then `@username`, then reply.
- **[our call]** `@username` lookup order is `known_members`, then
  `pending_onboarding`, then legacy keys. `known_members` comes from observed messages,
  so it's the freshest.
- **[our call]** A reply to the bot's own welcome or warning resolves to the pending
  member it was sent for.

**Member index**
- **[our call]** The `known_members` index is capped at 2,000 entries, with
  least-recently-seen eviction.

**Commands and edits**
- **[our call]** `/kick` and `/guestlist` reply `group_only_command_message` when the
  admin runs them in a private chat.
- **[our call]** `/guestlist` doesn't live-verify. It's non-destructive and only acts
  on pending members.
- **[our call]** Edited messages still count for `#whois`, as today.

**Text**
- **[our call]** New Russian strings in `text.py` (6E).

## 6. Detailed design by component

### A. Module extraction

#### Import graph (acyclic)

```text
settings      → dotenv
utils         → settings
text          → (no imports)
handler_utils → telegram, settings, utils
onboarding    → telegram, handler_utils, settings, text, utils, (stdlib: uuid, re, datetime)
main          → telegram, handler_utils, onboarding, ra, dice, models, settings,
                events_calendar, utils, text
```

`onboarding.py` must never import `main`.

#### `apps/bot/handler_utils.py` (new)

These move unchanged from `main.py`:
- `remove_job_if_exists(name, context) -> bool` (`main.py:622-628`)
- `should_ignore_command(update, context) -> bool` (`main.py:917-934`)
- `is_old_command(update, context)` (`main.py:937-943`)

#### `apps/bot/onboarding.py` (new)

These move out of `main.py` and are rewritten as described below:
- `member_left_command` (`111-123`)
- `new_member_welcome_command` (`126-160`)
- `whois_reply_command` (`163-177`)
- `guest_list_command` (`391-425`)
- `kick_command` (`428-462`)
- `warn_idle` (`812-830`)
- `kick_idle` (`833-861`)
- `clean_up_welcome_message` (`864-876`), `clean_up_warn_message` (`879-891`),
  `clean_up_joined_message` (`894-904`)
- `delete_kick_message` (`907-914`)

Module-level definitions (names are suggestions):

```python
PENDING_KEY = "pending_onboarding"
KNOWN_MEMBERS_KEY = "known_members"
KNOWN_MEMBERS_LIMIT = 2000
WARN_DELAY_SECONDS = 90 * 60
KICK_DELAY_SECONDS = 30 * 60
KICK_RETRY_SECONDS = 60
KICK_NOTICE_TTL_SECONDS = 5 * 60
BAN_WINDOW = datetime.timedelta(minutes=2)
JOB_KWARGS = {"misfire_grace_time": 300}
WHOIS_PATTERN = re.compile(r"(?i)(?:^|(?<!\w))#whois(?!\w)")

_active_removals: set[tuple[int, int]] = set()  # (chat_id, user_id), process-local

def onboarding_job_name(chat_id, user_id) -> str   # f"onboarding:{chat_id}:{user_id}"
def kick_notice_job_name(chat_id, user_id) -> str  # f"kick_msg:{chat_id}:{user_id}"
```

`clean_up_welcome_message`, `clean_up_warn_message` and `clean_up_joined_message`
keep their positional `(context, chat_id, user_id)` signature and stay importable.
They become thin wrappers over a shared best-effort delete helper that catches
`TelegramError`. They are no longer used to decide whether a member is pending.

#### `apps/bot/main.py`

- Delete the moved functions.
- Add `from handler_utils import is_old_command, remove_job_if_exists,
  should_ignore_command`. `main`'s own remaining handlers look these names up through
  `main`'s globals, so `patch("main.should_ignore_command")` still affects them.
- Add a re-export block (`# noqa: F401`):
  ```python
  from onboarding import (  # noqa: F401
      clean_up_joined_message,
      clean_up_warn_message,
      clean_up_welcome_message,
      delete_kick_message,
      guest_list_command,
      kick_command,
      kick_idle,
      member_left_command,
      new_member_welcome_command,
      register_onboarding_handlers,
      warn_idle,
      whois_reply_command,
  )
  ```
- Keep every other name that tests import or patch from `main` (checked with grep
  over `tests/`). All of these are still used by code that stays in `main`:
  - Defined in `main`: `create_event_command`, `get_configured_announcement_job_name`,
    `register_configured_announcement_job`, `get_rave_message`, `update_cache`,
    `update_announcement_timer`, `update_announcement`,
    `LAST_ANNOUNCEMENT_UPDATE_KEY`, `status_command`, `rave_command`, `help_command`,
    `calendar_command`, `set_command`, `unset_command`, `button_click_handler`,
    `register_handlers`, `is_rate_limited`.
  - Imported into `main`: `logger`, `BotConfiguration`, `AnnouncementConfiguration`,
    `create_calendar_event`, `get_calendar_date`, `get_events`, `process_ra_event`.
- Remove imports used only by the moved code:
  - `get_name`, `get_mention`
  - `welcome_message`, `success_message`, `warn_message`
  - `kick_message` (imported twice today, at `main.py:48` and `:56`)
  - `queue_user_not_found_message`, `guest_list_success_message`

  `BadRequest`, `TelegramError`, `MessageEntityType`, `ChatType` and
  `admin_access_error_message` are still used by remaining code.
- In `register_handlers` (`main.py:946-1011`):
  - Replace the registrations at `970-984` with one
    `register_onboarding_handlers(application)` call in the same place (after
    `unset`, before `createevent`).
  - Remove the `guestlist` and `kick` registrations at `991-999`.

Re-exports keep imports working, not patches. `patch("main.X")` doesn't reach code in
`onboarding.py` (section 7).

#### `register_onboarding_handlers(application)`

Group 0, in this order:
1. `MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member_welcome_command)`
2. `MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, member_left_command)`
3. `MessageHandler((filters.Regex(WHOIS_PATTERN) | filters.CaptionRegex(WHOIS_PATTERN))
   & filters.ChatType.GROUPS, whois_reply_command)`
4. `CommandHandler("guestlist", guest_list_command, filters=filters.UpdateType.MESSAGE)`
5. `CommandHandler("kick", kick_command, filters=filters.UpdateType.MESSAGE)`

Group 1:
6. `MessageHandler(filters.UpdateType.MESSAGE & filters.ChatType.GROUPS &
   ~filters.StatusUpdate.ALL, track_group_member)`, with `group=1` and the default
   `block=True`, so its ordering relative to later updates is deterministic.

How group-0 routing treats messages that contain both a command and `#whois`
(unchanged from today):
- `CommandHandler`s registered before the whois handler (`/rave`, `/update`, `/help`,
  `/set`, `/unset`) win for messages like `/rave #whois`.
- Commands registered after it (`/createevent`, `/guestlist`, `/kick`, `/calendar`,
  `/status`) lose to the whois handler when their text contains `#whois`.

### B. Per-chat state, generations and job scoping

#### State shape (plain types only)

```python
chat_data["pending_onboarding"] = {
    1234: {                          # int user_id
        "generation": "9f2c…",       # uuid.uuid4().hex, unique per enrollment
        "name": "First Last",        # get_name(first_name, last_name)
        "username": "nick" | None,   # no "@", original case
        "welcome_msg_id": int | None,
        "warn_msg_id": int | None,
        "joined_msg_id": int | None, # NEW_CHAT_MEMBERS service message
    },
}
chat_data["known_members"] = {"nick": {"user_id": 1234, "name": "First Last"}}
```

#### Pending status

A user is pending in a chat **only** if `pending_onboarding` has an entry for them.

- As a defensive fallback, a live scheduled job named `onboarding:{chat_id}:{user_id}`
  or the legacy `str(user_id)` also counts. Neither can exist without an entry after a
  deploy, because jobs aren't persisted.
- Legacy `welcome_<id>`, `warn_<id>`, `joined_<id>`, `"<id>"` and `@username` keys
  **never** prove pending status. Members who completed `#whois` before Phase 2 still
  have them.

#### Read paths never mutate `chat_data`

- `_pending_view(chat_data)` returns `chat_data.get(PENDING_KEY)` or an empty
  throw-away dict.
- Only enrollment (`new_member_welcome_command`) calls `setdefault(PENDING_KEY, {})`.
- `known_members` is created only by `_remember_member` when it has a username to
  store.

#### Legacy keys

`_pop_legacy_keys(chat_data, user_id) -> list[int]` pops `welcome_<id>`, `warn_<id>`,
`joined_<id>`, `str(user_id)` and every `@…` key whose value `== user_id`. It returns
the popped message ids.

It's called only on terminal events:
- `#whois` completion of a pending user
- `/guestlist` of a pending user
- member-left of a pending user
- `kick_idle`
- a successful `/kick`

It is **not** called for non-pending users in `/guestlist` or member-left, which keeps
legacy `@username` lookup available to `/kick`. No onboarding code writes
`user_data["new_member"]`. `context.user_data.pop("new_member", None)` runs only
where the context belongs to the member (`#whois`, and jobs scheduled with `user_id=`).

#### Message deletion

When a flow deletes messages (`/guestlist`, member-left, `/kick`, `kick_idle`):
- It snapshots the entry's ids and the popped legacy ids before its first deleting
  `await`, deduplicates them, and deletes each one with a best-effort call.
- Shared join message: if a join batch put several humans under one `joined_msg_id`,
  that id is **not** deleted while any other entry in `pending_onboarding` still
  references it. The check runs synchronously, immediately before the delete call.
- `#whois` deletes nothing.

#### Jobs

- `warn_idle` and `kick_idle` are both named `onboarding:{chat_id}:{user_id}` and get
  `data={"generation": g, "chat_type": "group" | "supergroup"}`.
- `delete_kick_message` is named `kick_msg:{chat_id}:{user_id}` and gets
  `data={"message_id": id}`.
- Every one of these gets `chat_id=`, `user_id=` and `job_kwargs=JOB_KWARGS`.
- `remove_job_if_exists(onboarding_job_name(...), context)` cancels scheduled jobs
  synchronously. A job that is already running is stopped by the generation check
  instead.

#### `new_member_welcome_command`

For each `member` in `message.new_chat_members`:

1. `if member.is_bot: continue`. Never `return`.
2. `_remember_member(chat_data, member)`.
3. **Synchronous section (no `await`):**
   - Snapshot `old = pending.get(member.id)`. Collect the old ids (welcome, warn, joined)
     and `_pop_legacy_keys` ids.
   - Install the new entry with a fresh `generation`, `joined_msg_id=message.message_id`
     and the other message ids set to `None`.
   - `remove_job_if_exists(onboarding_job_name(...))`.
   - `run_once(warn_idle, WARN_DELAY_SECONDS, data={"generation": g, "chat_type":
     chat.type}, name=..., chat_id=..., user_id=member.id, job_kwargs=JOB_KWARGS)`.
4. Best-effort deletion of the snapshotted old ids. The shared-`joined_msg_id` rule
   applies.
5. Send `welcome_message` (HTML, `disable_web_page_preview=False`) in
   `try/except TelegramError`, logging a warning on failure and continuing with the
   next member. On success, set `welcome_msg_id` only if
   `pending.get(member.id, {}).get("generation") == g`.

No `"@None"` or legacy keys are ever written.

#### `member_left_command`

1. Return if `member is None`, `member.is_bot` or `member.id is None`.
2. `_forget_member(chat_data, member.id)`.
3. If pending: pop the entry, cancel the job, `_pop_legacy_keys`, then delete the
   snapshotted welcome and warning ids (as today; not the join message). If not
   pending, do nothing else.

### C. `#whois` detection and completion

- Pattern `r"(?i)(?:^|(?<!\w))#whois(?!\w)"`, applied through `filters.Regex` (text)
  or `filters.CaptionRegex` (captions), groups only.
- New matches compared with today:
  - surrounding punctuation: `#whois:`, `#whois,`, `#whois!`, `(#whois)`
  - photo and media captions
- Still rejected: `#whois_me`, `foo#whois`, `#whoisNick`, `#whoisпривет`. `\w` is
  Unicode-aware.
- This approximates Telegram's hashtag entity boundaries. Equivalence for rare Unicode
  characters isn't claimed.

`whois_reply_command(update, context)`:

1. Return if `effective_user` or `effective_message` is `None`, or the user is a bot.
2. `pending = _pending_view(chat_data)`. If `user.id not in pending`, return with no
   side effects.
3. Synchronous section:
   - `pending.pop(user.id)`
   - `remove_job_if_exists(onboarding_job_name(...))`
   - `_pop_legacy_keys`
   - `user_data.pop("new_member", None)`

   A `warn_idle` that is mid-send sees the missing entry and backs off (6D).
4. No Telegram deletions.
5. `reply_html(success_message.format(name=get_mention(...)))` in
   `try/except TelegramError`, logging a warning on failure. Completion is already
   recorded at this point.

### D. Jobs, removal claim and the ban contract

#### `_entry_matches(chat_data, user_id, job) -> dict | None`

- Return the entry only if `isinstance(job.data, dict)`, the entry exists, and
  `entry.get("generation") == job.data.get("generation")`.
- Otherwise return `None`. A stale or legacy job does nothing.

#### `warn_idle(context)`

1. `entry = _entry_matches(...)`. If it's `None`, return.
2. Send `warn_message` (HTML) in `try/except TelegramError`, logging a warning
   (`warn_msg = None`) on failure.
3. Run `_entry_matches(...)` again after the `await`. If it's `None` (completed,
   guestlisted, left, kicked or re-enrolled while sending), delete `warn_msg` if one was
   sent (the raced-`#whois` exception in section 2), then return **without**
   scheduling `kick_idle`.
4. If sent, set `entry["warn_msg_id"]`. Schedule `kick_idle`
   (`KICK_DELAY_SECONDS`, same name and `job.data`, `JOB_KWARGS`), even if the send
   failed.

#### `kick_idle(context)`

1. `entry = _entry_matches(...)`. If it's `None`, return.
2. If `(chat_id, user_id) in _active_removals`, a `/kick` is in flight. Reschedule
   `kick_idle` in `KICK_RETRY_SECONDS` with the same `job.data`, then return.
   - If the `/kick` succeeds, it pops the entry and the retry does nothing.
   - If the `/kick` was refused, the retry proceeds normally.
3. Synchronous section:
   - `pending.pop(user_id)`
   - snapshot the ids, plus `_pop_legacy_keys`
   - `_forget_member`
   - `user_data.pop("new_member", None)`
   - `_active_removals.add(key)`
4. `try`:
   - `removed = await _remove_member(context, chat_id, job.data["chat_type"], user_id)`
   - If not removed, log at `ERROR` and return. No notice, no deletes.
   - Otherwise `_post_kick_notice(...)`, then delete the snapshotted welcome, warning and
     join ids (shared-join rule applies).

   `finally`: `_active_removals.discard(key)`.

#### `_remove_member(context, chat_id, chat_type, user_id) -> bool`

- **Supergroup:**
  - `ban_chat_member(chat_id, user_id, until_date=datetime.datetime.now(datetime.timezone.utc) + BAN_WINDOW)`
    (2 minutes, which leaves margin for clock and transport skew against Telegram's
    30-second "permanent" cutoff).
  - Then a best-effort `unban_chat_member(chat_id, user_id, only_if_banned=True)` in
    `try/except TelegramError` (warning on failure).
- **Basic group:** `ban_chat_member(chat_id, user_id)` with no `until_date` and no
  unban. `until_date` doesn't apply there, and `unbanChatMember` is documented for
  supergroups and channels only.
- **Any other type:** log and return `False`.
- If `ban_chat_member` raises `TelegramError`, log at `ERROR` and return `False`.

**Guarantees vs best effort:**
- A **successful** supergroup ban removes the member. The ban lapses by itself about
  2 minutes later even if the unban fails, and normally the unban lifts it at once.
- A **successful** basic-group ban removes the member. Per the Bot API, rejoining
  through a link is not blocked in basic groups. This hasn't been live-tested.
- A ban that **times out or hits a network error** has an unknown remote outcome. It's
  treated as a failure: no notice, no deletes, no retry. In a supergroup the
  `until_date` still bounds any ban that was applied.
- Notices and deletions are always best-effort (Telegram's age and permission limits).

#### `_post_kick_notice(context, chat_id, user_id, name)`

- Send `kick_message` (HTML, `get_mention`) in `try/except TelegramError`.
- If it was sent, schedule `delete_kick_message` (`KICK_NOTICE_TTL_SECONDS`,
  `kick_msg:{chat_id}:{user_id}`, `JOB_KWARGS`).
- `delete_kick_message` catches `TelegramError`.

### E. Member index, target resolution, `/kick` and `/guestlist`

#### `_remember_member(chat_data, user)`

1. **Always** run `_forget_member(chat_data, user.id)` first. This drops every
   `known_members` alias whose `user_id == user.id`, so a renamed or removed username
   leaves no stale alias.
2. If `user.username` is not `None`:
   - `key = user.username.lower()`
   - `known = chat_data.setdefault(KNOWN_MEMBERS_KEY, {})`
   - pop `key` if present, then set `known[key] = {"user_id", "name"}`, so dict order
     tracks recency
   - evict the oldest entries (`next(iter(known))`) while
     `len(known) > KNOWN_MEMBERS_LIMIT`
   - for every **other** pending entry whose `username` lowercases to `key`, set its
     `username` to `None`
3. If `pending_view` has `user.id`, set that entry's `username` to `user.username`
   (which may be `None`).

Every `.lower()` is guarded by an `is not None` check.

#### `track_group_member(update, context)` (group 1)

- Return if any of these hold:
  - `effective_user` is `None`, or the user is a bot
  - the message is `None`
  - `msg.sender_chat` is set
  - `msg.left_chat_member` is set (a defensive check; the filter already excludes it)
  - `msg.new_chat_members` is non-empty
- Otherwise `_remember_member(chat_data, user)`. It never sends anything and never
  creates `pending_onboarding`.

#### `_resolve_target_user(update, context) -> Resolved | Failure`

The result is `Resolved(user_id, name, via_username: str | None)`, or a failure of
`NOT_FOUND` or `AMBIGUOUS`. In priority order:

1. **Text mention.** The first `TEXT_MENTION` from `parse_entities([TEXT_MENTION])`
   with `entity.user` set gives `Resolved(user.id, get_name(...), None)`.
2. **`@username`.** The first `MENTION` from `parse_entities([MENTION])`. Strip `@`
   and lowercase it as `req`. Then:
   1. `known_members.get(req)` → `Resolved(..., via_username=req)`
   2. otherwise the pending entries whose `username` is not `None` and lowercases to
      `req` → the same
   3. otherwise legacy keys `k` with `k.startswith("@")`, `k != "@None"`,
      `k[1:].lower() == req` and an `int` value. Collect the distinct ids:
      - exactly one → `Resolved(id, "@" + req, req)`
      - more than one → `AMBIGUOUS`, failing closed
   4. otherwise → `NOT_FOUND`. Don't fall through to the reply.
3. **Reply.** With `reply = message.reply_to_message`, check in this order:
   1. `reply is None`, or `getattr(reply, "forum_topic_created", None) is not None` →
      no reply target, so `NOT_FOUND`. The second case is a topic-creation root.
      Telegram sets it as `reply_to_message` on topic messages without an explicit
      reply. Normal in-topic replies are kept.
   2. `reply.sender_chat is not None` or `reply.from_user is None` → `NOT_FOUND`.
   3. `reply.new_chat_members` is non-empty: if it holds **exactly one** non-bot human,
      return that member. Otherwise (bot-only or several humans) → `NOT_FOUND`. Never
      fall through to the inviter.
   4. `reply.from_user.id == context.bot.id` → the pending entry whose `welcome_msg_id`
      or `warn_msg_id` equals `reply.message_id`. If there's none,
      `Resolved(bot.id, …)`, which the guard then refuses.
   5. `reply.from_user.is_bot` → `NOT_FOUND`.
   6. Otherwise → `Resolved(reply.from_user.id, get_name(...), None)`.

#### `kick_command`

1. `if should_ignore_command(update, context): return` must be the first statement.
2. Not the admin → `reply_text(admin_access_error_message)`.
3. Chat type is neither group nor supergroup → `reply_text(group_only_command_message)`.
4. Resolve:
   - `NOT_FOUND` → `kick_target_not_found_message`
   - `AMBIGUOUS` → `kick_stale_username_message`
5. Target is the bot or the invoking user → `kick_forbidden_target_message`.
6. If `key in _active_removals`, log and return silently. Otherwise
   `_active_removals.add(key)`.
7. `try`:
   1. **Live check:** `member = await context.bot.get_chat_member(chat_id, target_id)`
      in `try/except TelegramError`. On error → `kick_failed_message` (fail closed).
   2. If `member.status in ("left", "kicked")`, or the status is `"restricted"` with
      `member.is_member` false → `kick_not_member_message`. No ban or unban, so a
      previously banned user is never unbanned through an old message or handle.
   3. If `member.status in ("creator", "administrator")` →
      `kick_forbidden_target_message`.
   4. If `via_username` is set and `(member.user.username or "").lower() !=
      via_username` → evict the stale `known_members` alias, then reply
      `kick_stale_username_message`.
   5. `if not await _remove_member(context, chat_id, chat.type, target_id)` →
      `kick_failed_message`. Onboarding state is untouched.
   6. Synchronous section:
      - `entry = pending.pop(target_id, None)` (only if a pending dict exists)
      - cancel the onboarding job
      - snapshot the ids and run `_pop_legacy_keys`
      - `_forget_member`
   7. `_post_kick_notice(...)`, using `entry["name"]` if pending, otherwise the
      resolved name.
   8. If the target was pending, delete the snapshotted welcome, warning and join ids
      (shared-join rule). For non-pending targets, popped legacy ids are **not** deleted
      **[our call]**.

   `finally`: `_active_removals.discard(key)`.

#### `guest_list_command`

1. Guard, admin and group-only checks as for `/kick`.
2. Resolve. A failure → `queue_user_not_found_message`.
3. If the target isn't pending → `queue_user_not_found_message`. **No** legacy pops.
4. Synchronous section:
   - pop the entry
   - cancel the job
   - snapshot the ids and run `_pop_legacy_keys`
5. The visible flow is unchanged:
   - `reply_html(guest_list_success_message)`
   - delete the welcome and warning ids
   - `send_message(success_message, parse_mode=HTML, disable_web_page_preview=False)`

   Every send uses `try/except TelegramError`. The mention is
   `get_mention(target_id, entry["name"])`.

#### New `text.py` strings **[our call]**

Plain text (sent with `reply_text`), with no user input:

```python
kick_target_not_found_message = (
    "Кого кикать? Ответь на сообщение участника или упомяни его."
)
kick_stale_username_message = (
    "Не могу точно определить участника по нику (ник мог смениться). "
    "Ответь на его сообщение."
)
kick_forbidden_target_message = "Себя, бота и админов кикать нельзя."
kick_not_member_message = "Этого участника уже нет в группе."
kick_failed_message = "Не получилось кикнуть. Проверь, что у бота есть права на бан."
group_only_command_message = "Эта команда работает только в группе."
```

Existing strings are unchanged.

### F. Non-blocking RA and Dice

- `ra.py`: add `import asyncio`. Line 58 becomes
  `event_data = await asyncio.to_thread(get_ra_event, event_id)`.
- `dice.py`: add `import asyncio`.
  - Line 48 becomes `event_id = await asyncio.to_thread(get_dice_event_id, url)`.
  - Line 52 becomes `event_data = await asyncio.to_thread(get_event_details, event_id)`.
- Getter signatures, requests, headers, timeouts and parsing are unchanged.
  `main.py` already awaits these and already runs Teamup through `asyncio.to_thread`
  (`main.py:323`, `348`, `383`, `800`).

What this changes:
- The asyncio event loop keeps running while the HTTP call is in flight, so `JobQueue`
  timers fire on time and other coroutines proceed.
- Incoming updates are still processed one at a time (PTB's default
  `concurrent_updates=False`). Other users' commands wait until `/createevent` returns,
  but onboarding jobs don't miss their window.

### G. Upgrade and compatibility

- Old pickles load unchanged.
- New keys are created only on write paths.
- Members who were pending at deploy time have no job and no entry, so they're treated
  as not pending. That matches today's behavior after a restart: no warning, no kick,
  and their `#whois` is ignored. `/guestlist` reports `queue_user_not_found_message`
  for them.
- `/kick @them` still works through the legacy `@username` lookup, protected by the
  live check.
- Legacy `user_data["new_member"]` flags are never read again.

## 7. Testing and validation plan

**Test doubles**
- Use real `telegram` objects (`User`, `Chat`, `Message`, `MessageEntity`, plus
  `set_bot`) for routing and resolver tests.
- Use `MagicMock` contexts with plain-dict `chat_data`/`user_data`, `AsyncMock` bot
  methods, an integer `context.bot.id` and a `MagicMock` `job_queue`.
- Patch names in their owning module (`onboarding.*`, `ra.*`, `dice.*`).
- Reset `onboarding._active_removals` between tests (autouse fixture).
- Every new test must fail on `db4200b`.

### `apps/bot/tests/test_onboarding.py` (new)

**Enrollment**
- An invited member gets an entry under the invitee's id with a generation. No
  `user_data` write. The invitee's `#whois` completes, and the inviter's does nothing.
- A `[bot, h1, h2]` join gives two entries with distinct generations and jobs named
  `onboarding:{chat}:{id}` with `job_kwargs == {"misfire_grace_time": 300}` and
  `data["generation"]` matching the entry.
- A welcome send failure for `h1` still welcomes `h2`. `h1` still has an entry and a
  job.
- A member without a username gets no `"@None"` key and no `known_members` creation.
- **Rejoin:** the entry is replaced with a new generation before the first `await`
  (assert inside the `delete_message` side effect). The old job is cancelled and the
  old ids are deleted.
- **Stale job after rejoin:** run the old `warn_idle` and `kick_idle` against the new
  entry. Neither sends, bans nor schedules.
- **Shared join message:** `h1` and `h2` from one join. `/kick h1` doesn't delete
  `joined_msg_id` while `h2` is pending. Deleting `h2` later does.

**`#whois`**
- Parametrized through `register_handlers` group-0 routing:
  - matches: `"#whois"`, `"Hi! #WHOIS,"`, `"(#whois)"`, `"#whois: Nick"`, and a photo
    caption `"#whois"`
  - non-matches: `"#whois_me"`, `"foo#whois"`, `"#whoisNick"`, `"#whoisпривет"`
- Completion pops the entry, cancels the job and replies with `success_message`.
  `delete_message` is not awaited. Legacy keys and `user_data["new_member"]` are
  removed.
- Not pending, but with legacy `welcome_<id>`/`@user` keys present → no reply, and
  `chat_data` is byte-for-byte unchanged (no `pending_onboarding` key created).
- `reply_html` raising `TelegramError` → the entry stays popped and nothing is raised.
- **Cross-group:** pending in chat A, `#whois` in chat B → no-op. Joins to A and B give
  distinct job names.

**Jobs**
- `warn_idle` with no entry, or a generation mismatch → no send.
- **Race:** a `send_message` side effect pops the entry. The warning is deleted and
  `run_once` isn't called.
- A warning send failure still schedules `kick_idle` with the same `data`.
- **`kick_idle` in a supergroup:**
  - order is ban, then unban with `only_if_banned=True`, then notice, then deletion
    schedule (`kick_msg:{chat}:{id}`, grace 300), then deletes
  - `until_date` is UTC-aware and 110–130 s ahead
- **`kick_idle` in a basic group:** ban called with no `until_date`, and
  `unban_chat_member` not awaited.
- A ban failure gives no notice and no deletes. The entry is gone and the claim is
  released.
- An unban failure still produces the notice and cleanup.
- **Removal claim:**
  - `kick_idle` while the key is claimed reschedules itself (60 s, same data) and
    doesn't ban.
  - Overlapping `/kick` and `kick_idle` (the ban `AsyncMock` awaits an
    `asyncio.Event`) give exactly one `ban_chat_member` call and one notice.
- `clean_up_*` and `delete_kick_message` with `Forbidden` or `NetworkError` → nothing
  is raised.

**`/kick`**
- Reply to an established member without a username → `get_chat_member`, ban, notice.
  No onboarding deletes.
- A `TEXT_MENTION` with no username kicks `entity.user.id`.
- `@GuEsT` against `known_members["guest"]`, with a live username of `"Guest"`, kicks.
- **Stale handle:** a live username of `"other"` or `None` →
  `kick_stale_username_message`, no ban, and the alias is evicted.
- **Legacy `{"@guest": 7}`** with a live username of `"guest"` → the notice text equals
  `kick_message.format(name=get_mention(7, "@guest"))`. This replaces
  `test_main.py::test_kick_sends_html_mention`.
- Legacy `{"@Guest": 7, "@guest": 8}` → `AMBIGUOUS` and no ban.
- `/kick @b` sent as a reply to `a` kicks `b`.
- Reply to the bot's welcome → the pending member.
- Reply to a single-human join → the joiner. Bot-only and multi-human joins →
  `NOT_FOUND`.
- Reply to a topic-creation root → `NOT_FOUND`. A normal reply inside a topic resolves.
- Reply from a `sender_chat` → `NOT_FOUND`, and `from_user.id` is never read.
- Live status `left`, `kicked` or `restricted` with `is_member=False` →
  `kick_not_member_message`, with no ban and no unban.
- Live status `creator` or `administrator` → `kick_forbidden_target_message`.
- `get_chat_member` raising → `kick_failed_message`, no ban.
- Target is the admin themselves or the bot → forbidden, with no `get_chat_member`
  call.
- A ban failure → `kick_failed_message`. The pending entry and job are untouched.
- In a private chat: the admin gets `group_only_command_message`, and a non-admin gets
  silence.

**`/guestlist`**
- Via reply and via mention → success flow; entry popped, job cancelled.
- Target resolves but isn't pending → `queue_user_not_found_message`. Legacy keys are
  left intact, and `/kick @them` still resolves afterwards.

**Member-left**
- A `None` or bot member → no-op.
- A pending member → cleanup; the join message is kept.
- A non-pending member → only the `known_members` alias is removed. Legacy keys stay.

**Index**
- `_remember_member`:
  - lowercase keys
  - recency re-insert
  - eviction past 2,000
  - a rename drops the old alias
  - removing the username drops the alias
  - the pending username is updated
  - another pending entry with the same username is set to `None`
- **Tracker routing:** group 1 only. It matches group and supergroup messages, but not
  private chats, edited messages, `new_chat_members` or `left_chat_member`. A leave
  update doesn't re-add the leaver to `known_members`.

**Persistence**
- `pickle.loads(pickle.dumps(...))` round-trips the `pending_onboarding` and
  `known_members` subtrees.
- Assert that every value in those two subtrees is `dict`, `int`, `str` or `None`. Not
  the whole `chat_data`, which also holds `models.Cache`.

### `apps/bot/tests/test_main.py` (updates)

- **`TestCommandHandlers.test_guard_first`** (`test_main.py:763`): patch
  `should_ignore_command` in the handler's own module:
  `patch.object(sys.modules[handler.__module__], "should_ignore_command",
  wraps=...)`. This keeps `guest_list_command` and `kick_command` in
  `GUARDED_COMMANDS` (`:678`).
- **`_routed_callbacks`** is a module-level function (`test_main.py:1183`). It iterates
  every handler group. Restrict it to group 0 (`application.handlers.get(0, [])`) so
  that these still see exactly one callback:
  - `test_command_routing`
  - `test_public_group_commands_run` (`[callback] = ...`)
  - `test_whois_routing`
- **Remove `test_kick_sends_html_mention`** (`test_main.py:1112-1131`), which moves to
  `test_onboarding.py`. Its mocks don't fit the new flow:
  - `parse_entities.return_value = {MagicMock(): "@guest"}` ignores entity types.
    The new resolver calls `parse_entities([TEXT_MENTION])` first, so the mock must
    filter by type (a `side_effect` that returns the mention only for `[MENTION]`).
  - It needs an integer `context.bot.id` and a `get_chat_member` `AsyncMock` returning a
    member with `status="member"` and `user.username="guest"`.
  - `_command_update` builds `ChatType.GROUP`, so it exercises the basic-group path (no
    unban).
- **`test_whois_routing`**: `main.whois_reply_command` is the re-exported object, so the
  identity check holds. Add a caption case.
- **`TestRemoveJobIfExists` and `TestShouldIgnoreCommand`** are unchanged.
  `patch("main.BotConfiguration.admin_id")` and `patch("main.logger.info")` patch
  shared objects, so they still apply inside `handler_utils`.

### `apps/bot/tests/test_ra.py` and `test_dice.py` (additions)

**Thread offload**
- The patched getters record `threading.get_ident()`. Assert it differs from the loop
  thread's id and that the event result is unchanged.

**Responsiveness (bounded, cannot hang)**

```python
release = threading.Event()
outcome = []

def fake_get(event_id):
    outcome.append(release.wait(timeout=2.0))  # False if the loop stayed blocked
    return VALID_RA_DATA

async def releaser():
    release.set()  # runs only while process_ra_event is awaiting the worker

with patch("ra.get_ra_event", fake_get):
    result, _ = await asyncio.gather(process_ra_event(RA_URL), releaser())
assert outcome == [True]
assert result is not None
```

- On `db4200b`, `fake_get` runs on the loop thread, `releaser` can't run, and the wait
  returns `False` after 2 s. The test fails in a bounded time.
- Dice does the same once for each of its two getters.

### CI-equivalent commands (from `apps/bot`, env from `test.yml`)

```bash
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics
black --check --diff .
pytest -v --tb=short
```

**Local baseline at `db4200b`:** 254 passed, 2 failed.
- The two failures are
  `test_events_calendar.py::TestRequestFailureLogs::test_json_error_is_a_parse_failure[get_events|search]`.
- They come from local `requests` 2.32.5 versus the pinned 2.33.0. Local Python 3.13
  and PTB 22.6 also differ from CI, so CI (Python 3.11, PTB 20.6) is authoritative.

## 8. Left to the builder

- Private helper names. The resolver's `Resolved`/`Failure` shape may be a
  `NamedTuple` or an enum, as a return value only and never stored.
- Whether `clean_up_*` delegate to one shared delete helper, as long as their names and
  positional signatures still work.
- Log levels and wording: user ids yes, message text no (Phase 1).
- Fixture structure in `test_onboarding.py`.
- Whether `_forget_member` uses a linear scan (≤2,000 entries) or keeps a reverse
  index inside the same plain-dict subtree.

## 9. Acceptance criteria

**Onboarding**
- An invited member who posts `#whois` (text or caption, with punctuation) is thanked
  and never warned or kicked.
- A `#whois` that races the warning is never followed by a kick, and the in-flight
  warning is deleted.
- Bots in a join batch don't affect the humans in it.
- Groups are isolated from each other.
- A stale job from an earlier enrollment never acts on a rejoined member.

**Message deletion**
- `#whois` deletes no messages, except the raced in-flight warning.
- `/guestlist`, member-left (pending), `/kick` and `kick_idle` delete messages as
  specified.
- A join message shared with another pending member is kept.

**Removal**
- Kicks are announced only after a successful ban.
- Supergroups use a 2-minute UTC `until_date` plus a best-effort
  `only_if_banned=True` unban.
- Basic groups use a plain ban with no unban.
- Overlapping `/kick` and `kick_idle` produce exactly one ban and one notice.

**`/kick`**
- Removes any member by reply, text mention or case-insensitive `@username`.
- Verifies the target live first.
- Refuses members who have left or been banned, admins, the bot and the invoking admin.
- Refuses stale or ambiguous handles.
- Reports a clear Russian message for each refusal or failure.

**`/guestlist`**
- Works by reply or mention.
- Reports `queue_user_not_found_message` when the target isn't pending.
- Never treats legacy keys as pending.

**State**
- Read paths don't create `pending_onboarding`.
- The tracker never re-adds a departing member.
- Existing `bot_data` pickles load.
- New state is plain data only.

**RA/Dice**
- `/createevent` with RA or Dice no longer blocks the event loop.
- Scraper wire behavior is unchanged.

**Compatibility and CI**
- `main` imports cleanly, and every name tests import or patch from `main` still
  resolves.
- Group commands stay public, and private non-admin commands stay ignored.
- CI (`Test and Lint`) passes.
