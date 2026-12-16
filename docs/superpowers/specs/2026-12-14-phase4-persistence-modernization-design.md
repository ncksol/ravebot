# Phase 4: durable state, drained single-owner deploys, PTB 22 and runtime modernization (design)

- Date: 2026-12-14
- Repo: ncksol/ravebot. Base: `origin/main` at `9bb4e6d889f63fcd2a10dd97f1b774cd6082f8d0`, which includes Phases 1–3.
- Status: **Revision 2**, which applies the user's confirmed decisions and the fact-check, was approved and built. The Revision 2.1 addendum below records what changed after the drain rehearsal and the PR review.
- Committed location during implementation: `docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md`.
- Line numbers refer to `9bb4e6d`. They were checked by viewing the files and running `Select-String`.
- Library citations:
  - `telegram/...` means the locally installed `python-telegram-bot==22.6` wheel.
  - `apscheduler/...` means APScheduler 3.11.2, installed alongside it.
  - Python behaviour (`datetime.fromisoformat`, `json`) was checked on CPython 3.11.16.
- Baseline:
  - CI run 49039173248 (`Test and Lint` on `9bb4e6d`; Python 3.11.18, PTB 20.6, httpx 0.25.2, urllib3 2.8.0, pytest 8.3.4): **966 passed** in 10.61 s.
  - Local recon run (Python 3.13.14, PTB 22.6, pytest 9.0.2, pytest-asyncio 1.3.0, CI env block): **966 passed**.
    - One `ResourceWarning: unclosed event loop` was reported while `apps/bot/tests/test_main.py::TestUpdateAnnouncement::test_finished_loops_are_not_kept_alive` ran. Which test owns the loop wasn't established (§5.3).
  - **Not exercised by anyone yet:**
    - the exact pin set in §5 on Python 3.11;
    - real Azure Files behaviour;
    - the ARM stop/start drain;
    - every `az` command in §4.

    Each is marked "verify" or "rehearse" where it matters.
- Inputs:
  - the two Phase 4 recon briefs, `p4-recon-code.md` and `p4-recon-env.md`;
  - the fact-check, `p4-spec-factcheck.md`;
  - the orchestrator's Revision 2 brief. The builder-check findings came only through this brief; no separate builder-check file was available.

  All are in the orchestrator's session files and aren't committed.

### Revision 2 changelog

Revision 1 SHA-256: `94f426ffb1fc3d0994cecd91676108a28ac548fe11dc89688aa709958c91885c`.

- **Cross-revision safety (user decision):**
  - The file lease is gone: no `apps/bot/lease.py`, `apps/bot/tests/test_lease.py`, lease TTL or fencing anywhere.
  - Instead, `azure-deploy.yml` drains the app before a new image starts (§4.2):
    1. stop it;
    2. wait for zero replicas;
    3. update the image;
    4. start it with one replica;
    5. recover it on failure.
  - The drain uses the ARM `stop`/`start` actions. Scaling to zero doesn't work:
    - ACA requires `maxReplicas` ≥ 1;
    - a scale change is a revision-scope change, so it would itself start a new revision that overlaps the old one.
  - A mandatory rehearsal on a throwaway app comes first.
- **Promoted to confirmed decisions:**
  - `drop_pending_updates=False` + `bootstrap_retries=-1`;
  - the Azure Files settings, including `terminationGracePeriodSeconds: 60`;
  - a clean initial state.
- **Cutover reordered** (§4.1):
  1. Record manual timers and warn the admin.
  2. Stop the app.
  3. Apply the mount YAML while it's stopped.
  4. Let the Phase 4 deploy start it.

  The mount is never added to a running old image, and the restart check now creates a real new revision.
- **Persistence** (§3):
  - strict parsing on load, rejecting `NaN`, `Infinity` and out-of-range floats;
  - container-type validation;
  - honest durability and `fsync` wording;
  - fail-closed `PERSISTENCE_REQUIRE_MOUNT`;
  - an unreadable file is never masked as empty state;
  - unique quarantine names;
  - `last_commit_failed`.
- **Onboarding** (§3.8):
  - a `warned_at` stamp, so a warned member always gets the full 30-minute window;
  - restore runs from a post-start bootstrap job with `misfire_grace_time=None`, instead of absolute-time jobs registered in `post_init`.
- **Workflow** (§4.3):
  - JSON guards instead of TSV;
  - `ANNOUNCEMENT_CHAT_ID=0` rejected;
  - provisioning with secure temp-file handling;
  - Log Analytics checks via `az rest`.
- **`models.py`** (§6.1):
  - tries `fromisoformat` first, including a trailing `Z`, and keeps the unpadded `strptime` fallback;
  - no `settings` import;
  - framed as hardening, since Teamup dates are already normalised.
- **Heartbeat** (§7):
  - the first write happens explicitly in `post_init`, and the repeating job starts with `first=30`;
  - `--start-period=60s`;
  - the state and heartbeat paths must resolve to different files;
  - the default path is computed lazily.
- **Tooling** (§8):
  - the flake8 selector is quoted in pre-commit;
  - removing Ruff is called out as narrowing local checks to what CI enforces.
- **Tests** (§9):
  - paths under `apps/bot/tests/`;
  - `mark_data_for_update_persistence` in the real-PTB round trip;
  - `Cache`/`Event` compared field by field;
  - corrected count arithmetic;
  - the ResourceWarning isn't attributed to a particular test.
- **Citations fixed:**
  - onboarding `disable_web_page_preview` is at `:699` and `:808`;
  - `TestEnrollment` is at `test_onboarding.py:1618`;
  - `copilot-instructions.md` already says "no external database";
  - `register_handlers` is already standalone at `main.py:1064`;
  - the ban `until_date` applies to supergroups only.

### Revision 2.1 addendum (build, rehearsal and review)

Revision 2 was approved and built as written, except for the changes below. Text changed for this addendum elsewhere in the spec is marked "(Rev 2.1)". Where the two disagree, the workflow and the code win.

**Drain rehearsal** (Owner, 2026-12-15, throwaway `ravebot-drain-test` in `ravebot-env`, Azure CLI 2.83.0; results in the orchestrator's `p4-azure-rehearse.md`, not committed). The app was created and deleted cleanly, and the live `ravebot` app wasn't touched.
- `POST /stop` and `POST /start` both returned **202**. Polling the operation URL returned a terminal **200 with no `status` field** after 6.5–8.2 s.
- `stop` sent SIGTERM, and the test process finished its 20.5 s drain under `terminationGracePeriodSeconds: 60`.
- **`runningStatus == Stopped` and `replicas == 0` on every revision appeared 1.1 s after the stop**, and the stop operation finished at 6.6 s. The old process logged `drained` 19.6 s after that state check. So neither signal proves the old process has exited.
- An image update while stopped took 14.2 s and created a new revision that stayed `Stopped` with 0 replicas for 60.2 s of polling (expectation 2 holds).
- `start` ran exactly one replica, on the newest revision.
- `stop` on a stopped app and `start` on a running app were accepted (202) and finished normally.
- An earlier attempt that sent `stop` straight after an accepted `start`, without polling the operation, got **409 `ContainerAppOperationInProgress`**.
- `revision list --all` reported a literal `0`, not `null`, for drained revisions.

**Deploy workflow** (`azure-deploy.yml`, §4.2, §4.3):
- **Operation polling.** After a 202, `arm_action.py` polls the `Azure-AsyncOperation` URL, or else the `Location` URL, until it finishes, before any other ARM call.
  - A 202 with neither header fails the step.
  - On `Azure-AsyncOperation`, the body must be JSON with a string `status`.
  - On `Location`, a terminal 2xx (200, 201 or 204) with an empty body, or a JSON object without `status`, counts as done, which is what the rehearsal returned (a 200). The Stop API reference likewise documents only `Location` and `Retry-After` on the 202 and a container app body on the 200.
  - Invalid JSON, a non-object body and a `status` that isn't a string fail the step on both.
  - **Strict UTF-8.** An operation body must be UTF-8 with no byte order mark; UTF-16, a lone surrogate or any other invalid byte fails the step. Only JSON's own whitespace (space, tab, CR and LF) makes a body empty, so a vertical tab, a form feed or U+00A0 doesn't.
  - **Strict JSON.** Every ARM body is parsed with `parse_constant` and `parse_float` hooks. `NaN`, `Infinity` and `-Infinity` aren't JSON. A number such as `1e999` is valid JSON syntax, but it overflows to a non-finite float, so it's rejected as out of range. Either way the body is invalid: an operation body fails the step, and an error body reads as "no error code". An empty `Location` 2xx body, or a JSON object without `status`, still counts as done.
- **The drain always stops.** It sends `stop` even when the app is already `Stopped`, because the time of an earlier stop is unknown. It polls the stop operation to a terminal 2xx, then records the runner's monotonic uptime (the first field of `/proc/uptime`) as `stop_mono`. Then it checks `Stopped` and the replica counts:
  - every active revision must report an integer `replicas == 0`;
  - `check_revisions.py` deliberately skips an inactive older revision that reports `replicas: null`: Azure doesn't run replicas for an inactive revision, so a missing count there can't hide a running one. The rehearsal saw a literal `0` for drained revisions. An inactive revision that does report a count must report 0.

  It reads `properties.template.terminationGracePeriodSeconds`, treating a missing value as 60.
- **The grace wait is never skipped.** Before `start`, both the start step and the recovery step wait until `grace + 5` s have passed since the stop operation finished. They time this with `clock.py` on `/proc/uptime`. Every step of the job runs on the same runner, so that clock is shared across steps, and NTP never steps it, unlike `date` or bash `SECONDS`.
  - If the mark is missing or invalid, the clock is unreadable, or the mark is in the future, they wait the full `grace + 5` s.
  - In recovery, a failing `clock.py` falls back to a bash `sleep` of `grace + 5` s.
  - The image update runs during this wait, not after it.
  - Counting from the operation's completion rather than from the POST is conservative: in the rehearsal, SIGTERM came about 0.1 s after the POST, and the operation finished at 6.6 s.
- **A healthy revision.** After `start`, the latest revision must report a `runningState` of `Running` or `RunningAtMaxScale` with exactly one replica, and every other revision 0. `Failed` or `ActivationFailed` fails at once. Any other state, such as `Provisioning`, `Degraded` or none, means "not yet".
- **Recovery fails loudly.** It checks the same healthy-revision condition until a 180 s deadline on the monotonic clock, however long each `az` call takes. Each `az` call runs under `timeout` with the budget left, and a healthy result that arrives after the budget ran out doesn't count. If `/proc/uptime` is unreadable, it uses bash `SECONDS` instead. If it can't confirm a healthy revision, it prints `::error::` lines with the manual steps and exits 1. It never ends with an unknown state.
  - The steps are: start the app if it's stopped; if the latest revision keeps failing, push a revert or a fix to `main` as a new commit, so the workflow deploys the new `main` tip, or stop the app, update its image and start it by hand.
  - Re-running an older run doesn't help: the deploy job skips any commit that is no longer the `main` HEAD.
- **Validation bounds.** Before the drain, `ANNOUNCEMENT_INTERVAL_SECONDS` must be ≥ 1 and `ANNOUNCEMENT_FIRST_RUN_SECONDS` ≥ 0, as in `settings.py`, so a deploy that can't start never stops the bot.

**Cutover runbook** (§4.1 step 5): the manual stop follows the workflow's rules.
- The operation URL is validated before the token is sent to it.
- The operation body is judged by the header it came from.
- Every request's timeout is the time left of 180 s.
- `runningStatus` and the replica counts are checked, not only printed.
- The wait is `max(grace, 60) + 5` s, using the live grace (30 s when unset).

**Persistence** (`persistence.py`, §3):
- **Cancellation-safe I/O.** A `threading.Lock` serialises every filesystem operation, and the write in flight is tracked until it settles. A cancelled caller can't let a newer write start while an older worker thread still runs, and an older snapshot never replaces a newer committed version.
- **Failed writes.** Any error during an atomic write clears the cached payload, so an unchanged payload is written again. A failure while closing the directory handle after `os.replace` is only a warning.
- **Read bound.** The loader reads at most 32 MiB + 1 byte. A larger file fails the load and isn't touched. Writes above 32 MiB fail too.
- **Quarantine copy.** A corrupt file is copied byte for byte into a new `{path}.corrupt.<suffix>` file, created with `O_CREAT | O_EXCL` and mode `0600` and fsynced, and then the original is unlinked. It's never renamed, so its old permissions aren't kept and an existing backup is never overwritten. A state path that isn't a regular file, such as a symlink (valid or dangling), a FIFO or a directory, fails the load before it is opened and isn't moved. The descriptor that was read must have the device and inode the `lstat` saw, so a file swapped in between fails the load. The unlink happens only if the path still has the device and inode that were read; a file replaced in between is left in place and the load fails. That check is a best-effort guard: it assumes the bot is the only writer during startup, which the deploy drain provides. It isn't an atomic compare-and-unlink, so an external edit in the moment between the check and the unlink can still be removed.
- **Read-only mount.** With `PERSISTENCE_REQUIRE_MOUNT=1`, the load creates and removes a probe file in the state directory, so a read-only share fails at startup. A share that allows creating the probe but not removing it fails at startup too, since every save renames over the state file.
- **Lossy decode.** Dropped unknown keys or malformed known fields in a `Cache` or `Event` also keep a private copy before the next commit. So do invalid `update_timers` values (anything but `true`), a non-integer or boolean `announcement_id`, and a `last_announcement_update` that isn't an object.
- **Log privacy.** Logs name only fixed schema labels. Unknown keys are logged as `<unknown_key>`.
- **Clean load log.** A successful load logs `Loaded bot state (bot_data_keys=N, chats=N, users=N)` at INFO. §9.4 checks this line.
- **Mount check on write.** With `PERSISTENCE_REQUIRE_MOUNT=1`, each write checks the mount again, so a mount that drops mid-run doesn't send writes to the container layer.
- **Key types.** `update_chat_data`, `drop_chat_data`, `update_user_data` and `drop_user_data` reject `bool` and non-`int` IDs.

**Onboarding** (`onboarding.py`, §3.8):
- `#whois` and `/guestlist` save the removal of the pending entry at once, before replying. A crash inside the 60 s save interval can't bring the entry back and kick an approved member.
  - The save is `update_persistence()` followed by `JsonPersistence.save_now()`, which ignores the 5 s failure back-off and reports the outcome; PTB itself passes write errors to the error handlers and never returns them (§3.4).
  - If the save fails, the member stays removed in memory, so this process won't kick them, and the next periodic save retries. `#whois` sends no thanks. `/guestlist` replies to the admin with the existing `event_creation_error_message` instead of the confirmation and sends no group welcome. Besides the store's `State write failed`, onboarding logs an ERROR naming the chat.
- A kick is deferred, without limit, every 10 s while the update queue still holds the startup backlog. The restore waits for polling to start before it counts its 60 s backlog floor.
  - (Rev 2.1) "Polling started" means `getUpdates` has fetched the whole startup backlog, not just that the updater is running: PTB sets `Updater.running` before its first call, which may retry for minutes, and a backlog of more than 100 updates takes more than one page. `build_application` gives PTB a `StartupCatchupBot` that records when a `getUpdates` call has returned and decoded an empty page, and the restore job retries every 5 s until then. A short page with updates isn't enough, because Telegram can cut a page short, for example at its response size cap, while more updates are pending. Until then its polls ask for `timeout=0`, so the empty page comes as soon as the backlog is drained (§7.1).
  - (Rev 2.1) Deferred kicks use `misfire_grace_time=None`, so a stalled event loop can't make APScheduler drop the member's only kick job.
- A timestamp too large to convert to a float counts as invalid, so one bad entry can't stop the restore of the others.

**Runtime** (§6, §7):
- `main.py`: a cached timestamp that can't be converted counts as stale. Message sizing replaces unpaired surrogates. `/status` and `update_announcement` tolerate a malformed `announcement_id` or `last_announcement_update`, and `/status` HTML-escapes what it shows.
- `PERSISTENCE_PATH` and `HEALTHCHECK_FILE` go through one shared `healthcheck.canonical_path` (directory `realpath`, file name kept), which `JsonPersistence` and the heartbeat use too. Directory spellings (`x/`, `x/.`, `x/..`) and empty paths are refused. The two are refused when their canonical or lexical (`abspath`) forms match under `normcase`, when they are case-folded names in one directory (equal under `normcase`, or both existing and one directory by `os.path.samefile`), or when both exist and `os.path.samefile` says they are one file (§6.2). A `samefile` error other than a missing path fails startup (§6.2). `healthcheck.is_fresh` accepts only a regular file (§7.3).
- The Dockerfile copies named runtime files only (§7.2).

## 1. Intent, goals, non-goals, anti-goals and constraints

### 1.1 Intent and why

- **All bot state dies on every deploy.**
  - `main.py:1112` builds `PicklePersistence("bot_data")`, a path relative to `WORKDIR /home/appuser/app` (`Dockerfile:6`). The container filesystem is ephemeral, and the Container App has no volumes (recon).
  - Every deploy loses the following. Deploys now run automatically after `Test and Lint` succeeds on `main` (`azure-deploy.yml:3-21`).
    - `chat_data[cid]["announcement_id"]`, so the bot posts and pins a fresh announcement.
    - Manual `/set` timers in `bot_data["update_timers"]` (`main.py:174`, `:188`, `:210`).
    - `pending_onboarding` entries **and their timers**. Jobs live only in the in-memory APScheduler, so anyone who joined in the 2 hours before a deploy is never warned or kicked.
    - `known_members` (used by `/kick @name`), duplicate prompts and the event cache.
- **The current file format is unsafe for shared storage.**
  - `PicklePersistence` writes in place (`telegram/ext/_picklepersistence.py:288`, `:292`, `open(..., "wb")`), so a crash mid-write leaves a torn file.
  - Pickle executes code on load, so a file on a network share becomes a code-execution trust boundary.
- **A mount alone isn't enough.** In Single revision mode, ACA keeps the old revision running until the new one is ready (recon). During that overlap:
  - two processes long-poll the same token, and Telegram answers `409 Conflict`;
  - two processes write the same file, and the old revision's final shutdown flush can overwrite what the new one already wrote.

  Atomic replace prevents torn files, but not stale overwrites or 409s. §4.2 removes the overlap on CI deploys by draining the old replica before the new image starts.
- **Dependencies are old and two alerts are open** (both on `apps/bot/requirements.txt`):
  - [#4](https://github.com/ncksol/ravebot/security/dependabot/4): `python-dotenv==1.0.1` (`requirements.txt:2`), vulnerable below 1.2.2. CVE-2026-28684 / GHSA-mf9w-mj56-hr94.
  - [#3](https://github.com/ncksol/ravebot/security/dependabot/3): `pytest==8.3.4` (`requirements.txt:6`), vulnerable below 9.0.3. CVE-2025-71176 / GHSA-6w46-j5rx-g56g.
  - `pytest`, `pytest-asyncio` and `pytest-mock` (`requirements.txt:6-8`) ship in the runtime image.
  - PTB 20.6 (`requirements.txt:3`) pins httpx 0.25.
- **`Event.__str__` is brittle.**
  - It calls `datetime.strptime(self.start_time, "%Y-%m-%dT%H:%M:%S")` (`models.py:29-37`).
  - Teamup events don't hit this today. `events_calendar.py:114-129` already normalises their dates to that naive format before building `Event`, so this isn't an active production crash.
  - Any `Event` built another way can still raise inside `format_rave_message` (`main.py:1002`, `str(event)` at `:1005`) and fail `/rave` and the pinned announcement for **every** event. That covers direct construction, a future source, and a restored cache entry with an unexpected string. The triggers are an offset-aware, date-only, malformed or `None` `start_time`.
  - Section D hardens this path.
- **Two settings are still parsed with bare `int()`:**
  - `ADMIN_ID` (`settings.py:34`) and `ANNOUNCEMENT_CHAT_ID` (`settings.py:63-64`);
  - `int("abc")`'s message echoes the raw value;
  - `ANNOUNCEMENT_CHAT_ID=0` is accepted, and a whitespace-only value crashes.
- **The container can't prove it's alive and can't own a share.**
  - The Docker `HEALTHCHECK` (`Dockerfile:26-27`) only imports modules, so it passes while polling is dead.
  - `appuser` gets a dynamic system UID/GID (`Dockerfile:4`), so the SMB `uid=`/`gid=` mount options can't be matched.
- **Startup isn't testable.** Wiring, `error_handler` and `post_init` sit inside `if __name__ == "__main__":` (`main.py:1108-1152`). `register_handlers` is already a standalone function (`main.py:1064`).
- **Tooling and docs disagree with CI and with reality.**
  - `pyproject.toml` says Python `>=3.9` (`:6`), ruff with 120 columns (`:8-49`) and mypy `3.9` (`:52`).
  - CI runs black (88 columns) and flake8 (`test.yml:33`, `:37-48`).
  - Pre-commit runs ruff v0.1.0 (`.pre-commit-config.yaml:2-7`).
  - The README and `.github/copilot-instructions.md` still describe PTB 20.6, `PicklePersistence`, `apps/updater`/`api/dice`, manual deploys and "no tests" (§8.2).

### 1.2 Goals

1. **State survives restarts and deploys.** `JsonPersistence` stores state on an Azure Files share. The file is schema-versioned, written atomically and parsed strictly. Integer keys and `Cache`/`Event` come back correctly, and nothing is unpickled.
2. **One poller and one writer on every CI deploy.** `azure-deploy.yml` stops the app and waits for zero replicas before the new image starts (§4.2).
   - There's no stale shutdown overwrite and no prolonged 409.
   - There's no readiness probe, so nothing can deadlock.
   - Overlaps that start outside CI aren't prevented: Portal edits and platform-initiated replica moves. If one happens, atomic `os.replace` still keeps the file whole and the last writer wins.
3. **Pending onboarding timers resume after a restart.** Entries record `joined_at`, `chat_type` and `warned_at`. A member who has been warned always gets the full 30-minute window, and Phase 2's invariants are unchanged.
4. **Current dependencies:**
   - PTB 22.6 with explicit `bootstrap_retries=-1` and `drop_pending_updates=False`;
   - runtime and dev requirements split;
   - alerts #3 and #4 closed;
   - `requests==2.33.0` kept.
5. `Event.__str__` renders naive ISO-8601 (including unpadded) and offset-aware ISO-8601. When it can't parse a date, it prints a placeholder instead of raising.
6. `ADMIN_ID` and `ANNOUNCEMENT_CHAT_ID` go through `_parse_int_env` and never echo raw values.
7. `build_application()`, `post_init()`, `post_shutdown()` and `run()` are importable and unit-tested.
8. **Liveness and image hygiene:**
   - a liveness heartbeat written at startup and every 30 s, with a real Docker `HEALTHCHECK`;
   - a pinned UID/GID of `10001:10001`;
   - a lean image.
9. **One-time provisioning, then guarded deploys.** The Owner provisions storage once and runs a documented cutover. After that, every routine deploy:
   - refuses to run without the mount;
   - drains the app before updating it;
   - restarts the replica if a later step fails;
   - verifies the mount afterwards.
10. Tooling (`pyproject.toml`, pre-commit and the root dev requirements) and docs match CI and the deployed system.

### 1.3 Non-goals (Phase 5 or later)

- **Transport and secrets:**
  - an async `httpx` rewrite of Teamup, RA or Dice (Approach C), or any change to `ra.py`, `dice.py` or `events_calendar.py`;
  - moving the 11 literal ACA environment values (including `BOT_TOKEN`) into ACA secrets or Key Vault;
  - managed-identity storage mounts (preview; recon).
- **Data migration and scheduling:**
  - importing the existing pickle (§3.7);
  - persisting APScheduler jobs generically;
  - restoring kick-notice deletion jobs (`delete_kick_message`, `onboarding.py:486-493`).
- **Overlap outside CI.** Preventing replica overlap caused by Portal edits, hand-run `az` edits or platform-initiated replica replacement. The drain covers CI deploys only (§4.2).
- **Not planned this phase:**
  - a storage field in `/status`;
  - a cap on quarantine files;
  - `.github/dependabot.yml`;
  - webhooks or more than one replica;
  - narrowing `allowed_updates`;
  - major bumps of bs4 or dateutil;
  - any `main.py` restructuring beyond §7.1.
- **Probes.** No ACA HTTP/TCP probes; ingress stays disabled.
- **`disable_web_page_preview`.** It stays (`onboarding.py:699`, `:808`; `main.py:143`, `:429`, `:440`, `:497`, `:588`, `:866`, `:915`). PTB 22.6 still accepts it and silently converts it to `LinkPreviewOptions`, with no deprecation warning (`telegram/_utils/argumentparsing.py:83-98`).

### 1.4 Anti-goals

- **Don't add admin checks or allowlists to group commands.** `/createevent`, `/update`, `/rave`, `/calendar` and `/help` stay open to every group member.
  - Keep `should_ignore_command` (`handler_utils.py:20-37`) exactly as it is: private-chat commands are ignored unless they come from `ADMIN_ID`.
  - Admin-only checks stay where they are:
    - `/set`, `/unset` and `/status` (`main.py:166`, `:200`, `:597`);
    - `/guestlist` and `/kick` (`_admin_in_group`, `onboarding.py:760-769`);
    - the duplicate-button admin rule (`main.py:514`, `:550`).
- **Don't unpickle anything in production.** No `pickle`, `shelve` or `PicklePersistence` import outside tests.
- **Don't add an ACA readiness, startup or liveness probe** that depends on polling, the heartbeat or state.
  - Any gate that waited for the old replica to stop would deadlock, because ACA keeps the old revision until the new one is ready.
  - ACA probes are HTTP/TCP only, and ingress is disabled.
- **Don't add a lease, lock file or fencing token on the share.** SMB has no atomic check-then-write across hosts, so a file lease can't fence a stale writer (§4.2, rejected options).
- **No new runtime dependency and no Azure SDK.** `persistence.py` uses only the stdlib and PTB; `healthcheck.py` uses only the stdlib.
- **No credentials anywhere:** not in state files, logs, workflow output, this spec or the repo.
  - Never print `az containerapp show` YAML, environment values, storage keys or the bot token.
  - The state file does hold community data: names, usernames, event titles, URLs and descriptions. So the file and any quarantined copy stay private (`file_mode=0600`, `dir_mode=0700`), and log lines never include their contents.
- **Don't add or change Russian text.** No new user-facing message is needed.
- **Don't put the heartbeat on the share** or the state in `/tmp`.

### 1.5 Constraints

- Python 3.11 (`Dockerfile:1`; `test.yml:28`, `:61`).
- ACA (recon):
  - `ravebot-rg` / `ravebot`, UK South;
  - environment `ravebot-env` (Consumption, no custom VNet, no environment identity);
  - Single revision mode, min = max = 1 replica;
  - no ingress, no probes, no volumes;
  - 0.25 CPU / 0.5 GiB;
  - the account signed in locally is `Owner` at `ravebot-rg`.
- **CI identity.** The identity behind CI's `AZURE_CREDENTIALS` is unknown.
  - A `Contributor` service principal exists at the resource group but wasn't matched to it.
  - The drain needs `Microsoft.App/containerApps/stop/action` and `start/action`, which `Contributor` includes. Check this in §9.3.
- **Telegram.** Long polling only. Telegram allows one `getUpdates` consumer per token and answers any other with 409.
- **Deploy workflow.** One production deploy at a time: the concurrency group `azure-deploy-prod` has `cancel-in-progress: false` and `queue: max` (`azure-deploy.yml:51-54`).
- Access policy: group commands are public; private commands from non-admins are ignored (repo memory, Phase 1).
- User-facing text is Russian, lives in `text.py` and is sent with `ParseMode.HTML`.
- Keep the hardened `requests==2.33.0` transport in `events_calendar.py`, `ra.py` and `dice.py`.
- On the author's machine `files.pythonhosted.org` is blocked, so local pip operations use `--index-url https://packagefeedproxy.microsoft.io/pypi/simple/`.
- CI gates:
  - `black --check --diff .` and `flake8 --select=E9,F63,F7,F82` in `apps/bot` (`test.yml:37-48`);
  - `pytest` (`test.yml:69-85`).
- Error handling stays log-and-continue for external APIs. New fatal paths are limited to:
  - startup misconfiguration;
  - unreadable state;
  - a missing required mount (§3.6).

**Protected files: no edits.**

| File | Why it's untouched |
|---|---|
| `apps/bot/ra.py`, `apps/bot/dice.py`, `apps/bot/events_calendar.py` | They hold the hardened Phase 3 transport and use no persistence or PTB API |
| `apps/bot/utils.py` | Logging, URL validation and redaction stay as they are. New modules only import `logger`; `models.py` uses a child logger name and doesn't import it (§6.1) |
| `apps/bot/handler_utils.py` | The access policy (`should_ignore_command`) and the staleness rule stay as they are |
| `apps/bot/text.py` | No new or changed Russian strings |
| `apps/bot/graphql_query_template.json` | Unrelated |
| `apps/bot/tests/test_ra.py`, `apps/bot/tests/test_dice.py`, `apps/bot/tests/test_events_calendar.py`, `apps/bot/tests/test_utils.py` | They cover protected modules |

If the builder finds that a protected file genuinely must change, stop and raise it with the orchestrator first.

**Files in scope:**

| Kind | Files |
|---|---|
| New | `apps/bot/persistence.py`, `apps/bot/healthcheck.py`, `apps/bot/requirements-dev.txt`, `apps/bot/tests/test_persistence.py`, `apps/bot/tests/test_healthcheck.py` |
| Changed (bot) | `apps/bot/main.py`, `apps/bot/onboarding.py`, `apps/bot/models.py`, `apps/bot/settings.py`, `apps/bot/Dockerfile`, `apps/bot/.dockerignore`, `apps/bot/requirements.txt` |
| Changed (tests) | `apps/bot/tests/test_main.py`, `apps/bot/tests/test_onboarding.py`, `apps/bot/tests/test_models.py`, `apps/bot/tests/test_settings.py` |
| Changed (repo) | `.github/workflows/test.yml`, `.github/workflows/azure-deploy.yml`, `requirements-dev.txt`, `pyproject.toml`, `.pre-commit-config.yaml`, `.env.example`, `.gitignore`, `README.md`, `.github/copilot-instructions.md`, plus this spec |

## 2. Approaches considered and decisions

### 2.1 The approaches

| | A: Azure Files + atomic JSON (**chosen**) | B: Blob Storage + managed identity + ETag JSON | C: A plus a full async `httpx` rewrite |
|---|---|---|---|
| State store | JSON file on an SMB share mounted at `/home/appuser/data` | JSON blob over HTTPS, with optimistic concurrency through `If-Match` ETags | Same as A |
| New runtime deps | None (stdlib only) | `azure-storage-blob` and `azure-identity`, about 15 packages with their dependencies | None for storage; `requests`/`urllib3` removed |
| Auth | Storage account key, held in the ACA environment storage definition (never in the app) | System-assigned identity plus an RBAC role; no keys | Same as A |
| Single writer and poller | A CI drain: the deploy workflow stops the app and waits for zero replicas before the new image starts (§4.2) | ETags stop stale writes but **not** Telegram 409s, so the CI drain is still needed | Same as A |
| Local dev and tests | The same file code path, on local disk | Needs a local fallback or Azurite: two code paths | Same as A |
| Failure modes | SMB I/O errors; a missing mount | Network, auth and token-refresh errors in the persistence path | Same as A, plus the transport rewrite |
| Diff and risk | Medium | Medium-high: SDK, RBAC, new failure surface | Largest: rewrites the freshly reviewed Phase 3 transport and about 300 tests |

**Why A** (the orchestrator recommended it; the user accepted with "A"):

- State is small and bounded, so rewriting the whole file is cheap:
  - `known_members` holds at most 2000 per chat (`onboarding.py:40`);
  - pending duplicate prompts hold at most 50 per chat (`main.py:115`).
- Atomic JSON on a mounted share gives durable state with zero SDK bloat, and the same code path runs locally and in Azure.
- It avoids the classic SQLite-on-a-network-share locking hazards.
- It leaves the Phase 3 `requests` transport alone.

B buys keyless auth and server-side ETags. It costs extra dependencies and a second code path, and it would still need the drain to avoid 409s. C is a transport rewrite the user didn't ask for.

### 2.2 Confirmed user decisions

1. **Scope.** The user said "continue with phase 4", "include storage" and "whatever is the best approach", then chose **"A"**. Approach A's agreed scope:
   - Azure Files with atomic JSON persistence replacing `PicklePersistence`;
   - PTB 22.x with a dependency split and the Dependabot fixes, keeping `requests`;
   - `Event.__str__`;
   - a live Docker `HEALTHCHECK`;
   - `_parse_int_env` for `ADMIN_ID`/`ANNOUNCEMENT_CHAT_ID`;
   - a docs/tooling sync.
2. **Drain the app in CI, with no lease (Option 1).** The fact-check showed that a file lease on Azure Files SMB can't provide atomic check-then-write fencing, and the user approved:
   - dropping `apps/bot/lease.py` and `apps/bot/tests/test_lease.py`;
   - draining in `azure-deploy.yml` instead (stop, then wait for zero replicas, then deploy at one replica), with a recovery step if it fails.

   The brief suggested `--min-replicas 0 --max-replicas 0`. That isn't valid on ACA, so §4.2 implements the same decision with the ARM `stop`/`start` actions (author call 1).
3. **`drop_pending_updates=False` with `bootstrap_retries=-1`.** Joins, leaves and `#whois` messages sent during the deploy pause are processed when the new replica starts. Commands older than 60 s are already ignored (`handler_utils.py:40-46`). See §5.3 for longer outages.
4. **Azure Files.**
   - **Storage account:** a new `Standard_LRS` `StorageV2` account with TLS 1.2 minimum, HTTPS only and `--allow-blob-public-access false`.
   - **Share:** a 1 GiB classic SMB share named `ravebot-data`, in `ravebot-rg`/`uksouth`.
   - **Attachment:** connected to `ravebot-env` with account-key auth. The local `Owner` provisions it out of band with `az`.
   - **Mount:** at `/home/appuser/data`, with `uid=10001,gid=10001,dir_mode=0700,file_mode=0600`, no `nobrl` and the default strict CIFS cache.
   - **Grace period:** `terminationGracePeriodSeconds: 60`.
   - **Cutover:** Phase 4 starts from a clean JSON state. That accepts one last fresh announcement pin and the reset of any running 2-hour `#whois` timers.
5. **Standing rules** (§1.4, §1.5):
   - group commands are public;
   - private commands from non-admins are ignored;
   - text is Russian;
   - the `requests` transport stays.

### 2.3 Author calls

Each call is tagged `[author call]` where it's specified. §10 lists them all with alternatives.

| # | Call | Where |
|---|---|---|
| 1 | The drain uses the ARM `stop`/`start` actions through `az rest`, because `--max-replicas 0` is invalid and a scale change creates an overlapping revision. A rehearsal on a throwaway app is mandatory before production | §4.2 |
| 2 | Drain timeout: 180 s (60 s grace plus platform overhead). The deploy fails closed before the image update if the drain doesn't finish | §4.3 |
| 3 | Start fresh: the existing pickle isn't imported | §3.7 |
| 4 | Pin **PTB 22.6**, not 22.8 | §5.1 |
| 5 | Dev requirements live in `apps/bot/requirements-dev.txt`, and the root file includes it | §5.2 |
| 6 | Onboarding entries record `joined_at`, `chat_type` and `warned_at`. A post-start bootstrap job restores them, using `misfire_grace_time=None` and a 60 s floor | §3.8 |
| 7 | Compact ASCII JSON (`ensure_ascii=True`), so lone surrogates in Telegram names round-trip | §3.3 |
| 8 | A corrupt file is quarantined and the bot starts empty. An unreadable file, a missing directory or a newer schema is fatal | §3.6 |
| 9 | Production sets `PERSISTENCE_REQUIRE_MOUNT=1`, so startup fails if the state directory isn't a mount point. Revision 1 warned and kept running instead | §3.6, §7.1 |
| 10 | A failed final write sets `last_commit_failed`, and `run()` returns exit code 1. `flush()` doesn't raise, so `post_shutdown` still runs | §3.4, §7.1 |
| 11 | Remove the `[tool.ruff*]` config. Black and flake8 are the formatter and linter of record, which narrows local checks to what CI enforces | §8.1 |
| 12 | Cutover order: stop, then apply the mount YAML while stopped, then let the Phase 4 deploy start the app | §4.1 |
| 13 | The heartbeat path stays at its default and isn't set in the workflow | §7.3 |
| 14 | `models.py` logs through `logging.getLogger("utils.models")`, which inherits the `utils` handler without importing `settings` | §6.1 |

## 3. Section A: schema-versioned atomic JSON persistence (`apps/bot/persistence.py`)

### 3.1 What gets persisted (inventory at `9bb4e6d`)

| Tree | Key | Shape | Notes |
|---|---|---|---|
| `bot_data` | `update_timers` | `{int chat_id: True}` | `main.py:174`, `:188`, `:210`. **Integer keys.** `post_init` compares them with `AnnouncementConfiguration.chat_id` and passes them to `run_repeating(chat_id=...)` (`main.py:1137-1146`) |
| `bot_data` | `last_announcement_update` | legacy | Popped by `record_announcement_update_status` (`main.py:767`) |
| `chat_data[cid]` | `cache` | `models.Cache(last_update: datetime, events: list[Event])` | `update_cache` creates `Cache(now UTC, [])` (`main.py:1056`); `Cache.update` sets an aware UTC time (`models.py:45-47`) |
| `chat_data[cid]` | `announcement_id` | `int` | Read with `int()` at `main.py:837` |
| `chat_data[cid]` | `last_announcement_update` | `{"timestamp": str, "outcome": str, "reason": str}` | `main.py:753-767` |
| `chat_data[cid]` | `pending_duplicate_events` | `{token: {"owner_user_id": int, "message_id": int, "created_at": float, "event": {6 str fields}}}` | `main.py:113-115`, `:241-318`. At most 50 per chat (`MAX_PENDING_DUPLICATES`, `main.py:115`) |
| `chat_data[cid]` | `pending_onboarding` | `{int user_id: Entry}` | `onboarding.py:62-68`. **Integer keys.** Phase 4 adds optional `joined_at`, `chat_type` and `warned_at` (§3.8) |
| `chat_data[cid]` | `known_members` | `{username_lower: {"user_id": int, "name": str}}` | **Insertion order matters**: past 2000 entries the oldest are evicted (`KNOWN_MEMBERS_LIMIT`, `onboarding.py:40`; `:268-282`) |
| `chat_data[cid]` | Legacy keys: `welcome_<id>`, `warn_<id>`, `joined_<id>`, a flat `str(user_id)`, and `@handle` aliases | Various primitive values | String keys. Only ever popped by onboarding (`_pop_legacy_keys`, `onboarding.py:151-169`; `_forget_member`, `:255-267`; `_resolve_username`, `:321` onward). They round-trip as plain string-keyed values |
| `user_data[uid]` | Legacy `new_member`, `event` | Anything | Only ever popped |

Chat IDs can be negative (`-100…` supergroups). `chat_data` and `user_data` are keyed by `int`.

These stay unpersisted:
- `_cache_generations` (`main.py:108`);
- announcement locks;
- rate-limit tracking;
- `_active_removals` (`onboarding.py:59`).

**Size.** State is bounded by the caps above, not by "a few KB". For example, 2000 `known_members` × about 80 bytes is about 160 KB per chat. A whole-file rewrite stays cheap at that scale.

**Privacy.** The data holds user-generated content: names, usernames, event titles, URLs and descriptions. Protect it like a private file (§1.4).

### 3.2 Class and constructor

```python
class PersistenceLoadError(RuntimeError):
    """State exists or is expected but cannot be read safely; starting empty would risk overwriting it."""


class JsonPersistence(BasePersistence[dict[Any, Any], dict[Any, Any], dict[Any, Any]]):
    def __init__(
        self,
        filepath: str | os.PathLike[str],
        *,
        require_mount: bool = False,
        update_interval: float = 60,
    ) -> None:
        super().__init__(
            store_data=PersistenceInput(
                bot_data=True, chat_data=True, user_data=True, callback_data=False
            ),
            update_interval=update_interval,
        )
```

- **`filepath`** is stored as an absolute path. (Rev 2.1) It is `healthcheck.canonical_path(filepath)`: the directory goes through `os.path.realpath` with no `abspath` first, so `link/..` follows `link` as the kernel does, and the file name is kept, so a symlinked state file is still refused on load. `settings` uses the same helper (§6.2). The temp-file prefix and the quarantine names come from its basename.
- **`require_mount=True`**: production passes it from `PersistenceConfiguration.require_mount` (§6.2). Loading then fails closed unless the state file's directory is a mount point (§3.6).
- **`update_interval=60`** is PTB's default (`BasePersistence.__init__(store_data=None, update_interval=60)`). It sets the **healthy-path cadence**: state is written at the next 60 s persistence cycle and at graceful shutdown.
  - It is **not** a recovery-point guarantee.
  - A `SIGKILL`, an OOM kill or a failing share loses everything since the last *successful* write. That can be more than 60 s if writes have been failing (§3.4).
- **`callback_data=False`**, because handlers use string callback payloads (recon). `get_callback_data` returns `None`, which PTB accepts.
- **Public attribute `last_commit_failed: bool`** (initially `False`).
  - `True` after any failed write. It goes back to `False` after the next successful write, or after a commit that finds the payload unchanged.
  - `run()` reads it after `run_polling` returns (§7.1).
- **Private state:**
  - `_tree`: the internal normalised representation (shape below);
  - `_loaded: bool`;
  - `_lock: asyncio.Lock | None`, created lazily on first use inside the running loop;
  - `_version`, `_written_version`, `_last_payload: bytes | None` and `_retry_not_before: float`.
- **`_tree` and the runtime objects are strictly separate:**
  - `_tree` has the shape `{"bot_data": {...}, "chat_data": {"<int>": {...}}, "user_data": {"<int>": {...}}}`, with string keys throughout. Its only values are `str`, `int`, finite `float`, `bool`, `None`, `list` and `dict`. It never holds `Cache`, `Event`, `datetime` or int-keyed dicts.
  - `update_*` **encodes** the runtime objects PTB passes in and stores them into `_tree`.
  - `get_*` **decodes** from `_tree` into new runtime objects: int-keyed dicts, `Cache` and `Event`.
  - No sub-object of `_tree` is ever handed to PTB, and no object PTB passed in is ever stored in `_tree`.
- A persistence instance is used on one event loop for its lifetime. Tests create one per loop.

### 3.3 The 16 PTB abstract methods (exact signatures; PTB 22.6, same as 20.6 per recon)

`CDCData`, `ConversationDict` and `ConversationKey` come from `telegram.ext._utils.types`. Import them under `TYPE_CHECKING`, or annotate with `object`/`Any`; the builder chooses.

| Method | Behaviour |
|---|---|
| `async def get_user_data(self) -> dict[int, dict[Any, Any]]` | `await self._ensure_loaded()`, then return a freshly decoded `{int(uid): decode(...)}` |
| `async def get_chat_data(self) -> dict[int, dict[Any, Any]]` | Same, for chats (negative IDs allowed) |
| `async def get_bot_data(self) -> dict[Any, Any]` | A freshly decoded dict. PTB requires a `dict` (`telegram/ext/_application.py:566-571`) |
| `async def get_callback_data(self) -> CDCData \| None` | `return None` |
| `async def get_conversations(self, name: str) -> ConversationDict` | `return {}`. The bot has no persistent `ConversationHandler`, and the docstring says so |
| `async def update_conversation(self, name: str, key: ConversationKey, new_state: object \| None) -> None` | No-op |
| `async def update_user_data(self, user_id: int, data: dict[Any, Any]) -> None` | Encode `data` at path `("user_data", uid)` (raises nothing, see below). Store it, or delete the key if it encodes to `{}`. Then `_version += 1` and `await self._commit()` |
| `async def update_chat_data(self, chat_id: int, data: dict[Any, Any]) -> None` | Same, at path `("chat_data", cid)` |
| `async def update_bot_data(self, data: dict[Any, Any]) -> None` | Encode at `("bot_data",)`, store, `_version += 1`, `await self._commit()`. PTB calls this **every** cycle, which is what drives retries (§3.4) |
| `async def update_callback_data(self, data: CDCData) -> None` | No-op |
| `async def drop_chat_data(self, chat_id: int) -> None` | Remove the key if present (`_version += 1` only if something was removed), then `await self._commit()` |
| `async def drop_user_data(self, user_id: int) -> None` | Same, for users |
| `async def refresh_user_data(self, user_id: int, user_data: dict[Any, Any]) -> None` | No-op: one process owns the state at a time (§4.2) |
| `async def refresh_chat_data(self, chat_id: int, chat_data: dict[Any, Any]) -> None` | No-op |
| `async def refresh_bot_data(self, bot_data: dict[Any, Any]) -> None` | No-op |
| `async def flush(self) -> None` | `await self._commit(final=True)`. **Never raises.** On failure it logs at ERROR and leaves `last_commit_failed = True` (§3.4) |

**Why `flush()` doesn't raise.** `flush()` is awaited inside `Application.shutdown()` (`_application.py:551-552`). If it raised, `run_polling` would skip `post_shutdown` (`:1079-1081`). The failure isn't hidden: the ERROR log and `last_commit_failed` record it, and `run()` exits with code 1 (§7.1).

**How each `update_*`/`drop_*` runs:**
- It first does `await self._ensure_loaded()`.
- It then mutates `_tree` **synchronously**, with no `await` between encoding and storing, before calling `_commit`.
- PTB already deep-copies the data it passes in (`_application.py:1707`, `:1720`, `:1736`).
- Encoding builds new containers anyway, so `_tree` never aliases live application objects.

The `get_*` methods build new objects on every call: decoded containers and new `Cache` and `Event` instances.

**Envelope.** `schema_version` comes first; the other keys keep insertion order:

```json
{"schema_version":1,"bot_data":{"update_timers":{"-1001897698612":true}},"chat_data":{"-1001897698612":{"announcement_id":4321,"cache":{"last_update":"2026-12-14T12:00:00.123456+00:00","events":[{"event_id":"77","title":"Night","start_time":"2026-12-19T23:00:00","end_time":"2026-12-20T06:00:00","location":"Venue","url":"https://ra.co/events/1","description":""}]},"pending_onboarding":{"7":{"generation":"9f…","name":"First Last","username":null,"welcome_msg_id":61,"warn_msg_id":null,"joined_msg_id":100,"joined_at":1765713600.25,"chat_type":"supergroup"}},"known_members":{"alice":{"user_id":7,"name":"Alice"}}}},"user_data":{}}
```

- Serialise with `json.dumps(envelope, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")`.
- There's no `sort_keys`, so `known_members` keeps its order.
- `[author call]` Use `ensure_ascii=True`. With `ensure_ascii=False`, a lone surrogate such as `"\ud83d"` makes `.encode("utf-8")` raise `UnicodeEncodeError`, while ASCII escapes round-trip it (verified on 3.11.16). Telegram names are user input.

**Encoder** (`_encode(value, path, depth) -> JSON-safe | _DROP`, no exceptions escape):

| Input | Output |
|---|---|
| `str` (including subclasses such as `ChatType`) | `str.__str__(value)`, so a plain `str` |
| `bool` | Unchanged |
| `int` (other than `bool`, including `IntEnum`) | `int(value)` |
| `float` | Unchanged if finite; otherwise `_DROP` with a WARNING |
| `None` | `None` |
| `list` | An element-wise encoded list; dropped elements are removed |
| `dict` at a **registered integer-key path** | Keys must be `int` and not `bool`, and become `str(key)`. Any other key is dropped with a WARNING |
| `dict` elsewhere | Keys must be `str` (subclasses normalised). Any other key is dropped with a WARNING |
| `models.Cache` at `("chat_data", *, "cache")` | The cache codec below |
| Anything else: `tuple`, `set`, `datetime`, a `Cache` at another path, arbitrary objects | `_DROP`, with a WARNING |
| Any value deeper than `MAX_DEPTH = 32` containers | `_DROP`, with a WARNING. Real state is at most 6 levels deep. The limit keeps recursion and `json.dumps` far from Python's recursion limit |

- **Registered integer-key paths:**
  - the top level of `chat_data` (negative IDs allowed);
  - the top level of `user_data`;
  - `("bot_data", "update_timers")`;
  - `("chat_data", *, "pending_onboarding")`.
- Every WARNING logs the **path and the type name only**, never values. For example: `"Dropped unsupported value at chat_data/<cid>/foo: tuple"`. Paths contain only fixed key names and chat or user IDs. Free-form keys, such as `known_members` usernames, appear as `<key>`.

**Serialiser** (`_serialise() -> bytes`; it never raises and never poisons retries):
1. Try `json.dumps` on the whole envelope.
2. If that raises `ValueError`, `TypeError` or `RecursionError` (a bug, since `_tree` is JSON-safe by construction), serialise each top-level entry separately:
   - every `bot_data` key;
   - every `chat_data[cid]`;
   - every `user_data[uid]`.
3. **Delete the failing entries from `_tree`**, with one ERROR per entry giving the path and exception type.
4. Serialise the rest.

The next commit then succeeds, instead of failing forever on the same bad subtree.

**Decoder** (`_decode(value, path, depth)`):
- **Keys at registered paths** must be canonical: `str(int(k)) == k`.
  - Rejected (verified): `"01"`, `"+1"`, `" 1"`, `"1_0"`, `"-0"`.
  - Accepted: `"-100123"`, `"0"`.
  - A rejected key is dropped with a WARNING.
- Lists become lists and objects become `dict`s, in order. JSON `true` decodes to `True`.
- **Container types at known keys are validated.** A value of the wrong type is **dropped** with a WARNING (degrade, not quarantine):
  - `bot_data["update_timers"]` must be an object;
  - `chat_data[cid]` must be an object;
  - `pending_onboarding`, `known_members` and `pending_duplicate_events` must be objects, and each of their entries must be an object;
  - `cache` follows the cache codec.
- Values deeper than `MAX_DEPTH` are dropped with a WARNING.
- If load-time decoding dropped anything, §3.6 step 7 keeps a private copy of the original bytes before the cleaned state is written.

**Cache codec.**
- **Encoding:** `{"last_update": cache.last_update.isoformat() if isinstance(cache.last_update, datetime.datetime) else None, "events": [...]}`.
  - Each event is `{"event_id", "title", "start_time", "end_time", "location", "url", "description"}`.
  - A field holding a `str` stays as it is; anything else becomes `None`.
  - Items that aren't `Event`s are dropped with a WARNING.
- **Decoding `last_update`:** it goes through `datetime.datetime.fromisoformat`; aware stays aware and naive stays naive.
  - A missing, `null` or invalid value becomes a **naive `datetime.datetime(1970, 1, 1)`**.
  - `_cache_needs_refresh` returns `True` for naive values (`main.py:967-975`), so the next request refreshes.
  - If that refresh fails, the decoded events are still served.
  - `None` is never produced, because `_is_aware(None)` (`main.py:963`) would raise.
- **Decoding events:** each becomes `Event(title=…, start_time=…, end_time=…, location=…, url=…, description=…, event_id=…)` (`models.py:11-27`).
  - Missing fields, and fields that aren't `str`, become `None`, which `models._text` already renders as blank.
  - An event that isn't an object is dropped with a WARNING.
- **A malformed `cache`** (not an object, or `events` not a list) is removed entirely with a WARNING, and `update_cache` recreates it.

### 3.4 Concurrency: `asyncio.Lock`, coalescing and failure recording

`Application.update_persistence()` gathers every `update_*` coroutine concurrently (`_application.py:1782`, `return_exceptions=True`). Errors go to `process_error` (`:1788`). PTB clears the dirty-ID sets **before** awaiting (`:1710-1713`), so a lost write is retried only through our own versioning.

```python
async def _commit(self, *, final: bool = False) -> None:
    async with self._get_lock():
        await asyncio.sleep(0)          # let the other gathered update_* calls land first
        if self._version == self._written_version:
            return
        if not final and time.monotonic() < self._retry_not_before:
            return                      # a write just failed in this cycle; the next cycle retries
        version = self._version
        payload = self._serialise()     # on the loop, so the tree is consistent; never raises
        if payload == self._last_payload:
            self._written_version = version
            self.last_commit_failed = False
            return
        try:
            await asyncio.to_thread(self._write_atomic, payload)
        except OSError as exc:
            self.last_commit_failed = True
            self._retry_not_before = time.monotonic() + 5
            if final:
                logger.error(
                    f"Final state write failed: {type(exc).__name__}; "
                    "changes since the last successful write are not persisted"
                )
                return                  # flush() never raises (§3.3)
            logger.error(f"State write failed: {type(exc).__name__}")
            raise                       # PTB routes it to process_error -> error_handler
        self._last_payload = payload
        self._written_version = version
        self.last_commit_failed = False
```

- **One `sleep(0)` is enough.** `gather` schedules every task up front, so they all mutate the tree and queue on the lock before the first one resumes. Usually one write per cycle results. Correctness doesn't depend on this; it only saves writes.
- **Mutations made during a write** bump `_version`, so the next waiter writes again. The bytes being written were frozen before the `await`.
- **Dirty state is kept on failure.** The tree already holds the new data, and `_written_version` and `_last_payload` don't advance. PTB calls `update_bot_data` every cycle, so the next cycle (60 s later) retries even if nothing else changed.
- **`flush()` (`final=True`)** ignores the 5 s back-off. It records and logs a failure instead of raising.
- (Rev 2.1) **`save_now() -> bool`** runs `_commit(force=True)`, which also ignores the back-off but logs a failure as a normal `State write failed`. It catches the `OSError` and returns whether `_written_version` has reached the `_version` it saw on entry, so a caller learns whether every change up to that point is on disk.
- **Blocking I/O** (reads, writes, `fsync`, `replace`) always runs in `asyncio.to_thread`.

### 3.5 Atomic write (`_write_atomic(payload: bytes) -> None`, worker thread)

1. **Create the temp file.** `fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)`.
   - The temp file is in the same directory, and therefore on the same share.
   - `mkstemp` creates it with mode `0600`; on the share, `file_mode` governs.
2. **Write and sync it.** `with os.fdopen(fd, "wb") as fh: fh.write(payload); fh.flush(); os.fsync(fh.fileno())`. The `with` block closes the file.
   - This file `fsync` is **required**. Any error propagates.
   - Up to this point the target file hasn't been touched.
3. **Replace the target.** `os.replace(tmp, path)`, then set `tmp = None`.
   - On Windows, `os.replace` maps to `MoveFileExW(..., MOVEFILE_REPLACE_EXISTING)`. On Linux CIFS it's a server-side rename.
   - Retry only `PermissionError` or `errno.EBUSY`, up to 5 attempts 50 ms apart. That covers a Windows reader holding the file, or a transient SMB sharing violation.
   - Any other error propagates, with the target still holding the previous complete payload.
4. **Directory `fsync`: POSIX only, best effort, after the replace.**

   ```python
   try:
       dfd = os.open(directory, os.O_RDONLY)
   except OSError: log once at WARNING (type name only); return
   try:
       os.fsync(dfd)
   except OSError: log once at WARNING (type name only)
   finally:
       os.close(dfd)
   ```

   - It's skipped on Windows. Its failure doesn't fail the commit:
     - The replace has already happened, so the **new bytes may already be visible**. Writing the same payload again wouldn't make the directory entry more durable.
     - On Linux CIFS, directory `fsync` can return 0 without flushing remote metadata, so even success isn't a durability guarantee on the share.
   - Nothing here claims the old bytes survive a post-replace failure.
   - (Rev 2.1) `os.close(dfd)` is inside the same warning-only handling, so an error closing the handle can't fail a commit whose replace has already happened.
5. **`finally`:** if `tmp` is still set, `os.unlink(tmp)` with `OSError` suppressed.

No other `fsync` or `replace` error is special-cased (recon).

### 3.6 Load, quarantine and failure policy (`_load_sync`, worker thread, under the lock, once)

1. **Mount check.** If `require_mount` and `not os.path.ismount(directory)`, raise `PersistenceLoadError("state directory is not a mount point")`.
   - `[author call]` In production the workflow sets `PERSISTENCE_REQUIRE_MOUNT=1` (§4.3).
   - `ismount` proves only that *something* is mounted there, not which share. The workflow's JSON guard checks the configured share (§4.3).
   - Locally and in tests the flag is off.
2. **Directory check.** If the parent directory doesn't exist, raise `PersistenceLoadError("state directory missing")`. That's misconfiguration, and the bot never silently falls back to local disk.
   - (Rev 2.1) **Write probe.** If `require_mount`, create a temp file in the directory with `tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp")`, write one byte, close and unlink it. An `OSError` while creating or writing it raises `PersistenceLoadError("state directory is not writable: <type>")`, so a `ReadOnly` share fails at startup instead of at the first write. An `OSError` from the unlink raises `PersistenceLoadError("state directory does not allow removing files: <type>")`, because every atomic save replaces the state file. The probe name matches the stale-temp pattern in step 3, so a probe that couldn't be removed is cleaned up at a later start.
3. **Stale temp cleanup.** Unlink files in the directory matching `^\.{re.escape(name)}\.[a-z0-9_]+\.tmp$` (`mkstemp` uses the alphabet `a-z0-9_`).
   - Log the count at INFO. An unlink error becomes a WARNING and the load continues.
   - This is safe because the CI drain guarantees a single process on deploys (§4.2).
   - In an unplanned overlap, deleting the other process's in-flight temp file makes its `os.replace` fail with `FileNotFoundError`. That process retries next cycle, and no file is torn.
4. **Read the bytes.**
   - (Rev 2.1) `os.lstat` the path first. Anything but a regular file (a symlink, valid or dangling, a FIFO, a socket, a device or a directory) raises `PersistenceLoadError("state file is not a regular file")` before anything is opened, and nothing is moved.
   - (Rev 2.1) Open with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK` (each where the platform has it) and check `stat.S_ISREG(os.fstat(fd).st_mode)`, so a swap between the `lstat` and the open can't follow a symlink or block on a FIFO. Then check that the descriptor's `(st_dev, st_ino)` is the one the `lstat` saw, or raise `PersistenceLoadError("state file changed while being opened")`. Windows has no `O_NOFOLLOW`, so this is what stops a symlink swapped in there; on POSIX it also refuses a regular file swapped in. Keep the descriptor's `(st_dev, st_ino)` for step 8.
   - `FileNotFoundError`: start empty (INFO `"No state file; starting empty"`).
   - **Any other `OSError`, including `IsADirectoryError` and `PermissionError`, raises `PersistenceLoadError` and is fatal.** Starting empty on a transient SMB error, or on an unreadable file, would overwrite good state 60 s later.
   - (Rev 2.1) At most `MAX_STATE_FILE_BYTES + 1` bytes (32 MiB + 1) are read. A larger file raises `PersistenceLoadError` and is left untouched.
5. **Strict parse.**
   - Decode as UTF-8 (strict).
   - Then `json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)`:
     - `_reject_constant` raises `ValueError` for `NaN`, `Infinity` and `-Infinity`;
     - `_finite_float` raises `ValueError` when `float(s)` isn't finite, for example `1e400`. That's valid JSON syntax, so it's rejected as an out-of-range number, not as a syntax error.
   - `UnicodeDecodeError`, `ValueError` (including `json.JSONDecodeError`) or `RecursionError` leads to **quarantine** (step 8). An empty file counts as invalid JSON.
   - Duplicate object keys follow `json`'s default: the last one wins. That's accepted and documented.
6. **Validate the envelope.**
   - The document must be a JSON object.
   - `schema_version` must be an `int`, not a `bool`:
     - `== 1` is OK;
     - `> 1` raises `PersistenceLoadError("state schema N is newer than supported 1")`. That's fatal, and the file is **not** touched. This is rollback protection: an older build never discards newer state.
     - missing, the wrong type or `< 1` leads to quarantine.
   - Each of `bot_data`, `chat_data` and `user_data`:
     - is `{}` if missing (WARNING);
     - leads to quarantine if present but not an object.
7. **Decode the sections** (§3.3) into `_tree`, kept JSON-safe, and set `_last_payload = None`.
   - If decoding dropped any nested value, first write the original bytes to a private copy named `{path}.corrupt.<suffix>`, using `os.open(..., O_WRONLY | O_CREAT | O_EXCL, 0o600)`. Then set `_version += 1`, so the next commit writes the cleaned state.
   - If that copy fails, raise `PersistenceLoadError`. Never overwrite bytes that weren't set aside.
8. **Quarantine** (only for a file that was read successfully and whose content failed steps 5–6).
   - (Rev 2.1) Step 4 has already refused anything that isn't a regular file, so nothing else reaches quarantine.
   - (Rev 2.1) Copy the bytes that were read into a new `{path}.corrupt.{suffix}` file, created with `os.open(..., O_WRONLY | O_CREAT | O_EXCL, 0o600)` and fsynced. It isn't renamed, so local `0644` permissions aren't carried over and an existing backup is never overwritten. The suffix is **always** `f"{utc:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"`.
   - (Rev 2.1) Right before the unlink, `os.lstat` the path again. Unlink it only if it is still a regular file with the `(st_dev, st_ino)` read in step 4. If someone replaced it in between, remove the new backup, log a WARNING that the new file is left in place and raise `PersistenceLoadError("state file changed while being quarantined")`; the next start loads the replacement. This is a best-effort guard that assumes the bot has the state directory to itself during startup (the drain, §4.2). The `lstat` and the unlink are two calls, not an atomic compare-and-unlink, so it doesn't protect against an external edit that lands between them.
   - Then start empty. Log one ERROR naming the quarantine file's basename and the reason class only (for example `json`, `schema`, `nan`), never content.
   - If the copy or the unlink fails, raise `PersistenceLoadError` (fatal).
   - Quarantine files stay private: `file_mode=0600` on the share, `0600` locally. The bot never deletes them (README).

**What happens on `PersistenceLoadError`:**
1. It propagates out of `Application.initialize()`.
2. The bootstrap retry loop retries only `TelegramError`s (`telegram/ext/_utils/networkloop.py:182-193`), so `run_polling` raises.
3. `run()` logs it, removes the heartbeat and exits with code 1 (§7.1).
4. ACA restarts the container with back-off.

The bot never polls without its state.

### 3.7 Legacy pickle policy `[author call]`

- There is **no import path**. Production code never imports `pickle` or `PicklePersistence`.
- **Why not import the old pickle:**
  - Today's `bot_data` pickle lives only on the running container's ephemeral filesystem, so it disappears at the cutover anyway.
  - A one-off export would need an exec into the live replica, and unpickling of a file in a PTB 20.6 class layout. That's low value against a real code-execution and compatibility risk.
  - The user confirmed a clean initial state (§2.2).
- **Consequences of the fresh start.** These are recorded in the cutover steps (§4.1) and the live checklist (§9.4).
  - **New announcement.** The first Phase 4 process finds no `announcement_id`, so it posts and pins a new announcement in the configured chat. An admin unpins the old one once.
  - **Manual timers.** Chats that used `/set` lose their manual timer.
    - **Before the cutover**, record which chats use `/set` (ask the admin), then re-run `/set` there afterwards.
    - The configured `ANNOUNCEMENT_CHAT_ID` job is re-registered from settings and isn't affected.
  - **Onboarding.** Pending onboarding entries and `known_members` start empty, and rebuild as members join or are seen. Members in an active 2-hour `#whois` window at the cutover are never warned or kicked. The admin can review them by hand (§4.1).
- **Tests:**
  - **`apps/bot/tests/test_models.py`:**
    - `LEGACY_PICKLE` (`:8-19`), `test_legacy_pickle_renders_null_fields` (`:89-100`) and `test_legacy_non_string_field_renders_blank` (`:104-121`) **stay as they are**. They are model-tolerance tests (blank rendering of `None` and non-`str` fields), and `PicklePersistence` still exists in PTB 22.6.
    - Add a JSON counterpart (§9.1). No production path may depend on these tests.
  - **`apps/bot/tests/test_main.py::TestPostCreateRefresh::test_post_create_pickle_round_trip`** (`:3482-3538`) is a two-case test, parametrized `marked`/`unmarked`. It's **replaced** by `test_post_create_json_round_trip` with the same two cases (§9.1), so it adds nothing to the test count.
  - **`apps/bot/tests/test_main.py::...::test_stored_entry_is_primitive_and_pickles`** (`test_main.py:2178-2206`, the duplicate-prompt store) becomes `..._and_serialises`.
    - It keeps the `_is_primitive` assertion (`test_main.py:2006-2011`, which already allows `float`).
    - It replaces the `pickle` round trip with a `JsonPersistence` encode/decode of that `chat_data`.
  - **`apps/bot/tests/test_onboarding.py::TestEnrollment::test_enrollment_pickle_subtrees`** (`:1863-1882`) has an `assert_plain` helper (`:1873-1878`) that allows only `dict`/`int`/`str`/`None`.
    - It must also accept `float`, because of the new `joined_at` and `warned_at` fields (§3.8).
    - Add a `JsonPersistence` round trip next to the pickle one.
  - **The `pickle.dumps(context.chat_data) == before` snapshots** in `test_onboarding.py` (for example `:1403`, `:1968`) stay. They are used only as deep-equality snapshots.

### 3.8 Onboarding restart continuity (`apps/bot/onboarding.py`, surgical)

**Assessment.**
- Durable entries without timestamps would make today's gap permanent. A restart loses the in-memory `warn_idle`/`kick_idle` jobs, and their entries then stay pending forever, until `#whois`, a departure, a rejoin or `/guestlist`.
- Recording when the member joined and when they were warned makes the remaining time computable. `chat_type` is needed because today it lives only in job data (`onboarding.py:686`), and `_remove_member` can't act without it (`:436-447`).
- `[author call]` Add all three fields, and restore from a post-start bootstrap job.

**Two scheduling facts this design depends on** (verified in PTB 22.6 and APScheduler 3.11.2):

- **`run_once` fixes an absolute time at registration.** `run_once(when=<seconds>)` converts the relative delay to an absolute datetime when it's called (`telegram/ext/_jobqueue.py:200-210`, `:329-338`).
  - The JobQueue only starts in `Application.start()` (`_application.py:615-631`, `JobQueue.start` at `_jobqueue.py:685`).
  - `run_polling` reaches `Application.start()` only after the updater has bootstrapped and started polling (`_application.py:1053-1084`). With `bootstrap_retries=-1`, a Telegram outage can stall that step indefinitely.
  - So a job registered in `post_init` can already be overdue when the scheduler starts.
- **APScheduler silently skips overdue jobs.** It drops a job that's later than its `misfire_grace_time` (`apscheduler/executors/base.py:161-177`).
  - Onboarding jobs use `JOB_KWARGS = {"misfire_grace_time": 300}` (`onboarding.py:48`).
  - The scheduler's own default is 1 s (`apscheduler/schedulers/base.py:908-912`).
  - A skipped `run_once` is never retried, so the member would be stranded.

**Changes:**

1. **`Entry` gains three optional fields.** `Entry` (`onboarding.py:62-68`) gets these, using `from typing import NotRequired` (available on 3.11):
   ```python
   joined_at: NotRequired[float]   # time.time() when enrolled (UTC epoch seconds)
   chat_type: NotRequired[str]     # "group" | "supergroup", plain str
   warned_at: NotRequired[float]   # time.time() when the warning was actually sent
   ```
   - Entries without them remain valid everywhere; only the restore step treats them specially.
   - Add `import time`, which isn't imported today (`onboarding.py:1-5`).
2. **Pass 1 stamps `joined_at` and `chat_type`.** In `new_member_welcome_command`'s pass 1 (`onboarding.py:672-679`), add `joined_at=time.time()` and `chat_type=str(chat.type)`.
   - `str(ChatType.SUPERGROUP) == "supergroup"` is a plain `str` (verified, PTB 22.6). The job data keeps `chat.type` as it is today (`:686`).
   - Pass 1 stays free of `await`s.
   - `joined_at` is processing time, not `message.date`. A member whose join arrives in a backlog gets the full window from the moment they're welcomed `[author call]`.
3. **`warn_idle` stamps `warned_at`.** In `warn_idle` (`onboarding.py:607-641`), set it next to `warn_msg_id` at `:631-632`:
   ```python
   if warn_msg is not None:
       entry["warn_msg_id"] = warn_msg.message_id
       entry["warned_at"] = time.time()
   ```
   - The existing `run_once(kick_idle, when=KICK_DELAY_SECONDS, ...)` (`:633-641`) is unchanged, so a member gets the full 1800 s after the warning is sent. That includes a warning sent by a restored `warn_idle`.
   - If the send failed, neither field is set, and today's behaviour stays: the kick is still scheduled in 1800 s.
4. **New constants** beside `onboarding.py:41-48`:
   ```python
   RESTORE_MIN_DELAY_SECONDS = 60
   MAX_CLOCK_SKEW_SECONDS = 300
   RESTORE_JOB_KWARGS = {"misfire_grace_time": None}
   ```
5. **New public bootstrap job and restore function:**
   ```python
   async def restore_onboarding_job(context: ContextTypes.DEFAULT_TYPE) -> None:
       application = context.application
       updater = getattr(application, "updater", None)
       if updater is not None and not (updater.running and _has_polled(application)):
           context.job_queue.run_once(
               restore_onboarding_job, when=RESTORE_RETRY_SECONDS,
               name=RESTORE_JOB_NAME, job_kwargs=RESTORE_JOB_KWARGS,
           )
           return
       count = restore_onboarding_jobs(application, now=time.time())
       logger.info(f"Restored {count} onboarding timers")


   def restore_onboarding_jobs(application: Application, *, now: float) -> int:
       ...
   ```
   - (Rev 2.1) **The restore waits until `getUpdates` has fetched the startup backlog.** `watch_first_poll(application, polled)` registers a callable in a module-level `weakref.WeakKeyDictionary` keyed by the `Application`, so it is never persisted and never keeps an application alive. `_has_polled` is true when nothing is registered (unit tests, `.updater(None)`) or when `polled()` is true. `build_application` registers `StartupCatchupBot.caught_up` (§7.1).
   - **`post_init` doesn't schedule onboarding timers.** It only registers the bootstrap job (§7.1):
     ```python
     application.job_queue.run_once(
         restore_onboarding_job, when=1, name="onboarding-restore", job_kwargs=RESTORE_JOB_KWARGS
     )
     ```
   - **The bootstrap job runs once the JobQueue has started,** however long bootstrap took. `misfire_grace_time=None` means APScheduler never skips it. By then polling has begun, so backlog updates are already flowing.
   - **The restore function is synchronous** (no `await`). It reads a consistent `application.chat_data` and schedules every timer *relative to that moment*, never relative to `post_init`.
6. **Restore rules.** For each `(chat_id, chat_data)` in `list(application.chat_data.items())` with a dict `pending_onboarding`:
   - **Skip, leaving the entry in place**:
     - a non-int key;
     - a non-dict entry;
     - a non-`str` `generation`;
     - a `chat_type` other than `"group"`/`"supergroup"`, or a missing one.

     Count these and report them in one WARNING for the run, counts only.
   - **Skip an entry that already has a live job.** Check `application.job_queue.get_jobs_by_name(onboarding_job_name(chat_id, user_id))`, or the legacy `str(user_id)` job name, mirroring `_has_live_job` (`onboarding.py:135-140`). For example, a member who joined in the first second after startup. This makes the call idempotent.
   - **Validate timestamps.** A timestamp is valid if:
     - it's an `int` or `float`, but not a `bool`;
     - it's finite;
     - it's `> 0`;
     - it's `<= now + MAX_CLOCK_SKEW_SECONDS`.

     If `joined_at` is invalid or missing, set it to `now`, which restarts the full window, and mark the chat with `application.mark_data_for_update_persistence(chat_ids=chat_id)`.
   - **Not yet warned** (`warn_msg_id` isn't an `int`): schedule `warn_idle` with `when = max(RESTORE_MIN_DELAY_SECONDS, joined_at + WARN_DELAY_SECONDS - now)`. When it fires, it sends the warning, stamps `warned_at`, and schedules `kick_idle` for the full `KICK_DELAY_SECONDS`.
   - **Already warned** (`warn_msg_id` is an `int`): schedule `kick_idle`.
     - If `warned_at` is valid: `when = max(RESTORE_MIN_DELAY_SECONDS, warned_at + KICK_DELAY_SECONDS - now)`.
     - If it's missing or invalid: `when = KICK_DELAY_SECONDS`, a fresh 30-minute window. Set `warned_at = now`, and mark the chat so a later restart continues from it.
     - The kick is **never** computed from `joined_at`. A warning sent late, followed by a second restart, still leaves the member the rest of their 30 minutes, never just 60 s.
   - **Every restored job uses the same call:**
     ```python
     application.job_queue.run_once(
         callback,
         when=when,
         chat_id=chat_id,
         user_id=user_id,
         data={"generation": entry["generation"], "chat_type": entry["chat_type"]},
         name=onboarding_job_name(chat_id, user_id),
         job_kwargs=RESTORE_JOB_KWARGS,
     )
     ```
     `chat_type` is a plain `str`. `_remove_member` compares it with `ChatType.SUPERGROUP`/`ChatType.GROUP` (`:439-442`), which works because `ChatType` is a `StrEnum`.
   - **Return value:** the number of jobs scheduled. The bootstrap job logs counts only.
7. **Why there's a 60 s floor.** It counts from when the restore runs, after the first `getUpdates` call has returned.
   - With `drop_pending_updates=False` (§5.3), Telegram delivers the backlog in the first `getUpdates` calls, so any `#whois` sent while the bot was down is processed in the first seconds.
   - `whois_reply_command` pops the entry and cancels the job by name, so the restored timer never fires for that member.
   - `kick_idle` also still defers while PTB's update queue holds updates (`_defer_for_queued_updates`). It defers every 10 s without limit, logging a WARNING every 6 deferrals, and each deferred job uses `DEFER_JOB_KWARGS = {"misfire_grace_time": None}`. It only sees updates already fetched, so the floor is the main protection for a backlog that hasn't arrived yet.

**Phase 2 invariants preserved** (none of these functions change, apart from the two-line `warned_at` stamp):

- **Generation match.** Timers act only when the job's `generation` matches the entry (`_entry_matches`, `onboarding.py:112-122`).
- **One job per member.** There's one job name per member (`onboarding_job_name`, `:87-88`). `_cancel_onboarding_jobs` (`:143-148`) removes it on `#whois`, departure, rejoin and `/guestlist`.
- **Serialised removals.** Removals are serialised by `_active_removals` (`:59`) and re-checked live (`_kick_idle_after_live_check`, `:565-604`).
- **Ban scope.** A supergroup ban is bounded by `until_date = now + BAN_WINDOW` (2 minutes; `:41`, `:439-441`) and never lifted. A basic group has no `until_date` (`:442-443`).
- **Pass 1 has no awaits.**
- **Primitive values only.** Stored values stay primitive; `float` joins the allowed set. See the `assert_plain` update in §3.7 and §9.1.
- **Normal grace unchanged.** Jobs scheduled during normal operation keep `JOB_KWARGS` (300 s grace). Only restored jobs, the bootstrap job and (Rev 2.1) kicks deferred behind queued updates use `misfire_grace_time=None`.

**Accepted edges** (documented in the module docstring):

- **Failed warning.** If the warning failed to send (`warn_msg_id is None`, with a kick job already scheduled by `:633-641`), a restart re-sends the warning, and the kick follows a full 30 minutes later.
- **Kick-notice deletion.** These jobs (`KICK_NOTICE_TTL_SECONDS`, `:42`) aren't restored. At worst, a kick notice from just before a restart stays visible.
- **Members who left while the bot was down.** `kick_idle`'s live check (`_is_absent`) cleans them up.
- **Long outages.** Telegram keeps undelivered updates for up to 24 hours. After a longer outage, a `#whois` from the gap may be lost, and that member can be kicked when their restored timer fires. This is the same risk as any long outage today.
- **Cutover.** At the Phase 4 cutover there are no prior entries, because the state starts clean (§3.7). Restore matters from the second deploy onward.

## 4. Section B: Azure Files provisioning, mount permissions and cross-revision rollout safety

### 4.1 One-time out-of-band provisioning and cutover (Owner, local `az`)

CI never provisions storage or edits volumes. The routine workflow only verifies them (§4.3).

The signed-in local account is `Owner` at `ravebot-rg` (recon). These commands are a runbook for the human operator, run in PowerShell 7.2 or later with Azure CLI 2.83.0 or later. **None of them have been run yet.**

**Run every step in order.** The order guarantees two things:
- the old image never runs with the mount, so there are no extra ephemeral resets or re-pins;
- the bot is down only once, from step 5 until the Phase 4 deploy starts it.

Every `az` call is followed by a `$LASTEXITCODE` check. The `Assert-Az` helper below stops the runbook on the first failure.

```powershell
$ErrorActionPreference = "Stop"
function Assert-Az([string]$what) { if ($LASTEXITCODE -ne 0) { throw "az failed: $what" } }
$RG = "ravebot-rg"; $LOC = "uksouth"; $ENV_NAME = "ravebot-env"; $APP = "ravebot"
$ACCT = "ravebotstate<4-6 random lowercase chars>"   # 3-24 chars, lowercase letters and digits, globally unique
$SHARE = "ravebot-data"
```

**Step 0: prepare. This changes nothing in Azure.**
- Have the Phase 4 PR reviewed and ready to merge, so that steps 5–7 run in one sitting.
- Ask the admin which chats use `/set` manual timers, and which members joined in the last 2 hours and haven't posted `#whois`. Their timers are reset by the clean cutover (§3.7), so the admin handles them by hand.
  - (Rev 2.1) Record the chats and members in **private admin notes** only. Never put member names, user IDs or chat IDs in the PR, which is public; record only that step 0 is done and the counts.
- Warn the admin about two things that will happen once:
  - a fresh announcement gets pinned after the cutover, and the old one needs unpinning;
  - `/set` has to be re-run in those chats.

**Step 1: rehearse the drain** on a throwaway app (§4.2). It must pass before step 5.

**Step 2: create the storage account.** `Standard_LRS`, TLS 1.2, HTTPS only, no public blob access.

```powershell
az storage account create -g $RG -n $ACCT -l $LOC --sku Standard_LRS --kind StorageV2 `
  --min-tls-version TLS1_2 --allow-blob-public-access false --https-only true --output none
Assert-Az "storage account create"
```

**Step 3: create the classic SMB file share** (control plane), with a 1 GiB quota.

```powershell
az storage share-rm create --resource-group $RG --storage-account $ACCT --name $SHARE `
  --enabled-protocols SMB --quota 1 --output none
Assert-Az "share create"
```

**Step 4: register the share with the ACA environment.** It uses the account key, which is never echoed.

```powershell
$KEY = az storage account keys list -g $RG -n $ACCT --query "[0].value" -o tsv; Assert-Az "keys list"
try {
  az containerapp env storage set -g $RG -n $ENV_NAME --storage-name $SHARE --access-mode ReadWrite `
    --azure-file-account-name $ACCT --azure-file-share-name $SHARE --azure-file-account-key $KEY --output none
  Assert-Az "env storage set"
} finally { Remove-Variable KEY -ErrorAction SilentlyContinue }
```

- **Key exposure on the command line.** The key appears briefly in the local process's arguments. That's acceptable on the operator's own machine; don't run this step on a shared host.
- **Shared-key access stays enabled.** The ACA key-based storage definition needs it, and managed-identity mounts are preview (§1.3).
- **The public endpoint stays reachable** over SMB on TCP 445. The environment has no custom VNet, so a private endpoint isn't available without re-creating the environment (recon).
- **Defaults kept, unchanged:** soft delete, and an account-level firewall `defaultAction` of Allow. Neither is verified.
  - `[author call]` Restricting the firewall to the environment's outbound IPs isn't viable on Consumption without a VNet.
  - Share-level backup or snapshots are an operator option and out of scope.

**Step 5: stop the bot and wait for zero replicas.** This uses the same mechanism as the workflow drain (§4.2). (Rev 2.1) As in the workflow, poll the stop operation to a terminal 2xx answer (200, 201 or 204) before any other ARM call, check that the app is stopped, then wait `max(grace, 60) + 5` s from the moment the operation finished. `az rest` returns no response headers, so this step sends the stop and the polls with .NET's `HttpClient`, not `Invoke-WebRequest`: in PowerShell 7.4 and later, `-TimeoutSec` is only the connection timeout and doesn't bound reading the body (with PowerShell 7.6, `-TimeoutSec 3` waited 30 s on a body that stalled). Each request gets a cancellation token armed for the time left of 180 s, which covers the headers and the body. The helpers apply the same rules as the workflow's `arm_action.py` and `check_revisions.py`.

```powershell
#Requires -Version 7.2
$APP_ID = az containerapp show -g $RG -n $APP --query id -o tsv; Assert-Az "show id"
function Get-ArmUri([string]$url, [string]$header) {
  # The token goes only to https://management.azure.com on port 443, with no user info.
  $u = $null
  if (-not [Uri]::TryCreate($url, [UriKind]::Absolute, [ref]$u) -or $u.Scheme -ne "https" -or
      $u.Host -ne "management.azure.com" -or $u.Port -ne 443 -or $u.UserInfo) {
    throw "refusing to poll a $header URL outside https://management.azure.com"
  }
  return $u
}
function Test-FiniteJson([Text.Json.JsonElement]$e) {
  # NaN and Infinity aren't JSON, and JsonDocument rejects them. 1e999 is valid JSON
  # syntax, but the number is out of range and reads as infinity, so it's refused, as in CI.
  switch ($e.ValueKind) {
    "Number" { $x = 0.0; return ($e.TryGetDouble([ref]$x) -and [double]::IsFinite($x)) }
    "Object" { foreach ($p in $e.EnumerateObject()) { if (-not (Test-FiniteJson $p.Value)) { return $false } } }
    "Array" { foreach ($i in $e.EnumerateArray()) { if (-not (Test-FiniteJson $i)) { return $false } } }
  }
  return $true
}
function Get-OperationState([string]$body, [string]$header) {
  # Azure-AsyncOperation: the body must carry a string status. Location: an empty body,
  # or a JSON object without status, is the finished result. Only JSON's own whitespace
  # (space, tab, CR and LF) makes a body empty, so U+00A0 doesn't.
  if ($body -match '^[ \t\r\n]*$') {
    if ($header -eq "Location") { return "done" }
    throw "the stop operation returned an empty body"
  }
  try { $doc = [Text.Json.JsonDocument]::Parse($body) } catch { throw "the stop operation returned a body that is not JSON" }
  try {
    if (-not (Test-FiniteJson $doc.RootElement)) { throw "the stop operation returned a number out of range" }
    if ($doc.RootElement.ValueKind -ne "Object") { throw "the stop operation returned a body that is not a JSON object" }
    $s = [Text.Json.JsonElement]::new()
    if (-not $doc.RootElement.TryGetProperty("status", [ref]$s)) {
      if ($header -eq "Location") { return "done" }
      throw "the stop operation returned no status field"
    }
    if ($s.ValueKind -ne "String") { throw "the stop operation returned a status that is not text" }
    $status = $s.GetString()
    if ($status -eq "Succeeded") { return "done" }
    if ($status -in "Failed", "Canceled", "Cancelled") { throw "the stop operation ended $status" }
    return "running"
  } finally { $doc.Dispose() }
}
$TOKEN = az account get-access-token --resource https://management.azure.com/ --query accessToken -o tsv
Assert-Az "token"
$clock = [Diagnostics.Stopwatch]::StartNew()   # 180 s for the POST and the whole poll
$strict = New-Object System.Text.UTF8Encoding($false, $true)   # invalid UTF-8 throws instead of becoming U+FFFD
function Send-Arm([System.Net.Http.HttpMethod]$method, [Uri]$uri) {
  # The token cancels the whole request, body included, when the 180 s run out.
  $rem = 180 - $clock.Elapsed.TotalSeconds
  if ($rem -le 0) { throw "the stop operation did not finish within 180 s" }
  $cts = [System.Threading.CancellationTokenSource]::new()
  $cts.CancelAfter([TimeSpan]::FromSeconds($rem))
  $req = [System.Net.Http.HttpRequestMessage]::new($method, $uri)
  try {
    $req.Headers.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new("Bearer", $TOKEN)
    $resp = $http.SendAsync($req, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead, $cts.Token).GetAwaiter().GetResult()
    try {
      $bytes = $resp.Content.ReadAsByteArrayAsync($cts.Token).GetAwaiter().GetResult()
      $found = @{}
      foreach ($name in "Azure-AsyncOperation", "Location") {
        $values = $null
        if ($resp.Headers.TryGetValues($name, [ref]$values)) { $found[$name] = @($values | Where-Object { $_ })[0] }
      }
      return [pscustomobject]@{ Status = [int]$resp.StatusCode; Headers = $found; Bytes = $bytes }
    } finally { $resp.Dispose() }
  } catch {
    if ($cts.IsCancellationRequested) { throw "the stop operation did not finish within 180 s" }
    throw
  } finally { $req.Dispose(); $cts.Dispose() }
}
$http = $null
try {
  # ReadAsByteArrayAsync with a token needs .NET 5 or later. #Requires only covers a saved .ps1;
  # pasted into a console it's a comment, but this check runs in the same statement as the POST.
  if ($PSVersionTable.PSVersion -lt [version]"7.2") { throw "step 5 needs PowerShell 7.2 or later" }
  $handler = [System.Net.Http.HttpClientHandler]::new()
  $handler.AllowAutoRedirect = $false   # a redirect is an error, never followed
  $http = [System.Net.Http.HttpClient]::new($handler)
  $http.Timeout = [System.Threading.Timeout]::InfiniteTimeSpan   # each request has its own deadline
  $r = Send-Arm ([System.Net.Http.HttpMethod]::Post) "https://management.azure.com$APP_ID/stop?api-version=2025-01-01"
  if ($r.Status -eq 202) {
    $op = $null; $kind = $null
    foreach ($header in "Azure-AsyncOperation", "Location") {
      if ($r.Headers[$header]) { $op = Get-ArmUri $r.Headers[$header] $header; $kind = $header; break }
    }
    if (-not $op) { throw "stop returned 202 with no operation URL" }
    do {
      if ($clock.Elapsed.TotalSeconds + 5 -gt 180) { throw "the stop operation did not finish within 180 s" }
      Start-Sleep -Seconds 5
      $p = Send-Arm ([System.Net.Http.HttpMethod]::Get) $op
      $state = "running"
      if ($p.Status -in 200, 201, 204) {
        try { $body = $strict.GetString($p.Bytes) } catch { throw "the stop operation returned a body that is not UTF-8" }
        $state = Get-OperationState $body $kind
      } elseif ($p.Status -ne 202) { throw "polling the stop operation returned HTTP $($p.Status)" }
    } until ($state -eq "done")
  } elseif ($r.Status -notin 200, 204) { throw "stop returned HTTP $($r.Status)" }
  # An answer that arrives when the 180 s are over doesn't count.
  if ($clock.Elapsed.TotalSeconds -ge 180) { throw "the stop operation did not finish within 180 s" }
} finally {
  if ($http) { $http.Dispose() }
  Remove-Variable TOKEN, http, handler -ErrorAction SilentlyContinue
}
$stopped = [Diagnostics.Stopwatch]::StartNew()   # the grace period counts from here
$live = az rest --method get --url "https://management.azure.com$APP_ID`?api-version=2025-01-01" `
  --query "{runningStatus: properties.runningStatus, grace: properties.template.terminationGracePeriodSeconds}" -o json
Assert-Az "show runningStatus"
$live = $live | ConvertFrom-Json
if ($live.runningStatus -ne "Stopped") { throw "runningStatus is not Stopped" }
$liveGrace = if ($null -eq $live.grace) { 30 } else { [int]$live.grace }   # ACA's default is 30 s
$revisions = az containerapp revision list -g $RG -n $APP --all `
  --query "[].{name: name, active: properties.active, replicas: properties.replicas}" -o json
Assert-Az "revision list"
$revisions = @($revisions | ConvertFrom-Json)
if ($revisions.Count -eq 0) { throw "no revision is listed" }
foreach ($rev in $revisions) {
  if ($rev.active -isnot [bool]) { throw "revision $($rev.name) does not report whether it is active" }
  if ($null -eq $rev.replicas -and -not $rev.active) { continue }   # as check_revisions.py allows
  if (($rev.replicas -isnot [long] -and $rev.replicas -isnot [int]) -or $rev.replicas -ne 0) {
    throw "revision $($rev.name) does not report 0 replicas"
  }
}
$left = [math]::Max($liveGrace, 60) + 5 - $stopped.Elapsed.TotalSeconds
if ($left -gt 0) { Start-Sleep -Seconds ([math]::Ceiling($left)) }
```

- (Rev 2.1) **Wait at least `max(grace, 60) + 5` s after the stop operation finished before step 6** (65 s unless the live grace is longer; the snippet ends with this wait). The live app may still have ACA's 30 s default, and step 6 sets 60 s, so the wait covers whichever is longer. Azure reports `Stopped` with 0 replicas about 1 s after the stop, before the old process has exited and before the stop operation has finished (rehearsal, Revision 2.1 addendum). An ARM call made while the operation runs fails with 409 `ContainerAppOperationInProgress`.
- (Rev 2.1) **Every failure throws**, and `$ErrorActionPreference = "Stop"` ends the runbook before step 6:
  - PowerShell older than 7.2, before the POST is sent: `ReadAsByteArrayAsync(CancellationToken)` needs .NET 5 or later, and on PowerShell 7.0 its call would fail only after the stop had gone out;
  - an operation URL that isn't `https://management.azure.com` on port 443 with no user info is refused before the token is sent to it;
  - a 409 or any other error status, a 3xx (a redirect isn't followed), a 202 with no operation URL, or an operation that ends `Failed` or `Canceled`;
  - an operation body that breaks the `arm_action.py` rules for its header: on `Azure-AsyncOperation`, a terminal 2xx needs a JSON object with a string `status`, so `{}` and `{"status": null}` throw; on `Location`, an empty body or a JSON object without `status` is done, but a `status` that isn't a string throws. On both, the body must be strict UTF-8 with no byte order mark, and only space, tab, CR and LF make it empty (U+00A0 doesn't), as in CI. `NaN` and `Infinity` aren't JSON, and `1e999` is a JSON number out of range: each makes the body invalid on both;
  - no terminal 2xx within 180 s of the POST. Each request, body included, is cancelled when the 180 s run out, and an answer that arrives at or after 180 s doesn't count;
  - a failed `az` query, a `runningStatus` other than `Stopped`, or a revision that doesn't report 0 replicas. An inactive revision may report `null`, as in `check_revisions.py`.

  If step 5 throws, don't go on to step 6. Find the cause, then run step 5 again: a `stop` on a stopped app is accepted (rehearsal).

**Step 6: add the volume, the mount and the grace period while the app is stopped.** This is a controlled YAML update with secure handling of the temporary file.

```powershell
$dir = Join-Path $env:LOCALAPPDATA ("ravebot-p4-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $dir | Out-Null
try {
  icacls $dir /inheritance:r /grant:r "$($env:USERNAME):(OI)(CI)F" | Out-Null; Assert-Az "icacls"   # owner-only ACL
  $yaml = Join-Path $dir "app.yaml"
  $before = az containerapp show -g $RG -n $APP --query "{registries: properties.configuration.registries[].{server: server, username: username, identity: identity, passwordSecretRef: passwordSecretRef}, secretNames: properties.configuration.secrets[].name}" -o json
  Assert-Az "show registries"
  az containerapp show -g $RG -n $APP -o yaml --only-show-errors | Set-Content -LiteralPath $yaml -Encoding utf8NoBOM
  Assert-Az "show yaml"
  # Edit $yaml in a local editor (below), save, then:
  az containerapp update -g $RG -n $APP --yaml $yaml --output none --only-show-errors; Assert-Az "update --yaml"
  $after = az containerapp show -g $RG -n $APP --query "{registries: properties.configuration.registries[].{server: server, username: username, identity: identity, passwordSecretRef: passwordSecretRef}, secretNames: properties.configuration.secrets[].name}" -o json
  Assert-Az "show registries (after)"
  if (($before | ConvertFrom-Json | ConvertTo-Json -Depth 5) -ne ($after | ConvertFrom-Json | ConvertTo-Json -Depth 5)) { throw "registry or secret references changed" }
} finally {
  Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
}
```

- **Treat the exported YAML as a secret.** It holds all 11 literal environment values, including `BOT_TOKEN`.
  - It lives only in the owner-only directory and is removed in `finally`.
  - Never `Write-Output`, `Get-Content` or paste it, and don't run `Start-Transcript`.
  - The before/after comparison prints nothing unless it throws. It covers non-secret fields only: the registry `server`, `username`, `identity`, the `passwordSecretRef` name, and the secret *names*.
- **Edit only these parts of the file:**
  - `properties.template.volumes`: add one entry.
    ```yaml
    - name: data
      storageType: AzureFile
      storageName: ravebot-data
      mountOptions: "uid=10001,gid=10001,dir_mode=0700,file_mode=0600"
    ```
    - There's no `nobrl`, so byte-range locks stay with the server.
    - There's no `cache=` option, so the CIFS default (`strict`) applies.
    - There's no `mfsymlinks`.
    - The numbers match the pinned `appuser` (§7.2). The image's `chown` doesn't apply to an SMB mount (recon).
  - The `ravebot` container's `volumeMounts`:
    ```yaml
    - volumeName: data
      mountPath: /home/appuser/data
    ```
  - `properties.template.terminationGracePeriodSeconds: 60` (user decision). In the ACA schema this is `Template.terminationGracePeriodSeconds`, an int64 that defaults to 30. It gives the stopping replica time to finish `Application.shutdown()` and `flush()`.
- **Limits of the CLI route:**
  - In CLI 2.83.0, `--yaml` ignores the other update flags (recon).
  - The CLI re-populates the secret values internally on update (`custom.py:184-246`, recon). The comparison above checks the result.
- **If the update fails or the comparison throws, stop.** Add the volume and mount through the Azure Portal instead: Container App → Volumes, then Containers → Volume mounts. The Portal creates the same template fields without exporting secrets. If the Portal can't set the grace period, leave it at 30 s and record that in the PR.
- **A new revision of the old image.** This update creates one while the app is stopped. The rehearsal (§4.2) must have shown that it **stays stopped**.
- **Verify, without printing secrets:**
  - the JSON guard from §4.3, run locally;
  - `az containerapp revision list -g $RG -n $APP --all --query "[].{name:name,active:properties.active,replicas:properties.replicas}" -o table`.

**Step 7: merge the Phase 4 PR.** No other merge to `main` may happen until the deploy finishes.
- After `Test and Lint` passes, the automatic deploy runs:
  1. the guard (it passes now);
  2. the drain. (Rev 2.1) It stops the app again, which Azure accepts, so the start in item 4 waits `grace + 5` s from a known stop time;
  3. the image update with `PERSISTENCE_PATH` and `PERSISTENCE_REQUIRE_MOUNT=1`;
  4. the start;
  5. the post-deploy verification.
- The bot is down from step 5 until the start, roughly CI duration plus 1–2 minutes. Telegram queues the updates sent meanwhile (§5.3).

**Step 8: after the deploy.** Run §9.4, then do the admin follow-ups from step 0.

**If step 7 fails:**
- **Recovery start.** The workflow's recovery step (§4.3) starts the latest revision. If the image update hadn't happened, that's the old image with the mount, which ignores it and uses its ephemeral pickle as before. Otherwise, fix forward with a new commit.
- **Recovery start failed too.** If the bot is still stopped, the operator runs the start command from §4.2 or starts the app in the Portal. (Rev 2.1) The recovery step prints these steps and fails the run whenever it can't confirm a healthy replica.

**Rollback caveat.**
- Rolling back to a pre-Phase-4 image means going back to the old code, which doesn't read or write the shared JSON.
- On roll-forward, the bot loads the last Phase 4 state. Work done during the rollback isn't in it:
  - a `#whois` or `/guestlist` handled while rolled back;
  - a `/set` changed while rolled back;
  - a new announcement pinned while rolled back.
- So entries can be stale. Before rolling forward, ask the admin to review pending onboarding with `/guestlist`.
- Use stop, update, start for rollbacks too, never a running edit (§4.2).

The operator records the storage account name in the PR description. It isn't a secret, but it isn't committed to code, and nothing in the workflow depends on it.

### 4.2 Cross-revision safety: the CI drain (user decision)

**The problem (recon).**
- Single revision mode starts the new revision, waits until it's "ready", then deactivates the old one. With no ingress and no probes, "ready" effectively means "the container started".
- During the overlap, both revisions poll (409s) and both write.
- Worse, the old revision's shutdown runs `update_persistence()` and `flush()` (`_application.py:551-552`) **after** the new revision has loaded. The new revision later overwrites that final flush with its own, older view. So the old revision's last changes are lost.
- Atomic `os.replace` prevents torn files, not lost updates.

**Decision.** The deploy workflow makes sure no replica is running before the new image starts:
1. **Stop** the app (ARM action).
2. **Wait** until it reports `Stopped` with zero replicas. This is bounded, and the deploy fails closed before touching the image.
3. **Update** the image and environment.
4. **Start** the app with one replica.
5. **Recover** with a start if anything fails after step 1.

(Rev 2.1) The rehearsal showed that step 2 alone doesn't prove the old process has exited. So the workflow also polls each ARM operation to completion, and before step 4 it always waits until `grace + 5` s have passed since the stop operation finished, timed on the runner's monotonic clock (Revision 2.1 addendum).

There is no lease, no lock file and no probe.

**Why the ARM stop/start actions** `[author call]`:
- **Scaling to zero doesn't work.**
  - `--max-replicas 0` is invalid, because ACA requires `maxReplicas` ≥ 1.
  - Scale settings are **revision-scope**: changing `min`/`max` creates a new revision, which starts before the old one deactivates. That's the same overlap.
  - `--min-replicas 0` alone gives no guarantee about when the old replica stops.
- **There's no `az containerapp stop/start` command** in CLI 2.83.0. `az containerapp --help` lists neither, checked locally for this revision. The ARM actions exist:
  - `POST https://management.azure.com{appId}/stop?api-version=2025-01-01`;
  - `POST .../start?api-version=2025-01-01`.

  Both return 200, or 202 as a long-running operation. `az rest` doesn't poll long-running operations, so the workflow polls state itself. The `GET` in `2025-01-01` includes `properties.runningStatus`. (Rev 2.1) Both returned 202 in the rehearsal, and the workflow polls the operation URL from the 202's headers until it finishes.
- **No overlap is possible.** Stop is app-level, and the image update happens while nothing runs. Start then runs only the latest revision.

**Unverified until rehearsed.** These are platform behaviours that no document read for this spec states explicitly. (Rev 2.1) The 2026-12-15 rehearsal confirmed 1–5 and measured 6; see the Revision 2.1 addendum.
1. `stop` sends SIGTERM to the replica and honours `terminationGracePeriodSeconds` before SIGKILL.
2. An image update (PATCH) while the app is stopped creates the new revision **without starting it**.
3. `start` runs exactly one replica of the **latest** revision, and none of the older ones.
4. `stop` on a stopped app, and `start` on a running app, are harmless.
5. `revision list --all` reports `properties.replicas` as `0` (not `null`) for a drained revision.
6. How long a stop and a start take.

**Mandatory rehearsal (Owner, before cutover step 5).**
- Run it on a throwaway app, `ravebot-drain-test`, in `ravebot-env`.
- The app has no ingress, min = max = 1, and no secrets, so plain YAML handling is fine.
- Image: `docker.io/library/python:3.11-slim`. Any image with Python 3 works.
- Command: `python`, with args `-u -c`, then a script that:
  1. logs `start <CONTAINER_APP_REVISION>` and `alive` every 5 s;
  2. on SIGTERM, logs `sigterm`;
  3. sleeps 20 s;
  4. logs `drained`;
  5. exits 0.

Steps:
1. Create the app, then set `terminationGracePeriodSeconds: 60` through YAML. Confirm it runs one replica.
2. POST `stop` and poll every 2 s. Record:
   - the time until `runningStatus == Stopped`;
   - `properties.replicas` on every revision;
   - the console log (`az containerapp logs show -g ravebot-rg -n ravebot-drain-test --type console --tail 50`), which must show `sigterm` and then `drained`. That proves the grace period is honoured.
3. While stopped, run `az containerapp update --image <same image> --min-replicas 1 --max-replicas 1 --set-env-vars REHEARSAL=2`. Confirm:
   - a new revision exists;
   - `runningStatus` stays `Stopped`;
   - no revision reports replicas > 0 over 60 s of polling.
4. POST `start` and poll every 2 s. Confirm:
   - only the newest revision ever reports replicas > 0, and exactly 1;
   - the log shows `start <newest revision>`.
5. POST `start` again, then `stop` twice. Record the responses (idempotency).
6. Delete the app with `az containerapp delete -g ravebot-rg -n ravebot-drain-test --yes`.
7. Record every observation in the PR.

**If the rehearsal fails:**
- **Expectation 2 fails** (an update while stopped starts the app):
  - Try single-mode `az containerapp revision deactivate` of the old revision in place of `stop` (unverified). Rehearse it the same way.
- **Both fail:**
  - Don't merge the drain. Report to the orchestrator and the user.
  - The remaining option is to accept ACA's built-in brief overlap. That's the status quo. Atomic writes keep the file whole, but the old revision's last changes (up to one `update_interval`) and a few seconds of 409s can be lost on each deploy.
  - **Never reintroduce the lease.**

**Downtime per deploy.** It's the drain, plus the image update, plus the start:
- the drain is usually seconds, because PTB shuts down quickly, and at most the 60 s grace;
- the image update takes about 10–30 s;
- the start takes about 15–60 s, including the image pull.

That's roughly 0.5–2 minutes, to be measured in the rehearsal. Telegram queues updates sent meanwhile (§5.3).

(Rev 2.1) With the fixed `grace + 5` s wait, the time from the stop to the start is always at least `grace + 5` s (65 s with the 60 s grace), and the image update runs within it. The start took about 1–9 s in the rehearsal, so a deploy keeps the bot down for about 1–2 minutes.

**Scope: what the drain covers.**

| Event | Covered | What happens |
|---|---|---|
| CI deploy (`azure-deploy.yml`, every path) | **Yes** | No overlap: one poller and one writer. The old process's final flush is the state the new one loads |
| Portal edit or hand-run `az containerapp update` on a running app | No | ACA's own overlap: brief 409s. The old revision's final changes can be overwritten, but the file stays whole. **Operators use stop → edit → start** (§4.1 step 6 pattern) |
| Platform-initiated replica move | No | Usually a plain restart. If ACA overlaps replicas, the same as above |
| Container crash or restart in place | No overlap | State as of the last successful write (§3.2) |
| Stop exceeds the grace period (SIGKILL) | n/a | Changes since the last successful write are lost. The new replica starts only after the old one is gone |

**Rejected options:**

| Option | Why it's rejected |
|---|---|
| **Lease file with fencing on the share** (Revision 1's `apps/bot/lease.py`) | SMB has no atomic check-then-write across hosts, so a token read followed by `os.replace` can't fence a stale writer. A rename isn't a fencing token. A matching hostname doesn't prove the old process is dead. CIFS directory `fsync` can return 0 without flushing. A delayed renewal can restore an obsolete token (fact-check). User decision: drop it |
| Scale to `--min-replicas 0 --max-replicas 0` | `maxReplicas` must be ≥ 1, and scale changes are revision-scope, so they overlap |
| Multiple revision mode with manual traffic switching | No ingress means traffic weights don't apply. Any Portal edit can leave two active pollers |
| Generation-checked writes (compare-and-swap) on their own | Stops some stale writes, but not 409s, and still needs a lock on SMB |
| Process-local locks | They don't cross processes (recon) |
| A readiness probe gated on the old replica stopping | Deadlock: ACA waits for the new replica to be ready before stopping the old. Also, probes are HTTP/TCP only and ingress is disabled |

### 4.3 `.github/workflows/azure-deploy.yml` changes

All new steps run in the `deploy` job, after Azure login (`:179-183`).
- **Conditions.** Each step uses the same `if:` as Deploy (`:384-386`), except Recovery, which has its own (step 7).
- **Shell.** Each `run:` starts with `set -euo pipefail`, because the default `bash -e` doesn't set `pipefail`.
- **Output.** Every `az` call uses `--only-show-errors`. Every query projects only non-secret fields, and nothing prints `show` without `--query`.
- **Job order:**
  1. Validate;
  2. build;
  3. re-check main (`:367-381`);
  4. **guard**;
  5. **drain**;
  6. deploy;
  7. **start**;
  8. **verify**;
  9. Promote and Release (`:408-451`, unchanged, and skipped on failure);
  10. **recovery** (only on failure or cancellation).

1. **Validate** (`:157-175`): reject `ANNOUNCEMENT_CHAT_ID=0`, matching `settings.py` (§6.2).
   ```python
   for name in integer_values:
       try:
           value = int(os.environ[name])
       except ValueError:
           print(f"::error::{name} must be an integer")
           failed = True
           continue
       if name == "ANNOUNCEMENT_CHAT_ID" and value == 0:
           print("::error::ANNOUNCEMENT_CHAT_ID must be a non-zero chat ID")
           failed = True
   ```
   (Rev 2.1) It also requires `ANNOUNCEMENT_INTERVAL_SECONDS >= 1` and `ANNOUNCEMENT_FIRST_RUN_SECONDS >= 0`, printing `::error::{name} must be an integer >= {minimum}` as `settings.py` does.
2. **New step "Verify state volume is configured"** (read-only), before the drain. It writes a checker once to `$RUNNER_TEMP/check_state_volume.py`, then pipes a filtered JSON projection into it:
   ```bash
   az containerapp show -g "$RESOURCE_GROUP" -n "$CONTAINER_APP_NAME" --only-show-errors -o json \
     --query "{volumes: properties.template.volumes[?name=='data'], mounts: properties.template.containers[?name=='${CONTAINER_APP_NAME}'] | [0].volumeMounts[?volumeName=='data']}" \
     | python3 "$RUNNER_TEMP/check_state_volume.py"
   ```
   The checker loads the document with `json.load(sys.stdin)`; there's no TSV parsing. With `-o tsv`, `knack` prints a 3-element list as 3 lines, not one row. It fails with `::error::` lines and exit code 1 unless all of these hold:
   - **Volume.** Exactly one `data` volume, with `storageType == "AzureFile"` and `storageName == "ravebot-data"`.
   - **Mount options.** `mountOptions`, split on `,` with whitespace trimmed, equals **exactly** `{"uid=10001", "gid=10001", "dir_mode=0700", "file_mode=0600"}`, with no duplicates. That rejects `nobrl`, conflicting modes and extra options.
   - **Mount.** Exactly one mount, with `mountPath == "/home/appuser/data"`, no `subPath`, and (Rev 2.1) `readOnly` absent, `null` or the JSON literal `false`. The check is by identity, so `0` or `0.0`, which equal `False` in Python, fail it.

   On failure it prints `::error::Run the one-time provisioning in docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md §4.1`.
   - The projection holds no secrets.
   - Purpose: Phase 4 code with `PERSISTENCE_REQUIRE_MOUNT=1` would refuse to start without the mount anyway (§3.6). The guard fails before the drain, so the bot is never stopped for a deploy that can't succeed.
   - Until the provisioning is done, this guard intentionally blocks every deploy from `main`. The Phase 4 PR is merged only at cutover step 7.
3. **New step "Drain the running replica"** (`id: drain`):
   ```bash
   APP_ID="$(az containerapp show -g "$RESOURCE_GROUP" -n "$CONTAINER_APP_NAME" --query id -o tsv --only-show-errors)"
   echo "app_id=${APP_ID}" >> "$GITHUB_OUTPUT"           # a resource ID, not a secret
   ARM="https://management.azure.com${APP_ID}"; API="api-version=2025-01-01"
   status="$(az rest --method get --url "${ARM}?${API}" --query properties.runningStatus -o tsv --only-show-errors)"
   echo "stopped=true" >> "$GITHUB_OUTPUT"               # set first: a POST that errors may still have stopped the app
   if [ "$status" != "Stopped" ]; then
     az rest --method post --url "${ARM}/stop?${API}" --only-show-errors --output none
   fi
   deadline=$((SECONDS + 180))
   until drained; do                                     # drained(): see below
     if [ "$SECONDS" -ge "$deadline" ]; then
       echo "::error::The app did not drain within 180 s; the image was not updated"; exit 1
     fi
     sleep 5
   done
   ```
   `drained` succeeds only when both of these hold:
   - `runningStatus` is `Stopped`.
   - `az containerapp revision list -g ... -n ... --all -o json --query "[].{active: properties.active, replicas: properties.replicas}"`, checked by an inline `python3` and `json.load`, shows that:
     - no revision reports an integer `replicas > 0`;
     - every revision with `active == true` reports integer `replicas == 0`.

     `null` on an active revision counts as "not yet".

   **Drain timeout.** `[author call]` It's 180 s: the 60 s grace period plus platform overhead. The brief suggested about 90 s.
   - A timeout fails the job **before** the image update.
   - Recovery (step 7) then starts the previous revision again.

   (Rev 2.1) The built step differs from the sketch above:
   - It always sends `stop`, even when `runningStatus` is already `Stopped`, so the grace period counts from a known time.
   - `arm_action.py` sends the POST and polls the operation URL until the operation finishes (Revision 2.1 addendum). The step then records `stop_mono`, the runner's monotonic uptime from `/proc/uptime`, with `clock.py now`. If the clock is unreadable, it prints a `::warning::` and records no mark, so the start waits the full `grace + 5` s.
   - It outputs `grace`, read from `properties.template.terminationGracePeriodSeconds` with 60 when it isn't set, for the start and recovery steps.
4. **Deploy** (`:383-406`), changed:
   ```bash
   az containerapp update \
     --only-show-errors \
     --resource-group "${RESOURCE_GROUP}" \
     --name "${CONTAINER_APP_NAME}" \
     --image "${IMAGE_REF}" \
     --min-replicas 1 --max-replicas 1 \
     --set-env-vars \
       ANNOUNCEMENT_CHAT_ID="${ANNOUNCEMENT_CHAT_ID}" \
       ANNOUNCEMENT_INTERVAL_SECONDS="${ANNOUNCEMENT_INTERVAL_SECONDS}" \
       ANNOUNCEMENT_FIRST_RUN_SECONDS="${ANNOUNCEMENT_FIRST_RUN_SECONDS}" \
       PERSISTENCE_PATH="/home/appuser/data/bot_state.json" \
       PERSISTENCE_REQUIRE_MOUNT="1" \
     --output none
   ```
   - In CLI 2.83.0, `update --help` accepts `--image`, `--min-replicas`, `--max-replicas` and `--set-env-vars` together. Only `--yaml` excludes other flags.
   - The update is a single GET → modify → PATCH (`custom.py`, recon), so it creates one revision, and it preserves `template.volumes`.
   - `PERSISTENCE_PATH` is hard-coded, not a repo variable, because it must match the mount the guard checked.
   - `[author call]` `HEALTHCHECK_FILE` isn't set; the default `/tmp/ravebot-heartbeat` is right in the image (§7.3).
5. **New step "Start the app"** (`id: start`):
   - POST `${ARM}/start?${API}`.
   - Read `latestRevisionName`.
   - Poll every 5 s, for up to 300 s, until:
     - `runningStatus == Running`;
     - the latest revision reports `replicas == 1`;
     - no other revision reports replicas > 0.
   - Fail early if the latest revision's `properties.runningState` is `Failed`.
   - On success, `echo "started=true" >> "$GITHUB_OUTPUT"`.
   - (Rev 2.1) Before the POST, `clock.py wait` waits until `grace + 5` s have passed since the stop operation finished, on the monotonic clock. Without a usable `stop_mono` it waits the full `grace + 5` s. The POST's operation is polled to completion. "Running" also requires the latest revision's `runningState` to be `Running` or `RunningAtMaxScale`, and `ActivationFailed` fails early like `Failed`.
6. **New step "Verify state volume after deploy".** It re-runs the step 2 checker, then a second projection filtered by name:
   ```bash
   az containerapp show -g "$RESOURCE_GROUP" -n "$CONTAINER_APP_NAME" --only-show-errors -o json \
     --query "{env: properties.template.containers[?name=='${CONTAINER_APP_NAME}'] | [0].env[?name=='PERSISTENCE_PATH' || name=='PERSISTENCE_REQUIRE_MOUNT'].{name: name, value: value}, grace: properties.template.terminationGracePeriodSeconds}"
   ```
   It's piped into `python3`. Fail unless `PERSISTENCE_PATH == "/home/appuser/data/bot_state.json"` and `PERSISTENCE_REQUIRE_MOUNT == "1"`.
   - Only these two non-secret values are ever read, and no other environment value is fetched.
   - If `grace != 60`, emit `::warning::`.
   - This step runs after the start, so a failure here doesn't stop the bot. It blocks promotion and release; fix forward.
7. **New step "Recover a stopped app"**:
   - Its `if:` is `(failure() || cancelled()) && steps.drain.outputs.stopped == 'true' && steps.start.outputs.started != 'true'`.
   - It prints `::error::Deploy failed after the app was stopped; starting the latest revision`.
   - It POSTs `start` using `steps.drain.outputs.app_id`, then polls for up to 180 s (best effort).
   - It finishes with one summary line giving the final `runningStatus` and `latestRevisionName`.
   - If the image update didn't happen, the latest revision is the previous one, so the bot returns to the old version. Otherwise it runs the new image.
   - If the start POST itself fails, it prints `::error::The bot is STOPPED. Start it: az rest --method post --url "https://management.azure.com<app id>/start?api-version=2025-01-01" (or Portal → Start)`.
   - The job still fails, so promotion and release are skipped.
   - (Rev 2.1) It waits out `grace + 5` s from the stop as the start step does, and if `clock.py` fails it sleeps the full `grace + 5` s. It polls the start operation. The 180 s check is no longer best effort, and its deadline is on the monotonic clock, with bash `SECONDS` as the fallback, so slow `az` calls can't stretch it. Each `az` call in the check runs under `timeout` with the whole seconds left of the budget, so a hung call can't outlast it, and a healthy result counts only if budget is still left after it arrives. It needs app-level `Running` and a healthy latest revision, as in step 5. If it can't confirm them, it prints the manual steps and exits 1. Those steps are: start the app if it's stopped; otherwise push a revert or a fix to `main` as a new commit, so the workflow deploys the new `main` tip, or stop the app, update its image and start it by hand.
8. **CI permissions.**
   - The identity needs `Microsoft.App/containerApps/read`, `write`, `stop/action` and `start/action`, plus `revisions/read`. `Contributor` at the resource group covers all of them.
   - No storage rights are needed in CI.
   - §9.3 confirms that the workflow identity holds such a role.

## 5. Section C: PTB 22 upgrade, dependency split and Dependabot alerts

### 5.1 `apps/bot/requirements.txt` (runtime only)

```text
python-telegram-bot[job-queue]==22.6
requests==2.33.0
urllib3==2.8.0
python-dotenv==1.2.4
beautifulsoup4==4.12.3
python-dateutil==2.9.0.post0
```

| Pin | Why |
|---|---|
| `python-telegram-bot[job-queue]==22.6` `[author call]` | The only 22.x whose source was read for this design, and the existing 966 tests passed with it (local recon). 22.x needs Python ≥ 3.10. Its `job-queue` extra brings `APScheduler>=3.10.4,<3.12`, and it depends on `httpx>=0.27,<0.29` (recon). 22.8, the latest available via the proxy, is left for a routine bump after Phase 4 lands |
| `requests==2.33.0` | Unchanged: the hardened Phase 3 transport (§1.5) |
| `urllib3==2.8.0` | Now pinned explicitly (it's transitive today). CI run 49039173248 already resolved `urllib3-2.8.0` on Python 3.11.18 under `requests==2.33.0`. Satisfies `>=2.6,<3` |
| `python-dotenv==1.2.4` | Closes alert #4 (`<1.2.2`). `dotenv_values()` is the only API used (`settings.py`), and its contract is stable |
| `beautifulsoup4==4.12.3` | Unchanged (no alert) |
| `python-dateutil==2.9.0.post0` | A packaging bugfix post-release of 2.9.0: it corrects the generated `_version.py`, so the installed package reports its version correctly. No API change; stays on 2.x |

- `httpx` stays transitive through PTB. App code doesn't import it.
- **The builder confirms the resolve** with a clean Python 3.11 environment, through the proxy where needed, with no install on the author's machine (§1.5). CI's `pip install` is the binding check.

### 5.2 Dev and test requirements layout `[author call]`

`apps/bot/requirements-dev.txt` (new):

```text
-r requirements.txt
pytest==9.0.3
pytest-asyncio==1.3.0
pytest-mock==3.15.1
flake8==7.5.0
black==26.12.0
```

- **Versions.**
  - `pytest==9.0.3` closes alert #3 (`<9.0.3`).
  - `pytest-asyncio` 1.3.0 is the version the recon ran with.
  - `flake8` and `black` are pinned so the CI lint result is reproducible. They're unpinned today (`test.yml:33`).
- **If `black==26.12.0` reformats existing files**, the builder commits that as a separate formatting-only commit in the same PR. The recon ran `black --check` with py311/88 against current `main` and it passed. The exact version still needs CI confirmation.

Root `requirements-dev.txt` (replacing the ruff-based content):

```text
-r apps/bot/requirements-dev.txt
mypy>=1.8.0,<2.0.0
pre-commit>=3.5.0,<5.0.0
types-requests>=2.31.0
types-python-dateutil>=2.8.0
```

- **One install.** pip resolves nested `-r` paths relative to the including file, so one install from the repo root gives runtime, test, lint and tooling packages.
- **Why this layout:**
  - the Dockerfile copies `apps/bot` only (`COPY requirements.txt .`, `Dockerfile:9`);
  - CI's bot jobs work in `apps/bot`;
  - Dependabot's pip ecosystem picks up both files from the default branch with no config;
  - `.dockerignore` keeps `requirements-dev.txt` out of the image.
- **`pytest.ini` needs no change.** `asyncio_mode = auto` (`pytest.ini:6`) works with 1.3.0. Add `asyncio_default_fixture_loop_scope = function` only if pytest-asyncio warns in CI.

### 5.3 PTB 20.6 → 22.6 behaviour handled in code

The new call (in `run()`, §7.1):

```python
application.run_polling(
    drop_pending_updates=False,
    bootstrap_retries=-1,
    allowed_updates=Update.ALL_TYPES,
)
```

| Change | Handling |
|---|---|
| `run_polling(bootstrap_retries=...)`: the default became **`0`** in 21.11 (`_application.py:746`), down from `-1` in 20.6 | **Pass `-1`** explicitly. In 22.6 it governs two retry loops, both through `network_retry_loop` (`telegram/ext/_utils/networkloop.py:156-200`): `Application.initialize()` (`_bootstrap_initialize`, `_application.py:1013-1019`, which includes `get_me` and the persistence load) and the updater's polling bootstrap (`delete_webhook`). Startup network blips no longer crash-loop the container. See the retry behaviour below the table |
| `drop_pending_updates=True` (`main.py:1152`) | **Change to `False`** (user decision). The CI drain stops the bot for roughly 0.5–2 minutes (§4.2). Dropping the backlog would discard `new_chat_members` joins, which start onboarding, and `#whois` replies, which complete it. See the backlog behaviour below the table |
| `allowed_updates=Update.ALL_TYPES` | Unchanged. 22.6 has 23 types, and unhandled types are ignored (recon). Narrowing is a non-goal |
| `ApplicationBuilder().token().persistence().build()` | Compatible. Use the builder methods `.post_init(cb)` and `.post_shutdown(cb)` (§7.1) instead of assigning the attribute (`main.py:1149`) |
| `JobQueue.run_once`, `run_repeating`, `get_jobs_by_name`, `job_kwargs` | Signatures unchanged (recon); already used in `onboarding.py` and `main.py`. `job_kwargs` is passed to APScheduler's `add_job`. So `{"misfire_grace_time": None}` (§3.8) means "run however late", per APScheduler 3.11.2 |
| `Application.mark_data_for_update_persistence(chat_ids=..., user_ids=...)` | Unchanged; used at `main.py:823` |
| `ChatMemberUpdated` | Keeps its arguments and adds an optional `via_join_request` (21.2). Onboarding uses status-message filters (recon) |
| `disable_web_page_preview=` on `send_message` and `edit_message_text` (`onboarding.py:699`, `:808`) | Still accepted. `parse_lpo_and_dwpp` (`telegram/_utils/argumentparsing.py:83-98`) converts it silently |
| `run_polling` dropped its `*_timeout` kwargs | Not used by ravebot (recon) |
| `stop_signals` | Default `SIGINT`/`SIGTERM`/`SIGABRT` on non-Windows (`_application.py:1038-1044`). The SIGTERM from the drain triggers a graceful shutdown, which ends with `update_persistence()` and `flush()` (`:551-552`) |

**Retry behaviour of `network_retry_loop`:**
- `RetryAfter` waits the server-specified time plus 0.5 s.
- `TimedOut` retries immediately.
- Other `TelegramError`s back off 1 s, growing ×1.5 up to 30 s.
- `InvalidToken` aborts.
- Non-Telegram exceptions aren't caught, so they propagate. That includes `PersistenceLoadError`, raised by the persistence load inside `initialize()` (§3.6), which is intended.
  - `Application.initialize()` sets `_initialized = True` only at its end (`_application.py:510`).
  - So when the load fails, `run_polling`'s `finally` calls `shutdown()` (`:1079`), which returns early (`:539-541`) without `update_persistence()` or `flush()`. **An unreadable state file is never overwritten.**
  - `post_shutdown` still runs (`:1080-1081`). Then the exception leaves `run_polling`.

**What happens to the backlog:**
- **Joins, leaves and `#whois` are processed late but normally.**
  - Telegram delivers each backlog update once; nothing is replayed twice.
  - A late-processed join stamps `joined_at` when the bot processes it, not when the member joined. So the member's window starts slightly later, never earlier.
  - A `#whois` is matched against the stored entry, as it would be live.
  - A leave cancels the member's jobs.
- **Commands older than 60 s are ignored** by `is_old_command` (`handler_utils.py:40-46`), so a stale `/createevent` doesn't run late.
- **Duplicate-confirmation buttons** are token-bound with a 900 s TTL (`main.py:114`).
- **Longer outages.** Telegram keeps unconfirmed updates for up to 24 hours. After a longer outage, joins and `#whois` replay, and old commands are ignored. Beyond 24 hours, updates are lost. A join lost that way never enrols the member, and that's accepted.
- **Updates in flight at a SIGKILL.**
  - `Updater` confirms an offset as soon as updates are fetched and queued (`_updater.py:357-366`), before handlers run.
  - So a SIGKILL during processing can lose the updates already fetched.
  - The graceful path (SIGTERM, then `updater.stop()` and `stop()`) processes the queued updates first.
  - The 60 s grace period (§4.1) makes SIGKILL unlikely.

**Windows `ResourceWarning`.** It was seen locally under PTB 22.6 on Windows (recon). Its source isn't proven: it is **not** attributed to `test_finished_loops_are_not_kept_alive` (`test_main.py:642-659`) or to any other test.
1. The builder reproduces it on Python 3.11 with PTB 22.6: `python -m pytest -W error::ResourceWarning`, with `PYTHONTRACEMALLOC=25`, which shows the allocation site.
2. If it reproduces in a test that creates an event loop or transport, the builder closes that resource in the test or fixture (`loop.close()` in `finally`), without changing what the test asserts.
3. If it comes from PTB or httpx internals, or doesn't reproduce on 3.11, the builder notes it in the PR and leaves it.

CI (Linux) doesn't show it.

### 5.4 `.github/workflows/test.yml`

- **Lint job, "Install dependencies"** (`:30-35`):
  - keep `python -m pip install --upgrade pip`;
  - replace `pip install flake8 black` / `cd apps/bot` / `pip install -r requirements.txt` (`:33-35`) with `cd apps/bot` and `pip install -r requirements-dev.txt`.

  The black and flake8 versions then come from the pin file. The flake8 and black steps (`:37-48`) are unchanged.
- **Test job.**
  - Replace `pip install -r requirements.txt` (`:67`) with `pip install -r requirements-dev.txt`.
  - Keep `pytest -v --tb=short` (`:72`) and the env block (`:73-85`).
  - Tests never use the production `PERSISTENCE_PATH`; they use `tmp_path`.
  - The env block leaves `PERSISTENCE_*` and `HEALTHCHECK_FILE` unset, so the defaults apply. They're never written, because no test calls `run()` against the real default paths.
- No other steps change. Python stays `'3.11'` (`:28`, `:61`).

### 5.5 Dependabot

- After merge, alert #4 (`python-dotenv`) and alert #3 (`pytest`) should close automatically, because the manifests no longer match the vulnerable ranges. The live checklist verifies this (§9.4).
- `pytest` now lives in `requirements-dev.txt`, which Dependabot also scans.
- Adding `.github/dependabot.yml` (update PRs) is a non-goal.

## 6. Section D: `models.py` and `settings.py` hardening

### 6.1 `apps/bot/models.py`

**What this fixes.** Teamup events are already normalised before an `Event` is built: `events_calendar.py:112-129` runs `parser.parse(...).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")`. So **there's no live Teamup crash to fix**. This change hardens `Event.__str__` for:
- events built directly, for example by tests or a future source;
- Dice/RA objects that reach rendering unnormalised;
- old stored objects with a `None` or malformed `start_time`.

Today, one such event raises inside `format_rave_message` (`main.py:1002-1005`), which loses the whole announcement.

**Logging without import-time settings** `[author call]`:
- `models.py` imports only the stdlib (`datetime`, `html`, `logging`) and defines `logger = logging.getLogger("utils.models")`. It **doesn't** import `utils`, because `utils` imports `settings` at import time (`utils.py:6`), which requires `BOT_TOKEN` and the other variables.
- `"utils.models"` is a child of the `utils` logger (`utils.py:59-61`), which has `propagate = False` and owns the stdout handler with the URL-stripping formatters (`:63-74`).
  - In the running bot, `utils` is imported first (`main.py`), so `models` records reach that handler and get the same JSON or line-safe formatting.
  - When only `models` is imported, records fall through to Python's last-resort handler.
  - **Tests patch `models.logger`** (for example `mocker.patch.object(models, "logger")`) instead of using `caplog`. Once any test has imported `utils`, records from `utils.models` stop at the `utils` logger (`propagate = False`), so they never reach the root handler that `caplog` installs.
  - `logger.setLevel(...)` isn't needed: the child inherits `utils`' INFO level once `utils` is imported.

**`Event.__str__`** (`models.py:29-37`):

```python
def __str__(self):
    title = html.escape(_text(self.title), quote=True)
    location = html.escape(_text(self.location), quote=True)
    url = html.escape(_text(self.url), quote=True)
    return (
        f"<b>{_day_month(self.start_time)}</b> - {title} @ {location} - "
        f'<a href="{url}">{url}</a>'
    )
```

**New module-level helper:**

```python
def _day_month(value: object) -> str:
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value).strftime("%d.%m")
        except ValueError:
            pass
        try:
            return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S").strftime("%d.%m")
        except ValueError:
            pass
    logger.warning("Event has unparseable start_time (%s)", type(value).__name__)
    return "--.--"
```

- **Order.** `fromisoformat` comes first, because it handles offsets. `strptime` with today's format is the fallback.
- **The `strptime` fallback keeps compatibility.** `strptime("%Y-%m-%dT%H:%M:%S")` accepts unpadded fields, so `2026-1-5T10:00:00` renders `05.01` exactly as today. CPython 3.11's `fromisoformat` rejects it.
- **CPython 3.11 `fromisoformat`** (checked on 3.11.16 for Revision 1). It accepts:
  - `2026-12-19T23:00:00`, today's format;
  - `2026-03-29T01:30:00+01:00` and `…+0100`;
  - a trailing `Z` (`2026-12-19T22:00:00Z`), supported natively since 3.11, so no special-casing is needed under `requires-python >= 3.11` (§8.1);
  - `2026-12-19`, date only, which gives midnight;
  - compact forms such as `20261219T230000`.
- **Never log the value**, only its type. A malformed string logs `(str)`.
- **No timezone conversion.** The date is shown as written. For an offset-aware value, that's the local date at the venue, which is what the source meant.
  - So `2026-03-29T00:30:00+01:00` renders `29.03`, and `2026-10-25T23:30:00-07:00` renders `25.10`.
  - `format_event_date` in `utils.py` is unrelated and untouched.
- **`"--.--"` is ASCII punctuation**, not new Russian copy (§1.4).
- `format_rave_message` (`main.py:1002-1005`) is unchanged. Every other event in the announcement still renders.

**`Cache.__init__`** (`models.py:41`): change the annotation from `last_update: datetime` (the module) to `last_update: datetime.datetime`. There's no behaviour change.

**`_text`'s docstring** (`models.py:6`) becomes `"""Treat non-string fields from older stored events as blank."""`. This is optional wording.

### 6.2 `apps/bot/settings.py`

**`_parse_int_env`** (`settings.py:14-21`) becomes:

```python
def _parse_int_env(
    name: str,
    raw: str | None,
    *,
    min_value: int | None = None,
    allow_zero: bool = True,
) -> int:
    if min_value is not None:
        message = f"{name} must be an integer >= {min_value}"
    elif not allow_zero:
        message = f"{name} must be a non-zero integer"
    else:
        message = f"{name} must be an integer"
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(message) from None
    if (min_value is not None and value < min_value) or (not allow_zero and value == 0):
        raise ValueError(message)
    return value
```

- **Messages never include `raw`.** `from None` drops the chained `int()` error, which would echo it.
- **Existing callers are unchanged.** They (`:50-52`, `:65-74`) already pass `min_value` as a keyword argument, so their messages stay the same. `test_invalid_bounded_env` (`apps/bot/tests/test_settings.py:94-114`) keeps passing, including its `__cause__`/`__context__` checks.
- **Whitespace.** `int()` already strips surrounding whitespace (`int(" 5 ") == 5`). A whitespace-only value raises `ValueError`, which becomes our message.

**`BotConfiguration.admin_id`** (`:34`):

```python
admin_id = _parse_int_env("ADMIN_ID", config_env.get("ADMIN_ID"), min_value=1)
```

- A missing `ADMIN_ID` now raises `ValueError("ADMIN_ID must be an integer >= 1")` instead of `KeyError`. Both are fatal at import, and the new message is clearer.
- Telegram user IDs are positive, so `0` and negative values are rejected.
- The access-control policy is unchanged (§1.5). Only the parsing changes.

**`AnnouncementConfiguration.chat_id`** (`:63-64`, with the `del` at `:75`):

```python
chat_id_value = config_env.get("ANNOUNCEMENT_CHAT_ID")
chat_id = (
    _parse_int_env("ANNOUNCEMENT_CHAT_ID", chat_id_value, allow_zero=False)
    if chat_id_value and chat_id_value.strip()
    else None
)
```

- An unset, empty or whitespace-only value gives `None`, which means no configured job. That's the dev default (`.env.example:24`).
- Negative supergroup IDs such as `-1001897698612` are accepted.
- `0` and non-integers raise `"ANNOUNCEMENT_CHAT_ID must be a non-zero integer"`. The workflow's Validate step rejects `0` the same way (§4.3).

**New `default_heartbeat_file()` and `PersistenceConfiguration`:**

`healthcheck.py` (§7.3) defines `default_heartbeat_file()`. `settings.py` imports it with `from healthcheck import default_heartbeat_file`. `healthcheck.py` is stdlib-only and imports nothing from the app, so there's no cycle.

```python
# healthcheck.py
def default_heartbeat_file() -> str:
    if os.name == "posix":
        return "/tmp/ravebot-heartbeat"
    return os.path.join(tempfile.gettempdir(), "ravebot-heartbeat")


def heartbeat_path() -> str:
    raw = (os.environ.get("HEALTHCHECK_FILE") or "").strip() or default_heartbeat_file()
    return canonical_path(raw)


def canonical_path(path) -> str:
    # (Rev 2.1) realpath on the directory only, with no abspath first, so `link/..`
    # follows `link` as the kernel does and a symlinked file name is kept.
    raw = os.fspath(path)
    if not raw.strip():
        raise ValueError("The path is empty")
    directory, name = os.path.split(raw)
    separators = tuple(sep for sep in (os.sep, os.altsep) if sep)
    if raw.endswith(separators) or name in ("", os.curdir, os.pardir):
        raise ValueError("The path names a directory, not a file")
    return os.path.join(os.path.realpath(directory or os.curdir), name)
```

- **No import-time side effects.** These are functions, not constants. `tempfile.gettempdir()` probes the filesystem on first call, so it isn't called at import.
- (Rev 2.1) **Only file spellings.** `canonical_path` raises `ValueError` for an empty or blank path, a trailing `os.sep` or `os.altsep`, and a last part of `.` or `..`, before `realpath` runs. So `README.md/` can't become the file `README.md`, and `link/.` can't step past the symlink refusal on load. `healthcheck.main()` returns 1 for such a `HEALTHCHECK_FILE` instead of raising.

`PersistenceConfiguration` (after `AnnouncementConfiguration`):

```python
_TRUE = {"1", "true", "yes"}
_FALSE = {"", "0", "false", "no"}


class PersistenceConfiguration:
    raw_path = (config_env.get("PERSISTENCE_PATH") or "").strip() or "bot_state.json"
    require_mount_value = (config_env.get("PERSISTENCE_REQUIRE_MOUNT") or "").strip().lower()
    if require_mount_value not in _TRUE | _FALSE:
        raise ValueError("PERSISTENCE_REQUIRE_MOUNT must be one of 1, 0, true, false, yes, no")
    require_mount = require_mount_value in _TRUE
    raw_healthcheck_file = (
        config_env.get("HEALTHCHECK_FILE") or ""
    ).strip() or default_heartbeat_file()
    path = _file_path("PERSISTENCE_PATH", raw_path)
    healthcheck_file = _file_path("HEALTHCHECK_FILE", raw_healthcheck_file)
    if _may_be_one_file(path, raw_path, healthcheck_file, raw_healthcheck_file):
        raise ValueError("PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files")
    del require_mount_value, raw_path, raw_healthcheck_file
```

(Rev 2.1) The two module-level helpers before the configuration classes:

```python
def _file_path(name: str, raw: str) -> str:
    try:
        return canonical_path(raw)
    except ValueError:
        raise ValueError(f"{name} must name a file, not a directory") from None


def _same_existing(path: str, other: str) -> bool:
    try:
        return os.path.samefile(path, other)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _may_be_one_file(path: str, raw: str, other: str, raw_other: str) -> bool:
    if os.path.normcase(path) == os.path.normcase(other):
        return True
    if os.path.normcase(os.path.abspath(raw)) == os.path.normcase(os.path.abspath(raw_other)):
        return True
    directory, name = os.path.split(path)
    other_directory, other_name = os.path.split(other)
    if name.casefold() == other_name.casefold() and (
        os.path.normcase(directory) == os.path.normcase(other_directory)
        or _same_existing(directory, other_directory)
    ):
        return True
    return _same_existing(path, other)
```

- **`path`.**
  - The local default `bot_state.json` is relative to the working directory: `apps/bot` when running `python main.py`, matching today's `bot_data` (README run instructions). It's git-ignored (§7.4).
  - Production sets `/home/appuser/data/bot_state.json` from the workflow (§4.3).
- **`require_mount`.** Production sets `PERSISTENCE_REQUIRE_MOUNT=1` from the workflow. Local runs leave it unset.
  - `[author call]` Unknown values raise. A typo such as `ture` must not quietly disable the mount check.
- **Disjoint paths.** `os.path.realpath` normalises the paths, resolves `..` and follows symlinks for the parts that exist. Equal resolved paths raise. So `post_shutdown`'s heartbeat cleanup (§7.1) can never delete the state file.
  - (Rev 2.1) Both are also passed through `os.path.normcase`, so `bot_state.json` and `BOT_STATE.JSON` count as the same file on Windows.
  - (Rev 2.1) **One canonical form.** `healthcheck.canonical_path` resolves the directory with `realpath` and keeps the file name, with no `abspath` first: `abspath` would collapse `link/..` before following `link`, while the kernel follows `link` first. `settings` stores the canonical `path` and `healthcheck_file`, and `JsonPersistence.filepath` and `healthcheck.heartbeat_path()` use the same helper, so the file each one opens is the one that was compared. On POSIX, with `/base/link -> /other/subdir`, `/base/link/../hb` is `/other/hb` everywhere.
  - (Rev 2.1) The lexical forms (`normcase(abspath(raw))`) must differ too. `/base/link/../hb` next to a heartbeat at `/base/hb` is two files on POSIX, but it reads as one, so it is refused rather than left to the reader.
  - (Rev 2.1) **Case-folded names in one directory clash on every OS.** When the canonical directories are equal under `normcase`, names equal under `str.casefold()` are refused on POSIX too, because a case-insensitive mount such as Azure Files over SMB makes `hb` and `HB` one file there. The same holds when the two directories are spelled differently but both exist and `os.path.samefile` says they are one directory, such as `/mnt/share/Group/state.json` and `/mnt/share/GROUP/STATE.JSON` on that mount, even before either file exists.
  - (Rev 2.1) **Other names for an existing file.** `os.path.samefile` must be false for the two canonical paths, which catches hard links and Windows 8.3 short names such as `BOT_ST~1.JSO`. It runs directly, with no `os.path.exists` first, because `exists` turns every stat error into "absent". Only `FileNotFoundError` and `NotADirectoryError` count as "not the same": a path that isn't there, or that runs through a regular file, is no other name for anything, and a missing state directory fails the load anyway (§6.1). Any other `OSError`, such as `EIO`, `EACCES` or an invalid Windows name, leaves the answer unknown, so it propagates and startup fails closed rather than risk the heartbeat writing over the state file. The directory check above uses the same helper.
  - (Rev 2.1) A path that names a directory raises `"PERSISTENCE_PATH must name a file, not a directory"` (or the same for `HEALTHCHECK_FILE`), with the `canonical_path` error suppressed.
- **`healthcheck_file` and `healthcheck.py` agree** in the container. The image doesn't contain `.env`, because `.dockerignore` excludes `.env` and `.env.*`. So there both read only the process environment:
  - `settings` merges `.env` with `os.environ`, with `os.environ` taking precedence (`settings.py:5-8`);
  - `healthcheck.heartbeat_path()` reads `os.environ` only.

  Locally, a `HEALTHCHECK_FILE` set **only** in `.env` is seen by the bot but not by `python healthcheck.py`. `.env.example` documents this (§8.2). Docker never runs with a `.env`.
- **Who reads the configuration.** `persistence.py` takes its path and `require_mount` as constructor arguments and doesn't import `settings`. Only `main.run()` reads `PersistenceConfiguration`, which keeps `persistence.py` unit-testable.

**Tests** (`apps/bot/tests/test_settings.py`, §9.1):
- New settings tests patch `dotenv.dotenv_values` to return `{}` through `monkeypatch`, so a developer's local `apps/bot/.env` can't leak in. Today `reload_settings` patches it only when `subcalendar_id is None` (`:24-26`).
  - The builder may add an `admin_id` parameter to `reload_settings` (with `None` meaning `delenv`), and patch `dotenv_values` unconditionally there.
  - CI has no `.env`, so its behaviour is unchanged either way.
- Assert exact messages, and that `raw` never appears in them.

## 7. Section E: container hardening, `build_application()` refactor and live `HEALTHCHECK`

### 7.1 `apps/bot/main.py` startup refactor

Move everything out of the `if __name__ == "__main__":` block (`main.py:1108-1152`) into module-level functions. Import side effects don't change: importing `main` builds nothing, starts no threads and touches no files.

`register_handlers` is **already** a standalone module-level function (`main.py:1064-1105`). It doesn't change, and neither do the command handlers.

**Imports:**
- remove `PicklePersistence` (`main.py:23`), and add `BasePersistence` to the same `telegram.ext` import (`:18-26`) for the annotation below;
- add `functools` and `sys`. `asyncio` and `os` are already imported (`:1`, `:6`);
- add `from persistence import JsonPersistence, PersistenceLoadError` and `from healthcheck import write_heartbeat, remove_heartbeat`;
- extend `:33` to `from settings import BotConfiguration, ENVIRONMENT, AnnouncementConfiguration, PersistenceConfiguration`;
- add `RESTORE_JOB_KWARGS` and `restore_onboarding_job` to the existing `from onboarding import (...)` list (`:35-48`);
- (Rev 2.1) add `watch_first_poll` to that list, and `ExtBot` to the `telegram.ext` import for `StartupCatchupBot`.

**`async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None`**: the same body as `:1124-1131`, now at module level.

**`def build_application(persistence: BasePersistence, *, token: str | None = None, heartbeat_path: str | None = None) -> Application`:**

```python
# With only a token, ExtBot builds the same requests as ApplicationBuilder.
bot = StartupCatchupBot(token=token or BotConfiguration.token)
application = (
    ApplicationBuilder()
    .bot(bot)
    .persistence(persistence)
    .post_init(functools.partial(post_init, heartbeat_path=heartbeat_path))
    .post_shutdown(functools.partial(post_shutdown, heartbeat_path=heartbeat_path))
    .build()
)
watch_first_poll(application, lambda: bot.caught_up)
register_handlers(application)
application.add_error_handler(error_handler)
return application
```

(Rev 2.1) `StartupCatchupBot(ExtBot)` overrides `get_updates`. It calls `super().get_updates(...)`, which posts the request and decodes the result with `Update.de_list`, and only after that returns does it check the page. The read-only `caught_up` property turns true once a decoded page is empty, so every update queued while the bot was down is already in PTB's update queue. A page with fewer updates than its limit doesn't count: Telegram can return a short page, for example when the response reaches its size cap, while more updates are pending. Until `caught_up` is true, each call passes `timeout=0` in place of PTB's 10 s long poll, so Telegram answers at once: queued pages come back one after another, and the first poll that finds nothing pending is the empty page, without waiting for a 10 s spell with no update in any chat. The read timeout is then the base request timeout, since PTB adds the poll timeout only when it is non-zero. Once `caught_up` is true, the caller's `timeout` is passed on unchanged, so normal polling keeps PTB's long poll. Only the poll that flips the flag comes back empty at once, so there is no busy loop. A failed call, a decoding error, any other method (such as `deleteWebhook` during bootstrap) or a page with updates leaves it unchanged. The flag is a protected slot, `_caught_up`, because PTB freezes public attributes on `Bot`. Given only a token, `ExtBot` builds the same two `HTTPXRequest`s as `ApplicationBuilder` (256 connections for requests and 1 for `getUpdates`), with the same base URL, defaults, rate limiter and callback data settings. `ApplicationBuilder.bot()` refuses `.token()` and the request settings, so none are set on the builder.

- `Application` uses `__slots__`, so per-app values go through `partial`, not attributes.
- Tests that need no network build their own application with `.updater(None)` and patch `ExtBot.initialize`/`shutdown`. `test_post_create_pickle_round_trip` (`test_main.py:3482-3538`) does that today. `build_application` itself is tested by inspecting the handlers, the error handler and the `post_init`/`post_shutdown` partials (§9.1).

**`async def post_init(application: Application, *, heartbeat_path: str | None = None) -> None`**, in order:
1. **Unchanged** from `main.py:1135-1147`: `register_configured_announcement_job(application)`, plus restoring `bot_data["update_timers"]`. `JsonPersistence` decodes the integer keys (§3.3).
2. **Onboarding bootstrap** (§3.8):
   ```python
   application.job_queue.run_once(
       restore_onboarding_job, when=1, name="onboarding-restore", job_kwargs=RESTORE_JOB_KWARGS
   )
   ```
3. **Heartbeat**, if `heartbeat_path` is set:
   - write the first heartbeat now: `await asyncio.to_thread(write_heartbeat, heartbeat_path)`;
   - then `application.job_queue.run_repeating(_heartbeat, interval=30, first=30, name="heartbeat", data=heartbeat_path)`.
   - An `OSError` on either write logs a WARNING with the type name only. It isn't fatal: the heartbeat is diagnostic.
   - **Why it's written explicitly.** No job runs during `post_init`, because the JobQueue starts only in `Application.start()` (`_application.py:1061`), after `post_init` and the updater bootstrap. `run_repeating(..., first=0)` wouldn't write anything until then. The explicit write makes the heartbeat present as soon as `post_init` finishes. From then on the job refreshes it every 30 s while the loop and JobQueue are alive.
4. **One INFO line, counts only:** `"Startup restore: {n_timers} manual timers; onboarding restore scheduled"`.

**`async def _heartbeat(context: ContextTypes.DEFAULT_TYPE) -> None`:** `await asyncio.to_thread(write_heartbeat, context.job.data)`. An `OSError` logs a WARNING.

**`async def post_shutdown(application: Application, *, heartbeat_path: str | None = None) -> None`:** if `heartbeat_path` is set, `await asyncio.to_thread(remove_heartbeat, heartbeat_path)`. `remove_heartbeat` suppresses `FileNotFoundError` and logs other `OSError`s at WARNING.
- It runs after PTB's final `update_persistence()` and `flush()` (`_application.py:1079-1081`).
- It never touches the state file. The paths are guaranteed disjoint (§6.2).

**`def run() -> int`** `[author call: name]`:

```python
def run() -> int:
    logger.info("RaveBot starting up...")
    logger.info(f"Environment: {ENVIRONMENT}")
    config = PersistenceConfiguration
    persistence = JsonPersistence(config.path, require_mount=config.require_mount)
    logger.info(
        f"State file: {canonical_path(config.path)} (require_mount={config.require_mount})"
    )
    application = build_application(persistence, heartbeat_path=config.healthcheck_file)
    try:
        logger.info("All handlers registered. Starting polling...")
        application.run_polling(
            drop_pending_updates=False,
            bootstrap_retries=-1,
            allowed_updates=Update.ALL_TYPES,
        )
    except PersistenceLoadError as exc:
        logger.critical(f"Cannot load bot state: {exc}")
        return 1
    finally:
        remove_heartbeat(config.healthcheck_file)
    if persistence.last_commit_failed:
        logger.error("Final state write failed; exiting with status 1")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
```

- **What gets logged.**
  - The `PersistenceLoadError` messages are fixed strings with no state content (§3.6).
  - The state path isn't secret, and logging it makes a wrong mount visible.
- **The `finally` cleanup** repeats `post_shutdown`'s heartbeat removal. That covers exceptions raised before `run_polling` reached its own `finally`. Removal is idempotent.
- **Other exceptions** (for example `InvalidToken`) propagate after `finally`. Python exits non-zero, and ACA restarts the container.
- **Exit code 1 after a failed final write** makes the failure visible in ACA's replica restart history and logs. The state on disk is the last *successful* write.
- **No custom `SIGTERM` handler, and no lease.**
  - The container runs `python main.py` as PID 1 (`Dockerfile:29`). The kernel ignores signals that PID 1 has no handler for.
  - `run_polling` installs loop signal handlers for `SIGINT`/`SIGTERM`/`SIGABRT` **before** bootstrap starts (`_application.py:1038-1044`, then `:1053`). So a SIGTERM during a long bootstrap retry, or during polling, raises `SystemExit` inside the loop and goes through the graceful path (`:1063-1081`).
  - Before `run_polling`, `run()` only constructs objects, which takes milliseconds.
- **Mount enforcement is in `JsonPersistence`** (`require_mount`, §3.6), not in `run()`.
  - With `PERSISTENCE_REQUIRE_MOUNT=1` (production), a missing mount fails `initialize()` and `run()` returns 1. ACA restarts the container, and the crash loop shows in logs and in the §9.4 checks.
  - Locally the flag is off, and a relative `bot_state.json` works.

### 7.2 `apps/bot/Dockerfile`

```dockerfile
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    HEALTHCHECK_FILE=/tmp/ravebot-heartbeat

# Non-root user with a fixed UID/GID matching the Azure Files mountOptions (uid=10001,gid=10001)
RUN groupadd --gid 10001 appuser \
 && useradd --uid 10001 --gid 10001 --no-log-init --create-home --home-dir /home/appuser appuser

WORKDIR /home/appuser/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py models.py settings.py persistence.py onboarding.py handler_utils.py healthcheck.py events_calendar.py ra.py dice.py text.py utils.py graphql_query_template.json ./

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}

# The Azure Files mount (uid=10001, dir_mode=0700) covers /home/appuser/data. The
# image directory under it is root-owned and read-only, so if the share is missing
# or drops, appuser can't write state into the container's own filesystem.
RUN mkdir -p /home/appuser/data \
 && chown -R appuser:appuser /home/appuser/app \
 && chown root:root /home/appuser/data \
 && chmod 0555 /home/appuser/data

USER appuser

# Liveness heartbeat written by the bot. Azure Container Apps does not run Docker
# HEALTHCHECKs; this is for docker run / compose and local diagnostics.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "healthcheck.py"]

CMD ["python", "main.py"]
```

- **`PYTHONUNBUFFERED=1`** sends log lines to ACA console logs immediately.
- **`HEALTHCHECK_FILE`** is set in the image environment. The bot (through `settings`) and `healthcheck.py` (through `os.environ`) then read the same value. `.env` is never in the image (§6.2).
- **The fixed IDs match `mountOptions`** (§4.1). At runtime the Azure Files mount overlays `/home/appuser/data`, and its ownership comes from the mount options.
- (Rev 2.1) **The unmounted `/home/appuser/data` is `root:root` with mode `0555`.** With the share mounted, `appuser` owns the mount and can write. If the share is missing or drops at runtime, the image directory underneath can't be written by `appuser`, so state can't land in the container's ephemeral filesystem. `PERSISTENCE_REQUIRE_MOUNT=1` also makes the startup load create and remove a probe file in the directory (§6.1), so a read-only share fails at startup, not at the first write. A local `docker run` that wants state under `/home/appuser/data` needs a bind mount writable by uid 10001; a named Docker volume would copy the read-only directory.
- **`--start-period=60s`** covers normal startup:
  - imports, plus `get_me`, plus the state load, plus `post_init`, which writes the first heartbeat;
  - then the updater bootstrap and `start()`.

  Normally that takes seconds. If Telegram is unreachable for longer, `bootstrap_retries=-1` keeps retrying. Either the heartbeat is never written (when `initialize()` is still retrying), or the one written in `post_init` goes stale after 90 s (when the updater bootstrap stalls). Either way the container reports **unhealthy**. That's accurate: it isn't serving.
- **ACA ignores Docker `HEALTHCHECK`.** ACA probes are HTTP(S)/TCP only (recon), and ingress stays disabled. No ACA probe is added (§1.4).
- `[author call]` **Don't set `PERSISTENCE_PATH` in the Dockerfile.**
  - An image run without the volume uses `bot_state.json` in the workdir, which is obviously ephemeral.
  - The deployed value and `PERSISTENCE_REQUIRE_MOUNT=1` come from the workflow (§4.3).
- `APP_VERSION` and the `COPY` order are unchanged (`Dockerfile:9-17`). The old `HEALTHCHECK` (`:26-27`) imported `main`, which needs every secret. It's replaced.
- (Rev 2.1) **The runtime `COPY` names each runtime file** instead of `COPY . .`. A local state file, a `.corrupt.*` backup or any other stray file under `apps/bot/` then can't end up in the image, even when its name isn't in `.dockerignore`. A new runtime module must be added to this list.

### 7.3 `apps/bot/healthcheck.py` (new, stdlib only)

```python
MAX_AGE_SECONDS = 90
MAX_FUTURE_SKEW_SECONDS = 30

def default_heartbeat_file() -> str: ...   # §6.2: "/tmp/ravebot-heartbeat" on POSIX; tempfile.gettempdir() on Windows (lazy)
def heartbeat_path() -> str: ...           # canonical_path(os.environ HEALTHCHECK_FILE (stripped) or default_heartbeat_file())
def canonical_path(path) -> str: ...       # §6.2 (Rev 2.1): realpath of the directory + the file name; no abspath first; ValueError for a directory spelling
def write_heartbeat(path: str) -> None: ...  # atomic: mkstemp in the same dir, write str(time.time()), close, os.replace; no fsync
def remove_heartbeat(path: str) -> None: ... # os.remove; FileNotFoundError suppressed; other OSError -> logging.getLogger("utils.healthcheck").warning(type name)
def is_fresh(path: str, *, max_age: float = MAX_AGE_SECONDS, now: float | None = None) -> bool: ...
def main() -> int: ...                       # 0 if is_fresh(heartbeat_path()) else 1; (Rev 2.1) 1 if heartbeat_path() raises ValueError
if __name__ == "__main__":
    sys.exit(main())
```

- **`is_fresh`** compares `age = now - os.stat(path).st_mtime`:
  - `0 <= age < max_age` is fresh;
  - `-MAX_FUTURE_SKEW_SECONDS <= age < 0` is fresh. That tolerates small clock and filesystem timestamp jitter;
  - `age < -MAX_FUTURE_SKEW_SECONDS` is **not** fresh. An mtime absurdly far in the future would otherwise count as healthy forever;
  - a missing file, or any `OSError`, is not fresh;
  - (Rev 2.1) anything but a regular file (`stat.S_ISREG`), such as a directory, is not fresh.
- **No app imports.** It doesn't import `settings`, `utils` or `main`. A health probe mustn't need the bot's secrets or import its handlers. `settings` imports `default_heartbeat_file` from here (§6.2), never the other way round.
- **The heartbeat lives on the container filesystem.** `/tmp` is the ephemeral container filesystem, **never** the share. Heartbeat writes don't touch Azure Files.
- **Thresholds.** Freshness is 90 s against a 30 s writer interval, so three missed writes count as stale.
- **What the heartbeat proves.** The event loop and the JobQueue are running. It doesn't prove that `getUpdates` is succeeding: `bootstrap_retries=-1` and PTB's polling retry loop handle network errors. `[author call]`: don't add a deeper polling probe.

### 7.4 `apps/bot/.dockerignore` and `.gitignore`

- **`apps/bot/.dockerignore`:**
  - add a `# Tests and dev tooling` block with `tests/`, `pytest.ini` and `requirements-dev.txt`;
  - add a `# Local state` block with `bot_data*`, `bot_state.json*` and `.bot_state.json.*`;
  - remove the stale `# Fly.io` / `fly.toml` lines (`:39-40`). The repo has no Fly.io config, and deployment is ACA.
  - **Builder check:** `healthcheck.py` and `persistence.py` must **not** be ignored. Only `*.md`, `docs/`, `.env*` (with `!.env.example`) and the list above are excluded.
- **Root `.gitignore`:**
  - keep `/bot_data` and `bot_data` (`:135-136`);
  - add `bot_state.json*` and `.bot_state.json.*`, which cover the state, quarantine and temp files.
- (Rev 2.1) Both files also ignore `*.corrupt.*`, so quarantine backups of a custom `PERSISTENCE_PATH` (`<path>.corrupt.<UTC time>-<hex>`) are ignored too.

## 8. Section F: tooling and documentation sync

### 8.1 `pyproject.toml`, pre-commit and root dev requirements

**`pyproject.toml`:**
- **`requires-python`:** set `requires-python = ">=3.11"` (`:6`, currently `>=3.9`).
- **Remove `[tool.ruff]`, `[tool.ruff.lint]` and `[tool.ruff.format]`** (`:8-49`). `[author call]`; see §2.3 #11.
  - CI enforces black plus `flake8 --select=E9,F63,F7,F82` (`test.yml:37-48`).
  - The ruff config has drifted: `py39`, 120 columns, and a broad rule set at `:29` that no one runs in CI. It also fights black's 88 columns.
  - Aligning the local hooks with CI **intentionally narrows** the local checks to what CI enforces. This is a deliberate trade-off, not an oversight.
- **Add a black section:**
  ```toml
  [tool.black]
  line-length = 88
  target-version = ["py311"]
  ```
  Black run from `apps/bot` finds the root `pyproject.toml` by walking up the tree. Recon verified that `black --check` passes on current `main` with py311/88.
- **mypy:** set `python_version = "3.11"` (`:52`). Keep the other mypy keys (`:53-62`) and the overrides (`:65+`). They don't name `apps/updater`.

**`.pre-commit-config.yaml`:**
- Replace the ruff repo (`:2-7`) with:
  ```yaml
  - repo: https://github.com/psf/black-pre-commit-mirror
    rev: 26.12.0
    hooks:
      - id: black
        files: ^apps/bot/
  - repo: https://github.com/PyCQA/flake8
    rev: 7.5.0
    hooks:
      - id: flake8
        args: ["--select=E9,F63,F7,F82"]
        files: ^apps/bot/
  ```
- **The selector must be quoted.** In a YAML flow sequence, an unquoted `[--select=E9,F63,F7,F82]` parses as four separate items: `--select=E9`, `F63`, `F7` and `F82`. flake8 would then treat `F63`, `F7` and `F82` as file paths.
- Keep `pre-commit-hooks` v4.5.0 and its six hooks (`:9-17`).
- **Builder checks:**
  - verify both tags exist (`git ls-remote --tags https://github.com/psf/black-pre-commit-mirror 26.12.0` and the same for `PyCQA/flake8 7.5.0`);
  - if a tag lags, use the nearest existing tag and match the pin in `apps/bot/requirements-dev.txt`;
  - run `pre-commit run --all-files` once locally to confirm the hooks pass. Network access to GitHub is needed.

**Root `requirements-dev.txt`:** as in §5.2. The ruff pin goes, and the file includes `apps/bot/requirements-dev.txt`.

### 8.2 Documentation

Every line reference below was verified at `9bb4e6d`.

**`.env.example`** (32 lines):
- Append:
  ```text
  # Optional: Persistent state file (default: bot_state.json in the working directory).
  # Production mounts Azure Files at /home/appuser/data and the deploy workflow sets
  # PERSISTENCE_PATH=/home/appuser/data/bot_state.json and PERSISTENCE_REQUIRE_MOUNT=1.
  # PERSISTENCE_PATH=bot_state.json
  # PERSISTENCE_REQUIRE_MOUNT=0

  # Optional: Liveness heartbeat for the Docker HEALTHCHECK
  # (default: /tmp/ravebot-heartbeat on Linux; the system temp dir on Windows).
  # healthcheck.py reads this from the process environment only, not from .env.
  # HEALTHCHECK_FILE=/tmp/ravebot-heartbeat
  ```
- At `ADMIN_ID` (`:18`), add the comment `# Your positive Telegram user ID`.
- At `ANNOUNCEMENT_CHAT_ID` (`:24`), add `# Optional; non-zero. Supergroup IDs are negative (-100...)`.

**`README.md`** (260 lines):
- **Stale claims to correct:**
  - `:18`: `apps/updater` is presented as an active "Updater" service. Remove it, because the directory is inactive.
  - `:24`: Python 3.9 becomes 3.11.
  - PostgreSQL at `:25`, `:64`, `:85`, `:105` and `:121`. There's no database: state is one JSON file (`PERSISTENCE_PATH`).
  - Updater, `DATABASE_URL` and TimeTree text at `:28`, `:46-50`, `:64`, `:79-80`, `:93-95` and `:117-122`. Remove all of it.
  - `:52-56`: the dev install becomes `pip install -r requirements-dev.txt` from the repo root, which includes the runtime and test pins (§5.2).
  - `:126` ("manual GitHub Actions workflow"): the bot now deploys **automatically** after a successful `Test and Lint` run on a push to `main`, and also via `workflow_dispatch` (`azure-deploy.yml:3-21`).
    - Each deploy briefly stops the app, roughly 15–60 s, so that exactly one instance owns the state file (§4.2).
    - Updates sent meanwhile are delivered when it restarts.
  - `:128` (`@np_dgm`): the default target is the workflow default `-1001897698612` (`azure-deploy.yml:138` and `:389`), overridable with the repository variable `ANNOUNCEMENT_CHAT_ID`.
- **Commands (`:132-150`):**
  - `/update` (`:148`) is listed under "Admin Commands", but it's public. Move it to "User Commands".
  - Add the missing `/status` to the admin table.
  - Add one policy sentence:
    - group commands `/createevent`, `/update`, `/rave`, `/calendar` and `/help` are open to all group members;
    - `/set`, `/unset`, `/status`, `/guestlist` and `/kick` are admin-only;
    - commands in private chats are ignored except from `ADMIN_ID`.
- **Development (`:154-190`) and Contributing (`:208-213`):**
  - "Ruff", `ruff check`/`ruff format`, "Maximum line length: 120" and `mypy apps/bot apps/updater` become black (88) plus `flake8 --select=E9,F63,F7,F82`, matching CI and the pre-commit config, and `mypy apps/bot`;
  - add `cd apps/bot && pytest`.
- **Add a short "State and storage" section:**
  - JSON persistence and the `PERSISTENCE_PATH` default;
  - the Azure Files mount at `/home/appuser/data` in production;
  - the CI stop → deploy → start handover that keeps one writer (§4.2), and the advice to avoid manual Portal edits while the bot is running;
  - state starts fresh at the Phase 4 cutover, and `/set` may need re-running once;
  - a pointer to this spec's §4.1 for the one-time provisioning.

**`.github/copilot-instructions.md`:**
- `:5`: PTB 20.6 becomes 22.6. Keep the sentence that `apps/updater/` and `api/dice/` are inactive or empty.
- `:17`: "via `PicklePersistence`" becomes "via `JsonPersistence` (`persistence.py`)".
- `:19`: "State is persisted to a local pickle file (`bot_data`) — there is no external database." The "no external database" part is already correct and stays.
  - Replace only the pickle part: state is a schema-versioned JSON file at `PERSISTENCE_PATH`, written atomically, on an Azure Files mount in production.
  - Deploys stop the app before starting the new revision, so there's a single writer.
- `:34`: "no test files currently exist" becomes the real suite:
  - `apps/bot/tests/`;
  - `pip install -r requirements-dev.txt`, then `pytest` from `apps/bot`;
  - the count is the exact number from the Phase 4 CI run (966 at `9bb4e6d`, plus the Phase 4 changes; §9.1).
- `:44` ("manual trigger"): automatic deploy after `Test and Lint` on `main`, plus `workflow_dispatch`. The one-time storage provisioning is out of band (§4.1).
- `:46`: "(Python 3.11-slim, non-root user, health check)" becomes "(Python 3.11-slim, non-root UID 10001, heartbeat `HEALTHCHECK` for Docker; ACA doesn't run it)".
- `:74-76` (Admin Commands): keep the list. Add the policy sentence from §1.4: group commands are public, and private-chat commands from non-admins are ignored.
- Keep the other sections: Russian text in `text.py`, `ParseMode.HTML`, URL validation and log-and-continue.

**Spec location.** This spec is committed at `docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md`. The implementation plan document comes separately, later.

## 9. Test inventory, acceptance criteria and live rollout checklist

Test conventions follow the existing suite:
- `asyncio_mode = auto` (`pytest.ini:6`);
- `unittest.mock` / `pytest-mock`;
- no network;
- `tmp_path` for every file;
- to assert logs, patch `<module>.logger`, because `utils.logger` and its children don't propagate (§6.1).

All new and changed tests live under `apps/bot/tests/`. No test may write to the working directory or to `/tmp/ravebot-heartbeat`; pass `tmp_path` paths explicitly.

**Test count.** The baseline at `9bb4e6d` is **966** collected tests (CI run 49039173248).
- Phase 4 **renames or replaces** three existing tests without changing the count:
  - `test_post_create_pickle_round_trip`, which collects 2 cases (`marked`/`unmarked`), becomes `test_post_create_json_round_trip` with the same 2 cases;
  - `test_stored_entry_is_primitive_and_pickles` is renamed `..._and_serialises`;
  - `test_enrollment_pickle_subtrees` is extended in place.
- **No test is deleted.** The final count is therefore 966 plus the new tests.
- The PR states the exact number from `pytest --collect-only -q | tail -1` and the CI run.

### 9.1 Tests

**New `apps/bot/tests/test_persistence.py`:**

| Test | Proves |
|---|---|
| `test_real_application_round_trip` | **Setup:** a real PTB 22.6 `ApplicationBuilder().token("123:ABC").persistence(JsonPersistence(path)).updater(None).build()`, with `ExtBot.initialize`/`shutdown` patched to `AsyncMock`, the same pattern as `test_main.py:3484-3538`.<br>**Steps:**<br>1. `await app.initialize()`.<br>2. Mutate `app.bot_data["update_timers"][-100123] = True`; `app.chat_data[-100123]` (a `Cache` with two `Event`s, `announcement_id`, `pending_onboarding[7]` with `joined_at`/`chat_type`/`warned_at`, and `known_members` with three ordered keys); and `app.user_data[7]`.<br>3. **`app.mark_data_for_update_persistence(chat_ids=-100123, user_ids=7)`**. Handlers are bypassed, so nothing marks the data otherwise, and PTB writes only marked chats and users (`_application.py:1710-1736`).<br>4. `await app.update_persistence()`; `await app.shutdown()`.<br>**Checks:** a **new** `JsonPersistence(path)` returns:<br>- `int` keys at all four registered paths;<br>- equal primitive subtrees;<br>- a `Cache` whose `last_update` and events match **field by field and in order**. `models.py` defines no `__eq__`, so compare `vars(event)` lists |
| `test_unmarked_chat_is_not_written` | The same app without the `mark_data_for_update_persistence` call: `chat_data[-100123]` is absent from the file, and `bot_data` is present |
| `test_concurrent_updates_are_serialised_and_coalesced` | `asyncio.gather` of `update_bot_data` plus 3× `update_chat_data` produces ≤ 1 `_write_atomic` call (patched to count), and the final file holds all four changes. No temp files remain |
| `test_mutation_during_write_is_written_next` | Block `_write_atomic` on an `asyncio.Event` via `to_thread`, mutate, then release. A second write follows with the newer content |
| `test_write_failure_keeps_dirty_and_retries` | The first `_write_atomic` raises `OSError`:<br>- `update_bot_data` re-raises, and the file is unchanged;<br>- `last_commit_failed` is `True`;<br>- a call within 5 s (with `time.monotonic` patched) is a silent no-op;<br>- after the window, a call with **identical** data writes the pending state, and `last_commit_failed` becomes `False` |
| `test_flush_failure_is_recorded_not_raised` | `_write_atomic` raises `OSError` during `flush()`. `flush()` returns, `last_commit_failed` is `True`, and one ERROR log contains `"Final state write failed"`. With a real app (as in the first row), `post_shutdown` still runs after the failing final flush |
| `test_flush_ignores_retry_window` | A failure, then `flush()` within 5 s, still attempts a write |
| (Rev 2.1) `test_save_now_ignores_retry_window`, `test_save_now_reports_a_failed_write`, `test_save_now_without_changes_is_true_and_writes_nothing`, `test_save_now_waits_for_a_write_in_flight` | `save_now()` writes inside the back-off and returns `True`; a failing write returns `False` with `last_commit_failed` set and no "Final" log; no change means no write; a write in flight is waited for |
| `test_atomic_write_cleans_temp_on_error[write/fsync/replace]` | An `OSError` at each point leaves no `.bot_state.json.*.tmp`, and the previous file content is intact. This holds because every one of these errors happens **before or at** `os.replace` |
| `test_directory_fsync_failure_is_logged_not_raised` | POSIX only (`skipif` on Windows). With `os.fsync` on the directory fd raising `OSError`, the commit succeeds (`last_commit_failed` is `False`), one WARNING is logged, and the dir fd is closed. The test makes **no** assertion about the old bytes |
| `test_directory_fsync_skipped_on_windows` | With `os.name` patched to `"nt"`, no `os.open` of the directory happens |
| `test_replace_retries_permission_error` | Two `PermissionError`s, then success, means one write and no error. Five `PermissionError`s propagate |
| `test_missing_file_starts_empty` | Empty trees and an INFO log |
| `test_missing_directory_is_fatal` | Raises `PersistenceLoadError` |
| `test_require_mount_not_mounted_is_fatal` | `require_mount=True` with `os.path.ismount` patched to `False` raises `PersistenceLoadError`, and nothing is created |
| `test_require_mount_mounted_loads` | `require_mount=True` with `ismount` patched to `True` loads normally, and the write probe leaves only the state file behind |
| (Rev 2.1) `test_require_mount_probes_that_the_mount_is_writable`, `test_no_write_probe_without_require_mount` | The probe is a `.bot_state.json.*.tmp` `mkstemp` in the state directory, made only with `require_mount` |
| (Rev 2.1) `test_require_mount_read_only_is_fatal[read-only/denied]`, `test_require_mount_unwritable_directory_is_fatal` | `EROFS`/`EACCES` from the probe, or a real `0555` directory (POSIX, not root), raise `PersistenceLoadError`, and nothing is read or created |
| (Rev 2.1) `test_require_mount_probe_that_cannot_be_removed_is_fatal` | A `PermissionError` from the probe's unlink raises `PersistenceLoadError("state directory does not allow removing files: PermissionError")`; the next start removes the leftover probe |
| (Rev 2.1) `test_symlink_to_valid_state_is_refused`, `test_dangling_symlink_is_refused`, `test_fifo_is_refused_without_blocking` | POSIX. A symlink (valid or dangling) or a FIFO at the state path raises `PersistenceLoadError` before any open, and nothing is moved |
| (Rev 2.1) `test_fifo_swapped_in_after_lstat_is_refused`, `test_symlink_swapped_in_after_lstat_is_refused` | POSIX. A swap between the `lstat` and the open is refused by the `fstat` check or `O_NOFOLLOW`, without blocking |
| (Rev 2.1) `test_file_swapped_between_lstat_and_open_is_refused`, `test_symlink_swapped_in_without_o_nofollow_is_refused` | A regular file, or (POSIX, with `O_NOFOLLOW` masked off as on Windows) a symlink, swapped in between the `lstat` and the open fails the identity check, and nothing is quarantined |
| (Rev 2.1) `test_quarantine_keeps_a_file_replaced_before_unlink` | A file replaced between the read and the unlink is kept with its new bytes, the backup is removed, a WARNING is logged and the load fails |
| (Rev 2.1) `test_filepath_follows_a_symlink_before_dotdot` | POSIX. `JsonPersistence("base/link/../x").filepath` is `other/x` for `link -> other/subdir`, matching `healthcheck.canonical_path` |
| `test_unreadable_file_is_fatal[permission/isdir/oserror]` | A read raising `PermissionError`, a directory at the path, or a generic `OSError` raises `PersistenceLoadError`. Nothing is renamed or written |
| `test_corrupt_file_is_quarantined[...]` | One case each:<br>- invalid UTF-8;<br>- invalid JSON;<br>- an empty file;<br>- a top-level list;<br>- `schema_version` missing, `"1"`, `true` or `0`;<br>- a section that's a list;<br>- **`NaN`**, **`Infinity`** and **`-Infinity`** literals;<br>- **`1e400`**;<br>- nesting deep enough to raise `RecursionError`.<br>**Each leads to:**<br>- a `bot_state.json.corrupt.<UTC>-<8 hex>` file with the original bytes;<br>- empty trees;<br>- one ERROR log with the reason class and no content |
| `test_quarantine_names_are_unique` | Two quarantines in the same second (clock patched) give two distinct files |
| `test_quarantine_rename_failure_is_fatal` | `os.replace` to the quarantine name raising `OSError` raises `PersistenceLoadError`, and the original stays in place |
| `test_newer_schema_is_fatal_and_untouched` | `schema_version: 2` raises `PersistenceLoadError`. The bytes are unchanged, and there's no quarantine file |
| `test_wrong_container_types_degrade[...]` | One case each:<br>- `update_timers` as a list;<br>- `pending_onboarding` as a string;<br>- a `known_members` entry as an `int`;<br>- `cache.events` as an object;<br>- `cache` as a list.<br>Each drops only that value with a WARNING (path and type only). A private `.corrupt.<suffix>` copy of the original bytes exists, and the next commit writes the cleaned state |
| `test_decode_drop_copy_failure_is_fatal` | The private-copy `os.open` raising `OSError` raises `PersistenceLoadError` |
| `test_int_keys_round_trip` | `-1001897698612`, `0` and `7` at every registered path. Non-canonical keys (`"01"`, `"+1"`, `" 1"`, `"1_0"`, `"-0"`, `"x"`) are dropped with a WARNING. A digit-string key at an unregistered path stays a `str` |
| `test_encoder_key_rules` | At an integer path, a `bool` or `str` key is dropped. Elsewhere, a non-`str` key is dropped. A `str` subclass key becomes a plain `str` |
| `test_cache_round_trip[aware/naive/none/invalid]` | Aware stays aware and equal; naive stays naive. `None`, invalid or missing values decode to a naive `datetime.datetime(1970, 1, 1)`, and `main._cache_needs_refresh` is `True` for them. Events keep their order and fields; fields that aren't `str` become `None`. A `Cache` at a non-`cache` path is dropped |
| `test_known_members_order_preserved` | Insertion order survives a round trip, including after a pop and re-insert (LRU). The file isn't key-sorted |
| `test_unsupported_values_dropped` | `tuple`, `set`, `datetime` and an arbitrary object are dropped with a path- and type-only WARNING, and so is `float("nan")`. A `ChatType` value is stored as a plain `"supergroup"`, and an `IntEnum` as an `int` |
| `test_depth_limit` | A value nested 33 containers deep is dropped with a WARNING on encode. The rest of the state is written |
| `test_serialise_fallback_drops_only_bad_entry` | `_tree` is corrupted with a `set` by direct injection (a simulated bug). The commit still writes every other entry, removes the bad one from `_tree` with one ERROR, and the next commit succeeds |
| `test_lone_surrogate_round_trip` | A name containing `"\ud83d"` round-trips, and the file is pure ASCII |
| `test_stale_temp_cleanup` | `.bot_state.json.ab_c9.tmp` is removed at load. `bot_state.json.corrupt.*`, `other.tmp` and `.bot_state.json.x.y.tmp` remain |
| `test_conversation_and_callback_methods` | `get_conversations` gives `{}` and `get_callback_data` gives `None`. The no-op methods don't write |
| `test_drop_chat_and_user_data` | The entries are removed from the file. Dropping a missing ID doesn't bump the version |
| `test_get_returns_independent_copies` | Mutating a returned dict or `Cache` doesn't change the next `get_*` or the file |
| `test_update_does_not_alias_input` | Mutating a dict after `update_chat_data` doesn't change the next write |

**`apps/bot/tests/test_main.py` changes:**
- **`TestPostCreateRefresh::test_post_create_pickle_round_trip`** (`:3482-3538`, 2 cases) becomes `test_post_create_json_round_trip`, with the same `marking` parametrisation and assertions.
  - It changes only the persistence classes: `JsonPersistence(tmp_path / "bot_state.json")` for writer and reader. `reader.set_bot(app.bot)` is kept.
  - `unmarked` still asserts `CFG_ID not in stored`.
- **`TestPendingDuplicates::test_stored_entry_is_primitive_and_pickles`** (`:2178-2206`) becomes `..._and_serialises`.
  - It keeps the `_is_primitive` check (`:2006-2011`).
  - The `pickle` round trip (`:2206`) is replaced by an encode, write and load through `JsonPersistence` in `tmp_path`. The decoded `chat_data` must equal the original.
- **Remove `import pickle`** (`:7`) only if nothing else in the file uses it after these edits.
- **New `TestBuildApplication`:**
  - `register_handlers` is called once;
  - `error_handler` is registered;
  - `application.post_init` and `application.post_shutdown` are `functools.partial` objects whose `keywords == {"heartbeat_path": <given>}`;
  - the persistence object is the one passed in;
  - (Rev 2.1) `test_only_a_successful_get_updates_is_the_first_poll`: with `HTTPXRequest.do_request` patched, a failing `getUpdates` and a successful `deleteWebhook` leave `_has_polled(app)` false, and a successful empty `getUpdates` makes it true.
  - (Rev 2.1) `test_bot_matches_the_default_builder_bot`: the bot is an `ExtBot` whose two requests, base URL, defaults, rate limiter and callback data cache match a stock `ApplicationBuilder().token(...)` bot.
  - (Rev 2.1) `test_an_update_that_fails_to_decode_leaves_the_gate_closed`: a `getUpdates` whose `Update.de_list` raises leaves `_has_polled(app)` false.
  - (Rev 2.1) `test_only_an_empty_page_means_the_backlog_is_fetched`: an empty page opens the gate, with no limit or `limit=5`; pages of 1, 50, 99 or 100 updates, and 4 with `limit=5`, don't.
  - (Rev 2.1) `test_pages_with_updates_wait_for_the_next_empty_page`: a full page of 100, a failed call and a short page of 3 leave the gate closed, a following empty page opens it, and a later full page doesn't close it again.
  - (Rev 2.1) `test_catch_up_polls_return_at_once`: until the gate opens, `getUpdates` is sent with `timeout=0` and the base read timeout, whether the caller asked for a 10 s `timedelta` or `10`; after it opens, the caller's `10` goes out with a read timeout 10 s longer, and a call with no timeout sends none.
- **New `TestPostInit`**, using a real `Application` built with `.updater(None)` plus a `JobQueue`, or the existing context mocks:
  - the configured announcement job is registered (existing behaviour);
  - an `int`-keyed `update_timers` entry restores `update_{chat_id}`, and the configured chat is skipped;
  - one `onboarding-restore` job is scheduled with `when=1` and `job_kwargs == RESTORE_JOB_KWARGS`;
  - **the initial heartbeat is written during `post_init`**: the file exists under `tmp_path` before any job runs;
  - a `heartbeat` repeating job exists with `interval=30` and `first=30`;
  - with `heartbeat_path=None`, no heartbeat file and no `heartbeat` job;
  - with `write_heartbeat` raising `OSError`, there's a WARNING and `post_init` completes.
- **New `TestPostShutdown`:**
  - the heartbeat is removed;
  - a missing heartbeat is fine;
  - an `OSError` on removal is logged;
  - the state file at a different `tmp_path` is untouched.
- **New `TestRun`**, with `build_application`, `JsonPersistence` and `remove_heartbeat` patched:
  - **Happy path.** `run_polling` is called with exactly `drop_pending_updates=False`, `bootstrap_retries=-1` and `allowed_updates=Update.ALL_TYPES`, and the return value is `0`.
  - `run_polling` raising `PersistenceLoadError` gives a return value of `1`, one CRITICAL log, and the heartbeat removed.
  - `persistence.last_commit_failed = True` after `run_polling` returns gives `1`.
  - Any other exception from `run_polling` propagates, and the heartbeat is still removed.
  - **Integration case.** A real `JsonPersistence(require_mount=True)` on an unmounted `tmp_path`, and a real `build_application` with `ExtBot.initialize` patched: `run()` returns `1`, **no state file is created**, and `post_shutdown` ran. That last point needs a real `run_polling`, so it uses the **non-network** pattern: `Application.initialize` is the first call that fails, so nothing reaches Telegram. Skip it on Windows if PTB's signal setup interferes, and say so in the test.
- **`TestUpdateAnnouncement::test_finished_loops_are_not_kept_alive`** (`:642-659`): no change, unless the §5.3 `ResourceWarning` investigation finds the source there.

**New `apps/bot/tests/test_healthcheck.py`:**
- `write_heartbeat` then `is_fresh(path)` is `True`, and the write leaves no temp file.
- With `now` injected:
  - an age of 89 s is fresh;
  - 91 s is stale;
  - an mtime 10 s in the future is fresh;
  - 31 s in the future is stale.
- A missing file gives `False`, and so does `os.stat` raising `PermissionError`.
- `main()` reads `HEALTHCHECK_FILE` from `os.environ`, set with `monkeypatch.setenv`, and returns `0` or `1`.
- `heartbeat_path()` strips whitespace and falls back to `default_heartbeat_file()`.
- `default_heartbeat_file()` returns `/tmp/ravebot-heartbeat` with `os.name == "posix"`. With `"nt"`, it returns a path under `tempfile.gettempdir()`.
- **Importing `healthcheck` has no side effects.** In a subprocess, `python -c "import healthcheck, sys; assert 'settings' not in sys.modules and 'utils' not in sys.modules"` runs with an empty environment and no `BOT_TOKEN`. Also patch `tempfile.gettempdir` to raise and confirm the import still succeeds.
- `remove_heartbeat` on a missing file doesn't raise.

**`apps/bot/tests/test_onboarding.py` changes:**
- Patch `onboarding.time.time` to a constant in the welcome tests that assert exact entries.
- Extend `make_entry` (`:75-90`) with optional `joined_at`, `chat_type` and `warned_at` keyword arguments, added to the dict only when given. Every non-welcome fixture stays unchanged.
- **`TestEnrollment`** (`:1618`):
  - update the exact assertions at `:1633`, `:1640` and `:1738` to expect `joined_at=<const>` and `chat_type="supergroup"`, or `"group"` per the test's chat;
  - add `test_joined_at_and_chat_type_are_plain`, which checks `type(entry["chat_type"]) is str` and `type(entry["joined_at"]) is float`.
- **`TestEnrollment::test_enrollment_pickle_subtrees`** (`:1863-1882`):
  - `assert_plain` (`:1873-1878`) also accepts `float` (`:1874`);
  - add a `JsonPersistence` round trip of the same subtrees next to the pickle one.
- The `pickle.dumps(context.chat_data) == before` snapshots (for example `:1403` and `:1968`) stay.
- **`warn_idle` tests:**
  - on a successful warning send, `entry["warned_at"]` equals the patched `time.time()`, next to `warn_msg_id`, and the chat is marked for persistence as today;
  - on a failed send, neither field is set, and the 1800 s kick is still scheduled.
- **New `TestRestoreOnboardingJobs`**, with `now` fixed. It uses `application.chat_data`, a `job_queue` mock exposing `run_once` and `get_jobs_by_name`, and a `mark_data_for_update_persistence` mock:
  - **Not warned, due later** (`joined_at = now - 3600`): `warn_idle` with `when = 5400 - 3600 = 1800` (`WARN_DELAY_SECONDS` is 5400, `onboarding.py:47`).
  - **Not warned, overdue:** `when == RESTORE_MIN_DELAY_SECONDS` (60).
  - **Warned with a valid `warned_at`** (`now - 600`): `kick_idle` with `when = 1800 - 600 = 1200`.
  - **Warned with an overdue `warned_at`:** `when == 60`.
  - **Warned, but `warned_at` missing or invalid:** `when == KICK_DELAY_SECONDS` (1800), `warned_at` is set to `now`, and the chat is marked.
  - **The kick never derives from `joined_at`.** With a warning sent late (`joined_at = now - 9000`, `warned_at = now - 60`), `when == 1740`.
  - **Invalid `joined_at`** (`True`, `"x"`, `nan`, `inf`, `0`, `-5`, `now + 301`): re-stamped to `now`, the chat marked, and the full window applies. `now + 299` is accepted.
  - **Skipped and left in place, with one aggregated WARNING:**
    - a missing `chat_type`, or `"channel"`;
    - a non-dict entry;
    - a non-int key;
    - a non-`str` generation.
  - **Idempotency.** An existing live job for the member, either `onboarding_job_name(...)` or the legacy `str(user_id)`, is skipped.
  - **Every scheduled call** passes `data={"generation": ..., "chat_type": ...}`, `name=onboarding_job_name(chat_id, user_id)` and `job_kwargs=RESTORE_JOB_KWARGS` (`misfire_grace_time=None`).
  - **Return value:** counts only scheduled jobs.
  - **`restore_onboarding_job`** calls `restore_onboarding_jobs(context.application, now=time.time())` and logs counts only.
  - (Rev 2.1) `test_restore_waits_for_the_first_successful_poll`: with the updater running but `polled()` false, it only reschedules itself (`when=5`); once `polled()` is true it restores. `test_first_poll_watch_does_not_keep_the_application`: the registry doesn't keep a dropped application alive.
- **End-to-end with a real `JobQueue`.** Build an `Application` with `.updater(None)` and start the job queue in the test loop.
  - **Slow bootstrap.** Register the bootstrap job, then advance past the 300 s misfire window before the queue starts: patch the scheduler clock, or start the queue later with `when` in the past. The job still runs (`misfire_grace_time=None`), and so do restored jobs with a past due time.
  - **Second restart.** Restore, run `warn_idle` (which stamps `warned_at`), then "restart" by restoring again 100 s later. The scheduled kick is `1800 - 100`, not 60.
  - (Rev 2.1) **Slow first poll.** With the updater running and `getUpdates` not yet caught up, thirteen 5 s restore retries (over 60 s) schedule no member job. Once it has caught up, the overdue kick is restored with `when=60`.
  - (Rev 2.1) **Busy queue.** With an update left in the queue, thirteen deferrals (over 120 s) each reschedule the kick with `queue_deferrals` counting up and `misfire_grace_time=None`. Once the queue drains, a deferred kick 400 s late, past the old 300 s grace, still runs and bans.
  - **Generation mismatch.** A restored `warn_idle` whose generation doesn't match (the member rejoined) is a no-op, through the existing `_entry_matches`.
  - **`chat_type` flows through.** A restored `kick_idle` passes `chat_type="supergroup"` to `_remove_member`. The supergroup branch sets `until_date` (`:439-441`); with `"group"`, no `until_date` (`:442-443`).

**`apps/bot/tests/test_models.py` changes:**
- Keep `LEGACY_PICKLE` (`:8-19`), `test_legacy_pickle_renders_null_fields` (`:89-100`) and `test_legacy_non_string_field_renders_blank` (`:104-121`) unchanged (§3.7).
- Add a parametrized `test_str_accepts_iso_variants`, using the `%d.%m` outputs:

  | Input | Output |
  |---|---|
  | `"2026-12-19T23:00:00"` | `19.12` |
  | `"2026-03-29T00:30:00+01:00"` (UK DST start) | `29.03` |
  | `"2026-10-25T01:30:00+00:00"` (DST end) | `25.10` |
  | `"2026-10-25T23:30:00-07:00"` | `25.10`: no UTC conversion |
  | `"2026-12-19T22:00:00Z"` | `19.12` |
  | `"2026-12-19T23:00:00+0100"` | `19.12` |
  | `"2026-12-19"` | `19.12` |
  | `"2026-1-5T10:00:00"` (unpadded, via the `strptime` fallback) | `05.01` |

- Add `test_str_degrades_on_bad_start_time`: `"garbage"`, `""`, `"2026-13-40T00:00:00"`, `None` and `123` render `<b>--.--</b>` with the rest of the line intact, and `models.logger.warning` (patched) is called with the type name only.
- Add `test_format_rave_message_survives_one_bad_event`, here or in `test_main.py`: three events, the middle one malformed. All three lines render.
- Add `test_json_cache_with_null_fields_renders_blanks`, the JSON counterpart of `test_legacy_pickle_renders_null_fields`.
- Add `test_models_imports_without_settings`: in a subprocess with an empty environment, `import models` succeeds and `"settings" not in sys.modules`.

**`apps/bot/tests/test_settings.py` changes** (`reload_settings` at `:6`). Add an `admin_id` parameter (default `"123456"`; `None` means `delenv`), and patch `dotenv.dotenv_values` to `{}` (§6.2).
- **`ADMIN_ID`:**
  - `"42"` and `" 42 "` give `42`;
  - `"0"`, `"-5"`, `"abc"`, `""`, `"   "` and an unset value raise `ValueError("ADMIN_ID must be an integer >= 1")`. The message never contains the raw value.
- **`ANNOUNCEMENT_CHAT_ID`:**
  - `"-1001897698612"` gives that `int`;
  - `"12345"` is accepted;
  - unset, `""` (existing `:72`) and `"   "` give `None`;
  - `"0"`, `"abc"` and `"1.5"` raise `"ANNOUNCEMENT_CHAT_ID must be a non-zero integer"`, without the raw value.
- **`_parse_int_env` unit tests:**
  - the three message variants;
  - `from None` (`__cause__ is None` and `__suppress_context__`);
  - the existing `min_value` callers are unchanged: `test_invalid_bounded_env` (`:94-114`) passes as it is.
- **`PersistenceConfiguration`:**
  - the defaults: `bot_state.json`, `require_mount is False`, and `healthcheck_file == default_heartbeat_file()`;
  - overrides, including whitespace stripping;
  - `PERSISTENCE_REQUIRE_MOUNT` values `1`, `true`, `YES`, `0`, `no` and `""` map correctly;
  - `"ture"` raises;
  - `PERSISTENCE_PATH` and `HEALTHCHECK_FILE` resolving to the same file (`tmp_path/x` and `tmp_path/./x`) raise `"PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files"`;
  - (Rev 2.1) POSIX, with `base/link -> other/subdir`: `base/link/../hb` next to a heartbeat at `base/hb` is refused (the lexical forms match), and `base/link/../bot_state.json` is stored as `other/bot_state.json`, equal to `JsonPersistence(raw).filepath`.
  - (Rev 2.1) `test_same_directory_names_that_differ_only_in_case_clash` on every OS (`bot_state.json`/`BOT_STATE.JSON` and `straße`/`STRASSE`); `test_names_differing_in_case_in_different_directories_are_allowed`; `test_two_names_for_one_existing_file_clash` (a hard link); `test_names_differing_in_case_under_one_directory_spelled_twice[same/vanished]` (two existing directories that `samefile`, patched, calls one, with no files yet: they clash, and a `samefile` that raises `FileNotFoundError` counts as not the same); `test_a_same_file_check_that_cannot_stat_fails_closed[file/directory]` (a one-shot `EIO` from `samefile`, on the two existing files or on the two directories of case-folded names, propagates and stops startup); `test_a_path_under_a_regular_file_is_not_another_name` (a state path under a regular file is accepted, its `NotADirectoryError` or, on Windows, `FileNotFoundError` counting as not the same); `test_persistence_paths_must_name_a_file` for each variable with a trailing `os.sep`, `/`, `/.` and `/..` after an existing file.
  - (Rev 2.1) `test_healthcheck.py`: `test_canonical_path_refuses_a_directory_spelling` (empty, blank, trailing separators, `.` and `..`), and `test_main_fails_cleanly_on_a_directory_spelling` returns 1.

**Protected tests** (`test_ra.py`, `test_dice.py`, `test_events_calendar.py`, `test_utils.py`) are unchanged and must pass as they are on PTB 22.6. They did in recon.

**There are no lease tests**, because `lease.py` doesn't exist (§4.2).

### 9.2 Acceptance criteria

1. **CI is green** on the PR (`Test and Lint`):
   - `black --check --diff .` and `flake8 --select=E9,F63,F7,F82` pass in `apps/bot` with the pinned versions (§5.2);
   - `pytest` passes on Python 3.11 with the §5.1 and §5.2 pins;
   - the collected count is 966 plus the new tests, with the exact number stated in the PR.
2. **No pickle in production code.** `git grep -nE "PicklePersistence|import pickle|pickle\.load" -- apps/bot ':!apps/bot/tests'` returns nothing.
3. **Protected files are untouched.** `git diff --stat origin/main -- apps/bot/ra.py apps/bot/dice.py apps/bot/events_calendar.py apps/bot/utils.py apps/bot/handler_utils.py apps/bot/text.py apps/bot/graphql_query_template.json apps/bot/tests/test_ra.py apps/bot/tests/test_dice.py apps/bot/tests/test_events_calendar.py apps/bot/tests/test_utils.py` is empty.
4. **Access policy is unchanged**: no new admin checks, and no handler body changes.
   - `git diff origin/main -- apps/bot/main.py` touches only:
     - the import block (`:1-89`);
     - the startup code that replaces the `__main__` block (`:1108-1152`, §7.1).
   - `register_handlers` (`:1064-1105`) and every handler and helper between `:90` and `:1105` are unchanged.
   - `should_ignore_command` (`handler_utils.py:20`) is protected by criterion 3.
5. **Onboarding changes are surgical.** `git diff origin/main -- apps/bot/onboarding.py` is limited to:
   - the `Entry` fields;
   - the pass-1 stamp;
   - the `warned_at` stamp in `warn_idle`;
   - the new constants;
   - `restore_onboarding_job` and `restore_onboarding_jobs`;
   - the module docstring (§3.8).
6. **The dependency split is clean.** `apps/bot/requirements.txt` contains exactly the six runtime pins (§5.1), with no `pytest*`, `flake8` or `black`. `apps/bot/requirements-dev.txt` includes it with `-r requirements.txt`.
7. **The image is right.** `docker build apps/bot` succeeds, and:
   - `docker run --rm --entrypoint id <img>` prints `uid=10001(appuser) gid=10001(appuser) groups=10001(appuser)`;
   - `docker run --rm --entrypoint ls <img> -a /home/appuser/app` shows no `tests`, `pytest.ini`, `requirements-dev.txt`, `.env` or `bot_state.json*`, but does show `healthcheck.py` and `persistence.py`;
   - `docker inspect --format '{{json .Config.Healthcheck}}' <img>` shows the new check with `StartPeriod` 60 s.

   Run this locally if Docker is available. Otherwise the deploy workflow's image build is the gate, and the PR says so.
8. **Local smoke run**, if the builder has a dev bot token (optional):
   - `python main.py` with the defaults creates `bot_state.json` with `schema_version: 1` within about 60 s, and the heartbeat file exists right after startup;
   - Ctrl+C leaves valid JSON and removes the heartbeat;
   - restarting loads the state (an INFO log with counts);
   - `PERSISTENCE_REQUIRE_MOUNT=1` with a non-mount directory exits with status 1 and a CRITICAL log, and creates no file.
9. **No secrets in workflow output.** Neither workflow prints secret values. Every new `az` call uses `--query` with explicit non-secret fields, or `--output none`.
10. **The docs are accurate** (§8.2). They contain no PostgreSQL, `apps/updater`-as-active, TimeTree, `@np_dgm`, "manual deploy", ruff/120 or `lease` references, and they document the public-group/private-non-admin command policy.
11. **The spec is committed** at its intended path, and no `apps/bot/lease.py` or `apps/bot/tests/test_lease.py` exists.

### 9.3 Builder pre-merge checks (no Azure mutation)

- **Tags and pins.** Check the `pre-commit` mirror tags (`black-pre-commit-mirror` 26.12.0, `flake8` 7.5.0) and the PyPI pins. Use the proxy index (§1.5), with `pip download --no-deps` or `pip index versions`, never `pip install` into the system.
- **The `ResourceWarning` investigation** (§5.3).
- **The ARM API version.** Read-only: `az rest --method get --url "https://management.azure.com<app id>?api-version=2025-01-01" --query "properties.runningStatus" -o tsv` returns `Running`, which proves the field exists at that version.
- **The CI identity's role.** Read-only: `az role assignment list --assignee <AZURE_CLIENT_ID> --scope /subscriptions/<sub>/resourceGroups/ravebot-rg --query "[].roleDefinitionName" -o tsv` includes `Contributor`, or a role with the `stop`/`start` actions (§4.3 step 8). The client ID is a repository secret, but it isn't sensitive. Read it from the Azure Portal, not from Actions logs.
- **The grace period field.** Confirm `properties.template.terminationGracePeriodSeconds` in the ACA ARM schema for the `api-version` the CLI uses (§4.1 step 6).
- **Owner results.** The Owner's drain rehearsal results (§4.2) are recorded in the PR **before** it's marked ready.

### 9.4 Live Azure rollout checklist (Owner, in order)

**Before merging (§4.1):**

1. Run steps 0–4: the admin notes, the **drain rehearsal**, the storage account, the share, and the environment storage.
2. Run step 5 (stop) and step 6 (volume, mount and grace period while stopped). Then verify, read-only and without printing secrets:
   - the §4.3 guard checker, run locally against the same projection, passes;
   - the registry and secret-name comparison from step 6 matches;
   - `az containerapp revision list -g ravebot-rg -n ravebot --all --query "[].{name:name,active:properties.active,replicas:properties.replicas}" -o table` shows no replicas;
   - `az rest --method get --url "https://management.azure.com<app id>?api-version=2025-01-01" --query "properties.runningStatus" -o tsv` prints `Stopped`.
3. Confirm the temporary YAML directory is gone (the step 6 `finally`) and that no YAML file was committed.

**Merge (§4.1 step 7), then the automatic deploy:**

4. The `Azure Deploy` run shows:
   - "Verify state volume is configured" ✔;
   - "Drain the running replica" ✔ (Rev 2.1: it stops again and polls the operation, which takes about 7 s);
   - Deploy ✔;
   - "Start the app" ✔ (record the duration; it includes the wait until `grace + 5` s after the stop);
   - "Verify state volume after deploy" ✔, with no grace-period warning;
   - "Recover a stopped app" skipped;
   - Promote and Release ✔.
5. **The revision logs** (`az containerapp logs show -g ravebot-rg -n ravebot --type console --tail 100`) show:
   - `State file: /home/appuser/data/bot_state.json (require_mount=True)`;
   - `No state file; starting empty`;
   - `Startup restore: …`;
   - `Restored 0 onboarding timers`;
   - polling started.

   They show no CRITICAL line and no `Conflict`.
6. **Files on the share**, names and metadata only:
   ```powershell
   $KEY = az storage account keys list -g ravebot-rg -n $ACCT --query "[0].value" -o tsv; Assert-Az "keys"
   try {
     az storage file list --account-name $ACCT --account-key $KEY --share-name ravebot-data `
       --query "[].{name:name,size:properties.contentLength,modified:properties.lastModified}" -o table
   } finally { Remove-Variable KEY }
   ```
   Within about 60 s of bot activity, expect `bot_state.json` with no `*.tmp` and no `*.corrupt.*`. Run it again after more activity: `modified` advances.
   - This proves `mkstemp`, file `fsync` and `os.replace` over an existing file work on the real Azure Files SMB mount with the configured `uid`/`gid` and modes.
   - It doesn't prove remote durability of directory metadata (§3.5).
7. The bot posts and pins a new announcement in the configured chat (fresh start, §3.7). An admin **unpins the old one**.
8. `/rave` works in the group, and `/status` works for the admin. `/status` shows the last announcement update.
9. Re-run `/set` in every chat recorded in §4.1 step 0.

**Durability and handover:**

10. **Restart survival.** Run `az containerapp revision restart -g ravebot-rg -n ravebot --revision <active>`.
    - This restarts the replica of the **same** revision. It doesn't create a revision, and it isn't drained by CI (§4.2 scope table).
    - The logs show the state loaded with non-zero counts: (Rev 2.1) `Loaded bot state (bot_data_keys=…, chats=…, users=…)`.
    - The next scheduled update **edits** the pinned announcement instead of posting a new one: `announcement_id` survived.
    - `/set` timers are restored ("Restored manual hourly update timer").
11. **Revision handover survival.** It must be a **real new revision**, so never use a same-SHA `workflow_dispatch`: it reuses the image digest and may create no new revision. Use either:
    - **(a) Preferred.** The next ordinary CI deploy of a **new commit** on `main`, for example the first post-Phase-4 change, or a docs-only commit if one is due. Confirm `latestRevisionName` changed (record it before and after).
    - **(b) Owner, on demand.** POST `stop`, wait for `Stopped`, run `az containerapp update -g ravebot-rg -n ravebot --revision-suffix p4verify1 --output none` (a revision-scope change with the same image), POST `start`, and wait for one replica on the new revision.
      - (Rev 2.1) As in the workflow, wait for each operation to finish before the next call (or 409 `ContainerAppOperationInProgress`), and send `start` only once at least `grace + 5` s (65 s) have passed since the stop operation finished.

    Then confirm:
    - a new revision name;
    - the state loaded;
    - the announcement **edited, not re-posted**;
    - no `Conflict` / `terminated by other getUpdates` lines;
    - the volume and mount still present (the §4.3 guard, run locally).
12. **Volumes survive routine deploys.** After the next CI deploy, the workflow's "Verify state volume after deploy" passes. That shows the routine `update --image` preserved `volumes` and `volumeMounts`.
13. **Onboarding continuity** (optional, with a test account). Join the group without `#whois`, then do a handover (11b) within 90 minutes. Check that:
    - the logs show `Restored 1 onboarding timers`;
    - the warning arrives about 90 minutes after the original join, or at least 60 s after polling resumes if that's already overdue;
    - a `#whois` before the warning cancels it.
14. **Zero unexpected errors in Log Analytics**, in the hour after rollout. This uses core `az rest`, the same call as Phases 1–3, and needs no `log-analytics` extension:
    ```powershell
    $body = @{ query = 'ContainerAppConsoleLogs_CL | where ContainerAppName_s == "ravebot" and TimeGenerated > ago(1h) | where Log_s has_any ("ERROR", "CRITICAL", "Traceback", "Conflict", "corrupt", "Final state write failed") | summarize count() by RevisionName_s' } | ConvertTo-Json -Compress
    $bodyFile = New-TemporaryFile
    try {
      Set-Content -Path $bodyFile -Value $body -Encoding utf8NoBOM
      az rest --method post `
        --url "https://api.loganalytics.io/v1/workspaces/e5d679c1-6323-48cd-98be-0efa6833a3d1/query" `
        --resource "https://api.loganalytics.io" `
        --body "@$bodyFile" `
        --query "tables[0].rows" -o json
      Assert-Az "log analytics query"
    } finally { Remove-Item $bodyFile -Force }
    ```
    - Expected: `[]`, with counts only and no log content.
    - If it isn't empty, inspect those rows with a narrower `project` query. An ERROR from an external API (Teamup, RA, Dice) is pre-existing behaviour, but still gets reviewed.
15. **Dependabot.** `gh api repos/ncksol/ravebot/dependabot/alerts/3 --jq .state` and the same for `/4` both return `fixed`.
16. **Rollback note.** See the rollback caveat in §4.1. Use stop → update → start, and re-check the pinned announcement, the `/set` timers and pending onboarding after any rollback or roll-forward.

## 10. Builder/Author calls (for user review)

**User decisions aren't listed here** (§2.2):
- the CI drain replacing the lease;
- `drop_pending_updates=False` with `bootstrap_retries=-1`;
- Azure Files with account-key auth, the mount options and the 60 s grace period;
- the clean cutover.

Rows 1–14 match §2.3. Rows 15–29 are smaller calls made inside the sections.

| # | Call | Alternative considered | Section |
|---|---|---|---|
| 1 | Drain with the ARM `stop`/`start` actions through `az rest`. A rehearsal on a throwaway app is mandatory before production | `--min-replicas 0 --max-replicas 0` (invalid: `maxReplicas` must be ≥ 1, and scale changes are revision-scope, so they overlap); single-mode `revision deactivate` (the fallback if the rehearsal fails). The lease is rejected outright (§4.2 rejected options) | §4.2 |
| 2 | Drain timeout of 180 s (the 60 s grace plus platform overhead). Fail closed before the image update | 90 s, as the brief suggested: too close to the 60 s grace, so a slow but healthy stop would fail the deploy | §4.3 |
| 3 | Start fresh: the existing `bot_data` pickle isn't imported. Re-pin and re-`/set` once | A trusted one-off export from the live replica | §3.7, §4.1 |
| 4 | Pin PTB **22.6**: its source was read for this design and the 966 tests passed on it | 22.8 (latest, but not exercised); left for a routine bump | §5.1 |
| 5 | `apps/bot/requirements-dev.txt` (`-r requirements.txt` plus test and lint pins). The root `requirements-dev.txt` includes it, plus mypy, pre-commit and stubs | A root-only dev file; `pyproject` optional dependencies | §5.2 |
| 6 | Onboarding entries record `joined_at`, `chat_type` and `warned_at`. A post-start bootstrap job restores them with `misfire_grace_time=None` and a 60 s floor. The post-warning window is never shorter than 30 minutes | No restore, so pending members are never warned or kicked after a deploy; restoring directly in `post_init`, where deadlines become absolute before polling starts | §3.8 |
| 7 | Compact ASCII JSON (`ensure_ascii=True`), insertion-ordered, no `sort_keys` | Pretty UTF-8: lone surrogates in names fail to encode | §3.3 |
| 8 | A corrupt file (parse or schema failure of a readable file) is quarantined as `<path>.corrupt.<UTC>-<8 hex>`, and the bot starts empty. An unreadable file, a missing directory, a newer schema or a failed quarantine rename is fatal | Always fatal (a crash loop on one bad file); always start empty (masks I/O errors and overwrites good state) | §3.6 |
| 9 | `PERSISTENCE_REQUIRE_MOUNT=1` in production: startup fails if the state directory isn't a mount point | Warn and keep running (Revision 1); no check (silently writes to the ephemeral disk) | §3.6, §4.3, §6.2 |
| 10 | A failed final write sets `last_commit_failed`, and `run()` returns exit code 1. `flush()` logs at ERROR and doesn't raise, so `post_shutdown` still runs | Raise from `flush()`, which would skip `post_shutdown`; ignore it, which falsely implies the state was saved | §3.4, §7.1 |
| 11 | Remove the `[tool.ruff*]` config and the ruff hooks. Black (88, py311) and `flake8 --select=E9,F63,F7,F82` become the local hooks. This **narrows** local pre-commit checks to what CI enforces | Keep ruff realigned to 88/py311 as a third tool; keep the drifted py39/120 config, which fights black | §8.1 |
| 12 | Cutover order: warn the admin and record the `/set` timers; stop; apply the mount YAML while stopped; let the Phase 4 deploy start the app. The old image never runs with the mount | A mount-only edit on the running old image (two resets and two re-pins) | §4.1 |
| 13 | `HEALTHCHECK_FILE` keeps its default (`/tmp/ravebot-heartbeat` on POSIX) and isn't set in the workflow | Set it explicitly in `--set-env-vars` | §4.3, §7.3 |
| 14 | `models.py` logs through `logging.getLogger("utils.models")`. It inherits the `utils` handler and JSON formatter without importing `settings` | `from utils import logger` (pulls in `settings` at import); `logging.getLogger(__name__)` (no handler) | §6.1 |
| 15 | Unknown `PERSISTENCE_REQUIRE_MOUNT` values (for example `ture`) raise | Treat them as false, which silently disables the check | §6.2 |
| 16 | `joined_at` is processing time, not `message.date` | `message.date`, which punishes members whose join arrived in a backlog | §3.8 |
| 17 | Restore skips invalid entries (bad key, type, `generation` or `chat_type`) and leaves them in place, with one aggregated WARNING of counts | Delete them, which loses evidence and risks dropping data a later fix could use | §3.8 |
| 18 | `bootstrap_retries=-1` (retry forever; `InvalidToken` still aborts). Because it also wraps `initialize()`, a `PersistenceLoadError` is still fatal | A positive count, which crash-loops through ACA restarts | §5.3 |
| 19 | Pin `urllib3==2.8.0` explicitly (CI already resolves it) | Leave it transitive | §5.1 |
| 20 | Pin `black==26.12.0` and `flake8==7.5.0`. Any reformat goes in a separate formatting-only commit | Leave them unpinned (as today) | §5.2 |
| 21 | `terminationGracePeriodSeconds: 60` is set in the one-time YAML. The workflow only warns if it differs | Fail the deploy on a mismatch | §4.1, §4.3 |
| 22 | Don't set `PERSISTENCE_PATH` in the Dockerfile; the workflow sets it | Bake the share path into the image, which breaks plain `docker run` and local development | §7.2 |
| 23 | Heartbeat: an explicit write in `post_init`, then every 30 s (`first=30`), in `/tmp`, stale after 90 s or more than 30 s in the future. Docker `--start-period=60s` | A deeper `getUpdates` probe; a heartbeat on the share; `first=0` (doesn't run during `post_init`) | §7.1, §7.3 |
| 24 | `PERSISTENCE_PATH` and `HEALTHCHECK_FILE` must resolve to different paths, or settings raise `ValueError` | No check: heartbeat cleanup could delete state | §6.2 |
| 25 | Name the entry point `run() -> int`, with `sys.exit(run())` | `main()`, which clashes with the module name in logs and tests | §7.1 |
| 26 | `Event.__str__` shows the date as written (no timezone conversion): `fromisoformat` first, then the legacy `strptime`, then `--.--` | Convert to `CalendarConfiguration.timezone`, which changes today's output | §6.1 |
| 27 | A missing `ADMIN_ID` raises `ValueError` (not `KeyError`) | Keep `KeyError` | §6.2 |
| 28 | Keep the legacy-pickle model tests in `test_models.py`, which use `PicklePersistence` in tests only | Delete them | §3.7 |
| 29 | Remove the stale Fly.io lines from `.dockerignore`. The Windows-only integration case in `test_main.py` may skip if PTB's signal setup interferes, and must say so | Leave the lines; force the test on Windows | §7.4, §9.1 |

## 11. Unverified items to confirm during build or rollout

**Azure Container Apps drain (§4.2 rehearsal; blocks cutover step 5):**
- ARM `stop` sends SIGTERM and honours `terminationGracePeriodSeconds: 60` before SIGKILL.
- An image update while the app is stopped creates the new revision without starting it.
- `start` runs exactly one replica of the latest revision and none of the older ones.
- Repeated `stop`/`start` calls are harmless.
- A drained revision reports `properties.replicas` as `0`, not `null`, in `revision list --all`.
- Real drain and start times, which replace the 0.5–2 minute estimate.
- The `CONTAINER_APP_REVISION` variable, which the rehearsal script logs, is injected.

**Azure configuration:**
- The `az containerapp update --yaml` round trip keeps registries, identity and secret references, and `terminationGracePeriodSeconds` sits where the schema expects it (§4.1; checked in §9.3).
- The CI identity can run `stop`/`start` and `GET` on the app. Its existing update rights imply this, but no role assignment was read (§9.3).
- The GitHub runner's `az` CLI version still preserves volumes on `update --image --set-env-vars`. This is source-checked for 2.83.0 and enforced by the post-deploy guard.

**Azure Files SMB behaviour** (live checklist §9.4):
- `os.replace` over an existing file on the share.
- File `fsync` before the replace.
- Directory `fsync` results. On Linux CIFS, it can return 0 without flushing remote metadata (§3.5).
- `O_EXCL` creation of the quarantine copy.
- `os.path.ismount` returning `True` for the CIFS mount, which the `PERSISTENCE_REQUIRE_MOUNT` check relies on.

**Build and tooling:**
- The exact pin set (§5.1, §5.2) resolves and passes on Python 3.11 in CI.
- The pre-commit tags exist: black-pre-commit-mirror `26.12.0` and flake8 `7.5.0`.
- `black==26.12.0` reformats nothing on `main`. Recon passed `--check` with the local black; CI must confirm with the pinned one.
- The source of the Windows `ResourceWarning` (`ProactorEventLoop`) seen under PTB 22.6. It isn't attributed to any test without proof (§5.3).
