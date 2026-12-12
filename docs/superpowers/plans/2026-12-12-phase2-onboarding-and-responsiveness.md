# Phase 2 Onboarding and Responsiveness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Thank the right newcomer and never kick them for a completed introduction; let an admin remove any eligible group member; keep moderation timers running during event lookups.

**Architecture:** Hybrid B. Extract shared command guards into `handler_utils` and the per-chat onboarding state machine into `onboarding`; keep `main` as the registration point and compatibility surface. Tag each enrollment and its jobs with a generation, claim removals before yielding, and send notices only after removal succeeds. Offload the three synchronous RA/Dice getter calls without changing the getters.

**Tech Stack:** Python 3.11, `python-telegram-bot[job-queue]==20.6`, PTB `JobQueue` / APScheduler `~=3.10.4`, `PicklePersistence`, stdlib `asyncio`, `datetime`, `re`, `uuid`, pytest/pytest-asyncio and `unittest.mock`.

**Spec:** docs/superpowers/specs/2026-12-12-phase2-onboarding-and-responsiveness-design.md

**Review amendment (PR #42).** Supersedes the matching parts of T2 (join ownership), T3 (corrupt index), T4 (strict targets), T5 Steps 1 and 3 (no unban: the 2-minute supergroup ban lapses by itself), T6 Step 1 (call order `lookup, ban, notice, schedule notice deletion, deletes`; queued-update deferral, repeated after the lookup on the ban path; live-status branches; generation recheck after the lookup), T8 (two-pass enrollment), T11 (every named handle is live-checked; disproven handles are evicted on every outcome and the live identity is re-indexed; notice-name fallbacks) and T12 Step 3 (`guestlist` and `kick` registered before the whois handler). Spec "Review amendment (PR #42)" has the details.

## Global Constraints

- Python **3.11**, PTB **20.6**. No new dependencies; do not import transitive `httpx`.
- From `apps/bot`, CI runs `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics`, `flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics`, `black --check --diff .` (88 columns), `pytest -v --tb=short` with the dummy `test.yml` environment.
- Keep public group commands open; private-chat commands from anyone but `ADMIN_ID` are ignored. `/guestlist` and `/kick` remain admin-only: “any member” describes the **target**, not the caller.
- `#whois` keeps the welcome, join and any already-delivered warning in chat. Only an **in-flight** warning delivered after completion is deleted. Pending guestlist/leave delete welcome and warning, not join; successful kicks of pending members also delete join unless shared. Do not delete an established member's historical messages.
- Existing Russian strings stay unchanged; new refusal text lives in `text.py`. Use `ParseMode.HTML` and `utils.get_mention` for names in HTML; log IDs/reasons, never message text. Telegram sends/deletes/unbans are best-effort, not proof of success.
- No request, header, timeout, getter signature or parsing changes in `ra.py` / `dice.py`. Keep the 30 s timeouts and sequential PTB update processing; a worker does not make another incoming command run concurrently.
- Existing `bot_data` pickles must load unchanged. Persist only `dict`, `int`, `str` and `None` in the two new subtrees; no new persisted classes or migration. Do not touch unrelated `cache` or `user_data` keys. No restart rescheduling, polling-flag change or basic-group migration support.
- **Protected:** `apps/bot/events_calendar.py`, `apps/bot/models.py`, `apps/bot/settings.py`, `apps/bot/requirements.txt`, `apps/bot/Dockerfile`, `.github/workflows/*`. No changes to Teamup, duplicate buttons, Dice 403 handling or tooling policies.

## Review Focus

1. An unknown or ambiguous explicit `@handle` on a reply must never target the innocent author of the replied-to message (`test_explicit_handle_never_falls_back`, T4).
2. The idle deadline falls during a manual live check that is then refused: the claim must release and the same-generation retry must still run once (`test_refused_manual_check_preserves_idle_retry`, T11).
3. A warning returns after re-enrollment: delete only the obsolete warning, without writing into or scheduling a kick for the new enrollment (`test_warn_rejoin_during_send`, T7).
4. A join ID becomes shared while a prior delete awaits Telegram: recheck the *current* pending records immediately before deleting that ID (`test_delete_rechecks_shared_join_at_last_await`, T2).
5. Dice's first getter yields but its second blocks: the heartbeat must run **after** the selected getter starts, including the details getter (`test_dice_getter_allows_heartbeat`, T14).

---

## File Structure

Paths and line anchors are pre-change at `origin/main` = `db4200be4a7703796b184d7bb66b70ef1700b394`; use symbols after lines move.

| File | Change and responsibility |
|---|---|
| `docs/superpowers/specs/2026-12-12-phase2-onboarding-and-responsiveness-design.md` | Create: approved decision, verbatim. |
| `docs/superpowers/plans/2026-12-12-phase2-onboarding-and-responsiveness.md` | Create: this plan, verbatim. |
| `apps/bot/handler_utils.py` | Create: three existing shared job/command helpers; imports no bot handlers. |
| `apps/bot/onboarding.py` | Create: pending records, index, resolver, Telegram cleanup/removal, handlers, jobs and registration. Never import `main`. |
| `apps/bot/main.py` | Modify: import/re-export extracted functions and delegate registration; keep unrelated handlers intact. |
| `apps/bot/text.py` | Modify: six new plain-text Russian messages. |
| `apps/bot/ra.py` | Modify: offload one getter call. |
| `apps/bot/dice.py` | Modify: offload two getter calls. |
| `apps/bot/tests/test_onboarding.py` | Create: state, resolver, handlers, timer/race, persistence and tracker tests. |
| `apps/bot/tests/test_main.py` | Modify: extraction contract, guard patch ownership, routing, move legacy kick case. |
| `apps/bot/tests/test_ra.py` | Modify: bounded offload/heartbeat test. |
| `apps/bot/tests/test_dice.py` | Modify: independent bounded test for each getter. |

**Execution conventions.** Run commands in PowerShell, tests from `apps\bot` in the T15 environment. Each numbered task has one gate. T1–T11 build against the owning modules without wiring incomplete behavior into `main`; T12 switches registration in one commit. T13 and T14 are independent of onboarding. No network calls, real tokens or production pickles in tests. Patch the global where the handler/getter looks it up (`onboarding.*`, `ra.*`, `dice.*`). Run the new tests before each implementation: they must expose a missing interface or behavior at the baseline, not misconfigured credentials or a broken fixture. Existing compatibility tests can stay green throughout.

In interfaces, `Ctx` means `ContextTypes.DEFAULT_TYPE`, `Data` means PTB's existing mutable `dict`, `Job` means `telegram.ext.Job`. `H` means exactly `async def H(update: Update, context: Ctx) -> None`, `J` means exactly `async def J(context: Ctx) -> None`; the name preceding `: H` or `: J` replaces the letter. `Entry` is a `TypedDict` type for an ordinary dict, not a stored instance of a custom class. Return types on `async def` denote the awaited value. A `Tn`-qualified **Consumes** name imports the exact typed signature from that task's **Produces** block; it is not a request for a new adapter.

**Commit rule for every Step 5 that writes files:** From repo root run `git add -- <only the created/modified paths in this task's Files>` then `git commit -m "<Step 5 subject>" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>"`. Check each exit code. T15 makes no empty “verification” commit.

### T0: Commit the approved documents before code

**Files:** Create `docs/superpowers/specs/2026-12-12-phase2-onboarding-and-responsiveness-design.md`, `docs/superpowers/plans/2026-12-12-phase2-onboarding-and-responsiveness.md`.

**Interfaces:**
- Consumes: two UTF-8 Markdown files in the coordinator's `$src`; approved design SHA-256 `491CF33F54A667E3C580EC6E98EBF2F51904B6A70F18B95241B1F0ACCE0EAA98`.
- Produces: the two versioned files above; no Python interface.

- [ ] **Step 1: Identify inputs.** At repo root set `PHASE2_ARTIFACTS` to the absolute directory containing the two handed-off source files (the coordinator's `files` directory, not the implementation worktree):

```powershell
$src = (Resolve-Path -LiteralPath $env:PHASE2_ARTIFACTS -ErrorAction Stop).Path
$stem = '2026-12-12-phase2-onboarding-and-responsiveness'
$sourceDesign = Join-Path $src "$stem-design.md"
$sourcePlan = Join-Path $src "$stem-plan.md"
$design = "docs\superpowers\specs\$stem-design.md"
$plan = "docs\superpowers\plans\$stem.md"
```

- [ ] **Step 2: Check red.** `git rev-parse HEAD` must equal the pinned base before the first implementation commit. `(Test-Path $design) -or (Test-Path $plan)` must be `False`; both sources must exist. Stop on a conflicting destination.
- [ ] **Step 3: Copy verbatim.** `Copy-Item -LiteralPath $sourceDesign -Destination $design` and `Copy-Item -LiteralPath $sourcePlan -Destination $plan`. Do not re-render or substitute a summary.
- [ ] **Step 4: Check green.** Compare `(Get-FileHash $sourceDesign).Hash` to the approved digest **and** `(Get-FileHash $design).Hash`; compare `(Get-FileHash $sourcePlan).Hash` to `(Get-FileHash $plan).Hash`. All equalities must hold **before staging**.
- [ ] **Step 5: Commit** `docs: record phase two onboarding design and plan`. This is the first commit and contains only the two docs.

### T1: Extract the shared synchronous helpers

**Files:** Create `apps/bot/handler_utils.py`; modify `apps/bot/main.py:622-628,917-943` and `apps/bot/tests/test_main.py:11-66,643-776`.

**Interfaces:**
- Consumes: `context.job_queue.get_jobs_by_name(name: str) -> tuple[Job, ...]`, synchronous `Job.schedule_removal() -> None`, `BotConfiguration.admin_id: int`, `utils.logger` and `ChatType.PRIVATE`.
- Produces: `remove_job_if_exists(name: str, context: Ctx) -> bool`, `should_ignore_command(update: Update, context: Ctx) -> bool`, `is_old_command(update: Update, context: Ctx) -> bool` in `handler_utils`, re-exported by identity in `main`.

- [ ] **Step 1: Pin extraction.** Add `test_main_shares_handler_utils`: for the three names `assert getattr(main, name) is getattr(handler_utils, name)`. Keep `TestRemoveJobIfExists`, `TestShouldIgnoreCommand` and `TestIsOldCommand` intact.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py -k "shares_handler_utils or RemoveJobIfExists or ShouldIgnoreCommand or IsOldCommand"` → new test cannot import `handler_utils`.
- [ ] **Step 3: Move, do not redesign.** Move those three bodies (including the >60 s age check), import their dependencies in `handler_utils` and replace the definitions in `main` with imports. `main`'s remaining handlers must still look up `main.should_ignore_command` at call time.
- [ ] **Step 4: Green.** Repeat Step 2 and run `pytest -q tests\test_main.py -k guard_first` → all pass; shared configuration/logger patches still apply.
- [ ] **Step 5: Commit** `refactor: share Telegram handler and job helpers`.

### T2: Define generation-safe state, compatibility reads and snapshot deletion

**Files:** Create `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`. Reference `main.py:864-914` in `apps/bot`; leave the originals live until T12.

**Interfaces:**
- Consumes: T1 `remove_job_if_exists(name: str, context: Ctx) -> bool`; PTB `Job`, `TelegramError`.
- Produces: `PENDING_KEY="pending_onboarding"`, `Entry` fields `generation: str`, `name: str`, `username: str | None`, `welcome_msg_id`, `warn_msg_id`, `joined_msg_id: int | None`. `_pending_view(chat_data: Data) -> dict[int, Entry]`, `_entry_matches(chat_data: Data, user_id: int, job: Job) -> Entry | None`, `onboarding_job_name(chat_id: int, user_id: int) -> str`, `kick_notice_job_name(chat_id: int, user_id: int) -> str`.
- Produces: `_has_live_job(context: Ctx, chat_id: int, user_id: int) -> bool`, `_cancel_onboarding_jobs(context: Ctx, chat_id: int, user_id: int) -> None`, `_pop_legacy_keys(chat_data: Data, user_id: int) -> list[int]`, `_take_message_ids(chat_data: Data, user_id: int, entry: Entry | None, *, include_joined: bool) -> list[int]`, `async _delete_ids(context: Ctx, chat_id: int, ids: list[int]) -> None`. Compatibility wrappers `clean_up_welcome_message`, `clean_up_warn_message`, `clean_up_joined_message` each have `async (context: Ctx, chat_id: int, user_id: int) -> None`.

- [ ] **Step 1: Pin reads and cleanup.** In `TestState`, default `get_jobs_by_name` to `()`; use plain dicts, integer `bot.id` and `AsyncMock` bot methods. Test `_pending_view({"@guest":7}) == {}` without inserting a key; null/non-dict job data, missing or different generation → `None`; matching token returns the same entry. Test same user in chats A/B: neither detection nor cancellation in A touches a legacy `str(id)` job belonging to B. Seed overlapping new/old message IDs and unrelated `@other`/`cache`; assert distinct welcome/warn IDs only without `include_joined`, all three with it; remove **every** matching legacy alias, preserve unrelated keys. Parameterize wrappers with `Forbidden` and `NetworkError`: no exception, other deletes still attempted.

  `TestState.test_delete_rechecks_shared_join_at_last_await`: delete `[11,30]`; the async delete of `11` synchronously installs another pending member with `joined_msg_id=30` before it returns. `assert deleted == [11]`; pop the other member and retry `[30]`; `assert deleted == [11,30]`.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestState` → new module/operations absent.
- [ ] **Step 3: Implement.** Read with `.get`, never `setdefault` on read. Match only a present string generation with dict `job.data`. Job names are `onboarding:{chat_id}:{user_id}` and `kick_msg:{chat_id}:{user_id}`. Recognize/cancel the scoped name and, defensively, only bare-ID jobs whose `job.chat_id == chat_id` (never bulk-cancel another chat's bare-ID job). Legacy keys alone are never evidence of pending. `_pop_legacy_keys` pops `welcome_`, `warn_`, `joined_` + decimal id, `str(id)`, and `@…` entries mapping to that id, returning only message IDs. Snapshot by **role before popping**, then combine new/legacy IDs in welcome, warning, join order, omitting join when requested and deduplicating. `_delete_ids` checks remaining entries for a matching `joined_msg_id` immediately before each individual await; catch/log `TelegramError` per ID. Each wrapper snapshots/clears **its own** entry field and legacy key, then delegates; never use a wrapper to decide eligibility.
- [ ] **Step 4: Green.** Repeat Step 2 → pass, including the late shared-reference check. Only enrollment may later call `setdefault(PENDING_KEY, {})`.
- [ ] **Step 5: Commit** `feat: add per-chat onboarding state and safe message cleanup`.

### T3: Track current usernames without creating pending state

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`.

**Interfaces:**
- Consumes: `_pending_view(chat_data: Data) -> dict[int, Entry]`, `utils.get_name(first_name: str, last_name: str) -> str` (accepts `None` for last name at runtime).
- Produces: `KNOWN_MEMBERS_KEY="known_members"`, `KNOWN_MEMBERS_LIMIT=2000`, `known_members: dict[str, KnownMember]` (`KnownMember` is a `TypedDict` with `user_id: int, name: str`), `_forget_member(chat_data: Data, user_id: int) -> None`, `_remember_member(chat_data: Data, user: User) -> None`, `track_group_member: H`.

- [ ] **Step 1: Pin index and tracker.** `TestMemberIndex`: remember `Guest`, then `Else`, then `GUEST`; `assert list(known) == ["else","guest"]` and `known["guest"] == {"user_id":7,"name":"First Last"}`. Fill to 2,001 → oldest evicted, length 2,000. Rename then remove username → all old aliases gone, stored pending username updated to original-case name then `None`. When another user claims an alias, their record wins and the other pending user's stored username becomes `None`. A never-indexed user without username leaves `{}` intact. Tracker with bot/missing user, missing message, `sender_chat`, join or leave → unchanged; ordinary group sender indexed, `assert PENDING_KEY not in chat_data` and no sends.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestMemberIndex` → missing index/tracker.
- [ ] **Step 3: Implement.** Always forget this user's aliases first with a bounded scan. Only if `username is not None`, lowercase it, lazily create the index, pop/reinsert for recency, evict via `next(iter(known))` and clear any other pending owner's matching handle. Synchronize own pending username even on removal. Guard every username `.lower()` from `None`. Tracker ignores the listed service/anonymous cases before remembering the effective user; registration belongs to T12.
- [ ] **Step 4: Green.** Repeat Step 2 → pass without persistence writes on anonymous/irrelevant tracker paths.
- [ ] **Step 5: Commit** `feat: index observed group usernames with bounded recency`.

### T4: Resolve mentions and explicit replies without guessing

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`. Reference legacy lookup in `apps/bot/main.py:399-411,436-448`.

**Interfaces:**
- Consumes: T2 `_pending_view(chat_data: Data) -> dict[int, Entry]`, T3 index `dict[str, KnownMember]`, `Message.parse_entities` returning `dict[MessageEntity, str]` and `context.bot.id: int`.
- Produces: `Resolved(user_id: int, name: str, via_username: str | None)` (`NamedTuple`); enum `Failure.NOT_FOUND`, `Failure.AMBIGUOUS`; `_resolve_target_user(update: Update, context: Ctx) -> Resolved | Failure`. Results are ephemeral.

- [ ] **Step 1: Pin the decision table** in `TestResolveTarget`. Build real `User`, `Chat`, `Message`, `MessageEntity`, `Update` with `Message.set_bot`, UTF-16 offsets for entities and explicit `sender_chat`/topic/service fields. Text mention without username beats `@handle` and reply; mixed-case `@B` beats reply to A; index beats pending beats legacy; duplicate legacy keys mapping to **one** id are safe. `{"@Guest":7,"@guest":8}` → `AMBIGUOUS`; literal `@None`/non-int values do not resolve. `test_explicit_handle_never_falls_back`: `(absent handle, NOT_FOUND)` and `(conflicting legacy case variants, AMBIGUOUS)` while replying to eligible A: `assert result is expected_failure`, not `Resolved(A, ...)`. Assert input dict unchanged.

  Reply cases: ordinary member; one human among bots in a join → that human not inviter; bot-only or 2 humans → `NOT_FOUND`; matching own welcome **or** warning → pending target; unrelated own message → bot ID for caller guard; other bot, missing sender, anonymous `sender_chat` (including a populated synthetic sender), topic-creation root or absent reply → `NOT_FOUND`; explicit ordinary reply in a forum topic still resolves.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestResolveTarget` → resolver missing.
- [ ] **Step 3: Implement.** Use first valid `TEXT_MENTION` entity's `.user`, then first `MENTION`'s parsed text; these are **separate** `parse_entities([type])` calls. Normalize `@` lookup only, no fallback to reply once requested. Collect distinct int IDs for case-folded-by-`.lower()` legacy keys, excluding `"@None"`; if unique use `Resolved(id, "@"+req, req)`. No raw parsing of command arguments. For replies reject topic root, then sender chat/missing sender, then count joiners, then match own bot by `reply.message_id` in pending, then reject other bots, otherwise use `from_user`. Direct-user results use `get_name` and `via_username=None`.
- [ ] **Step 4: Green.** Repeat Step 2 → pass; resolver does not call Telegram or mutate state.
- [ ] **Step 5: Commit** `feat: resolve moderation targets from mentions and replies`.

### T5: Implement bounded removal and best-effort notices

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`. Reference existing notice and cleanup in `apps/bot/main.py:833-861,907-914` and `apps/bot/text.py:29`.

**Interfaces:**
- Consumes: `kick_notice_job_name(chat_id: int, user_id: int) -> str`, `async _delete_ids(context: Ctx, chat_id: int, ids: list[int]) -> None`, `get_mention(user_id: int, name: str | None) -> str`.
- Produces: `async _remove_member(context: Ctx, chat_id: int, chat_type: str, user_id: int) -> bool`, `async _post_kick_notice(context: Ctx, chat_id: int, user_id: int, name: str) -> None`, `delete_kick_message: J`; `BAN_WINDOW=timedelta(minutes=2)`, `KICK_NOTICE_TTL_SECONDS=300`, `JOB_KWARGS={"misfire_grace_time":300}`.

- [ ] **Step 1: Pin Telegram contracts.** `TestRemovalPrimitives`: supergroup ban's `until_date` is UTC-aware, `110 <= seconds_ahead <= 130`; next call `unban_chat_member(chat_id=..., user_id=..., only_if_banned=True)`. Basic group ban has **no** `until_date` kwarg or unban. Neither method for any other chat type. Ban `TimedOut`/`Forbidden` → `False`, no unban; unban `NetworkError` → `True`. Notice uses `kick_message.format(name=get_mention(7,"<A>"))`, HTML; assert deletion job callback/name, `when=300`, `data={"message_id":51}`, chat/user IDs and grace 300. Notice send failure → no job. Deletion job with `Forbidden`/`NetworkError` returns normally.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestRemovalPrimitives` → no removal/notice interface.
- [ ] **Step 3: Implement.** Use `datetime.datetime.now(datetime.timezone.utc) + BAN_WINDOW` only in supergroups; only a successful ban counts as removal. Log ban errors at `ERROR`; timeout has unknown remote outcome, no retry invented. Return success on best-effort unban failure. Schedule `delete_kick_message` only after a successful HTML send; keep `chat_id=`, `user_id=`, job name and `job_kwargs=JOB_KWARGS`. Catch/log `TelegramError` at individual Telegram boundaries, not across the whole flow.
- [ ] **Step 4: Green.** Repeat Step 2 → pass; no live bans or Telegram calls.
- [ ] **Step 5: Commit** `fix: bound supergroup removals and expire successful kick notices`.

### T6: Consume overdue enrollments exactly once

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`; reference `apps/bot/main.py:833-861`.

**Interfaces:**
- Consumes: T2 `_entry_matches`, `_take_message_ids`, `_delete_ids`, `onboarding_job_name`; T3 `_forget_member`; T5 `_remove_member`, `_post_kick_notice` with their declared signatures. `job.data={"generation": str, "chat_type": str}`.
- Produces: `kick_idle: J`, process-local `_active_removals: set[tuple[int,int]]`, `KICK_RETRY_SECONDS=60`.

- [ ] **Step 1: Pin idle removal.** `TestIdleKick`: non-dict/no generation/no entry/mismatched generation → no calls. A claimed `(chat_id,7)` schedules only `kick_idle` at 60 s with same data, same scoped name, chat/user IDs and grace. In the ban side effect assert `7 not in pending`, own legacy flag/aliases gone, key claimed. Check supergroup call order `ban, unban, notice, schedule notice deletion, deletes`; basic group omits unban. Ban failure → entry consumed, no notice/deletes/retry, key released; unban failure → notice and cleanup still happen. A notice-send or one delete failure doesn't suppress remaining deletes. Reset the set before/after each test with a local autouse fixture (start it here).
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestIdleKick` → job missing.
- [ ] **Step 3: Implement.** Match generation first. If claimed, schedule the 60 s retry and return **without popping anything**. Otherwise pop, snapshot including join, forget aliases, pop only this job user's `new_member`, acquire claim, all before first await. Use `try/finally` to discard the claim. On failed removal log `ERROR` and return; on success await notice then best-effort snapshot deletion. Never pop a newer entry after the network awaits.
- [ ] **Step 4: Green.** Repeat Step 2 → pass including both chat types.
- [ ] **Step 5: Commit** `fix: claim idle removals and announce only successful kicks`.

### T7: Revalidate warnings after the network await

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`; reference `apps/bot/main.py:812-830`.

**Interfaces:**
- Consumes: T2 `_entry_matches`, `_delete_ids`, `onboarding_job_name`, T5 `JOB_KWARGS`, T6 `kick_idle: J`, `text.warn_message: str`.
- Produces: `warn_idle: J`, `KICK_DELAY_SECONDS=1800`.

- [ ] **Step 1: Pin race boundaries.** `TestWarning`: absent/stale/malformed entry/job → no send or schedule. Successful warning records returned ID and schedules one same-generation `kick_idle` at 1,800 s; send failure still schedules it, leaves ID `None`, logs. Parametrize post-send outcomes: pop entry → delete returned warning only, no kick; `test_warn_rejoin_during_send`: async send replaces old entry `g1` with `g2`, own welcome ID `12`, then returns warning ID `71`. `assert deleted == [71]`; `assert pending[7] == new_entry_snapshot`; `run_once.assert_not_called()`. Repeat with delete failure to verify it doesn't resurrect the job.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestWarning` → job missing.
- [ ] **Step 3: Implement.** Compare enrollment token both before HTML `send_message` and after it (also after send failure). If now stale, best-effort delete only the just-sent warning; return. Otherwise store the returned ID if any, schedule T6 with same data, name, IDs and grace. Do not consult whether the warning job is still in the queue.
- [ ] **Step 4: Green.** Repeat Step 2 → pass; no orphan kick for the next enrollment.
- [ ] **Step 5: Commit** `fix: recheck enrollment after sending idle warnings`.

### T8: Enroll the actual humans in each join batch

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`; reference `apps/bot/main.py:126-160`.

**Interfaces:**
- Consumes: T2 `Entry`, `_take_message_ids`, `_cancel_onboarding_jobs`, `_delete_ids`; T3 `_remember_member`; T7 `warn_idle: J`; `text.welcome_message: str`.
- Produces: `new_member_welcome_command: H`, `WARN_DELAY_SECONDS=5400`; `pending_onboarding: dict[int, Entry]` in that chat only.

- [ ] **Step 1: Pin enrollment and serialization.** `TestEnrollment`: inviter 99 sends `[bot,7,8]`; `assert set(pending)=={7,8}`, distinct 32-hex generations, `joined_msg_id` is the service ID, original-case usernames, no inviter/user_data writes. Each human has a warn job at 5,400 s with exact name `onboarding:{chat_id}:{id}`, same generation, `chat_type`, IDs and grace 300. First welcome raises → both still timed, second receives welcome. No-username-only join creates neither `"@None"` nor `known_members`. In a rejoin delete side effect assert new generation installed and old job cancelled **already**; old IDs deleted once. Run captured old warn and idle callbacks → no sends/bans/schedules, new generation unchanged. If send returns after replacement, the old welcome ID is not stored in it. Same user in A and B → different job names; neither cancels the other.

  `test_enrollment_pickle_subtrees`: round-trip actual enrolled state via `pickle.loads(pickle.dumps(...))`; recursively assert `type(x) in (dict,int,str,type(None))` for keys **and** values in the two new subtrees only; `cache` may legitimately be `models.Cache`.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestEnrollment` → enrollment missing.
- [ ] **Step 3: Implement.** `continue` for bots; remember each human, lazily create pending here only. Before first await for that member: snapshot old entry and legacy IDs (re-enrollment cleanup is intentional), install `uuid.uuid4().hex` entry with `get_name`, username and current join ID, clear welcome/warn IDs, cancel old jobs, schedule T7 with all fields. Delete old snapshots respecting shared IDs. Send formatted HTML welcome (`disable_web_page_preview=False`), warn/log on `TelegramError` and continue. Assign its ID only to the same generation. Never write `new_member` or legacy keys.
- [ ] **Step 4: Green.** Repeat Step 2 → pass, including stale callbacks replayed against a rejoin.
- [ ] **Step 5: Commit** `fix: enroll invited members independently per chat`.

### T9: Complete introductions and process departures

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/tests/test_onboarding.py`; reference `apps/bot/main.py:111-123,163-177`.

**Interfaces:**
- Consumes: T2 `_pending_view`, `_has_live_job`, `_cancel_onboarding_jobs`, `_pop_legacy_keys`, `_take_message_ids`, `_delete_ids`; T3 `_forget_member`; T7 `warn_idle: J`; T8 enrollment; `text.success_message: str`.
- Produces: `whois_reply_command: H`, `member_left_command: H`.

- [ ] **Step 1: Pin visible history.** `TestCompletion`: actual invitee introduction succeeds even with zero scheduled jobs; inviter and user in wrong chat do nothing. On success: entry, scoped timer, target legacy keys and *own* `user_data["new_member"]` cleared before `reply_html`, correct HTML mention, `delete_message.assert_not_awaited()`. Preexisting warning remains; unrelated `user_data["event"]` and member index remain. Nonpending with legacy keys/flag only → no reply/flag mutation and identical `pickle.dumps(chat_data)`; missing message/user or bot → no-op; reply error leaves completion recorded. Invoke real completion in the warning send side effect: one thank-you, only raced warning deleted, no follow-up kick.

  `TestDeparture`: missing/bot/no-id member → no action. Pending leaver loses scoped job and own keys/index; delete welcome/warn not join, even if legacy join ID is present. Nonpending leaver loses only index aliases, retains legacy history/lookup and unrelated inviter state.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py -k "TestCompletion or TestDeparture"` → handlers missing.
- [ ] **Step 3: Implement.** For `#whois` require effective human, message and actual record (spec §6C); never use `_user_id`, flags or scheduled-job presence as proof of completion. Pop/cancel/purge before first await; thank with current user's escaped name in `reply_html`; catch/log Telegram errors without reversal. For leave, guard missing member **before** `.is_bot`, forget index, process only actual entry or verified same-chat live-job fallback (§6B). Pop/cancel/snapshot without join before deleting. Never pop another user's `user_data` on join/leave/admin commands.
- [ ] **Step 4: Green.** Repeat Step 2 → pass, including the actual completion interleaving.
- [ ] **Step 5: Commit** `fix: preserve welcome history on introductions and clean up departures`.

### T10: Guestlist a pending target or explain why not

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/text.py:23-29`, `apps/bot/tests/test_onboarding.py`. Reference `apps/bot/main.py:391-425`.

**Interfaces:**
- Consumes: T1 `should_ignore_command(update: Update, context: Ctx) -> bool`, T4 `_resolve_target_user(update: Update, context: Ctx) -> Resolved | Failure`, T2 `_pending_view`, `_has_live_job`, `_take_message_ids`, `_cancel_onboarding_jobs`, `_delete_ids`; `BotConfiguration.admin_id: int`.
- Produces: `guest_list_command: H`, `text.group_only_command_message: str`, private `async _reply_text(message: Message, text: str) -> None` (best-effort plain reply; reused in T11).

- [ ] **Step 1: Pin guestlist.** `TestGuestlist`: fresh ordinary group caller → existing admin error; private non-admin → silence; private admin → exact new string below, no resolution. Admin with reply, text mention, or `@mention` of pending target → pop and cancel before reply, then `reply_html(guest_list_success_message.format(name=mention))`, delete welcome/warn only, send `success_message.format(name=mention)` HTML with preview enabled; `get_chat_member.assert_not_awaited()`. Make reply, one delete, or final send raise `TelegramError` independently; remaining actions still occur. Unresolved/ambiguous/legacy-only, or resolved but not pending → `queue_user_not_found_message`, no deletes/pops/new dict; subsequent `_resolve_target_user` still resolves the legacy handle. A bare-ID *scheduled job in this chat* without a record exercises the defensive fallback, unlike a bare persisted ID.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestGuestlist` → command/copy missing.
- [ ] **Step 3: Implement.** First statement is `if should_ignore_command(update, context): return`; then admin check, then group/supergroup check. In `text.py`, add `group_only_command_message = "Эта команда работает только в группе."`. Resolve without live lookup; pending means entry or verified live job, never legacy keys. On success use entry name (resolved name for recordless live job); pop, cancel and snapshot synchronously. Preserve exact visible order and escaped mention. Catch/log `TelegramError` separately per send/delete including plain replies.
- [ ] **Step 4: Green.** Repeat Step 2 → pass, including old-pickle behavior and failure continuation.
- [ ] **Step 5: Commit** `fix: guestlist pending members by reply or mention`.

### T11: Kick any eligible member after a live check

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/text.py:23-29`, `apps/bot/tests/test_onboarding.py`. Reference `apps/bot/main.py:428-462`, `apps/bot/tests/test_main.py:1112-1131` (remove old test only at T12).

**Interfaces:**
- Consumes: T1 `should_ignore_command`; T2 `_pending_view`, `_has_live_job`, `_cancel_onboarding_jobs`, `_take_message_ids`, `_delete_ids`; T3 `known_members`, `_forget_member`; T4 `_resolve_target_user(update: Update, context: Ctx) -> Resolved | Failure`; T5 `_remove_member`, `_post_kick_notice`; T6 `_active_removals`, `kick_idle: J`; T10 `async _reply_text(message: Message, text: str) -> None`, `group_only_command_message: str`.
- Produces: `kick_command: H`; `text.kick_target_not_found_message`, `kick_stale_username_message`, `kick_forbidden_target_message`, `kick_not_member_message`, `kick_failed_message` (all `str`).

- [ ] **Step 1: Pin decisions and races** in `TestManualKick`. Same guard/admin/group matrix as T10. Verify reply to established user (no handle), text mention, `@GuEsT` matching live `Guest`, explicit handle over reply, bot welcome target, legacy `{"@guest":7}` with exact `kick_message.format(name=get_mention(7,"@guest"))` and `ParseMode.HTML`. Established target: no job required; purge their legacy keys after success, never delete old messages. For pending batch members 7/8 sharing join ID 30: first kick retains 30, second deletes 30 once. Mark aliases and queue before failing a ban: both intact after, no notice/deletes/implicit retries. Refusal matrix:

  | Input / live result | Reply | Network/state assertion |
  |---|---|---|
  | Not found / ambiguous | target-not-found / stale | no live check or ban |
  | Own bot / invoking user | forbidden | no live check |
  | `left`, `kicked`, `restricted` + `is_member=False` | not-member | no ban or unban |
  | `creator`, `administrator` | forbidden | no ban |
  | Live username differs or is `None` for a handle | stale | evict only that stale known alias; no ban |
  | `get_chat_member` raises or ban fails/times out | failed | no success actions; pending state/job untouched |
  | `member` or `restricted` + `is_member=True` | kick notice after ban | exactly one removal |

  Drive overlaps with `asyncio.Event`, bounded `asyncio.wait_for(..., 2)` and `finally` releasing gates. Block manual ban, invoke real `kick_idle`, invoke duplicate manual command, finish manual and replay captured retry: `assert (ban.await_count, notices) == (1,1)`; duplicate was silent. `test_refused_manual_check_preserves_idle_retry`: block manual **get_chat_member**, run due idle job, assert retry `when=60` with original generation/no ban; make live check raise `Forbidden`, assert claim released, old entry intact. Run captured retry after releasing gate: it removes and announces once. Also run manual while idle holds the claim: no second live lookup/notice.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py::TestManualKick` → new command/copy absent.
- [ ] **Step 3: Implement the table.** Put these exact five values in `text.py`:

  | Name | Value |
  |---|---|
  | `kick_target_not_found_message` | Кого кикать? Ответь на сообщение участника или упомяни его. |
  | `kick_stale_username_message` | Не могу точно определить участника по нику (ник мог смениться). Ответь на его сообщение. |
  | `kick_forbidden_target_message` | Себя, бота и админов кикать нельзя. |
  | `kick_not_member_message` | Этого участника уже нет в группе. |
  | `kick_failed_message` | Не получилось кикнуть. Проверь, что у бота есть права на бан. |

  Guard first as T10. After resolution and self/bot check, synchronously test/add claim before the first live lookup; if held log and return silently. Inside `try/finally` verify `get_chat_member(chat_id, target_id)`; check status **before** handle equality; compare `(member.user.username or "").lower()` to `via_username`. Only after `_remove_member` succeeds synchronously pop current entry if present, cancel scoped jobs, pop/snapshot target's legacy keys and forget index. Take pending status (incl. live-job fallback) before cancellation; never create a pending dict here. Post notice using entry's name else resolved name; delete snapshotted welcome/warn/join only if pending. Always discard the claim, even on an early return/error. Use `_reply_text` for refusals.
- [ ] **Step 4: Green.** Repeat Step 2 then `pytest -q tests\test_onboarding.py` → pass; timeout/refusal doesn't strand a claim or produce a success notice.
- [ ] **Step 5: Commit** `fix: verify and remove eligible group members by reply or mention`.

### T12: Wire PTB routing once and preserve the `main` surface

**Files:** Modify `apps/bot/onboarding.py`, `apps/bot/main.py:10-67,111-177,391-462,812-914,946-1011`, `apps/bot/tests/test_onboarding.py`, `apps/bot/tests/test_main.py:11-31,678-689,763-779,1112-1131,1183-1190,1241-1359`.

**Interfaces:**
- Consumes: T8–T11 handlers, T3 `track_group_member: H`, T5–T7 jobs, T2 cleanup wrappers. Existing `main.register_handlers(application: Application) -> None`.
- Produces: `onboarding.WHOIS_PATTERN: re.Pattern[str]`, `onboarding.register_onboarding_handlers(application: Application) -> None`; `main` re-exports `clean_up_joined_message`, `clean_up_warn_message`, `clean_up_welcome_message`, `delete_kick_message`, `guest_list_command`, `kick_command`, `kick_idle`, `member_left_command`, `new_member_welcome_command`, `register_onboarding_handlers`, `warn_idle`, `whois_reply_command`, plus T1's three helpers.

- [ ] **Step 1: Pin routing at the application boundary.** Extend `TestHandlerRouting.test_whois_routing` with real text, photo caption, edited group text/caption and private/channel negatives. Assert callback identity for `#whois`, `Hi! #WHOIS,`, `(#whois)`, `#whois: Nick`, `#whois!`, `#whois\nhello`; no whois for `#whois_me`, `foo#whois`, `#whoisNick`, `#whoisпривет`. Exercise first matching group-0 callback for `/rave #whois` vs `/createevent #whois` and `/kick #whois`. In `TestTrackerRouting` use actual registered group 1, `check_update` and callback: group and supergroup ordinary messages (including commands) → tracker only, `block=True`; private, edit and all service messages (join, leave, topic creation) → none. Dispatch a real leave in group order; assert leaver isn't reinserted.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py::TestHandlerRouting tests\test_onboarding.py::TestTrackerRouting` → old filter misses punctuation/captions, no group 1. In `test_main` make `_routed_callbacks` enumerate **only** `application.handlers.get(0, [])`; in overlapping-command assertions use the *first* matching handler, not a claim that only one predicate matched.
- [ ] **Step 3: Switch registration.** In `onboarding`, `WHOIS_PATTERN = re.compile(r"(?i)(?:^|(?<!\w))#whois(?!\w)")`. Group 0 in order: `NEW_CHAT_MEMBERS`, `LEFT_CHAT_MEMBER`, `(filters.Regex(WHOIS_PATTERN) | filters.CaptionRegex(WHOIS_PATTERN)) & filters.ChatType.GROUPS`, `CommandHandler("guestlist", ..., filters=filters.UpdateType.MESSAGE)`, same for `"kick"`. Add `MessageHandler(filters.UpdateType.MESSAGE & filters.ChatType.GROUPS & ~filters.StatusUpdate.ALL, track_group_member)` with `group=1`, default blocking. In `main` call registration after `unset`, before `createevent`; remove replaced registrations and old bodies, never duplicate them. Direct-import re-exports with `# noqa: F401`, not forwarding wrappers. Remove moved-only `MessageHandler`, `get_name`, `get_mention`, welcome/success/warn/kick (both duplicate imports), queue/guestlist text; keep `BadRequest`, `TelegramError`, `MessageEntityType`, `ChatType`, `admin_access_error_message` and remaining `main` globals.

  In `test_guard_first` use `owner = sys.modules[handler.__module__]`, `patch.object(owner, "should_ignore_command", wraps=owner.should_ignore_command)`; keep **all** `GUARDED_COMMANDS`. Remove only the obsolete `test_kick_sends_html_mention` plus orphan test imports; T11 preserves its exact HTML assertion with real entity filtering, an integer bot ID and a live-member mock. Shared-object patches in `TestShouldIgnoreCommand` still work. Do not mechanically redirect other `patch("main.…")` calls.
- [ ] **Step 4: Green.** `pytest -q tests\test_main.py tests\test_onboarding.py` and `python -c "import main, onboarding; assert main.kick_command is onboarding.kick_command"` → pass. No `onboarding` → `main` import cycle.
- [ ] **Step 5: Commit** `refactor: register onboarding handlers and preserve command routing`.

### T13: Move the RA lookup off the event loop

**Files:** Modify `apps/bot/ra.py:1,51-60`, `apps/bot/tests/test_ra.py:1-15,108-173`.

**Interfaces:**
- Consumes: existing synchronous `get_ra_event(id: str) -> dict | None`, `RA_URL`, `VALID_RA_EVENT` and `asyncio.to_thread`.
- Produces: existing `async process_ra_event(url: str) -> Event | None`, same result and early returns.

- [ ] **Step 1: Pin responsiveness.** Add `TestProcessRaEvent.test_ra_getter_allows_heartbeat`. Capture loop and loop thread ID. Fake `ra.get_ra_event` records thread ID, signals `loop.call_soon_threadsafe(entered.set)` (`entered` is an `asyncio.Event`), appends `release.wait(timeout=2.0)` (`release` is a `threading.Event`), then returns `VALID_RA_EVENT`. A heartbeat coroutine awaits `asyncio.wait_for(entered.wait(), 3)` and sets `release`. Gather processor and heartbeat with outer timeout 5 s; set `release` in `finally`. `assert outcome == [True]`, `assert ids[0] != loop_id`, and assert title, description, URL, location and normalized timestamps match the existing valid fixture. No sleeps, sockets or mock `to_thread`.
- [ ] **Step 2: Red.** `pytest -q tests\test_ra.py -k getter_allows_heartbeat` → baseline getter waits on the loop; `outcome == [False]` after at most its bounded wait.
- [ ] **Step 3: Implement.** Add `import asyncio`; replace only `event_data = get_ra_event(event_id)` with `event_data = await asyncio.to_thread(get_ra_event, event_id)`. Keep parsing on the event loop and all HTTP behavior unchanged.
- [ ] **Step 4: Green.** `pytest -q tests\test_ra.py` → heartbeat and existing success/error cases pass.
- [ ] **Step 5: Commit** `perf: offload the RA event lookup from the event loop`.

### T14: Offload both sequential Dice lookups

**Files:** Modify `apps/bot/dice.py:1,47-54`, `apps/bot/tests/test_dice.py:1-4,92-147`.

**Interfaces:**
- Consumes: unchanged sync `get_dice_event_id(url) -> str`, `get_event_details(item_id: str) -> dict` (both may return `None` in existing code).
- Produces: existing `async process_dice_event(url: str) -> Event` (existing annotation; actual `Event | None` behavior unchanged). The details getter takes the resolved ID, not the URL.

- [ ] **Step 1: Pin each await.** Add `TestProcessDiceEvent.test_dice_getter_allows_heartbeat` parametrized on `"id"` and `"details"`. Both getters are sync fakes returning `"12345"` and the same five-field fixture as `test_process_dice_event_success`. Use the T13 bounded *entered → release* protocol only inside the selected getter, with fresh events per parametrization. The other returns immediately. Record args and threads: `assert calls == [("id",url),("details","12345")]`, selected thread differs from loop's, `assert outcome == [True]`; compare title, URL, description, normalized fixture dates and location. The details case must still fail if only the first call is offloaded.
- [ ] **Step 2: Red.** `pytest -q tests\test_dice.py -k getter_allows_heartbeat` → both parameters fail their bounded wait when their getter runs on-loop.
- [ ] **Step 3: Implement.** Add `import asyncio`; `event_id = await asyncio.to_thread(get_dice_event_id, url)`, then, only after the existing `None` check, `event_data = await asyncio.to_thread(get_event_details, event_id)`. Leave getter bodies, headers, URLs, timeouts, parse logic and fallback returns untouched.
- [ ] **Step 4: Green.** `pytest -q tests\test_dice.py tests\test_ra.py` → both Dice parameters and all scraper regressions pass.
- [ ] **Step 5: Commit** `perf: offload both Dice event lookups from the event loop`.

### T15: Verify CI parity, compatibility and change boundaries

**Files:** Verify all 12 File Structure paths; read `apps/bot/requirements.txt:1-8`, `.github/workflows/test.yml:25-48,58-85`, `apps/bot/Dockerfile`; **modify none**.

**Interfaces:**
- Consumes: T0–T14 artifacts, `main.register_handlers(application: Application) -> None`, `onboarding.register_onboarding_handlers(application: Application) -> None`, both scraper processor signatures and T2/T3 persisted schemas.
- Produces: full-head SHA and pass/fail evidence for the implementation; no runtime interface, no live deploy or moderation.

- [ ] **Step 1: Verify runtime and set the test environment.** Use this block before earlier Python tasks too. From repo root with CI's Python 3.11 environment active:

```powershell
Set-Location apps\bot
$env:ENVIRONMENT='dev'; $env:BOT_TOKEN='dummy_token'; $env:BOT_TOKEN_DEV='dummy_dev_token'
$env:TEAMUP_API_KEY='dummy_api_key'; $env:TEAMUP_API_KEY_DEV='dummy_dev_api_key'
$env:TEAMUP_CALENDAR_KEY='dummy_calendar_key'; $env:TEAMUP_CALENDAR_KEY_DEV='dummy_dev_calendar_key'
$env:TEAMUP_CALENDAR_READER_KEY='dummy_reader_key'; $env:TEAMUP_SUBCALENDAR_ID='dummy_subcalendar_id'
$env:ADMIN_ID='123456'; $env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'
python -c "import sys,telegram,requests; assert sys.version_info[:2]==(3,11) and telegram.__version__=='20.6' and requests.__version__=='2.33.0'"
```

  Use the pinned requirements and CI's existing `flake8`/`black`; stop on a nonzero exit. The spec's historical 254-pass/2-fail run was under different package versions, **not** a waiver for CI.
- [ ] **Step 2: Run both CI lint passes and the formatter.** From `apps\bot` run the three exact lint/Black commands under Global Constraints. Hard flake8 count 0, advisory flake8 exit 0, Black exits 0 without changes.
- [ ] **Step 3: Run all tests, compile and import.** `pytest -v --tb=short` → no failures, including the existing real `PicklePersistence` old-file read in `tests/test_models.py::TestEvent::test_legacy_pickle_renders_null_fields` and T8's new-state round-trip. `python -m py_compile handler_utils.py onboarding.py main.py text.py ra.py dice.py tests\test_onboarding.py tests\test_main.py tests\test_ra.py tests\test_dice.py` → exit 0. `python -c "import main, settings, models; print('Health check passed')"` → Docker health-check output with dummy config. `python -c "import onboarding, main; assert main.register_onboarding_handlers is onboarding.register_onboarding_handlers"` checks the opposite import order.
- [ ] **Step 4: Verify scope against the pinned base.** From repo root:

```powershell
$base='db4200be4a7703796b184d7bb66b70ef1700b394'
git --no-pager diff --exit-code $base -- apps\bot\events_calendar.py apps\bot\models.py apps\bot\settings.py apps\bot\requirements.txt apps\bot\Dockerfile .github\workflows
git --no-pager diff --name-status $base
git --no-pager diff $base -- apps\bot\ra.py apps\bot\dice.py
git --no-pager diff --check $base
```

  First command: no output, exit 0. Name-status: exactly the file map. Scraper diff: only `asyncio` imports and the three awaits. `--check`: exit 0. No extra files, workflow edits, or changed event/request behavior.
- [ ] **Step 5: Record the verified revision.** `git status --porcelain --untracked-files=all` → empty; `git rev-parse HEAD` → full SHA; `git --no-pager log --reverse --format="%s%n%(trailers:key=Co-authored-by)" "$base..HEAD"` → docs first, each implementation commit has `Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>`. Record test count, lint/import results and scope evidence at this SHA. No empty commit; if a gate fails, fix the owning task with the same trailer and rerun affected gates and T15 before reporting success.

## Self-Review

| Spec | Owning tasks / evidence |
|---|---|
| §§1–5: original failures, decisions, anti-goals, PTB limits | Global Constraints; T0 records decision, T1 preserves policy, T12 verifies actual PTB routing, T13–T15 bound wire/runtime scope. |
| §6A: extraction, re-exports, precedence and tracker | T1, T3, T12, T15 import checks. |
| §6B–C: legacy/read-only state, invitees, generations, scoped jobs, deletion and `#whois` | T2, T7–T9, T12 routing; T8 pickle round-trip. |
| §6D: callback interleaving, removal claim, ban/unban, failure and TTL | T5–T7, T9 and T11; no early notice, no duplicate removal. |
| §6E: index, target resolution, admin-only moderation, exact copy | T3–T4, T10–T12. |
| §6F–G: responsive scrapers and upgrade compatibility | T2, T8–T11, T13–T15. Jobs are not restored; retained legacy handles still permit verified manual removal. |
| §§7–9: test doubles, builder choices and acceptance criteria | T1–T15 name red/green gates; no protected file or live service required. |

All five Review Focus cases have an owning regression test. The interfaces are defined before use: removal → idle kick → warning → enrollment; resolver/index and completion are independent of `main` until the routing switch. Verification is the implementation executor's gate, not a claim that future tests have already passed.
