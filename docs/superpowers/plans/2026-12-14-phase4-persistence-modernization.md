# Phase 4 Persistence & Modernization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the bot's ephemeral pickle file with schema-versioned, atomically written JSON state on an Azure Files mount, keep onboarding timers across restarts, move to PTB 22.6 with a clean runtime/dev dependency split, harden `models`/`settings`, add a live Docker heartbeat, and make every deploy single-writer (stop → update → start).

**Architecture:** A new `apps/bot/persistence.py` (`JsonPersistence(BasePersistence)`) owns load, strict decode, encode and atomic writes. `main.py`'s `__main__` block becomes module-level `build_application`/`post_init`/`post_shutdown`/`run`, which wire persistence, an onboarding restore bootstrap job (`onboarding.restore_onboarding_jobs`) and a heartbeat written by the stdlib-only `healthcheck.py`. The deploy workflow refuses to run without the provisioned volume, drains the app with ARM `stop`, deploys, starts it and verifies; the one-time storage provisioning and cutover are Owner work, out of band (spec §4.1).

**Tech Stack:** Python 3.11; python-telegram-bot[job-queue] 22.6 (APScheduler 3.11); requests 2.33.0; pytest 9.0.3, pytest-asyncio 1.3.0, pytest-mock 3.15.1; black 26.12.0; flake8 7.5.0; Docker `python:3.11-slim`; GitHub Actions with Azure CLI (`az rest`, ARM `api-version=2025-01-01`); Azure Container Apps with Azure Files (SMB).

**Spec:** `docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md` (Rev 2, SHA-256 `3E94C2F08EBF0FDC0F12EE88976A38574D2243A943C72A7CCE3EE4B79B14C0C9`). Section numbers (§) below refer to it. Read it with this plan: fixed copy, code shapes and rationale live there and are not repeated here.

## Global Constraints

- Base: `origin/main` = `9bb4e6d889f63fcd2a10dd97f1b774cd6082f8d0`. Branch work only; the PR merges only at cutover step 7 (§4.1).
- Group commands (`/createevent`, `/update`, `/rave`, `/calendar`, `/help`) are intentionally open to all group members; ignore private chat commands except from `ADMIN_ID`. No new admin checks and no handler body changes (acceptance 4).
- Keep all user-facing Telegram messages in Russian (`text.py`, `ParseMode.HTML`). `"--.--"` is ASCII punctuation, not new copy. No new user-facing text.
- Protected, never edited (acceptance 3): `apps/bot/ra.py`, `apps/bot/dice.py`, `apps/bot/events_calendar.py`, `apps/bot/utils.py`, `apps/bot/handler_utils.py`, `apps/bot/text.py`, `apps/bot/graphql_query_template.json`, `apps/bot/tests/test_ra.py`, `apps/bot/tests/test_dice.py`, `apps/bot/tests/test_events_calendar.py`, `apps/bot/tests/test_utils.py`. The hardened `requests==2.33.0` transport stays untouched. If one of these genuinely must change, stop and raise it with the orchestrator.
- Public PyPI (`files.pythonhosted.org`) is blocked on this machine. Every install or index check uses `--index-url https://packagefeedproxy.microsoft.io/pypi/simple/`, into a venv **outside the repo**; never `pip install` into the system interpreter or inside the repo.
- Python `>=3.11` (`requires-python`, CI `'3.11'`, image `python:3.11-slim`).
- Runtime pins, exactly (§5.1): `python-telegram-bot[job-queue]==22.6`, `requests==2.33.0`, `urllib3==2.8.0`, `python-dotenv==1.2.4`, `beautifulsoup4==4.12.3`, `python-dateutil==2.9.0.post0`. Dev pins (§5.2): `pytest==9.0.3`, `pytest-asyncio==1.3.0`, `pytest-mock==3.15.1`, `flake8==7.5.0`, `black==26.12.0`.
- No pickle in production code (acceptance 2). No `apps/bot/lease.py` or `apps/bot/tests/test_lease.py` (acceptance 11).
- Logs never contain state values, raw env values or file content: type names, fixed reasons, IDs and paths only. `models.py` logs via `logging.getLogger("utils.models")`, `persistence.py` via `logging.getLogger("utils.persistence")`, `healthcheck.py` via `logging.getLogger("utils.healthcheck")`; none of the three imports `utils` or `settings`. `onboarding.py` and `main.py` keep `from utils import ... logger`. Tests assert logs by patching `<module>.logger`, never `caplog` (§6.1).
- Tests: no network; every file under `tmp_path`; nothing written to the working directory or `/tmp/ravebot-heartbeat`. Baseline **966** collected tests; none deleted (§9).
- CI gates, from `apps/bot`: `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics` (fatal), `flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics` (advisory), `black --check --diff .`, `pytest -v --tb=short`.
- No secrets in workflow output: every new `az` call uses `--only-show-errors` and either `--query` with non-secret fields or `--output none`; every new `run:` starts with `set -euo pipefail` (acceptance 9).
- All git commits must include the `Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>` trailer. Remove `.impeccable/` if a plugin hook creates it before committing.

## Review Focus

1. A deploy that runs **before** the Owner provisions storage: the guard receives `{"volumes": null, "mounts": null}` (or empty lists) and must print `::error::` lines including the §4.1 runbook pointer and exit 1 **without a traceback**, so the drain never stops the bot; options written with spaces (`"uid=10001, gid=10001, dir_mode=0700, file_mode=0600"`) must still pass (`check_state_volume` fixtures, T10).
2. A member's `#whois` that arrives in the backlog seconds after a restart must cancel the **restored** timer and complete onboarding; nobody is warned or kicked afterwards (`test_whois_after_restore_cancels_restored_timer`, T8).
3. Cyrillic and emoji text in member names, `known_members` keys and event titles must round-trip exactly through the state file, and the file stays pure ASCII (`test_non_ascii_text_round_trip[cyrillic/emoji]`, T5).
4. `/set` manual timers must survive a real JSON restart: an `int`-keyed `update_timers` entry written through `JsonPersistence` restores exactly one `update_<id>` job with an `int` `chat_id` in a fresh application, and the configured chat is skipped (`test_update_timers_restore_through_json_file`, T9).
5. The cutover deploy meets an app the Owner already stopped: `Stopped` plus an active revision with integer `replicas: 0` counts as drained immediately, while `null`/`1` on an active revision, or any revision with `replicas > 0`, does not (`check_revisions drained` fixtures, T10; the live rehearsal must confirm integer `0`, T12 notes).

---

## File Structure

Baseline: fetched `origin/main` = `9bb4e6d889f63fcd2a10dd97f1b774cd6082f8d0`. Anchors are **pre-change**; use their symbols after edits. 27 paths: 7 added, 20 modified.

| Path | Change and responsibility |
|---|---|
| `docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md` | Add, byte-identical approved spec (T0) |
| `docs/superpowers/plans/2026-12-14-phase4-persistence-modernization.md` | Add, this plan, byte-identical (T0) |
| `apps/bot/requirements.txt` | Exactly the six runtime pins of §5.1 (T1) |
| `apps/bot/requirements-dev.txt` | **New**: `-r requirements.txt` plus the five dev pins of §5.2 (T1) |
| `.github/workflows/test.yml` | Lint `:33-35` and test `:67` install `requirements-dev.txt` (T1) |
| `apps/bot/models.py` | `_day_month`, tolerant `Event.__str__`, `"utils.models"` logger, `Cache` annotation (T2) |
| `apps/bot/tests/test_models.py` | Date-variant, degrade, isolation tests (T2); JSON null-field counterpart (T5) |
| `apps/bot/healthcheck.py` | **New**, stdlib only: heartbeat path, write, remove, freshness, CLI (T3) |
| `apps/bot/tests/test_healthcheck.py` | **New** (T3) |
| `apps/bot/settings.py` | `_parse_int_env` variants, `ADMIN_ID >= 1`, non-zero `ANNOUNCEMENT_CHAT_ID`, `PersistenceConfiguration` (T4) |
| `apps/bot/tests/test_settings.py` | `reload_settings` isolation and new cases (T4) |
| `apps/bot/persistence.py` | **New**: `PersistenceLoadError`, `JsonPersistence` (T5 core, T6 load policy, T7 commit robustness) |
| `apps/bot/tests/test_persistence.py` | **New** (T5–T7) |
| `apps/bot/onboarding.py` | `Entry` fields, stamps, restore constants, `restore_onboarding_job(s)`, module docstring (T8) |
| `apps/bot/tests/test_onboarding.py` | Stamp, restore and real-JobQueue tests (T8) |
| `apps/bot/main.py` | Imports `:1-89`; `__main__` block `:1108-1152` becomes `error_handler`, `build_application`, `post_init`, `_heartbeat`, `post_shutdown`, `run` (T9) |
| `apps/bot/tests/test_main.py` | JSON round-trip rename/replace, new lifecycle classes (T9) |
| `apps/bot/Dockerfile` | §7.2 verbatim (T10) |
| `apps/bot/.dockerignore` | Tests/dev and local-state blocks; drop Fly.io `:39-40` (T10) |
| `.gitignore` | Add `bot_state.json*`, `.bot_state.json.*` (T10) |
| `.github/workflows/azure-deploy.yml` | Validate rejects `0`; guard, drain, deploy flags/env, start, verify, recovery (T10) |
| `pyproject.toml` | `requires-python >=3.11`, drop ruff, add black, mypy 3.11 (T11) |
| `.pre-commit-config.yaml` | black mirror + flake8 with quoted selector (T11) |
| `requirements-dev.txt` | Root: `-r apps/bot/requirements-dev.txt` plus tooling (T11) |
| `.env.example` | Persistence/heartbeat block and two comments (T11) |
| `README.md` | §8.2 corrections, command policy, "State and storage" (T11) |
| `.github/copilot-instructions.md` | §8.2 line updates (T11) |

**Execution conventions.** Git runs from the repo root. Python runs from `apps\bot` in a venv **outside** the repo (for example `$env:USERPROFILE\.venvs\ravebot-p4`), created with Python 3.11 if available (`py -3.11 -m venv ...`), otherwise 3.13 with a note in the PR that CI 3.11 is the binding gate. After T1, install with `python -m pip install --index-url https://packagefeedproxy.microsoft.io/pypi/simple/ -r apps\bot\requirements-dev.txt pyyaml` (PyYAML is a verification aid only, not a repo dependency). "The test env" means these variables, matching `test.yml:73-85`:

```powershell
$env:ENVIRONMENT='dev'; $env:BOT_TOKEN='dummy_token'; $env:BOT_TOKEN_DEV='dummy_dev_token'
$env:TEAMUP_API_KEY='dummy_api_key'; $env:TEAMUP_API_KEY_DEV='dummy_dev_api_key'
$env:TEAMUP_CALENDAR_KEY='dummy_calendar_key'; $env:TEAMUP_CALENDAR_KEY_DEV='dummy_dev_calendar_key'
$env:TEAMUP_CALENDAR_READER_KEY='dummy_reader_key'; $env:TEAMUP_SUBCALENDAR_ID='12345'
$env:ADMIN_ID='123456'; $env:RA_QUERY_TEMPLATE_PATH='graphql_query_template.json'
```

Leave `PERSISTENCE_*` and `HEALTHCHECK_FILE` unset. `pytest.ini` has `asyncio_mode = auto`, so async tests need no marker. Red means the named tests fail for the stated reason and nothing else; green means the named file passes and `pytest -q` stays green.

**Interfaces notation.** `Consumes` lists names a task uses from earlier tasks; `Produces` lists names later tasks rely on, exactly as written. An implementer who sees only one task uses those blocks as the contract.

**Commit rule for every writing task, T0–T11:** "Step 5: Commit `<subject>`" means `git add -- <exact paths in Files>` then `git commit -m "<subject>" -m "Co-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>"`. Remove `.impeccable/` first if present. Stage only the listed paths. Stop on a nonzero exit. No empty verification commit.

---

### T0: Record the approved spec and this plan

**Files:** Create `docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md`, `docs/superpowers/plans/2026-12-14-phase4-persistence-modernization.md`.

**Interfaces:**
- Consumes: `$env:PHASE4_ARTIFACTS`, the orchestrator's folder holding `2026-12-14-phase4-persistence-modernization-design.md` and `2026-12-14-phase4-persistence-modernization-plan.md`.
- Produces: the committed spec path that the deploy guard's error line (T10) and the README (T11) cite.

- [ ] **Step 1: Set the inputs.**

  ```powershell
  $base='9bb4e6d889f63fcd2a10dd97f1b774cd6082f8d0'
  $src=(Resolve-Path -LiteralPath $env:PHASE4_ARTIFACTS -ErrorAction Stop).Path
  $stem='2026-12-14-phase4-persistence-modernization'
  $specSrc=Join-Path $src "$stem-design.md"; $planSrc=Join-Path $src "$stem-plan.md"
  $specDst="docs\superpowers\specs\$stem-design.md"; $planDst="docs\superpowers\plans\$stem.md"
  ```
- [ ] **Step 2: Check preconditions.** `git fetch origin main`; `git rev-parse HEAD origin/main` prints `$base` twice; `git status --porcelain --untracked-files=all` is empty; `Test-Path -LiteralPath $specSrc,$planSrc` is `True True`; `Test-Path -LiteralPath $specDst,$planDst` is `False False`. Any mismatch: stop and report.
- [ ] **Step 3: Copy.** `New-Item -ItemType Directory -Force docs\superpowers\specs, docs\superpowers\plans | Out-Null`; `Copy-Item -LiteralPath $specSrc -Destination $specDst`; `Copy-Item -LiteralPath $planSrc -Destination $planDst`.
- [ ] **Step 4: Verify bytes.** `(Get-FileHash -Algorithm SHA256 -LiteralPath $specSrc).Hash` and the same for `$specDst` both equal `3E94C2F08EBF0FDC0F12EE88976A38574D2243A943C72A7CCE3EE4B79B14C0C9`; the plan's source and destination hashes are equal. `git status --porcelain --untracked-files=all` lists exactly the two new files.
- [ ] **Step 5: Commit** `docs: record phase four persistence design and plan`.

### T1: Pin PTB 22.6 and split runtime and dev requirements

**Files:** Modify `apps/bot/requirements.txt`, `.github/workflows/test.yml:30-35,67`; Create `apps/bot/requirements-dev.txt`.

**Interfaces:**
- Consumes: nothing.
- Produces: the pinned venv every later task tests in; `apps/bot/requirements-dev.txt`, which T10's `.dockerignore` excludes and T11's root `requirements-dev.txt` includes.

- [ ] **Step 1: Pin the target.** The check: `apps\bot\requirements.txt` equals the six §5.1 lines in that order; `apps\bot\requirements-dev.txt` equals `-r requirements.txt`, `pytest==9.0.3`, `pytest-asyncio==1.3.0`, `pytest-mock==3.15.1`, `flake8==7.5.0`, `black==26.12.0`; `test.yml` has no `pip install flake8 black` and both jobs run `pip install -r requirements-dev.txt` after `cd apps/bot` (lint) or in `working-directory: apps/bot` (test). Write it as one PowerShell comparison of `Get-Content` arrays against literal arrays plus two `Select-String` checks.
- [ ] **Step 2: Red.** Run the check → fails: runtime pins PTB `20.6` and contains test packages, the dev file is missing, `test.yml:33` still installs unpinned `flake8 black`.
- [ ] **Step 3: Implement.** Write both requirement files verbatim from §5.1/§5.2. In `test.yml`, lint job "Install dependencies" keeps `python -m pip install --upgrade pip` and replaces `:33-35` with `cd apps/bot` and `pip install -r requirements-dev.txt`; test job replaces `:67` with `pip install -r requirements-dev.txt`. Keep `pytest -v --tb=short` (`:72`), the env block (`:73-85`), Python `'3.11'` (`:28`, `:61`) and every other step.
- [ ] **Step 4: Green.** Re-run the check → passes. Create the out-of-repo venv and install per Execution conventions; `python -m pip check` → no broken requirements; `python -c "from importlib.metadata import version as v; assert (v('python-telegram-bot'),v('requests'),v('urllib3'),v('python-dotenv'),v('beautifulsoup4'),v('python-dateutil'),v('pytest'),v('pytest-asyncio'),v('pytest-mock'),v('flake8'),v('black'))==('22.6','2.33.0','2.8.0','1.2.4','4.12.3','2.9.0.post0','9.0.3','1.3.0','3.15.1','7.5.0','26.12.0')"` → exit 0. In `apps\bot` with the test env: `pytest -q` → **966 passed** on PTB 22.6 with unchanged code; both flake8 commands (fatal count 0); `black --check --diff .` → clean. `python -c "import yaml; yaml.safe_load(open(r'..\..\.github\workflows\test.yml'))"` → exit 0. If black 26.12.0 reformats existing files, run `black .`, confirm `pytest -q` is still 966 passed, and commit those files separately **after** Step 5 as `style: apply black 26.12.0` (formatting only).
- [ ] **Step 5: Commit** `build: pin python-telegram-bot 22.6 and split dev requirements`.

### T2: Render events with any ISO start time

**Files:** Modify `apps/bot/models.py:1-47` (imports, `_text` docstring `:6`, `Event.__str__` `:29-37`, `Cache.__init__` `:41`); Test `apps/bot/tests/test_models.py`.

**Interfaces:**
- Consumes: nothing.
- Produces: `models.logger = logging.getLogger("utils.models")`; `models._day_month(value: object) -> str`. `Event(title, start_time, end_time, location, url, description, event_id=None)` and `Cache(last_update: datetime.datetime, events: list[Event])` keep their signatures (T5's codec builds them by keyword).

- [ ] **Step 1: Write the failing tests** in `TestEvent`, keeping `LEGACY_PICKLE` (`:10-19`), `test_legacy_pickle_renders_null_fields` and `test_legacy_non_string_field_renders_blank` unchanged:
  - `test_str_accepts_iso_variants[...]`, parametrized over the eight §9.1 rows: `"2026-12-19T23:00:00"`→`19.12`, `"2026-03-29T00:30:00+01:00"`→`29.03`, `"2026-10-25T01:30:00+00:00"`→`25.10`, `"2026-10-25T23:30:00-07:00"`→`25.10`, `"2026-12-19T22:00:00Z"`→`19.12`, `"2026-12-19T23:00:00+0100"`→`19.12`, `"2026-12-19"`→`19.12`, `"2026-1-5T10:00:00"`→`05.01`; assert `str(event).startswith(f"<b>{expected}</b> - ")`.
  - `test_str_degrades_on_bad_start_time[...]` over `"garbage"`, `""`, `"2026-13-40T00:00:00"`, `None`, `123`: with `mocker.patch.object(models, "logger")`, `str(event)` starts `<b>--.--</b> - ` and still contains the escaped title, location and `href`; `logger.warning` called once with `("Event has unparseable start_time (%s)", type(value).__name__)`, and the raw value appears nowhere in the call args.
  - `test_format_rave_message_survives_one_bad_event`: `from main import format_rave_message` inside the test; three events, the middle with `start_time="garbage"`; the output contains all three titles and one `--.--`.
  - `test_models_imports_without_settings`: `subprocess.run([sys.executable, "-c", "import models, sys; assert 'settings' not in sys.modules and 'utils' not in sys.modules"], cwd=<apps/bot>, env=<only SYSTEMROOT and PATH if present>)` → returncode 0.
- [ ] **Step 2: Red.** `pytest -q tests\test_models.py` → the offset, `Z`, date-only and degrade cases raise `ValueError`/`TypeError` from `strptime`; `models.logger` doesn't exist; the subprocess test passes already (models imports only stdlib), which is fine.
- [ ] **Step 3: Implement.** Add `import logging` and `logger = logging.getLogger("utils.models")`; add `_day_month` exactly as §6.1 (`fromisoformat` first, then `strptime("%Y-%m-%dT%H:%M:%S")`, else WARNING with the type name and `"--.--"`); `__str__` uses `_day_month(self.start_time)` per §6.1; annotate `last_update: datetime.datetime`; `_text` docstring `"""Treat non-string fields from older stored events as blank."""`. No timezone conversion; don't import `utils` or `settings`.
- [ ] **Step 4: Green.** `pytest -q tests\test_models.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `fix: render events with offset or malformed start times`.

### T3: Add the stdlib heartbeat module

**Files:** Create `apps/bot/healthcheck.py`, `apps/bot/tests/test_healthcheck.py`.

**Interfaces:**
- Consumes: nothing (stdlib only: `logging`, `os`, `sys`, `tempfile`, `time`).
- Produces (§7.3): `MAX_AGE_SECONDS = 90`; `MAX_FUTURE_SKEW_SECONDS = 30`; `logger = logging.getLogger("utils.healthcheck")`; `default_heartbeat_file() -> str`; `heartbeat_path() -> str`; `write_heartbeat(path: str) -> None`; `remove_heartbeat(path: str) -> None`; `is_fresh(path: str, *, max_age: float = MAX_AGE_SECONDS, now: float | None = None) -> bool`; `main() -> int`; `if __name__ == "__main__": sys.exit(main())`. T4 imports `default_heartbeat_file`; T9 imports `write_heartbeat`, `remove_heartbeat`; T10's Dockerfile runs `python healthcheck.py`.

- [ ] **Step 1: Write the failing tests** (all paths under `tmp_path`):
  - `test_write_then_fresh_and_no_temp_left`: `write_heartbeat(p)`; `is_fresh(p)`; the directory holds only `p`.
  - `test_is_fresh_age_bounds[age89/age91/future10/future31]`: `os.utime(p, (t, t))`, then `is_fresh(p, now=t + 89)` True, `t + 91` False, `t - 10` True, `t - 31` False.
  - `test_missing_file_is_stale`; `test_stat_permission_error_is_stale` (patch `healthcheck.os.stat` to raise `PermissionError`) → `False`.
  - `test_main_reads_env[fresh/stale]`: `monkeypatch.setenv("HEALTHCHECK_FILE", str(p))`; fresh file → `main() == 0`; missing → `1`.
  - `test_heartbeat_path_strips_and_falls_back`: `"  x  "` → `"x"`; unset and `"   "` → `default_heartbeat_file()`.
  - `test_default_heartbeat_file[posix/nt]`: `os.name` patched to `"posix"` → `"/tmp/ravebot-heartbeat"`; `"nt"` with `tempfile.gettempdir` patched to return `str(tmp_path)` → `os.path.join(str(tmp_path), "ravebot-heartbeat")`.
  - `test_import_has_no_side_effects`: subprocess `import healthcheck, sys; assert 'settings' not in sys.modules and 'utils' not in sys.modules` with env containing only `SYSTEMROOT`/`PATH` → 0. `test_import_survives_gettempdir_failure`: patch `tempfile.gettempdir` to raise, `importlib.reload(healthcheck)` succeeds.
  - `test_remove_missing_heartbeat_is_silent`; `test_remove_error_logs_type_name`: `os.remove` patched to raise `PermissionError("secret")`, `healthcheck.logger` patched → one `warning` whose args contain `"PermissionError"` and not `"secret"`.
- [ ] **Step 2: Red.** `pytest -q tests\test_healthcheck.py` → `ModuleNotFoundError: healthcheck`.
- [ ] **Step 3: Implement** per §7.3 and §6.2: functions only, nothing computed at import. `write_heartbeat`: `tempfile.mkstemp(dir=os.path.dirname(path) or ".")`, write `str(time.time())`, close, `os.replace`; unlink the temp on error; no fsync. `is_fresh`: `age = (time.time() if now is None else now) - os.stat(path).st_mtime`; fresh iff `-MAX_FUTURE_SKEW_SECONDS <= age < max_age`; any `OSError` → `False`. `remove_heartbeat`: suppress `FileNotFoundError`; other `OSError` → `logger.warning("Could not remove heartbeat file (%s)", type(exc).__name__)`. `main()` returns `0 if is_fresh(heartbeat_path()) else 1`.
- [ ] **Step 4: Green.** `pytest -q tests\test_healthcheck.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `feat: add a stdlib heartbeat health check`.

### T4: Validate IDs and add persistence settings

**Files:** Modify `apps/bot/settings.py:14-21` (`_parse_int_env`), `:34` (`admin_id`), `:63-64,75` (`chat_id`), new class after `AnnouncementConfiguration`; Test `apps/bot/tests/test_settings.py` (`reload_settings` `:6`).

**Interfaces:**
- Consumes: `healthcheck.default_heartbeat_file` (T3).
- Produces: `_parse_int_env(name: str, raw: str | None, *, min_value: int | None = None, allow_zero: bool = True) -> int`; `PersistenceConfiguration.path: str`, `.require_mount: bool`, `.healthcheck_file: str` (T9's `run()` reads these three); `AnnouncementConfiguration.chat_id: int | None` (never `0`).

- [ ] **Step 1: Write the failing tests.** Extend `reload_settings` with `admin_id="123456"` (`None` → `delenv`) and `env: dict[str, str | None] | None = None` (value `None` → `delenv`); it always patches `dotenv.dotenv_values` to `lambda *a, **k: {}` and deletes `PERSISTENCE_PATH`, `PERSISTENCE_REQUIRE_MOUNT`, `HEALTHCHECK_FILE` unless `env` sets them. Existing callers keep working; `test_invalid_bounded_env` (`:94-114`) is unchanged. New tests, asserting exact messages and that a non-blank raw value never appears in `str(exc)`:
  - `test_admin_id_valid[plain/padded]`: `"42"`, `" 42 "` → `42`.
  - `test_admin_id_invalid[zero/negative/alpha/empty/blank/unset]`: `"0"`, `"-5"`, `"abc"`, `""`, `"   "`, `None` → `ValueError("ADMIN_ID must be an integer >= 1")`.
  - `test_announcement_chat_id_valid[supergroup/positive]`: `"-1001897698612"` → that int; `"12345"` → `12345`.
  - `test_announcement_chat_id_blank_is_none`: `"   "` → `None` (unset and `""` are covered by existing `:72`).
  - `test_announcement_chat_id_invalid[zero/alpha/float]`: `"0"`, `"abc"`, `"1.5"` → `"ANNOUNCEMENT_CHAT_ID must be a non-zero integer"`.
  - `test_parse_int_env_messages`: `min_value=1` → `"X must be an integer >= 1"`; `allow_zero=False` → `"X must be a non-zero integer"`; neither → `"X must be an integer"`. `test_parse_int_env_suppresses_context`: `exc.__cause__ is None and exc.__suppress_context__`.
  - `test_persistence_defaults`: `path == "bot_state.json"`, `require_mount is False`, `healthcheck_file == healthcheck.default_heartbeat_file()`.
  - `test_persistence_overrides_strip_whitespace`: `" /x/state.json "`, `" /y/hb "` → stripped.
  - `test_require_mount_values[1/true/YES/0/no/empty]` → `True, True, True, False, False, False`. `test_require_mount_rejects_unknown`: `"ture"` → `ValueError("PERSISTENCE_REQUIRE_MOUNT must be one of 1, 0, true, false, yes, no")`.
  - `test_persistence_and_heartbeat_paths_must_differ`: `PERSISTENCE_PATH=str(tmp_path/"x")`, `HEALTHCHECK_FILE=str(tmp_path)+"/./x"` → `ValueError("PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files")`.
- [ ] **Step 2: Red.** `pytest -q tests\test_settings.py` → `ADMIN_ID` `"0"`/`"-5"` load, `"0"` chat ID loads, unset `ADMIN_ID` raises `KeyError`, `PersistenceConfiguration` is missing, `_parse_int_env` rejects `allow_zero`.
- [ ] **Step 3: Implement** §6.2 as written: `_parse_int_env` with three messages and `from None`; `admin_id` with `min_value=1`; `chat_id` with `allow_zero=False` when the value is non-blank, else `None`; `from healthcheck import default_heartbeat_file`; `_TRUE`/`_FALSE` sets and `PersistenceConfiguration` with the `realpath` disjointness check and `del require_mount_value`. Existing `min_value` callers (`:50-52`, `:65-74`) don't change.
- [ ] **Step 4: Green.** `pytest -q tests\test_settings.py` → pass; `pytest -q` → green (the CI env sets `ADMIN_ID=123456`).
- [ ] **Step 5: Commit** `fix: validate admin and announcement chat ids and add persistence settings`.

### T5: JSON persistence core

**Files:** Create `apps/bot/persistence.py`, `apps/bot/tests/test_persistence.py`; Modify `apps/bot/tests/test_models.py` (one test).

**Interfaces:**
- Consumes: `models.Cache`, `models.Event` (T2).
- Produces: `class PersistenceLoadError(RuntimeError)`; `class JsonPersistence(BasePersistence[dict[Any, Any], dict[Any, Any], dict[Any, Any]])` with `__init__(self, filepath: str | os.PathLike[str], *, require_mount: bool = False, update_interval: float = 60) -> None`, public `filepath: str` (absolute) and `last_commit_failed: bool` (initially `False`), and the 16 PTB methods of §3.3 with those exact signatures; module constants `SCHEMA_VERSION = 1`, `MAX_DEPTH = 32`; `logger = logging.getLogger("utils.persistence")`; private `_tree`, `_loaded`, `_version`, `_written_version`, `_last_payload`, `_retry_not_before`, `_get_lock() -> asyncio.Lock`, `async _ensure_loaded()`, `_load_sync()`, `_read_bytes(path: str) -> bytes` (module-level, patchable), `_encode(value, path, depth)`, `_decode(value, path, depth)`, `_serialise() -> bytes`, `async _commit(*, final: bool = False)`, `_write_atomic(payload: bytes)`. T6 and T7 extend `_load_sync`, `_commit` and `_write_atomic`; T8/T9 tests and `main.run()` construct `JsonPersistence(path)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_persistence.py`. Shared helper: a real app `ApplicationBuilder().token("123:ABC").persistence(JsonPersistence(path)).updater(None).build()` with `ExtBot.initialize`/`shutdown` patched to `AsyncMock` (pattern of `test_main.py:3482-3538`). Names and assertions from §9.1:
  - `test_real_application_round_trip`: the §9.1 setup on chat `-100123`/user `7` (a `Cache` with two `Event`s, `announcement_id`, `pending_onboarding[7]` with `joined_at`/`chat_type`/`warned_at`, three ordered `known_members`, `user_data[7]`), `mark_data_for_update_persistence(chat_ids=-100123, user_ids=7)`, `update_persistence()`, `shutdown()`. A **new** `JsonPersistence(path)` returns `int` keys at all four registered paths, equal primitive subtrees, and a `Cache` whose `last_update` is equal and whose `[vars(e) for e in events]` lists are equal in order. The file starts `{"schema_version":1,`.
  - `test_unmarked_chat_is_not_written`: same without the mark → `"-100123"` absent from the file's `chat_data`; `bot_data` present.
  - `test_int_keys_round_trip`: `-1001897698612`, `0`, `7` at every registered path survive; a hand-written file with keys `"01"`, `"+1"`, `" 1"`, `"1_0"`, `"-0"`, `"x"` at those paths drops each with a WARNING (patched `persistence.logger`); `{"123": 1}` at an unregistered path stays `{"123": 1}`.
  - `test_encoder_key_rules`: at an int path a `True` or `"5"` key is dropped; elsewhere a `5` key is dropped; a `str`-subclass key (`ChatType.GROUP`) is written as plain `"group"`.
  - `test_cache_round_trip[aware/naive/none/invalid]`: aware UTC → equal and aware; naive → naive; `last_update` `None` (encoded) or `"nope"` (hand-written) → `datetime.datetime(1970, 1, 1)` and `main._cache_needs_refresh(cache) is True`; events keep order and fields, non-`str` fields become `None`; a `Cache` stored under `chat_data[-1]["other"]` is dropped.
  - `test_known_members_order_preserved`: insert `c`, `a`, `b`, pop `a`, re-insert `a` → reloaded keys `["c", "b", "a"]`; the raw file has them in that order.
  - `test_unsupported_values_dropped`: `tuple`, `set`, `datetime`, `object()` and `float("nan")` dropped, each WARNING carrying path and type name only (no value repr); `ChatType.SUPERGROUP` stored as `"supergroup"` (`type(...) is str`), an `IntEnum` member as `int`.
  - `test_depth_limit`: a list nested 33 deep is dropped with a WARNING; sibling keys are written.
  - `test_serialise_fallback_drops_only_bad_entry`: inject `{1, 2}` into `_tree["chat_data"]["5"]["x"]` directly; the next commit writes every other entry, removes `chat_data/5` from `_tree` with one ERROR (path and exception type), and the following commit succeeds.
  - `test_lone_surrogate_round_trip`: a name containing `"\ud83d"` round-trips; `path.read_bytes().isascii()`.
  - `test_non_ascii_text_round_trip[cyrillic/emoji]` (Review Focus 3): `"Алиса Иванова"`/key `"алиса"`/title `"Ночь техно"`, and `"🎧 DJ"`/key `"🎧"`/title `"Rave 🔊"`, as the `pending_onboarding[7]["name"]`, a `known_members` key and its `"name"`, and a cached event title → all equal after reload; the file is pure ASCII.
  - `test_conversation_and_callback_methods`: `get_conversations("x") == {}`, `get_callback_data() is None`; `update_conversation`, `update_callback_data`, `refresh_*` don't create the file.
  - `test_drop_chat_and_user_data`: dropped IDs vanish from the file; dropping a missing ID leaves `_version` unchanged.
  - `test_get_returns_independent_copies`; `test_update_does_not_alias_input`; `test_mutation_during_write_is_written_next` (the spec's "`asyncio.Event` via `to_thread`": `_write_atomic` runs in a worker thread, so wrap it to wait on a `threading.Event` that the test sets from the loop after a second `update_chat_data`; the first write holds the old bytes, a second write follows, and the file ends with the newer content).
  - `test_missing_file_starts_empty`: empty trees, INFO `"No state file; starting empty"`, no file created by `get_*`.
  - `test_persistence_imports_without_settings`: subprocess `import persistence, sys; assert 'settings' not in sys.modules and 'utils' not in sys.modules` → 0.
  - In `test_models.py`: `test_json_cache_with_null_fields_renders_blanks`, the JSON counterpart of `test_legacy_pickle_renders_null_fields`: a state file whose cached event has `null` title/location/url loads and `str(event)` renders blanks.
- [ ] **Step 2: Red.** `pytest -q tests\test_persistence.py tests\test_models.py` → `ModuleNotFoundError: persistence`.
- [ ] **Step 3: Implement** §3.2–§3.3. Envelope and `json.dumps(..., ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")`, `schema_version` first, no `sort_keys`. Encoder/decoder tables, registered int-key paths (`("chat_data",)`, `("user_data",)`, `("bot_data", "update_timers")`, `("chat_data", *, "pending_onboarding")`), canonical-key rule `str(int(k)) == k`, container validation at known keys, Cache codec with the `1970-01-01` naive fallback, `MAX_DEPTH`, serialiser fallback per §3.3. Every `update_*`/`drop_*` awaits `_ensure_loaded()`, mutates `_tree` with no `await` in between, bumps `_version`, awaits `_commit()`; `get_*` decode fresh objects. In this task keep load and commit minimal: `_load_sync` reads via `_read_bytes`, `FileNotFoundError` → empty with the INFO line, else `json.loads(data.decode("utf-8"))` and decode the three sections; `_commit` takes the lock, returns if `_version == _written_version`, serialises, `await asyncio.to_thread(self._write_atomic, payload)`, records `_written_version`; `_write_atomic` is `mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)`, write, flush, `os.fsync`, close, `os.replace`; `flush()` awaits `_commit(final=True)`. Docstring: no persistent `ConversationHandler`.
- [ ] **Step 4: Green.** `pytest -q tests\test_persistence.py tests\test_models.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `feat: add schema-versioned JSON persistence`.

### T6: Fail closed or quarantine unreadable state

**Files:** Modify `apps/bot/persistence.py` (`_load_sync`); Test `apps/bot/tests/test_persistence.py`.

**Interfaces:**
- Consumes: T5's `JsonPersistence`, `_read_bytes`, `_decode`.
- Produces: the §3.6 load contract. Fixed messages, used verbatim by T9: `PersistenceLoadError("state directory is not a mount point")`, `PersistenceLoadError("state directory missing")`, `PersistenceLoadError(f"state schema {n} is newer than supported 1")`. Private `_reject_constant(s)` and `_finite_float(s)` raise `_NonFiniteError(ValueError)`.

- [ ] **Step 1: Write the failing tests** (§9.1 rows):
  - `test_missing_directory_is_fatal` → `PersistenceLoadError("state directory missing")`.
  - `test_require_mount_not_mounted_is_fatal` (`persistence.os.path.ismount` → `False`) → `"state directory is not a mount point"`; the directory stays empty. `test_require_mount_mounted_loads` (`ismount` → `True`) → loads a valid file.
  - `test_unreadable_file_is_fatal[permission/isdir/oserror]`: `_read_bytes` patched to raise `PermissionError` / a directory at the path / `_read_bytes` raising `OSError(5, "x")` → `PersistenceLoadError`; directory listing unchanged.
  - `test_corrupt_file_is_quarantined[invalid_utf8/invalid_json/empty/top_level_list/schema_missing/schema_str/schema_bool/schema_zero/section_list/nan/infinity/neg_infinity/huge_float/deep_nesting]` with bytes `b"\xff\xfe{"`, `b"{"`, `b""`, `b"[]"`, envelopes with `schema_version` absent / `"1"` / `true` / `0`, `"chat_data":[]`, `NaN` / `Infinity` / `-Infinity` / `1e400` as a `bot_data` value, and `b"[" * 100_000 + b"]" * 100_000`. Each: exactly one `bot_state.json.corrupt.<YYYYMMDDTHHMMSSZ>-<8 hex>` file (regex `^bot_state\.json\.corrupt\.\d{8}T\d{6}Z-[0-9a-f]{8}$`) holding the original bytes, no `bot_state.json`, empty trees, one `logger.error` whose message names that basename and the reason class and contains none of the file's bytes. Reason classes: `utf8`, `json` (includes empty), `depth` (`RecursionError`), `nan` (`_NonFiniteError`), `schema` (envelope checks).
  - `test_quarantine_names_are_unique`: two quarantines with the clock fixed to one second → two distinct names.
  - `test_quarantine_rename_failure_is_fatal`: `persistence.os.replace` raising `OSError` → `PersistenceLoadError`; the original file is still at `path`.
  - `test_newer_schema_is_fatal_and_untouched`: `schema_version: 2` → `PersistenceLoadError("state schema 2 is newer than supported 1")`; bytes unchanged; no `.corrupt.` file.
  - `test_wrong_container_types_degrade[update_timers_list/pending_string/known_member_int/events_object/cache_list]`: only that value is dropped with a WARNING (path and type); a private `bot_state.json.corrupt.<suffix>` copy holds the original bytes; the next `update_bot_data` writes the cleaned state.
  - `test_decode_drop_copy_failure_is_fatal`: the private-copy `os.open` raising `OSError` → `PersistenceLoadError`; the original file is unchanged.
  - `test_stale_temp_cleanup`: `.bot_state.json.ab_c9.tmp` removed at load (INFO with the count); `bot_state.json.corrupt.20261214T000000Z-0123abcd`, `other.tmp` and `.bot_state.json.x.y.tmp` remain.
- [ ] **Step 2: Red.** `pytest -q tests\test_persistence.py -k "missing_directory or require_mount or unreadable or corrupt or quarantine or newer_schema or wrong_container or copy_failure or stale_temp"` → raw `JSONDecodeError`/`UnicodeDecodeError`/`OSError` instead of quarantine or `PersistenceLoadError`; no copy, no cleanup.
- [ ] **Step 3: Implement** `_load_sync` steps 1–8 of §3.6 in order: mount check, directory check, stale-temp regex `^\.{re.escape(name)}\.[a-z0-9_]+\.tmp$`, read (`FileNotFoundError` → empty; any other `OSError` → `PersistenceLoadError`), strict parse with `parse_constant=_reject_constant, parse_float=_finite_float`, envelope validation, decode with private copy via `os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` then `_version += 1` when anything was dropped, quarantine via `os.replace(path, f"{path}.corrupt.{utc:%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}")`. ERROR text: `f"State file quarantined as {basename} ({reason}); starting empty"`. `_ensure_loaded` leaves `_loaded` False when loading raises.
- [ ] **Step 4: Green.** `pytest -q tests\test_persistence.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `feat: fail closed or quarantine unreadable bot state`.

### T7: Serialise, coalesce and retry state writes

**Files:** Modify `apps/bot/persistence.py` (`_commit`, `_write_atomic`, `flush`); Test `apps/bot/tests/test_persistence.py`.

**Interfaces:**
- Consumes: T5's `_commit`, `_write_atomic`, `_serialise`, `last_commit_failed`.
- Produces: `last_commit_failed` semantics read by T9's `run()`: `True` after any failed write, `False` after a successful write or an unchanged-payload commit; `flush()` never raises and logs ERROR containing `"Final state write failed"`.

- [ ] **Step 1: Write the failing tests** (§9.1):
  - `test_concurrent_updates_are_serialised_and_coalesced`: `asyncio.gather(update_bot_data, 3 × update_chat_data)` → `_write_atomic` (wrapped to count) called ≤ 1 time; the file holds all four; no `*.tmp` left.
  - `test_unchanged_payload_skips_write`: two commits of identical data → one `_write_atomic` call; `last_commit_failed is False`.
  - `test_write_failure_keeps_dirty_and_retries`: first `_write_atomic` raises `OSError` → `update_bot_data` re-raises, file unchanged, `last_commit_failed is True`; with `persistence.time.monotonic` patched, a call at +4 s is a silent no-op, a call at +6 s with **identical** data writes the pending state and clears the flag.
  - `test_flush_failure_is_recorded_not_raised`: `_write_atomic` raises during `flush()` → returns, flag `True`, one `logger.error` containing `"Final state write failed"`. Real-app variant: `await app.shutdown()` completes without raising after the failing final flush. That is the precondition for `post_shutdown`: PTB calls it only from `run_polling`'s `finally`, after `shutdown()` returns (`_application.py:1079-1081`).
  - `test_flush_ignores_retry_window`: failure, then `flush()` at +1 s still calls `_write_atomic`.
  - `test_atomic_write_cleans_temp_on_error[write/fsync/replace]`: `OSError` at the write, `persistence.os.fsync`, or `persistence.os.replace` → no `.bot_state.json.*.tmp` left; previous content intact.
  - `test_directory_fsync_failure_is_logged_not_raised` (`skipif(os.name == "nt")`): directory `fsync` raises → commit succeeds, flag `False`, one WARNING, the dir fd closed (spy `os.close`); no assertion about old bytes.
  - `test_directory_fsync_skipped_on_windows`: `persistence.os.name` patched to `"nt"` → `persistence.os.open` never called with the directory.
  - `test_replace_retries_permission_error`: `os.replace` raising `PermissionError` twice then succeeding → one write, no error, `persistence.time.sleep` (patched) called twice with `0.05`; five `PermissionError`s → the error propagates.
- [ ] **Step 2: Red.** `pytest -q tests\test_persistence.py -k "coalesced or unchanged_payload or write_failure or flush or cleans_temp or directory_fsync or replace_retries"` → two writes per gather, rewrites of identical bytes, `flush()` raising, temp files left behind, no retries, no directory fsync.
- [ ] **Step 3: Implement** `_commit` exactly as §3.4 (`await asyncio.sleep(0)` first; version check; 5 s back-off unless `final`; `_last_payload` skip; `to_thread(_write_atomic)`; failure → flag, back-off, ERROR, re-raise unless `final`). `_write_atomic` exactly as §3.5: `finally` unlinks a remaining temp with `OSError` suppressed; replace retry on `PermissionError` or `errno.EBUSY`, 5 attempts, `time.sleep(0.05)` between; best-effort POSIX directory fsync after the replace, skipped when `os.name == "nt"`, WARNING with type name only.
- [ ] **Step 4: Green.** `pytest -q tests\test_persistence.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `fix: serialise, coalesce and retry state writes`.

### T8: Restore onboarding timers after a restart

**Files:** Modify `apps/bot/onboarding.py` (imports `:1-5`, constants `:41-48`, `Entry` `:62-68`, pass 1 `:672-679`, `warn_idle` `:631-632`, new functions, module docstring); Test `apps/bot/tests/test_onboarding.py` (`make_entry` `:75-90`, `TestWarning` `:1496`, `TestEnrollment` `:1618`, new classes).

**Interfaces:**
- Consumes: `persistence.JsonPersistence` (T5–T7, tests only).
- Produces: `RESTORE_MIN_DELAY_SECONDS = 60`, `MAX_CLOCK_SKEW_SECONDS = 300`, `RESTORE_JOB_KWARGS = {"misfire_grace_time": None}`; `async def restore_onboarding_job(context: ContextTypes.DEFAULT_TYPE) -> None`; `def restore_onboarding_jobs(application: Application, *, now: float) -> int`; `Entry` with `NotRequired` `joined_at: float`, `chat_type: str`, `warned_at: float`. T9's `post_init` imports `RESTORE_JOB_KWARGS` and `restore_onboarding_job`.

- [ ] **Step 1: Write the failing tests.**
  - `make_entry` gains optional `joined_at`, `chat_type`, `warned_at` kwargs, added to the dict only when given. Patch `onboarding.time.time` to a constant in welcome tests that compare whole entries; update the exact assertions at `:1633`, `:1640`, `:1738` to include `joined_at=<const>` and `chat_type="supergroup"` (or `"group"` for that test's chat).
  - `TestEnrollment::test_joined_at_and_chat_type_are_plain`: `type(entry["chat_type"]) is str`, `type(entry["joined_at"]) is float`. `test_enrollment_pickle_subtrees` (`:1863-1882`): `assert_plain` also accepts `float`; add a `JsonPersistence(tmp_path / "s.json")` round trip of the same subtrees that compares equal after reload. The `pickle.dumps(...) == before` snapshots (e.g. `:1403`, `:1968`) stay.
  - `TestWarning::test_warn_stamps_warned_at`: successful send → `entry["warned_at"] == <patched time>` beside `warn_msg_id`, and the chat is marked for persistence as today. `test_failed_warn_sets_no_warned_at`: send raises `TelegramError` → neither field set, kick still scheduled with `when=1800`.
  - New `TestRestoreOnboardingJobs` with `NOW_TS = 1_800_000_000.0`, an `application` mock holding a real `chat_data` dict, `job_queue` mock (`run_once`, `get_jobs_by_name` → `()`), and `mark_data_for_update_persistence` mock:
    - `test_not_warned_due_later`: `joined_at = NOW_TS - 3600` → `run_once(warn_idle, when=1800, ...)`.
    - `test_not_warned_overdue_uses_floor` → `when == 60`.
    - `test_warned_valid_warned_at`: `warn_msg_id=5`, `warned_at = NOW_TS - 600` → `kick_idle`, `when == 1200`. `test_warned_overdue_uses_floor` → `60`.
    - `test_warned_missing_or_invalid_warned_at[missing/none/str/nan/future]` → `when == 1800`, `entry["warned_at"] == NOW_TS`, mark called with `chat_ids=CHAT_ID`.
    - `test_late_warning_kick_ignores_joined_at`: `joined_at = NOW_TS - 9000`, `warned_at = NOW_TS - 60` → `when == 1740`.
    - `test_invalid_joined_at_restamped[true/str/nan/inf/zero/negative/future]` (`True`, `"x"`, `nan`, `inf`, `0`, `-5`, `NOW_TS + 301`) → `entry["joined_at"] == NOW_TS`, marked, `warn_idle` `when == 5400`. `test_joined_at_within_skew_is_kept`: `NOW_TS + 299` kept, `when == 5400 + 299`.
    - `test_invalid_entries_skipped_with_one_warning`: missing `chat_type`, `"channel"`, a non-dict entry, key `"7"`, `generation=5` → nothing scheduled, entries untouched, one `logger.warning` with counts only.
    - `test_existing_live_job_is_skipped[new_name/legacy_name]`: `get_jobs_by_name` non-empty for `onboarding_job_name(CHAT_ID, 7)` or `"7"` → no `run_once`.
    - `test_restore_call_shape`: every call is `run_once(cb, when=..., chat_id=CHAT_ID, user_id=7, data={"generation": "g1", "chat_type": "supergroup"}, name=onboarding_job_name(CHAT_ID, 7), job_kwargs=RESTORE_JOB_KWARGS)`.
    - `test_returns_scheduled_count`: two valid, one skipped → `2`. `test_restore_onboarding_job_logs_count`: `restore_onboarding_jobs` patched to return `3` and called with `(context.application, now=<patched time>)`; `logger.info("Restored 3 onboarding timers")`.
  - New `TestRestoreWithJobQueue`, real `Application` built `.updater(None)`, `ExtBot.initialize`/`shutdown` patched, job queue started in the test loop and stopped in `finally`:
    - `test_bootstrap_job_runs_after_slow_start`: register `restore_onboarding_job` with `when=1, job_kwargs=RESTORE_JOB_KWARGS`, delay the queue start until > 300 s later on the scheduler clock (or start with `when` in the past); it still runs and schedules the overdue member's job with `when == 60`, and a restored job whose due time is already past still runs.
    - `test_second_restart_keeps_remaining_kick_window`: restore, run the restored `warn_idle` (stamps `warned_at`), restore again with `now = warned_at + 100` → kick `when == 1700`.
    - `test_restored_warn_with_stale_generation_is_noop`: entry generation changed after restore → no send, no kick.
    - `test_restored_kick_passes_chat_type[supergroup/group]`: `ban_chat_member` gets `until_date` for `"supergroup"` and none for `"group"`.
    - `test_whois_after_restore_cancels_restored_timer` (Review Focus 2): `chat_data[CHAT_ID][PENDING_KEY] = {7: make_entry(generation="g1", joined_at=NOW_TS - 3600, chat_type="supergroup")}`, `restore_onboarding_jobs(app, now=NOW_TS) == 1`; then `whois_reply_command(whois_update(), ctx)` with `ctx` from `pending_context` whose `chat_data` is `app.chat_data[CHAT_ID]` and `job_queue` is `app.job_queue` → `app.job_queue.get_jobs_by_name(onboarding_job_name(CHAT_ID, 7)) == ()`, the entry is popped, no job in `app.job_queue.jobs()` has callback `warn_idle` or `kick_idle`, and `ban_chat_member` is never awaited.
- [ ] **Step 2: Red.** `pytest -q tests\test_onboarding.py` → missing `joined_at`/`chat_type` in entries, no `warned_at`, `ImportError` for `restore_onboarding_jobs`/`RESTORE_JOB_KWARGS`.
- [ ] **Step 3: Implement** §3.8 changes 1–6: `import time`, `from typing import NotRequired`; pass 1 adds `joined_at=time.time(), chat_type=str(chat.type)` (no `await`; job data keeps `chat.type`); `warn_idle` sets `entry["warned_at"] = time.time()` inside `if warn_msg is not None:`; the three constants; `restore_onboarding_job` and synchronous `restore_onboarding_jobs` following the skip, live-job, timestamp-validity (`int`/`float`, not `bool`, finite, `> 0`, `<= now + MAX_CLOCK_SKEW_SECONDS`) and `when` rules, using the §3.8 call shape. Add a module docstring listing the §3.8 accepted edges. No other function changes (acceptance 5).
- [ ] **Step 4: Green.** `pytest -q tests\test_onboarding.py` → pass; `pytest -q` → green.
- [ ] **Step 5: Commit** `feat: restore onboarding timers after a restart`.

### T9: Build the application in functions and persist state as JSON

**Files:** Modify `apps/bot/main.py:1-89` (imports) and `:1108-1152` (startup), nothing in `:90-1105`; Test `apps/bot/tests/test_main.py` (`:7`, `:2178-2206`, `:3482-3538`, new classes).

**Interfaces:**
- Consumes: `JsonPersistence`, `PersistenceLoadError` (T5–T7); `write_heartbeat`, `remove_heartbeat` (T3); `PersistenceConfiguration` (T4); `RESTORE_JOB_KWARGS`, `restore_onboarding_job` (T8).
- Produces (§7.1): `async error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None`; `build_application(persistence: BasePersistence, *, token: str | None = None, heartbeat_path: str | None = None) -> Application`; `async post_init(application: Application, *, heartbeat_path: str | None = None) -> None`; `async _heartbeat(context: ContextTypes.DEFAULT_TYPE) -> None`; `async post_shutdown(application: Application, *, heartbeat_path: str | None = None) -> None`; `run() -> int`; `if __name__ == "__main__": sys.exit(run())`. T10's Dockerfile keeps `CMD ["python", "main.py"]`.

- [ ] **Step 1: Write the failing tests.**
  - Replace `TestPostCreateRefresh::test_post_create_pickle_round_trip` with `test_post_create_json_round_trip[marked/unmarked]`: same parametrisation and assertions; writer and reader are `JsonPersistence(tmp_path / "bot_state.json")`; keep `reader.set_bot(app.bot)`; `unmarked` asserts `CFG_ID not in stored`.
  - Rename `TestPendingDuplicates::test_stored_entry_is_primitive_and_pickles` to `..._and_serialises`: keep the `_is_primitive` check; replace the `pickle` round trip (`:2206`) with `update_chat_data` → new `JsonPersistence` → `get_chat_data()[chat] == original`. Remove `import pickle` (`:7`) only if nothing else uses it.
  - `TestBuildApplication`: `test_registers_handlers_once` (`main.register_handlers` patched with `wraps`), `test_error_handler_registered` (`main.error_handler in app.error_handlers`), `test_lifecycle_hooks_are_partials` (`app.post_init.func is main.post_init`, `app.post_shutdown.func is main.post_shutdown`, both `.keywords == {"heartbeat_path": hb}`), `test_uses_given_persistence` (`app.persistence is persistence`). Build with `token="123:ABC"`.
  - `TestPostInit`, real app `.updater(None)` with a `JobQueue`, `AnnouncementConfiguration.chat_id` patched to `CFG_ID`: `test_registers_configured_announcement_job`; `test_restores_manual_timers_except_configured` (`update_timers {CFG_ID: True, OTHER_TIMER_ID: True}` with `OTHER_TIMER_ID = -1001111111111` → one `update_-1001111111111` job, none named `f"update_{CFG_ID}"`); **`test_update_timers_restore_through_json_file`** (Review Focus 4: write those timers through a real app with `JsonPersistence(path)` and `update_persistence()`/`shutdown()`, then `build_application(JsonPersistence(path), token="123:ABC")`, `initialize()`, `await main.post_init(app2)` → exactly one `update_-1001111111111` job whose `chat_id` is `-1001111111111` and `type(...) is int`; no `f"update_{CFG_ID}"`); `test_schedules_onboarding_restore_bootstrap` (spy on `run_once` → one call `(restore_onboarding_job, when=1, name="onboarding-restore", job_kwargs=RESTORE_JOB_KWARGS)`); `test_writes_initial_heartbeat_before_jobs_run` (queue not started; `tmp_path / "hb"` exists after `post_init`); `test_schedules_heartbeat_job` (spy → `run_repeating(main._heartbeat, interval=30, first=30, name="heartbeat", data=str(hb))`); `test_no_heartbeat_without_path`; `test_heartbeat_write_error_is_warning` (`main.write_heartbeat` raising `OSError` → `main.logger.warning` with the type name; `post_init` completes); `test_logs_startup_restore_counts` (`"Startup restore: 1 manual timers; onboarding restore scheduled"`).
  - `TestPostShutdown`: `test_removes_heartbeat`; `test_missing_heartbeat_is_fine`; `test_remove_error_is_logged` (`os.remove` raising `PermissionError` → `healthcheck.logger.warning`); `test_state_file_untouched` (a state file elsewhere under `tmp_path` keeps its bytes).
  - `TestRun` with `main.build_application`, `main.JsonPersistence`, `main.remove_heartbeat` patched: `test_run_polls_with_phase4_arguments` (`run_polling` called once with exactly `drop_pending_updates=False, bootstrap_retries=-1, allowed_updates=Update.ALL_TYPES`; returns `0`); `test_run_returns_1_on_load_error` (the patched app's `run_polling` raises `PersistenceLoadError("state directory missing")` → `1`, one `logger.critical("Cannot load bot state: state directory missing")`, heartbeat removed); `test_run_returns_1_after_failed_final_write` (`last_commit_failed = True` → `1` and the ERROR line); `test_run_propagates_other_errors_and_removes_heartbeat` (`RuntimeError` propagates; `remove_heartbeat` called).
  - `test_run_exits_1_when_state_dir_is_not_a_mount` (integration, nothing patched except below): `main.PersistenceConfiguration` replaced by `types.SimpleNamespace(path=str(state_dir / "bot_state.json"), require_mount=True, healthcheck_file=str(tmp_path / "hb"))` with `state_dir` existing; `ExtBot.initialize`/`shutdown` patched; `main.post_shutdown` replaced by an `AsyncMock` spy **before** `run()`; a fixture creates and sets a fresh event loop and restores/clears it afterwards, because `run_polling` closes the loop. Assert `run() == 1`, `main.logger.critical` once with `"Cannot load bot state: state directory is not a mount point"`, no `bot_state.json`, the spy awaited once. If PTB's signal setup interferes on Windows, `skipif(os.name == "nt")` with that reason in the marker.
- [ ] **Step 2: Red.** `pytest -q tests\test_main.py` → `AttributeError` (or `ImportError`) for `main.build_application`, `main.post_init`, `main.post_shutdown` and `main.run`. The renamed JSON round-trip tests may already pass, because they use `JsonPersistence` directly.
- [ ] **Step 3: Implement** §7.1: imports (drop `PicklePersistence`, add `BasePersistence`, `functools`, `sys`, `persistence`, `healthcheck`, `PersistenceConfiguration`, `RESTORE_JOB_KWARGS`, `restore_onboarding_job`); replace `:1108-1152` with the six functions and `sys.exit(run())`. `post_init` keeps the `:1135-1147` loop verbatim (same `run_repeating(update_announcement_timer, interval=1 * 60 * 60, first=60, chat_id=chat_id, name=f"update_{chat_id}")` and its INFO line), then the bootstrap `run_once`, then the heartbeat write via `asyncio.to_thread` and `run_repeating(_heartbeat, interval=30, first=30, name="heartbeat", data=heartbeat_path)` (each `OSError` → WARNING with the type name), then the counts INFO. `run()` is §7.1 verbatim. Nothing in `:90-1105` changes (acceptance 4).
- [ ] **Step 4: Green.** `pytest -q tests\test_main.py` → pass; `pytest -q` → green, collected count = 966 + new tests (the two renames add none). `git grep -nE "PicklePersistence|import pickle|pickle\.load" -- apps/bot ":!apps/bot/tests"` → no output.
- [ ] **Step 5: Commit** `refactor: build the application in functions and persist state as JSON`.

### T10: Harden the image and make deploys single-writer

**Files:** Modify `apps/bot/Dockerfile`, `apps/bot/.dockerignore`, `.gitignore`, `.github/workflows/azure-deploy.yml` (Validate `:157-175`; new steps between "Re-check target is still current main" `:367-381` and "Promote commit and latest image tags" `:408`; Deploy `:383-406`).

**Interfaces:**
- Consumes: `healthcheck.py` (T3), `persistence.py` (T5), `main.run` (T9), the committed spec path (T0).
- Produces: deploy-job steps, in order, with these names and ids: "Verify state volume is configured"; "Drain the running replica" (`id: drain`, outputs `app_id`, `stopped`); "Deploy to Azure Container Apps"; "Start the app" (`id: start`, output `started`); "Verify state volume after deploy"; then unchanged Promote and Release; last, "Recover a stopped app". Runner-temp checkers, each written by a quoted heredoc (`<<'PY'`) and reading JSON from stdin: `$RUNNER_TEMP/check_state_volume.py` (written in the guard step) and `$RUNNER_TEMP/check_revisions.py` with modes `drained` and `started <latestRevisionName>` (written in the drain step). Exit codes: `0` pass, `1` not satisfied or invalid input (always `::error::` lines for the volume checker, never a traceback), and `check_revisions.py started` exits `2` when the latest revision's `runningState` is `Failed`.

- [ ] **Step 1: Write the failing checks** as `run_checks.py` in `$env:TEMP\ravebot-p4-checks` (outside the repo; delete it after Step 4). It loads `.github/workflows/azure-deploy.yml` with `yaml.safe_load`, extracts each heredoc body between `cat > "$RUNNER_TEMP/<name>" <<'PY'` and the next line `PY` from the step `run:` text, writes them to the temp dir, and runs each fixture with `subprocess.run([sys.executable, checker, *args], input=json_bytes, env={**os.environ, "PYTHONIOENCODING": "utf-8"})`:
  - Volume checker (Review Focus 1). Exact passing doc: `{"volumes":[{"name":"data","storageType":"AzureFile","storageName":"ravebot-data","mountOptions":"uid=10001,gid=10001,dir_mode=0700,file_mode=0600"}],"mounts":[{"volumeName":"data","mountPath":"/home/appuser/data"}]}` → 0; the same with `"uid=10001, gid=10001, dir_mode=0700, file_mode=0600"` → 0. Fail → 1, stdout contains `::error::` and `::error::Run the one-time provisioning in docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md §4.1`, stderr has no `Traceback`: `{"volumes":null,"mounts":null}`, `{"volumes":[],"mounts":[]}`, non-JSON stdin, options plus `,nobrl`, a duplicated `uid=10001`, `dir_mode=0777`, `storageType` `"EmptyDir"`, `storageName` `"other"`, two `data` volumes, `mountPath` `"/data"`, a `subPath`, two mounts.
  - Revisions checker (Review Focus 5). `drained`: `[{"active":true,"replicas":0},{"active":false,"replicas":0}]` → 0; `[{"active":true,"replicas":0},{"active":false,"replicas":null}]` → 0; `[{"active":true,"replicas":null}]` → 1; `[{"active":true,"replicas":1}]` → 1; `[{"active":false,"replicas":2},{"active":true,"replicas":0}]` → 1; `[{"active":true,"replicas":"0"}]` → 1. `started r2`: `[{"name":"r2","active":true,"replicas":1,"runningState":"Running"},{"name":"r1","active":false,"replicas":0,"runningState":"Deprovisioned"}]` → 0; `r2` with `replicas` `0` or `null` → 1; `r1` with `replicas` `1` → 1; `r2` `runningState` `"Failed"` → 2.
  - Validate python (from the existing `python - <<'PY'` block) run with `ANNOUNCEMENT_INTERVAL_SECONDS=3600`, `ANNOUNCEMENT_FIRST_RUN_SECONDS=60` and `ANNOUNCEMENT_CHAT_ID` = `0` → exit 1 with `::error::ANNOUNCEMENT_CHAT_ID must be a non-zero chat ID`; `abc` → `::error::ANNOUNCEMENT_CHAT_ID must be an integer`; `-1001897698612` → 0.
  - Structure: the step order above; the four new steps and Deploy use `if:` `steps.current.outputs.deploy == 'true' && steps.pre_deploy_current.outputs.deploy == 'true'`; Recovery uses `(failure() || cancelled()) && steps.drain.outputs.stopped == 'true' && steps.start.outputs.started != 'true'`; every new `run:` starts with `set -euo pipefail`; every logical `az` command (backslash continuations joined) in those steps contains `--only-show-errors`; Deploy contains `--min-replicas 1 --max-replicas 1`, `PERSISTENCE_PATH="/home/appuser/data/bot_state.json"`, `PERSISTENCE_REQUIRE_MOUNT="1"`; the drain writes `stopped=true` to `$GITHUB_OUTPUT` before any `stop` POST and skips the POST when `runningStatus` is already `Stopped`; no new step prints `az ... show` without `--query`. If `bash` is on PATH, `bash -n` on each new `run:` → 0.
- [ ] **Step 2: Red.** `python $env:TEMP\ravebot-p4-checks\run_checks.py` → fails: no checkers, no new steps, Validate accepts `0`.
- [ ] **Step 3: Implement.** Dockerfile verbatim §7.2. `.dockerignore` per §7.4 (add `# Tests and dev tooling`: `tests/`, `pytest.ini`, `requirements-dev.txt`; `# Local state`: `bot_data*`, `bot_state.json*`, `.bot_state.json.*`; remove the `# Fly.io`/`fly.toml` lines; don't ignore `healthcheck.py` or `persistence.py`). `.gitignore` keeps `/bot_data` and `bot_data` and adds `bot_state.json*` and `.bot_state.json.*`. Workflow per §4.3 steps 1–7: Validate's loop as §4.3; guard with the §4.3 `--query` projection piped into the checker; drain as §4.3 (ARM `api-version=2025-01-01`, 180 s, `drained()` = `runningStatus == Stopped` and `az containerapp revision list ... --all -o json --query "[].{active: properties.active, replicas: properties.replicas}" | python3 "$RUNNER_TEMP/check_revisions.py" drained`); Deploy flags and env per §4.3; start (POST `start`, read `latestRevisionName`, poll 5 s up to 300 s with `runningStatus == Running` and `check_revisions.py started "$LATEST"` on projection `[].{name: name, active: properties.active, replicas: properties.replicas, runningState: properties.runningState}`, exit on code 2, then `started=true`); verify (re-run the guard, then the §4.3 env/grace projection checked by inline `python3`; `::warning::` if grace ≠ 60); recovery per §4.3 step 7 with its two `::error::` texts and a final summary line of `runningStatus` and `latestRevisionName`.
- [ ] **Step 4: Green.** `run_checks.py` → all pass. `python -c "import yaml; yaml.safe_load(open('.github/workflows/azure-deploy.yml'))"` → 0. If Docker is available: `docker build -t ravebot-p4 apps\bot`, then the three acceptance-7 commands → `uid=10001(appuser) gid=10001(appuser) groups=10001(appuser)`; `ls -a /home/appuser/app` lists `healthcheck.py` and `persistence.py` and none of `tests`, `pytest.ini`, `requirements-dev.txt`, `.env`, `bot_state.json*`; Healthcheck JSON shows `CMD python healthcheck.py` and `StartPeriod` `60000000000`. Without Docker, note "acceptance 7 not run locally; the deploy image build is the gate" for the PR. Delete `$env:TEMP\ravebot-p4-checks`.
- [ ] **Step 5: Commit** `ci: drain the app and guard the state volume on deploy`.

### T11: Align tooling and documentation

**Files:** Modify `pyproject.toml` (`:6`, `:8-49`, `:52`), `.pre-commit-config.yaml` (`:2-7`), `requirements-dev.txt`, `.env.example` (`:18`, `:24`, append), `README.md`, `.github/copilot-instructions.md` (`:5`, `:17`, `:19`, `:34`, `:44`, `:46`, `:74-76`).

**Interfaces:**
- Consumes: `apps/bot/requirements-dev.txt` (T1); `PERSISTENCE_PATH`, `PERSISTENCE_REQUIRE_MOUNT`, `HEALTHCHECK_FILE` (T4); the deploy behaviour (T10).
- Produces: documentation only; no code interface.

- [ ] **Step 1: Pin the target** as checks run from the repo root:
  - `python -c "import tomllib; d=tomllib.load(open('pyproject.toml','rb')); t=d['tool']; assert d['project']['requires-python']=='>=3.11' and 'ruff' not in t and t['black']=={'line-length':88,'target-version':['py311']} and t['mypy']['python_version']=='3.11'"`.
  - `python -c "import yaml; r=yaml.safe_load(open('.pre-commit-config.yaml'))['repos']; f=[h for x in r for h in x['hooks'] if h['id']=='flake8'][0]; b=[x for x in r if x['repo'].endswith('black-pre-commit-mirror')][0]; assert f['args']==['--select=E9,F63,F7,F82'] and f['files']=='^apps/bot/' and b['rev']=='26.12.0' and not any('ruff' in x['repo'] for x in r)"` (the one-element `args` list pins the quoting).
  - Root `requirements-dev.txt` equals the five §5.2 root lines.
  - `Select-String -Path README.md,.github\copilot-instructions.md -Pattern 'PostgreSQL','DATABASE_URL','TimeTree','np_dgm','[Mm]anual (trigger|GitHub Actions)','[Rr]uff','line length: 120','\blease\b','PicklePersistence','pickle file','20\.6','Python 3\.9','no test files'` → no output; `Select-String -Path README.md -Pattern 'apps/updater'` → no output; both files match `ADMIN_ID` in a sentence about private chats; README has a `State and storage` heading, `/status` in the admin table, `/update` under user commands; `copilot-instructions.md` mentions `JsonPersistence` and `22.6`.
  - `.env.example` contains the §8.2 block lines `# PERSISTENCE_PATH=bot_state.json`, `# PERSISTENCE_REQUIRE_MOUNT=0`, `# HEALTHCHECK_FILE=/tmp/ravebot-heartbeat` and the two new comments.
- [ ] **Step 2: Red.** Run the checks → each fails on current content (ruff config, `>=3.9`, unquoted/ruff hooks, PostgreSQL/TimeTree/`@np_dgm` text, `PicklePersistence`, no persistence block).
- [ ] **Step 3: Implement** §8.1 and §8.2 exactly: pyproject (`>=3.11`, remove `[tool.ruff*]` `:8-49`, add `[tool.black]`, mypy `3.11`, keep other mypy keys and overrides); pre-commit (replace `:2-7` with the two §8.1 repos; keep `pre-commit-hooks` v4.5.0 `:9-17`); root `requirements-dev.txt` per §5.2; `.env.example` append and two comments; README and copilot-instructions edits at the §8.2 line references, including the policy sentence (group commands public, `/set`, `/unset`, `/status`, `/guestlist`, `/kick` admin-only, private chats ignored except from `ADMIN_ID`), the automatic deploy with its brief stop, and the "State and storage" section pointing to the spec's §4.1. The copilot-instructions test-count line uses "966 at `9bb4e6d` plus the Phase 4 tests" until T12 records the exact number.
- [ ] **Step 4: Green.** Re-run Step 1 → all pass. `git ls-remote --tags https://github.com/psf/black-pre-commit-mirror 26.12.0` and `git ls-remote --tags https://github.com/PyCQA/flake8 7.5.0` each print one ref (if a tag is missing, use the nearest existing tag and change `apps/bot/requirements-dev.txt` to match in this commit). Install the root file into the venv through the proxy, then `$env:PIP_INDEX_URL='https://packagefeedproxy.microsoft.io/pypi/simple/'; pre-commit run --all-files` → pass; if hook environments can't be built behind the proxy, record that for the PR instead. `pytest -q` (from `apps\bot`) → green.
- [ ] **Step 5: Commit** `docs: sync tooling and docs with phase four`.

### T12: Verify CI parity and scope, and hand over the cutover notes

**Files:** Verify exactly the **27** paths in File Structure. **Modify none** in this gate; repair any failure in its owning task with the same trailer, then rerun T12.

**Interfaces:**
- Consumes: T0–T11.
- Produces: full-head SHA, exact test count, CI-parity and scope results, and the PR handoff notes below. No code interface.

- [ ] **Step 1: Verify the environment.** From `apps\bot` in the venv with the test env: Step 4's `importlib.metadata` assertion from T1 → exit 0; `python -c "import sys; print(sys.version)"` (record it; CI 3.11 is binding if it isn't 3.11). Use a clean environment without a real `.env`, secrets or local `bot_state.json`.
- [ ] **Step 2: Run CI's gates.** Both flake8 commands (fatal count `0`, advisory exit 0); `black --check --diff .` → clean; `pytest -v --tb=short` → all pass; `pytest --collect-only -q | Select-Object -Last 1` → record `966 + N`. `python -m py_compile main.py models.py settings.py onboarding.py persistence.py healthcheck.py` → exit 0. ResourceWarning investigation (§5.3): `$env:PYTHONTRACEMALLOC='25'; python -m pytest -q -W error::ResourceWarning` → if a test-created loop/transport is the source, fix it in its owning task (close it in `finally`, assertions unchanged); if it comes from PTB/httpx or doesn't reproduce, record that for the PR.
- [ ] **Step 3: Check scope and acceptance.** From the repo root:

  ```powershell
  $base='9bb4e6d889f63fcd2a10dd97f1b774cd6082f8d0'
  git --no-pager diff --exit-code $base -- apps/bot/ra.py apps/bot/dice.py apps/bot/events_calendar.py apps/bot/utils.py apps/bot/handler_utils.py apps/bot/text.py apps/bot/graphql_query_template.json apps/bot/tests/test_ra.py apps/bot/tests/test_dice.py apps/bot/tests/test_events_calendar.py apps/bot/tests/test_utils.py
  git --no-pager grep -nE "PicklePersistence|import pickle|pickle\.load" -- apps/bot ":!apps/bot/tests"
  git --no-pager diff --name-status $base
  git --no-pager diff $base -- apps/bot/main.py apps/bot/onboarding.py
  Test-Path apps\bot\lease.py, apps\bot\tests\test_lease.py
  git --no-pager diff --check $base
  git status --porcelain --untracked-files=all
  ```

  Expected: protected diff empty (acceptance 3); grep prints nothing (2); exactly the 27 paths, 7 `A` and 20 `M` (plus any `style:` files from T1, listed in the PR); the `main.py` hunks touch only the import block and the old `__main__` region, and the `onboarding.py` hunks only the §9.2 acceptance-5 items; `False False` (11); diff check clean; status empty. `apps/bot/requirements.txt` holds exactly the six runtime pins (6).
- [ ] **Step 4: Record the revision.** `git rev-parse HEAD`; `git --no-pager log --reverse --format="%s%n%(trailers:key=Co-authored-by)" "$base..HEAD"` → the docs commit first, and every commit ends with the Copilot App trailer. Put the exact `966 + N` count into the PR (and, via T11's owner commit, into `copilot-instructions.md` if it differs from the placeholder wording).
- [ ] **Step 5: Hand over the operational notes** in the PR description; they are Owner work, out of band, and nothing here runs them:
  - **Before the PR is marked ready:** §9.3 read-only checks (tags and pins via the proxy, ARM `runningStatus` readable at `api-version=2025-01-01`, the CI identity holds `Contributor` or `stop`/`start` actions on `ravebot-rg`, `terminationGracePeriodSeconds` in the ACA schema) and the Owner's §4.2 drain rehearsal results. The rehearsal must confirm that a stopped app's revisions report `properties.replicas` as integer `0`, not `null` (§4.2 unverified item 5); if they report `null`, the drain can never pass and the design must be revised, not patched here.
  - **Cutover (§4.1), in order:** step 0 (record `/set` chats and pending members), step 1 (rehearsal), steps 2–4 (storage account, 1 GiB SMB share, environment storage; key never echoed), step 5 (stop, zero replicas), step 6 (volume, mount, `terminationGracePeriodSeconds: 60` via the secured temporary YAML), step 7 (merge this PR; no other merge to `main` until its deploy finishes), step 8 (§9.4).
  - **Until provisioning is done**, the "Verify state volume is configured" guard intentionally fails every deploy from `main` before draining, so merging early blocks deploys without stopping the bot.
  - **After the deploy:** §9.4 items 4–16 (workflow step results, revision logs, share file list, new pinned announcement and unpinning the old one, `/rave` and `/status`, re-running `/set`, restart and new-revision survival, volume persistence across deploys, optional onboarding continuity, Log Analytics zero-error query, Dependabot alerts #3 and #4 `fixed`, rollback caveat).
  - Also record: local Python version vs CI 3.11, the ResourceWarning outcome, acceptance 7 (local Docker or "deploy build is the gate"), the pre-commit result, and that state starts fresh at cutover (§3.7).

## Self-Review

| Approved design | Owning implementation and evidence |
|---|---|
| §1–§2: scope, decisions, file list | Global Constraints, File Structure (27 paths), T12 scope check. No lease, no pickle import, no ACA probe, no Dependabot config. |
| §3.1–§3.3: inventory, class, 16 methods, codecs | T5 (round trip through a real PTB app, int keys, Cache codec, order, unsupported values, depth, serialiser fallback, ASCII/surrogates, copies). |
| §3.4–§3.5: lock, coalescing, retries, atomic write | T7 (coalescing, unchanged payload, back-off, flush never raises, temp cleanup, dir fsync, replace retry); T5 mutation-during-write. |
| §3.6: load policy | T6 (mount, directory, unreadable, quarantine matrix, unique names, rename failure, newer schema, degrade copy, stale temps). |
| §3.7: legacy pickle | T5 JSON model counterpart; T8 `assert_plain` and JSON subtree round trip; T9 JSON round-trip replacement and `..._and_serialises`; legacy pickle model tests untouched. |
| §3.8: onboarding continuity | T8 (stamps, constants, restore rules and floors, idempotency, call shape, real-JobQueue slow start, second restart, generation, `chat_type`, whois after restore). |
| §4.1–§4.2: provisioning, rehearsal, single writer | T12 Step 5 operational notes (Owner, out of band); T10 guard message cites §4.1. |
| §4.3: workflow | T10 (Validate `0`, guard, drain, deploy flags/env, start, verify, recovery, `set -euo pipefail`, `--only-show-errors`). |
| §5: PTB 22.6, dependency split, `run_polling`, CI | T1 (pins, `test.yml`, 966 on 22.6); T9 (`run_polling` arguments); T12 ResourceWarning. |
| §6: models and settings | T2; T4 (with T3's `default_heartbeat_file`). |
| §7: startup refactor, Dockerfile, healthcheck, ignore files | T9; T10; T3. |
| §8: tooling and docs | T11. |
| §9.1–§9.2: tests and acceptance 1–11 | T1–T11 red/green steps; T12 gates and scope (acceptance 1–7, 9–11); acceptance 8 is optional and needs a dev token. |
| §9.3–§9.4 | T12 Step 5. |

All five Review Focus tests are named in their owning tasks' red steps (T10 twice, T8, T5, T9). Signatures are defined once in the producing task's Interfaces block and used verbatim later: `_parse_int_env(name, raw, *, min_value=None, allow_zero=True)`, `JsonPersistence(filepath, *, require_mount=False, update_interval=60)`, `restore_onboarding_jobs(application, *, now)`, `build_application(persistence, *, token=None, heartbeat_path=None)`, `post_init(application, *, heartbeat_path=None)`, `post_shutdown(application, *, heartbeat_path=None)`, `run() -> int`. Plan decisions the spec leaves open, made once here: `persistence.py` logs via `"utils.persistence"` (keeps it free of `settings`), `_read_bytes` is the patch point for read errors, the quarantine reason classes, and the shared `check_revisions.py` for drain and start. This is the implementation plan, not a claim that its tests or the live checks have run.
