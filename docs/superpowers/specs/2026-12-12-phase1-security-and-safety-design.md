# Phase 1: Security and Safety Fixes Design

Date: 2026-12-12 (revised after fact-check)
Repository: `ncksol/ravebot` (base `main` at `9697bb9`)
Status: approved by the user, including the defaults marked **[our call]**.
Fixes from the PR #41 reviews supersede the matching details below; they are
listed in the PR's review-fix commits and the plan's Task 1 amendment.

## 1. Intent and why

Phase 1 closes the highest-risk gaps found in the repository audit without
restructuring the bot. It has two parts:

- **Phase 1 proper:** make production deploys safe and predictable, keep
  Teamup keys out of logs, and record announcement update status per chat
  instead of globally.
- **Folded quick safety wins** (user: "fold them as well"): restore `INFO`
  logging, escape untrusted text in HTML messages, stop edited commands from
  crashing handlers, fix the `/kick` message that shows raw HTML, and guard
  against `null` and wrongly typed fields from RA and Teamup.

It also applies the user's chat policy: the bot ignores commands in private
chats unless they come from `ADMIN_ID`. Group commands stay open to everyone.

Why now:

- `azure-deploy.yml` can deploy a commit other than the one that passed tests,
  can be triggered by a fork pull request whose branch is named `main`, can be
  dispatched from any branch, can roll production back when an older run
  finishes last or is rerun, and creates a GitHub release before it knows
  whether the deploy worked.
- Teamup `requests` errors include the request URL, and the URL contains
  `CalendarConfiguration.calendar_key`
  (`api_url = f"https://api.teamup.com/{calendar_key}"` in `settings.py`). Those
  errors are logged verbatim.
- `logger.info(...)` output is dropped today (section 6E).
- Untrusted event titles, venue names and user names go into `ParseMode.HTML`
  messages unescaped. A title such as `<3 Techno` makes Telegram reject the
  whole `/rave` message or pinned announcement.
- python-telegram-bot 20.6 `CommandHandler` defaults to
  `filters.UpdateType.MESSAGES`, which includes edited messages. For an edited
  command `update.message` is `None`, so `is_old_command()` raises
  `AttributeError`.

## 2. Goals, non-goals and anti-goals

### Goals

1. Production deploys run only for a tested push to `main` in this repository,
   or for a manual dispatch from `main`. One exact commit is built, tagged,
   deployed and released.
2. Deploys never overlap, and a run whose commit is no longer `main` HEAD
   never deploys.
3. The `:latest` image tag and the GitHub release are published only after
   `az containerapp update` succeeds.
4. Error and warning logs from `events_calendar.py` never contain Teamup keys.
5. `/status` reports the announcement status of the chat it describes, and
   never mixes in another chat's data.
6. One central guard, run first in every command handler, ignores edited
   commands, stale commands and private-chat commands from non-admins.
7. `INFO` logs are emitted once each.
8. Every untrusted value placed in an HTML-mode message is escaped.
9. `/kick` renders the mention as a link instead of raw HTML.
10. Malformed RA and Teamup payloads (`null` fields, wrong types, `null`
    envelopes) no longer crash event creation, `/rave` or announcement
    updates, and a malformed Teamup response never wipes the cache.

### Non-goals (deferred to Phases 2–4)

- Full `#whois` onboarding state rewrite (the per-user `new_member` flag,
  `context._user_id`, the early `return` when a bot joins alongside people,
  restart-safe join timers).
- `/kick` overhaul: ban/unban semantics, reply-targeting, and the 1-minute
  `until_date`. Phase 1 only fixes the parse mode.
- Making `search_event` tell API errors apart from "not found" (a fail-closed
  duplicate check). Phase 1 still returns `None` for both; deferred to
  Phase 3.
- Dice.fm API investigation or migration, and Dice null-field hardening.
- Replacing `PicklePersistence` with persistent storage.
- Splitting `main.py` into modules. Extracting `register_handlers()` within
  `main.py` (section 6B) is not a module split.
- Unifying `ruff`/`mypy` (`pyproject.toml`, `.pre-commit-config.yaml`) with the
  `black`/`flake8` checks CI actually runs.
- Ownership checks on the duplicate-event inline buttons in groups.
- Persisting the `/createevent` rate limiter.
- Moving deployment secrets into a GitHub Protected Environment (optional ops
  follow-up; section 6A).
- Removing the unused `FLY_API_TOKEN` repository secret.

### Anti-goals (must not happen)

- Do **not** add admin checks, allowlists or group allowlists to
  `/createevent`, `/update`, `/rave`, `/calendar` or `/help` in group chats.
  User: "The only change we don't need is locking down who can modify calendar
  and make announcements. that's public on purpose."
- Do **not** break production when the `ANNOUNCEMENT_CHAT_ID` repository
  variable is unset. Production relies on the `-1001897698612` fallback.
- Do **not** break loading of the existing `bot_data` pickle. No new pickled
  classes, no changes to the attribute set of `Event` or `Cache`.
- Do not change the user-facing Russian strings in `text.py`. Ignored commands
  are ignored silently, so no new text is needed.
- Do not add dependencies.

## 3. Constraints

- Python 3.11 (`apps/bot/Dockerfile` uses `python:3.11-slim`; CI uses
  `python-version: '3.11'`).
- `python-telegram-bot[job-queue]==20.6` (`apps/bot/requirements.txt`).
  Verified against the v20.6 source: `CommandHandler(command, callback,
  filters=None, ...)` defaults to `filters.UpdateType.MESSAGES`;
  `MessageHandler` filters receive `update.effective_message`;
  `filters.UpdateType.MESSAGE` and `filters.ChatType.GROUPS` exist.
- CI (`.github/workflows/test.yml`, workflow name `Test and Lint`, runs on
  push and pull_request to `main` and `develop`), from `apps/bot`:
  - `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics`
    (hard fail)
  - `flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127
    --statistics` (warnings only)
  - `black --check --diff .`: there is no black config, so the default 88-char
    line length applies. The 120-char setting in `pyproject.toml` is for
    ruff, which CI does not run.
  - `pytest -v --tb=short` with dummy env vars, including `ENVIRONMENT: dev`
    and `ADMIN_ID: 123456`
- Repository Actions variables: `gh variable list -R ncksol/ravebot` returned
  zero variables on 2026-12-12. Repository secrets are `ACR_PASSWORD`,
  `ACR_USERNAME`, `AZURE_CREDENTIALS` and `FLY_API_TOKEN`. The deploy job uses
  no `environment:`, so production takes `ANNOUNCEMENT_CHAT_ID` from the
  `'-1001897698612'` fallback, `ANNOUNCEMENT_INTERVAL_SECONDS` from `'3600'` and
  `ANNOUNCEMENT_FIRST_RUN_SECONDS` from `'60'`.
- Persisted state (`PicklePersistence("bot_data")`):
  - `bot_data["update_timers"]`: `{chat_id: True}` for manual `/set` timers.
  - `bot_data["last_announcement_update"]`: legacy global status dict
    (`timestamp`, `outcome`, `reason`) written by
    `record_announcement_update_status()`. It records no chat id.
  - `chat_data[chat_id]`: `cache` (`models.Cache` holding `models.Event`
    objects), `announcement_id`, onboarding keys (`welcome_<id>`,
    `joined_<id>`, `warn_<id>`, `<id>`, `@<username>`).
  - `user_data[user_id]`: `new_member`, `event` (pending duplicate-event
    `Event`).
  Already-pickled `Event` objects may hold `None` in `title`, `location` or
  `url`, because today's parsers can produce them.

## 4. Approaches considered

### Approach A: one focused PR with a central command guard (**selected**)

One PR changes `azure-deploy.yml`, `main.py`, `events_calendar.py`, `ra.py`,
`models.py`, `utils.py` and their tests. Every command handler calls a single
guard function first, and handler registration adds update-type and chat-type
filters. The file layout stays as it is.

- Pros: one review and one deploy; the private-chat policy, the
  edited-command fix and the stale check live in one tested place; the folded
  fixes touch the same files, so splitting them only adds rebase work.
- Cons: a larger diff mixing CI and bot code; one revert would undo both.

### Approach B: two PRs (deploy workflow first, then bot safety)

- Pros: the deploy hardening lands and is exercised before the bot changes;
  each PR is smaller.
- Cons: merging the first PR triggers a production deploy of unchanged bot
  code just to test the workflow; two review cycles; the second PR then
  exercises the new deploy path again anyway.

### Why A

The user chose A. It also fits the facts: the bot changes are small and share
files, and the first merge exercises the new deploy workflow either way.
Revert risk is acceptable because the workflow and bot changes are
independent; a follow-up PR can restore either half.

## 5. Confirmed user decisions vs our calls

### User-confirmed

- Scope: Phase 1 (deploy safety, Teamup credential log scrubbing, per-chat
  announcement update status) plus the folded quick fixes (`INFO` logging,
  HTML escaping, edited-command crash fix, `/kick` raw HTML fix, RA/Teamup
  null-field guards). User: "start working on phase 1", "fold them as well".
- Group commands (`/createevent`, `/update`, `/rave`, `/calendar`, `/help`,
  etc.) stay open to all group members.
- In private chats the bot ignores commands unless they come from `ADMIN_ID`.
  User: "in general the bot should not react to commands in private chats and"
  / "except from admin".
- Approach A: one focused PR, existing file layout, central command guard.

### Our calls (proposed defaults for the user to review)

- **[our call] Split the deploy workflow into a `resolve` gate job and a
  concurrency-locked `deploy` job.** Ineligible runs never reach the lock.
  Inside the lock, a run whose commit is no longer `main` HEAD skips itself
  without deploying (section 6A).
- **[our call] Manual deploys only from `main`.** A `workflow_dispatch` run on
  any other ref fails loudly in the `resolve` job, before it takes the lock or
  uses a secret.
- **[our call] Keep the `-1001897698612` default** for `ANNOUNCEMENT_CHAT_ID`
  in `azure-deploy.yml`, and remove the unreachable empty check for that
  variable. Integer validation stays.
- **[our call] Ignore edited slash commands** rather than run them: register
  the ten `CommandHandler`s with `filters.UpdateType.MESSAGE`, and have the
  central guard ignore any update where `update.message is None`.
- **[our call] Restrict the `#whois` handler to `filters.ChatType.GROUPS`.**
  This blocks a `#whois` sent in a DM from clearing the onboarding flag, and
  stops channel posts (where `context.user_data` is `None`) from crashing it.
- **[our call] Record announcement status per chat** in `context.chat_data`.
  `/status` never shows the old global record: it shows "Not recorded" until
  the chat's first per-chat update, and the legacy key is deleted at the first
  per-chat write.
- **[our call] When `ANNOUNCEMENT_CHAT_ID` is configured but that chat has no
  `chat_data` yet, `/status` uses an empty mapping** instead of the invoking
  chat's data, and reports "Not initialized"/"Not recorded".
- **[our call] `/kick` fix limited to `ParseMode.HTML`.** The ban/unban and
  reply-targeting overhaul moves to Phase 2.
- **[our call] Apply the private-chat policy to inline button presses** in
  `button_click_handler`, and handle `query.message is None`.
- **[our call] `get_mention()` with a `None` name** falls back to the user id
  as the link text instead of rendering the word `None`.
- **[our call] A Teamup response without a valid `events` list counts as an
  API failure** (`None`, cache kept), not as an empty week.

## 6. Detailed design by component

### A. Deployment pipeline (`.github/workflows/azure-deploy.yml`)

Current behaviour (verified):

- Triggers: `workflow_dispatch`, and `workflow_run` of `Test and Lint`
  (`types: [completed]`, `branches: [main]`).
- The single job's `if:` checks only `github.event_name == 'workflow_dispatch'
  || github.event.workflow_run.conclusion == 'success'`. `Test and Lint` also
  runs on `pull_request`, and the `branches: [main]` filter matches the
  triggering run's head branch name, so a successful fork PR from a branch
  named `main` passes this check.
- `actions/checkout@v4` has no `ref:`. In a `workflow_run` run, `github.sha`
  and the default checkout point at the latest default-branch commit, which
  may be newer than the commit that passed tests.
- `github.sha` / `GITHUB_SHA` is used for the release `--target`, the image
  tag and `az containerapp update --image`.
- `Create GitHub Release` runs before Azure login, build and deploy; `:latest`
  is pushed before the deploy.
- No `concurrency:`, so two runs can compute the same next version and deploy
  in either order.
- The prerequisites step checks `ANNOUNCEMENT_CHAT_ID` for emptiness, but its
  value is `${{ vars.ANNOUNCEMENT_CHAT_ID || '-1001897698612' }}`, which is
  never empty.

#### Job structure

Keep the triggers unchanged. Replace the single job with two jobs.

**Job `resolve`** (no secrets, no lock):

```yaml
resolve:
  name: Resolve deployment target
  runs-on: ubuntu-latest
  if: >-
    github.event_name == 'workflow_dispatch' ||
    (github.event_name == 'workflow_run' &&
     github.event.workflow_run.conclusion == 'success' &&
     github.event.workflow_run.event == 'push' &&
     github.event.workflow_run.head_branch == 'main' &&
     github.event.workflow_run.head_repository.full_name == github.repository)
  outputs:
    sha: ${{ steps.target.outputs.sha }}
  steps:
    - name: Resolve deployment target
      id: target
      env:
        RUN_HEAD_SHA: ${{ github.event.workflow_run.head_sha }}
      run: |
        if [ "$GITHUB_EVENT_NAME" = "workflow_dispatch" ]; then
          if ! test "$GITHUB_REF" = "refs/heads/main"; then
            echo "::error::Manual deploys are only allowed from main (got $GITHUB_REF)"
            exit 1
          fi
          TARGET_SHA="$GITHUB_SHA"
        else
          TARGET_SHA="$RUN_HEAD_SHA"
        fi
        if ! echo "$TARGET_SHA" | grep -Eq '^[0-9a-f]{40}$'; then
          echo "::error::Could not resolve a deployment commit"
          exit 1
        fi
        echo "sha=$TARGET_SHA" >> "$GITHUB_OUTPUT"
```

- An ineligible `workflow_run` skips `resolve`. `deploy` needs `resolve`, so
  it is skipped too and never joins the concurrency group. It cannot displace
  a valid pending deploy.
- A dispatch from a non-`main` ref passes the job `if:` and fails loudly in
  the resolve step, before it takes `azure-deploy-prod` and before any secret
  is used. `test` compares exactly and is case-sensitive.

**Job `deploy`**:

```yaml
deploy:
  name: Build and Deploy to Azure
  needs: resolve
  runs-on: ubuntu-latest
  concurrency:
    group: azure-deploy-prod
    cancel-in-progress: false
  env:
    RESOURCE_GROUP: ravebot-rg
    CONTAINER_APP_NAME: ravebot
    ACR_REGISTRY: ravebotacr.azurecr.io
    IMAGE_NAME: ravebot
    TARGET_SHA: ${{ needs.resolve.outputs.sha }}
```

`TARGET_SHA` is wired explicitly: `actions/checkout@v4` uses
`ref: ${{ needs.resolve.outputs.sha }}`, and every shell step reads the
job-level `TARGET_SHA` env var. No step may use `github.sha` or `GITHUB_SHA`.
If the builder keeps a single job instead, the resolve step must use
`steps.target.outputs.sha` for `checkout` `ref:` and write
`TARGET_SHA=...` to `$GITHUB_ENV` for shell steps. The lock must then still
apply only to eligible runs.

#### Stale-target check

Concurrency alone does not guarantee that the latest `main` wins. GitHub keeps
one running and one pending job per group, and a newer pending job replaces an
older pending one. But a run that is already running, or a rerun of an old
workflow run, can still deploy an older commit after a newer one. The first
step after checkout, inside the lock, checks the target against `main`:

```yaml
- name: Check target is current main
  id: current
  run: |
    MAIN_SHA="$(git ls-remote origin refs/heads/main | cut -f1)"
    if [ -z "$MAIN_SHA" ]; then
      echo "::error::Could not read the main branch tip"
      exit 1
    fi
    if [ "$MAIN_SHA" != "$TARGET_SHA" ]; then
      echo "::notice::$TARGET_SHA is no longer main HEAD ($MAIN_SHA); skipping deploy"
      echo "deploy=false" >> "$GITHUB_OUTPUT"
    else
      echo "deploy=true" >> "$GITHUB_OUTPUT"
    fi
```

Every later step has `if: steps.current.outputs.deploy == 'true'`. A
superseded run ends green with a notice and changes nothing. The newer commit
is deployed by its own run, provided its `Test and Lint` passes. `git
ls-remote origin` works because `actions/checkout` persists its credentials by
default.

#### Step order inside `deploy`

1. `actions/checkout@v4` with `ref: ${{ needs.resolve.outputs.sha }}`
2. Check target is current main (`id: current`)
3. Determine next version (before the build, because
   `--build-arg APP_VERSION=` needs it)
4. Validate deployment prerequisites
5. Login to Azure
6. Login to Azure Container Registry
7. Build the image, tagged `:${TARGET_SHA}` and `:latest`; push **only**
   `:${TARGET_SHA}`
8. Deploy: `az containerapp update ... --image
   "${ACR_REGISTRY}/${IMAGE_NAME}:${TARGET_SHA}"` (the env-var block stays as
   today)
9. After `az containerapp update` succeeds: `docker push ...:latest`
10. After that: `gh release create "$VERSION" --target "$TARGET_SHA" --title
    "$VERSION" --generate-notes`

"Succeeds" means the `az containerapp update` command exited zero. It does not
mean runtime health was verified; Phase 1 adds no health probe.

If the deploy fails, nothing is released, `:latest` is not moved, and the next
run reuses the same version number. If `gh release create` fails after Azure
has already been updated, production runs `TARGET_SHA` without a release. To
recover, rerun the workflow (the stale check still applies) or create the
release by hand against the deployed SHA. If the tag already exists,
`gh release create` reuses it and does not move it to `--target`; check that
the tag points at the deployed SHA before reconciling.

#### Prerequisites cleanup

Remove `ANNOUNCEMENT_CHAT_ID` from the emptiness loop. Keep the loop for
`AZURE_CREDENTIALS`, `ACR_USERNAME` and `ACR_PASSWORD`, and keep the Python
integer validation for `ANNOUNCEMENT_CHAT_ID`,
`ANNOUNCEMENT_INTERVAL_SECONDS` and `ANNOUNCEMENT_FIRST_RUN_SECONDS`. Keep the
`vars.X || 'default'` fallbacks in both the validation and deploy steps. Keep
`permissions: contents: write` (needed by `gh release create`).

#### Security boundary (honest scope)

These checks only govern the workflow file on `main`. `workflow_run` always
uses the default branch's workflow file, so its checks hold. A
`workflow_dispatch` runs the workflow file **from the dispatched ref**: anyone
with write access can push a branch with an edited workflow and dispatch it.
Repository-wide secrets (`AZURE_CREDENTIALS`, `ACR_*`) are then available to
it. YAML alone cannot close this. The real boundary is a GitHub Protected
Environment (for example `production`) holding the deploy secrets, with a
deployment-branch rule allowing only `main`. That is an optional ops follow-up
outside this PR.

Residual: a manual dispatch from `main` deploys `main` HEAD even when
`Test and Lint` has not passed for it. That is the purpose of a manual
override and is unchanged.

### B. Central command guard and private-chat policy (`apps/bot/main.py`)

Existing code: `is_old_command(update, context)` (`main.py:893`) computes
`abs(update.message.date - now)` and returns `True` beyond 60 s. Ten handlers
call it: `rave_command`, `update_command`, `help_command`, `set_command`,
`unset_command`, `create_event_command`, `guest_list_command`,
`kick_command`, `calendar_command`, `status_command`. `rave_command`
(`main.py:75-79`) and `help_command` (`main.py:97-100`) first log
`update.effective_user.id` in `logger.info(...)` and only then call
`is_old_command`. `tests/test_main.py` imports `is_old_command` and tests it in
`TestIsOldCommand` via `update.message.date`.

New design:

1. Keep `is_old_command(update, context)` with the same signature and
   behaviour, made `None`-safe: if `update.message` is `None`, return `True`.
   The existing `TestIsOldCommand` tests stay valid.

2. Add `should_ignore_command(update, context) -> bool`. It returns `True`
   (ignore) when any of these holds, checked in this order:
   1. `update.message is None`: edited messages (PTB sets `edited_message`,
      not `message`), channel posts or any non-message update. Use
      `update.message`, not `update.effective_message`, because
      `effective_message` returns the edited message for an edit.
   2. The chat is private (`update.effective_chat.type == ChatType.PRIVATE`,
      `ChatType` from `telegram.constants`) and the sender is not the admin
      (`update.effective_user is None or update.effective_user.id !=
      BotConfiguration.admin_id`).
   3. `is_old_command(update, context)` is `True`.

   Log each ignore once at `INFO` with the reason and the user id (when
   present), never the message text. The guard must not dereference
   `update.effective_user` before step 1.

3. In all ten handlers, `if should_ignore_command(update, context): return`
   is the **very first statement**, before any logging or attribute access.
   Specifically:
   - `rave_command`: move `logger.info(f"Received /rave command from user
     ...")` below the guard and delete the duplicate
     `logger.info("Command is old, ignoring")` line (the guard logs ignores).
   - `help_command`: move `logger.info(f"Received /help command from user
     ...")` below the guard.

   In the admin commands (`/set`, `/unset`, `/guestlist`, `/kick`,
   `/status`) the guard runs before the admin check, so:
   - private chat, non-admin: silently ignored (no
     `admin_access_error_message`);
   - private chat, admin: runs as today;
   - group, non-admin: unchanged, gets `admin_access_error_message`;
   - group, admin: unchanged.

4. Public group commands are unchanged: in groups and supergroups any member
   can use `/rave`, `/update`, `/help`, `/calendar` and `/createevent`
   (anti-goal).

5. **Handler registration.** Move the handler setup from the
   `if __name__ == "__main__":` block into `register_handlers(application)` in
   `main.py`, called from `__main__`. Error handler and `post_init` may stay in
   `__main__`. This makes routing testable. Then:
   - All ten `CommandHandler`s get `filters=filters.UpdateType.MESSAGE`.
     "Edited commands are ignored" applies to these ten slash commands; the
     guard's `update.message is None` check is the second line of defence.
   - `whois_handler` becomes
     `MessageHandler(filters.Regex(r"(?i)(^|\s+)#whois($|\s+)") &
     filters.ChatType.GROUPS, whois_reply_command)`. DM and channel `#whois`
     no longer match. An edited group message that adds `#whois` still
     matches. Edited messages have a user and `user_data`, and editing a
     message to add the tag is a reasonable way to introduce yourself.
   - `NEW_CHAT_MEMBERS` and `LEFT_CHAT_MEMBER` handlers are unchanged (these
     events only occur in groups).

6. **Inline buttons [our call].** `button_click_handler` must not call
   `should_ignore_command`, because callback updates have
   `update.message is None` and would always be ignored. Instead:

   ```python
   query = update.callback_query
   await query.answer()
   if query.message is None:
       return
   if (
       query.message.chat.type == ChatType.PRIVATE
       and query.from_user.id != BotConfiguration.admin_id
   ):
       return
   ```

   `query.answer()` is the protocol acknowledgement that stops the client's
   loading spinner. It sends no chat message. `query.message` can be `None`
   (for example for inline-mode messages), so the check comes before any
   `query.message.chat` or `query.message.text` access. After this change
   non-admins can't start `/createevent` in a DM, so new buttons there only
   reach the admin. The check covers buttons sent before the deploy. Group
   button behaviour is unchanged.

Interaction notes:

- Admin using `/createevent` in a DM: allowed by the guard; the duplicate
  prompt buttons work because the admin passes the button check.
- Existing tests build `update` with `MagicMock()`. `update.message` is a mock
  (not `None`) and `update.effective_chat.type` is a mock that does not equal
  `ChatType.PRIVATE`, so existing handler tests are treated as fresh group
  commands and keep passing.

### C. Per-chat announcement status (`apps/bot/main.py`)

Existing code: `record_announcement_update_status(context, outcome, reason)`
writes `context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]`, one global record
with no chat id. It is called only from `update_announcement(context,
chat_id)`, which runs from `/update` (current chat) or
`update_announcement_timer` (a job with `chat_id`, so `context.chat_data` is
that chat's data). `status_command` builds `status_chat_data` as the
configured chat's `application.chat_data[AnnouncementConfiguration.chat_id]`
when present, **otherwise the invoking chat's `context.chat_data`**, and reads
the status from `context.bot_data`. Two bugs follow:

- With several announcing chats, `/status` shows whichever chat updated last.
- When the configured chat is set but has no `chat_data` yet, `/status` run
  from a DM shows the DM's cache and announcement id next to the configured
  job's status.

New design:

1. `record_announcement_update_status` writes
   `context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY] = {...}` (same dict shape:
   `timestamp`, `outcome`, `reason`), then deletes the legacy record with
   `context.bot_data.pop(LAST_ANNOUNCEMENT_UPDATE_KEY, None)`.
2. `status_command` resolves `status_chat_data` as:
   - `AnnouncementConfiguration.chat_id is None`: `context.chat_data` (as
     today);
   - configured, and `application.chat_data.get(chat_id)` is a `Mapping`:
     that mapping;
   - configured but absent: `{}` **[our call]**. Cache then reports "Not
     initialized", the message "Not initialized" and the last update "Not
     recorded".
3. `status_command` reads
   `status_chat_data.get(LAST_ANNOUNCEMENT_UPDATE_KEY)` only. It never reads
   the legacy `bot_data` key **[our call]**: that record has no chat id, so it
   cannot be attributed correctly. Until the chat's first per-chat update
   completes, `/status` shows "Not recorded". The output format is otherwise
   unchanged.
4. Migration: nothing to run. The legacy key sits in the pickle unused until
   the first per-chat write deletes it. No timing is promised: the first
   scheduled run happens `ANNOUNCEMENT_FIRST_RUN_SECONDS` after start, but
   that is only the first attempt.

Test impact:

- All seven tests in `TestUpdateAnnouncement` assert
  `context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]`; switch them to
  `context.chat_data[...]`.
- `test_status_command_reports_announcement_configuration` puts the record in
  `context.bot_data`; move it into
  `context.application.chat_data[-1001234567890]`.
- `test_status_command_with_malformed_last_update` (`chat_id = None`) puts the
  record in `context.bot_data`; move it into `context.chat_data`.
- Both would fail unchanged, because the legacy key is no longer read.

### D. Teamup log scrubbing (`apps/bot/events_calendar.py`)

Add a module-private helper:

```python
def _redact_secrets(text) -> str:
    text = str(text)
    secrets = {
        CalendarConfiguration.calendar_key,
        CalendarConfiguration.api_key,
    }
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return text
```

Rules:

- Read keys at call time from `CalendarConfiguration` (tests patch these).
- Skip `None` and empty keys. `str.replace("", ...)` would insert the marker
  between every character.
- Replace longer keys first, so one key that contains another is fully
  redacted.
- `calendar_reader_key` is not redacted: the reader URL is public and posted
  by `/calendar`.

Apply it to **every** error and warning log in `events_calendar.py` that
interpolates an exception, the timezone value or response text:

- `get_events`: the invalid-timezone log (`CalendarConfiguration.timezone`
  and `e`), `Failed to fetch events from calendar API: {e}`, `Failed to parse
  JSON response from calendar API: {e}`, `Failed to parse event data: {e}`.
  The last one includes `dateutil` parse errors, which echo the untrusted
  input string verbatim.
- `search_event`: `Failed to search event: {e}`, `Failed to parse JSON
  response: {e}`, `Failed to parse event data in search: {e}`.
- `create_calendar_event`: `Failed to create event: {r.text}` and `Failed to
  create event (network error): {e}`.
- Any new log added by section 6H (envelope errors, skipped items).

Guarantee scope: logs emitted by `events_calendar.py` through our `logger`.
Out of scope: tracebacks of unexpected exceptions logged with `exc_info` by
`error_handler` in `main.py`, and any third-party library logging.

### E. Restore `INFO` logging (`apps/bot/utils.py`)

Today `logger = logging.getLogger(__name__)` (name `utils`) has no level, so
its effective level is the root default, `WARNING`. The handler's
`setLevel(logging.DEBUG)` does not help. Nothing calls `basicConfig`.

Change: after adding the handler, set `logger.setLevel(logging.INFO)` and
`logger.propagate = False`. Each `logger.info` call then produces one line on
stdout in text or JSON format. Turning off propagation prevents duplicates if a
root handler is ever configured. Add the handler only when
`not logger.handlers`, so a re-import doesn't add a second one.

Visibility change: existing `INFO` lines now reach stdout and Azure logs,
including user ids, usernames, validated event URLs and event titles. Examples:

- `main.py`: `Event creation attempt by user {username} (ID: {user_id})`,
  `Valid URL from user {username} (ID: {user_id}): {sanitized_url}, domain:
  ...`, `Event created successfully by user {username} (ID: {user_id}):
  {event.title}`;
- `dice.py`: `Retrieving the URL: {url}`.

These contain no credentials, and the URLs are public event pages, but they
are user data that wasn't visible before. Phase 1 accepts this and adds no
new `INFO` logs beyond the guard's ignore log (section 6B).

### F. HTML escaping (`models.py`, `utils.py`, `main.py`)

In Telegram's HTML mode, a `<` that does not start a supported, balanced tag
(for example `<3` or `<tag>`) makes the whole message fail with `Can't parse
entities`. A bare `&` is sometimes tolerated, but that should not be relied
on. Escape all untrusted text **and** attribute values with
`html.escape(value, quote=True)`. Telegram accepts `&lt;`, `&gt;`, `&amp;`,
`&quot;` and numeric entities such as `&#x27;`. Escaping is not URL
validation: it keeps a URL from breaking the markup but does not make its
scheme or target safe.

1. `models.Event.__str__`: escape `self.title`, `self.location` and
   `self.url` (in both the `href` attribute and the link text). Treat `None`
   as `""` (`html.escape(self.title or "", quote=True)`) so `Event` objects
   already pickled with `None` fields render instead of raising. The date
   prefix is unchanged. Keep the `Event` attribute set unchanged (pickle
   compatibility).
2. `utils.get_mention(user_id, name)`: escape the name
   (`html.escape(str(name), quote=True)`). **[our call]** When `name is None`,
   use `str(user_id)` as the text. Today `warn_idle` and `kick_idle` can pass
   `None` (`chat_data.get/pop(str(user_id), None)`), which renders as `None`.
   The `href` stays `tg://user?id=<int>`.
3. `main.status_command`: escape `app_version` (from the `APP_VERSION` env
   var) and the `outcome`, `timestamp` and `reason` of the last announcement
   update. `reason` can contain Telegram error text, such as `Can't parse
   entities: ...`. Cache counts, formatted datetimes and `announcement_id` are
   safe.

Existing test that must change:
`TestGetMention.test_get_mention_with_special_chars` in
`apps/bot/tests/test_utils.py` asserts
`"<a href='tg://user?id=123456'>John & Doe</a>"`. It must expect
`"<a href='tg://user?id=123456'>John &amp; Doe</a>"`.
`TestEvent.test_event_str_representation` in `test_models.py` uses plain
values and keeps passing.

Already safe, no change needed: `/rave` and announcement text are
`upcoming_events_header` (static) plus `str(event)`; the duplicate-event reply
is sent as plain text; `/calendar` sends the configured reader URL.

### G. `/kick` raw HTML fix (`apps/bot/main.py`)

In `kick_command`, the `context.bot.send_message(chat_id=...,
text=kick_message.format(name=mention))` call (`main.py:434-436`) gets
`parse_mode=ParseMode.HTML`. `kick_message` is `"{name}, not today. Sorry!"`
and `mention` is the `<a href=...>` link from `get_mention`, so today users
see raw HTML. `kick_idle` already passes `ParseMode.HTML`. Nothing else in
`/kick` changes.

### H. Malformed payload guards (`events_calendar.py`, `ra.py`, `utils.py`)

JSON `null` defeats `dict.get(key, default)` because the key exists, and wrong
types (lists, numbers) reach code that expects strings or dicts. Validate the
response **envelope** and each **item** separately.

#### Teamup: `get_events()` and `search_event()`

- If `response_data` is not a `dict`, or `response_data.get("events")` is not
  a `list` (including `null` or a missing key), log an error and return
  `None`. **[our call]** This is an API/response failure: `update_cache` keeps
  the existing cache. It must not return `[]`, which would wipe the cache.
  Today a missing `events` key returns `[]`, and `"events": null` raises
  `TypeError`.
- Skip non-`dict` items in the list (for example `[null]`) with a warning.
- Catch `(KeyError, ValueError, TypeError, OverflowError)` around
  `_parse_event`. `dateutil` raises `ParserError` (a `ValueError`) or
  `OverflowError` on bad dates.
- `search_event`: skip parsed events whose `event_id` is empty, so it never
  returns a link ending in `/events/` or `/events/None`. It still returns
  `None` for both "not found" and API failure; separating them is deferred to
  Phase 3.

#### Teamup: `_parse_event(data)`

- If `data` is not a `dict`, raise `ValueError`.
- `start_dt`/`end_dt` must be non-empty `str`; otherwise raise `ValueError`
  (a numeric timestamp would otherwise raise `TypeError` inside
  `dateutil.parser.parse`).
- `custom = data.get("custom")`; use it only if `isinstance(custom, dict)`,
  otherwise `{}`. `url = custom.get("url")`; keep it only if
  `isinstance(url, str)`, otherwise `""`.
- `title`, `location`, `description` (`notes`): keep each only if it is a
  `str`, otherwise `""`.
- `event_id`: `str(raw)` when `raw` is a non-empty `str` or an `int` (not
  `bool`), otherwise `""`.

Today `"custom": null` raises `AttributeError`, which the existing
`except (KeyError, ValueError)` does not catch, so `/rave` and announcement
updates crash instead of skipping one bad event.

#### Teamup: `create_calendar_event(event)`

Build the payload from `event.title or ""`, `event.location or ""`,
`event.description or ""` and `event.url or ""`, so Teamup never receives the
string `"None"`.

#### RA: `ra.py`

- `get_ra_event`: if `data` is not a `dict`, log and return `None`. If
  `data.get("data")` is not a `dict`, log and return `None`. The GraphQL spec
  allows `"data": null` when an execution error prevents a result. Today
  `data["data"].get("event")` then raises `AttributeError`, which nothing
  catches, so `/createevent` dies without a reply. Return
  `payload.get("event")` only if it is a `dict`, otherwise `None`.
- `process_ra_event`: `venue = event_data.get("venue"); venue = venue if
  isinstance(venue, dict) else {}`; `location`, `title` (`title`) and
  `description` (`content`) are kept only if they are `str`, otherwise `""`.
  `startTime`/`endTime` must be non-empty `str`, otherwise log and return
  `None`. Also catch `TypeError` alongside `(ValueError, KeyError)`.

#### `utils.cut_string`

Return `""` when `string is None`. Everything else is unchanged (the four
existing `TestCutString` cases stay valid).

## 7. Testing and validation plan

Add tests to the existing files and classes. Use `MagicMock`/`AsyncMock` the
way the existing tests do.

### `apps/bot/tests/test_main.py`

Guard unit tests:

- `TestIsOldCommand`: `update.message = None` returns `True`.
- New `TestShouldIgnoreCommand`:
  - `update.message is None` with `update.effective_user = None` (edited
    command or channel post): ignored, no exception.
  - private chat (`effective_chat.type = ChatType.PRIVATE`), non-admin:
    ignored.
  - private chat, admin (patch `main.BotConfiguration.admin_id`): not ignored.
  - group/supergroup, non-admin, fresh: not ignored.
  - group, stale (`message.date` 120 s ago): ignored.

Handler tests:

- `rave_command` and `help_command` with `update.message = None` and
  `update.effective_user = None`: return without `AttributeError` and send
  nothing (proves the guard runs first).
- `help_command` in a private chat from a non-admin: no `send_message`.
- `status_command` in a private chat from a non-admin: no reply at all (no
  `admin_access_error_message`).
- `kick_command` success path: `send_message` called with
  `parse_mode=ParseMode.HTML`.
- `button_click_handler`:
  - `query.message is None`: `query.answer` awaited, nothing else called, no
    exception;
  - private chat, non-admin: `query.answer` awaited, no
    `create_calendar_event`, no `edit_message_text`.

Dispatch-level routing tests (through `register_handlers(application)`), using
real `telegram` `Update`/`Message`/`Chat`/`User` objects. Assert which
handler's `check_update` matches, or run `application.process_update` with the
callbacks patched:

- public `/update` from a non-admin in a supergroup reaches `update_command`;
- public `/createevent` from a non-admin in a supergroup reaches
  `create_event_command`;
- `/help` from a non-admin in a private chat is routed, then ignored by the
  guard (nothing sent);
- an edited `/rave` (`edited_message`) matches no `CommandHandler`;
- `#whois` in a private chat and in a channel post matches no handler;
  `#whois` in a group matches `whois_handler`;
- a callback query with `query.message is None` reaches
  `button_click_handler` and is handled cleanly.

Announcement status:

- `TestUpdateAnnouncement` (all seven): assert
  `context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY]`. Add one test that an
  existing `context.bot_data[LAST_ANNOUNCEMENT_UPDATE_KEY]` is deleted after
  an update.
- `status_command`:
  - two chats: `application.chat_data = {A: {record "success"}, B: {record
    "failure"}}`, configured chat `A`, invoked from `B`
    (`context.chat_data` = B's dict). The output shows A's record and cache
    and none of B's;
  - configured chat absent from `application.chat_data` while the invoking
    chat has a cache and a record: the output shows "Cache: Not initialized",
    "Announcement message: Not initialized" and "Last announcement update:
    Not recorded";
  - only a legacy `bot_data` record: "Not recorded";
  - escapes `reason` containing `<b>` and `&` (output contains `&lt;b&gt;`),
    and escapes `APP_VERSION` (monkeypatch env).
- Update `test_status_command_reports_announcement_configuration` and
  `test_status_command_with_malformed_last_update` as described in
  section 6C.

### `apps/bot/tests/test_utils.py`

- Update `test_get_mention_with_special_chars` to expect `John &amp; Doe`.
- `get_mention(1, "<b>x</b>")` escapes the tags; `get_mention(42, None)`
  renders `42` as the link text.
- `cut_string(None, 10) == ""`.
- Logger: `utils.logger.level == logging.INFO`,
  `utils.logger.propagate is False`, exactly one handler.

### `apps/bot/tests/test_models.py`

- `Event.__str__` escapes `&`, `<`, `>` and `"` in title, location and URL;
  a URL containing `"` cannot break out of `href`.
- `Event.__str__` with `title=None` and `location=None` does not raise.

### `apps/bot/tests/test_events_calendar.py`

- Fix the existing `test_search_event_http_error`. Today it sets
  `status_code = 500` on a `MagicMock` whose `raise_for_status` does not
  raise. It passes only because the mocked `json()` produces no events, not
  because of an HTTP error. Make `raise_for_status` raise
  `requests.exceptions.HTTPError` whose message contains a URL with the
  (patched) calendar key. Assert `None` is returned, and that the
  `events_calendar.logger.error` text contains `[REDACTED]` and not the key.
- Same redaction check for `get_events` (`RequestException` with the key in
  its message) and for `create_calendar_event` (non-201 response whose `text`
  contains the API key).
- `_redact_secrets` with empty/`None` keys returns the text unchanged.
- Envelope: `get_events` returns `None` (not `[]`) for a non-dict body, for
  `{"events": None}` and for `{}`; `update_cache` then keeps the existing
  cache (covered by the existing `None` path).
- Items: `{"events": [None, <valid event>]}` returns the one valid event.
- `_parse_event` with `"custom": None`, `"custom": ["x"]`, `"url": ["x"]`,
  `"title": None`, `"location": None`, `"notes": None`: returns an `Event`
  with `""` fields. `start_dt` as a number: skipped, no crash.
- `search_event` whose only match has no `id`: returns `None`, never a URL
  ending in `/None`.
- `create_calendar_event` with `None` title/location/description/url: the
  posted JSON contains `""`, never `"None"`.

### `apps/bot/tests/test_ra.py`

- `get_ra_event` with `{"data": None}` and with a non-dict JSON body (for
  example a list): returns `None`.
- `process_ra_event` with `venue: None`, `venue: "x"`, `title: None`,
  `content: None`: returns an `Event` with `""` for location, title and
  description.
- `process_ra_event` with a numeric `startTime`: returns `None`, no crash.

### Workflow validation

No automated tests exist for workflows.

- Review the final `azure-deploy.yml` for: the `resolve` job `if:` and its
  exact `test "$GITHUB_REF" = "refs/heads/main"`; job-level `concurrency` on
  `deploy` only; the stale-target step and the `if:` on every later step; no
  `github.sha`/`GITHUB_SHA` use outside the resolve step; `:latest` push and
  release after `az containerapp update`.
- Run `actionlint` on the file if it is available (optional; not part of CI).
- After merge, check the first `workflow_run` deploy: the image tag and the
  release tag both equal the tested commit, and `:latest` and the release
  appear only after the deploy step.

### CI-equivalent commands

From `apps/bot`, with the env vars from `test.yml`:

```bash
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
flake8 . --count --exit-zero --max-complexity=10 --max-line-length=127 --statistics
black --check --diff .
pytest -v --tb=short
```

Baseline on 2026-12-12 at `9697bb9`: 84 tests pass locally (Python 3.13,
python-telegram-bot 22.6, so not CI parity). CI on Python 3.11 with
python-telegram-bot 20.6 is the authoritative run.

## 8. Left to the builder

- Exact helper names (`should_ignore_command`, `_redact_secrets`,
  `register_handlers`) and whether the guard returns or only logs its reason.
- Split jobs (proposed) versus a single job with `$GITHUB_ENV` wiring, as long
  as ineligible runs never take the lock and the stale check runs inside it.
- Fixture structure: shared `make_update(chat_type=..., user_id=...,
  message_date=...)` helpers versus inline `MagicMock` setup; how the
  dispatch-level tests build real `telegram` objects (for example
  `Message.set_bot(...)` versus `Application.process_update`).
- Log wording for ignored commands and skipped malformed items, keeping user
  ids but not message text.
- Whether to add `--repo "$GITHUB_REPOSITORY"` to the `gh release` commands
  for clarity.

## 9. Acceptance criteria

- A fork PR from a branch named `main`, a `develop` push, or a failed
  `Test and Lint` run never starts the `deploy` job or takes the lock. A
  manual dispatch from a non-main ref fails in `resolve`, before the lock and
  before any secret is used.
- One commit SHA is checked out, built, tagged, deployed and released per
  run. Deploys never overlap. A run whose SHA is no longer `main` HEAD skips
  deploy without changing production.
- `:latest` and the GitHub release are published only after
  `az containerapp update` succeeds.
- Production deploys keep working with no repository variables set
  (`ANNOUNCEMENT_CHAT_ID` falls back to `-1001897698612`).
- No Teamup API or calendar key appears in any error or warning log emitted
  by `events_calendar.py`.
- `/status` shows only the reported chat's cache, announcement and last
  update. It shows "Not recorded" until that chat's first per-chat update,
  never the chat-less legacy record. It never falls back to the DM's data
  when the configured chat is absent.
- In private chats, commands and button presses from non-admins get no
  response. The admin keeps full access. In groups every command behaves as
  before, and `/createevent` and `/update` stay open to all members.
- Edited slash commands neither run nor raise. Every command handler runs the
  guard before touching `update.effective_user`.
- `#whois` only counts in groups.
- `INFO` logs appear once each.
- Event titles, venues, URLs, user names and status fields containing `<`,
  `>`, `&` or quotes render as text and never break an HTML message.
- `/kick` shows a clickable mention.
- Malformed RA/Teamup payloads produce a skipped event, a kept cache or a
  clean error reply, never an unhandled exception.
- The existing `bot_data` pickle loads and works without manual steps.
- CI (`flake8`, `black --check`, `pytest`) passes.
