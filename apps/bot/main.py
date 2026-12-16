import asyncio
import datetime
import functools
import html
import itertools
import math
import os
import re
import secrets
import sys
import time
import weakref
from collections import defaultdict
from collections.abc import Mapping
import threading
from zoneinfo import ZoneInfoNotFoundError

from telegram import CallbackQuery, Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    BasePersistence,
    ContextTypes,
    CommandHandler,
    ExtBot,
    filters,
    CallbackQueryHandler,
)
from telegram.constants import ChatType, MessageLimit, ParseMode
from telegram.constants import MessageEntityType

from ra import process_ra_event
from dice import process_dice_event
from healthcheck import canonical_path, remove_heartbeat, write_heartbeat
from models import Cache, Event
from persistence import JsonPersistence, PersistenceLoadError
from settings import (
    BotConfiguration,
    ENVIRONMENT,
    AnnouncementConfiguration,
    PersistenceConfiguration,
)
from handler_utils import is_old_command, remove_job_if_exists, should_ignore_command
from onboarding import (  # noqa: F401
    RESTORE_JOB_KWARGS,
    RESTORE_JOB_NAME,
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
    restore_onboarding_job,
    warn_idle,
    watch_first_poll,
    whois_reply_command,
)
from events_calendar import (
    MAX_DESCRIPTION_LENGTH,
    MAX_LOCATION_LENGTH,
    MAX_TITLE_LENGTH,
    EventSearchResult,
    get_calendar_date,
    get_calendar_link,
    get_events,
    create_calendar_event,
    search_event,
)
from utils import (
    cut_string,
    logger,
    redact_url_for_log,
    validate_and_sanitize_url,
)
from text import (
    help_message,
    no_event_url_message,
    unsupported_event_url_message,
    event_created_message,
    event_creation_error_message,
    admin_access_error_message,
    upcoming_events_header,
    no_upcoming_events_message,
    calendar_unavailable_message,
    events_truncated_message,
    events_truncated_unlinked_message,
    duplicate_event_message,
    duplicate_event_question_message,
    duplicate_event_sent_as_chat_message,
    duplicate_event_create_button_text,
    duplicate_event_skip_button_text,
    duplicate_event_expired_message,
    duplicate_event_not_owner_message,
    invalid_url_scheme_message,
    malformed_url_message,
    configured_announcement_set_message,
    configured_announcement_unset_message,
)

# Track bot start time for uptime calculation
bot_start_time = datetime.datetime.now(datetime.timezone.utc)

# Announcement update tracking key
LAST_ANNOUNCEMENT_UPDATE_KEY = "last_announcement_update"
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")

# Telegram also caps raw message text at 32768 UTF-8 bytes; PTB has no constant.
MAX_MESSAGE_HTML_BYTES = 32768

# Per-loop, per-chat locks serializing announcement updates. Never persisted.
# Loop -> chat id -> lock, weak at both levels: a lock lives only while an update
# holds or awaits it, so neither a finished loop nor its locks are kept alive.
_announcement_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

# Fetch-start order of the calendar data applied to each Cache, so a slow older
# fetch never replaces a newer one whatever order they finish in. Never persisted.
_cache_fetch_sequence = itertools.count(1)
_cache_generations: "weakref.WeakKeyDictionary[Cache, int]" = (
    weakref.WeakKeyDictionary()
)

# Duplicate-confirmation prompts, stored per chat as plain pickle-safe dicts.
PENDING_DUPLICATES_KEY = "pending_duplicate_events"
PENDING_DUPLICATE_TTL = 900.0
MAX_PENDING_DUPLICATES = 50
EVENT_FIELDS = ("title", "start_time", "end_time", "location", "url", "description")
DUP_CALLBACK_RE = re.compile(r"^dup:(create|skip):([A-Za-z0-9_-]{1,32})$")
LEGACY_DUP_CALLBACKS = {"duplicate_event_create", "duplicate_event_skip"}
# Telegram's stand-in users for anonymous group admins and channel posts.
STAND_IN_SENDER_IDS = frozenset({1087968824, 136817688})
PENDING_TEXT_LIMITS = {
    "title": MAX_TITLE_LENGTH,
    "location": MAX_LOCATION_LENGTH,
    "description": MAX_DESCRIPTION_LENGTH,
}

# Rate limiting configuration
RATE_LIMIT_WINDOW = 60  # 1 minute window
RATE_LIMIT_MAX_REQUESTS = 3  # Max 3 requests per minute per user
rate_limit_tracker = defaultdict(list)
rate_limit_lock = threading.Lock()  # Thread-safe lock for rate limiting


async def rave_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    logger.info(f"Received /rave command from user {update.effective_user.id}")
    message = await get_rave_message(context)
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=message,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
    logger.info("Rave command completed")


async def update_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    await update_announcement(context, update.effective_chat.id, force_refresh=True)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    logger.info(f"Received /help command from user {update.effective_user.id}")
    await context.bot.send_message(chat_id=update.effective_chat.id, text=help_message)
    logger.info("Help command completed")


async def set_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    user_id = update.effective_user.id
    if user_id != BotConfiguration.admin_id:
        await update.effective_message.reply_text(admin_access_error_message)
        return

    chat_id = update.effective_message.chat_id
    if chat_id == AnnouncementConfiguration.chat_id:
        remove_job_if_exists(f"update_{chat_id}", context)
        register_configured_announcement_job(context.application)
        context.bot_data.get("update_timers", {}).pop(chat_id, None)
        await update.effective_message.reply_text(configured_announcement_set_message)
        return

    job_removed = remove_job_if_exists(f"update_{chat_id}", context)
    context.job_queue.run_repeating(
        update_announcement_timer,
        interval=1 * 60 * 60,
        first=60,
        chat_id=chat_id,
        name=f"update_{chat_id}",
    )

    # Persist timer state so it can be restored after restart
    context.bot_data.setdefault("update_timers", {})[chat_id] = True

    text = "Update timer successfully set!"
    if job_removed:
        text += " Old one was removed."
    await update.effective_message.reply_text(text)


async def unset_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    user_id = update.effective_user.id
    if user_id != BotConfiguration.admin_id:
        await update.effective_message.reply_text(admin_access_error_message)
        return

    chat_id = update.effective_message.chat_id
    if chat_id == AnnouncementConfiguration.chat_id:
        await update.effective_message.reply_text(configured_announcement_unset_message)
        return

    job_removed = remove_job_if_exists(f"update_{chat_id}", context)
    context.bot_data.get("update_timers", {}).pop(chat_id, None)
    text = (
        "Update timer successfully removed!"
        if job_removed
        else "You have no active update timer."
    )
    await update.effective_message.reply_text(text)


def is_rate_limited(user_id: int) -> bool:
    """Check if user is rate limited for createevent command. Thread-safe."""
    with rate_limit_lock:
        current_time = datetime.datetime.now(datetime.timezone.utc)
        user_requests = rate_limit_tracker[user_id]

        # Remove requests outside the time window
        user_requests[:] = [
            req_time
            for req_time in user_requests
            if (current_time - req_time).total_seconds() < RATE_LIMIT_WINDOW
        ]

        # Check if user has exceeded the limit
        if len(user_requests) >= RATE_LIMIT_MAX_REQUESTS:
            return True

        # Add current request
        user_requests.append(current_time)
        return False


def _pending_duplicates(chat_data: dict) -> dict:
    pending = chat_data.get(PENDING_DUPLICATES_KEY)
    if not isinstance(pending, dict):
        pending = {}
        chat_data[PENDING_DUPLICATES_KEY] = pending
    return pending


def _valid_pending_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    for key in ("owner_user_id", "message_id"):
        value = entry.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            return False
    if not isinstance(entry.get("created_at"), (int, float)):
        return False
    event = entry.get("event")
    return isinstance(event, dict) and all(
        isinstance(event.get(field), str) for field in EVENT_FIELDS
    )


def _pending_expired(entry: dict, now: float) -> bool:
    try:
        age = now - float(entry["created_at"])
    except (OverflowError, TypeError, ValueError):
        return True
    return not (math.isfinite(age) and 0 <= age < PENDING_DUPLICATE_TTL)


def _prune_pending_duplicates(
    pending: dict, now: float, keep: str | None = None
) -> None:
    for token in list(pending):
        if token == keep:
            continue
        entry = pending[token]
        if not _valid_pending_entry(entry) or _pending_expired(entry, now):
            del pending[token]
    while len(pending) > MAX_PENDING_DUPLICATES:
        evictable = [token for token in pending if token != keep]
        if not evictable:
            break
        oldest = min(evictable, key=lambda token: pending[token]["created_at"])
        del pending[oldest]


def _new_pending_token(chat_data: dict) -> str:
    """Pick an unused token without touching chat_data."""
    pending = chat_data.get(PENDING_DUPLICATES_KEY)
    taken = pending if isinstance(pending, dict) else {}
    token = secrets.token_urlsafe(8)
    while token in taken:
        token = secrets.token_urlsafe(8)
    return token


def _store_pending_duplicate(
    chat_data: dict,
    token: str,
    message_id: int,
    owner_user_id: int,
    event: Event,
    now: float,
) -> bool:
    """Record a prompt Telegram has accepted; never replace another prompt's entry."""
    pending = _pending_duplicates(chat_data)
    if token in pending:
        return False
    pending[token] = {
        "owner_user_id": owner_user_id,
        "message_id": message_id,
        "created_at": now,
        "event": _pending_event_fields(event),
    }
    _prune_pending_duplicates(pending, now, keep=token)
    return True


def _pending_event_fields(event: Event) -> dict:
    """Plain event fields, clipped the way the Teamup POST clips them."""
    fields = {}
    for field in EVENT_FIELDS:
        value = str(getattr(event, field) or "")
        limit = PENDING_TEXT_LIMITS.get(field)
        fields[field] = value if limit is None else cut_string(value, limit)
    return fields


def _sent_as_chat(update: Update) -> bool:
    """True when the command was posted anonymously or on behalf of a chat.

    The button click would then come from a real user id that can never match
    the stand-in owner, so such senders get no confirmation buttons.
    """
    if update.effective_message.sender_chat is not None:
        return True
    user = update.effective_user
    return user is not None and user.id in STAND_IN_SENDER_IDS


def _event_from_pending(ev: dict) -> Event:
    return Event(
        title=ev["title"],
        start_time=ev["start_time"],
        end_time=ev["end_time"],
        location=ev["location"],
        url=ev["url"],
        description=ev["description"],
    )


async def create_event_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return

    # Check rate limiting
    user_id = update.effective_user.id
    username = update.effective_user.username or update.effective_user.first_name
    if is_rate_limited(user_id):
        await update.effective_message.reply_text(
            f"⚠️ Rate limit exceeded. Please wait before creating more events. "
            f"(Max {RATE_LIMIT_MAX_REQUESTS} events per {RATE_LIMIT_WINDOW} seconds)"
        )
        logger.warning(f"Rate limit exceeded for user {user_id}")
        return

    logger.info(f"Event creation attempt by user {username} (ID: {user_id})")

    mentions = update.effective_message.parse_entities(MessageEntityType.URL)
    if len(list(mentions.values())) == 0:
        # await update.effective_message.reply_text(no_event_url_message)
        return

    url = next(iter(mentions.values()))

    if url is None:
        # await update.effective_message.reply_text(no_event_url_message)
        return

    # Validate and sanitize the URL
    allowed_domains = ["ra.co", "dice.fm"]
    is_valid, sanitized_url, error_msg, domain = validate_and_sanitize_url(
        url, allowed_domains
    )

    if not is_valid:
        logger.warning(
            f"Invalid URL provided by user {username} (ID: {user_id}), domain: {domain or 'unknown'}. Error: {error_msg}"
        )
        if "HTTPS" in error_msg or "scheme" in error_msg:
            await update.effective_message.reply_text(invalid_url_scheme_message)
        elif "Unsupported domain" in error_msg:
            await update.effective_message.reply_text(unsupported_event_url_message)
        else:
            await update.effective_message.reply_text(malformed_url_message)
        return

    logger.info(
        f"Valid URL from user {username} (ID: {user_id}): "
        f"{redact_url_for_log(sanitized_url)}, domain: {domain}"
    )

    event = None
    if domain == "ra.co":
        event = await process_ra_event(sanitized_url)
    elif domain == "dice.fm":
        event = await process_dice_event(sanitized_url)

    if event is None:
        logger.error(
            f"Event processing failed for URL: {redact_url_for_log(sanitized_url)}"
        )
        await update.effective_message.reply_text(event_creation_error_message)
        return

    search = await asyncio.to_thread(search_event, event)
    if search.status == "found" and not search.url:
        search = EventSearchResult("error")
    if search.status == "error":
        logger.error("Duplicate check failed; event not created")
        await update.effective_message.reply_text(event_creation_error_message)
        return
    if search.status == "found" and _sent_as_chat(update):
        try:
            await update.effective_message.reply_text(
                duplicate_event_sent_as_chat_message + "\n\n" + search.url,
                disable_web_page_preview=True,
            )
        except TelegramError as e:
            logger.error(f"Failed to send duplicate notice: {e.message}")
        return
    if search.status == "found":
        token = _new_pending_token(context.chat_data)
        message = duplicate_event_question_message + "\n\n" + search.url
        try:
            sent = await update.effective_message.reply_text(
                message,
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                duplicate_event_create_button_text,
                                callback_data=f"dup:create:{token}",
                            ),
                            InlineKeyboardButton(
                                duplicate_event_skip_button_text,
                                callback_data=f"dup:skip:{token}",
                            ),
                        ]
                    ]
                ),
            )
        except TelegramError as e:
            logger.error(f"Failed to send duplicate prompt: {e.message}")
            return
        message_id = getattr(sent, "message_id", None)
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            logger.error("Duplicate prompt sent without a message id; not stored")
            return
        if not _store_pending_duplicate(
            context.chat_data, token, message_id, user_id, event, time.time()
        ):
            logger.error("Duplicate prompt token already in use; not stored")
        return
    if search.status != "not_found":
        return

    created = await asyncio.to_thread(create_calendar_event, event)
    if created:
        logger.info(
            f"Event created successfully by user {username} (ID: {user_id}): {event.title}"
        )
        try:
            await update.effective_message.reply_text(event_created_message)
        except TelegramError as e:
            logger.error(f"Failed to send event-created reply: {e.message}")
        await refresh_after_event_created(context, update.effective_chat.id)
    else:
        logger.error(f"Event creation failed for user {username} (ID: {user_id})")
        await update.effective_message.reply_text(event_creation_error_message)


async def _safe_answer(
    query: CallbackQuery, text: str | None = None, show_alert: bool | None = None
) -> None:
    try:
        await query.answer(text=text, show_alert=show_alert)
    except TelegramError as e:
        logger.warning(f"Failed to answer callback query: {e.message}")


async def _safe_edit(query: CallbackQuery, text: str) -> None:
    try:
        await query.edit_message_text(text=text, disable_web_page_preview=True)
    except TelegramError as e:
        logger.warning(f"Failed to edit duplicate prompt: {e.message}")


async def button_click_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if query.message is None:
        await _safe_answer(query)
        return
    if query.from_user is None:
        await _safe_answer(query)
        return
    if (
        query.message.chat.type == ChatType.PRIVATE
        and query.from_user.id != BotConfiguration.admin_id
    ):
        await _safe_answer(query)
        return
    if not isinstance(query.data, str):
        await _safe_answer(query)
        return
    if query.data in LEGACY_DUP_CALLBACKS:
        # The prompt may belong to someone else, so never edit it here.
        context.user_data.pop("event", None)
        await _safe_answer(query, duplicate_event_expired_message)
        return
    match = DUP_CALLBACK_RE.fullmatch(query.data)
    if match is None:
        await _safe_answer(query)
        return
    action, token = match.groups()

    pending = _pending_duplicates(context.chat_data)
    if token not in pending:
        # Already consumed, evicted or never issued: the prompt may show a result.
        await _safe_answer(query, duplicate_event_expired_message)
        return
    entry = pending[token]
    valid = _valid_pending_entry(entry)
    # Only the message a token was issued on may act on it or be edited.
    bound = valid and entry["message_id"] == query.message.message_id
    if not valid or _pending_expired(entry, time.time()):
        pending.pop(token, None)
        await _safe_answer(query, duplicate_event_expired_message)
        if bound:
            await _safe_edit(query, duplicate_event_expired_message)
        return
    if not bound:
        await _safe_answer(query, duplicate_event_expired_message)
        return
    if query.from_user.id not in {entry["owner_user_id"], BotConfiguration.admin_id}:
        await _safe_answer(query, duplicate_event_not_owner_message, show_alert=True)
        return

    # Consume before the first await so a replayed click can't act twice.
    pending.pop(token)
    _prune_pending_duplicates(pending, time.time())
    await _safe_answer(query)

    if action == "skip":
        text = query.message.text
        if isinstance(text, str) and duplicate_event_question_message in text:
            message = text.replace(
                duplicate_event_question_message, duplicate_event_message
            )
        else:
            message = duplicate_event_message
        await _safe_edit(query, message)
        return

    created = await asyncio.to_thread(
        create_calendar_event, _event_from_pending(entry["event"])
    )
    if created:
        await _safe_edit(query, event_created_message)
        await refresh_after_event_created(context, query.message.chat_id)
    else:
        await _safe_edit(query, event_creation_error_message)


async def calendar_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    message = get_calendar_link()
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=message,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command to check bot health and status."""
    if should_ignore_command(update, context):
        return
    user_id = update.effective_user.id
    if user_id != BotConfiguration.admin_id:
        await update.effective_message.reply_text(admin_access_error_message)
        return

    status_message = "🤖 <b>Bot Status</b>\n\n"

    # Version
    app_version = html.escape(os.environ.get("APP_VERSION", "dev"), quote=True)
    status_message += f"📦 Version: {app_version}\n"

    # Check bot basic info
    status_message += "✅ Bot is running\n"
    uptime = datetime.datetime.now(datetime.timezone.utc) - bot_start_time
    hours, remainder = divmod(int(uptime.total_seconds()), 3600)
    minutes, seconds = divmod(remainder, 60)
    status_message += f"⏱️ Uptime: {hours}h {minutes}m {seconds}s\n"

    # Read announcement data only from the configured chat when one is set
    status_chat_data = context.chat_data
    if AnnouncementConfiguration.chat_id is not None:
        status_chat_data = {}
        application = getattr(context, "application", None)
        app_chat_data = getattr(application, "chat_data", None)
        if isinstance(app_chat_data, Mapping):
            configured_chat_data = app_chat_data.get(AnnouncementConfiguration.chat_id)
            if isinstance(configured_chat_data, Mapping):
                status_chat_data = configured_chat_data

    # Check cache status
    cache = status_chat_data.get("cache", None)
    if cache:
        status_message += f"💾 Cache: {len(cache.events)} events loaded\n"
        status_message += (
            f"🕐 Last update: {cache.last_update.strftime('%Y-%m-%d %H:%M:%S')}\n"
        )
    else:
        status_message += "⚠️ Cache: Not initialized\n"

    # Check announcement updater status
    if AnnouncementConfiguration.chat_id is None:
        status_message += "📌 Announcement config: Disabled\n"
        status_message += "📌 Announcement job: Inactive\n"
    else:
        status_message += "📌 Announcement config: Enabled\n"
        configured_jobs = context.job_queue.get_jobs_by_name(
            get_configured_announcement_job_name(AnnouncementConfiguration.chat_id)
        )
        announcement_job_status = "Active" if configured_jobs else "Inactive"
        status_message += f"📌 Announcement job: {announcement_job_status}\n"

    announcement_id = _announcement_id(status_chat_data)
    if announcement_id is None:
        status_message += "📌 Announcement message: Not initialized\n"
    else:
        status_message += f"📌 Announcement message: {announcement_id}\n"

    last_announcement_update = status_chat_data.get(LAST_ANNOUNCEMENT_UPDATE_KEY)
    if last_announcement_update and isinstance(last_announcement_update, Mapping):
        outcome = html.escape(
            str(last_announcement_update.get("outcome", "unknown")), quote=True
        )
        timestamp = html.escape(
            str(last_announcement_update.get("timestamp", "unknown")), quote=True
        )
        status_message += "🧾 Last announcement update: " f"{outcome} at {timestamp}"
        if last_announcement_update.get("reason"):
            reason = html.escape(str(last_announcement_update["reason"]), quote=True)
            status_message += f" ({reason})"
        status_message += "\n"
    else:
        status_message += "🧾 Last announcement update: Not recorded\n"

    # Check rate limiting - use generator expression for efficiency
    active_users = sum(1 for v in rate_limit_tracker.values() if v)
    status_message += f"⏱️ Rate limiting: Active ({active_users} users tracked)\n"

    # Check scheduled jobs - count all jobs in the job queue
    try:
        # Try to get all jobs (works in most versions)
        all_jobs = context.job_queue.jobs()
        job_count = len(all_jobs) if all_jobs else 0
    except AttributeError:
        # Fallback for older versions - use -1 to indicate unavailable
        job_count = -1

    if job_count >= 0:
        status_message += f"⚙️ Scheduled jobs: {job_count}\n"
    else:
        status_message += "⚙️ Scheduled jobs: N/A\n"

    await update.effective_message.reply_html(status_message)


def get_configured_announcement_job_name(chat_id: int) -> str:
    return f"configured_update_{chat_id}"


def register_configured_announcement_job(
    application: Application,
    chat_id: int | None = None,
    interval_seconds: int | None = None,
    first_run_seconds: int | None = None,
) -> bool:
    configured_chat_id = (
        AnnouncementConfiguration.chat_id if chat_id is None else chat_id
    )
    if configured_chat_id is None:
        logger.warning(
            "ANNOUNCEMENT_CHAT_ID is not configured; announcement updater not scheduled"
        )
        return False

    configured_interval = (
        AnnouncementConfiguration.interval_seconds
        if interval_seconds is None
        else interval_seconds
    )
    configured_first_run = (
        AnnouncementConfiguration.first_run_seconds
        if first_run_seconds is None
        else first_run_seconds
    )
    job_name = get_configured_announcement_job_name(configured_chat_id)

    for job in application.job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()

    application.job_queue.run_repeating(
        update_announcement_timer,
        interval=configured_interval,
        first=configured_first_run,
        chat_id=configured_chat_id,
        name=job_name,
    )
    logger.info(
        f"Configured announcement updater scheduled for chat {configured_chat_id}"
    )
    return True


RECOVERABLE_ANNOUNCEMENT_EDIT_ERRORS = (
    "message to edit not found",
    "message not found",
    "message can't be edited",
    "message cannot be edited",
)


def is_recoverable_announcement_edit_error(error_message: str) -> bool:
    normalized_error = error_message.lower()
    return any(
        recoverable_error in normalized_error
        for recoverable_error in RECOVERABLE_ANNOUNCEMENT_EDIT_ERRORS
    )


def record_announcement_update_status(
    context: ContextTypes.DEFAULT_TYPE,
    outcome: str,
    reason: str,
    chat_data: dict | None = None,
):
    data = context.chat_data if chat_data is None else chat_data
    data[LAST_ANNOUNCEMENT_UPDATE_KEY] = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "outcome": outcome,
        "reason": reason,
    }
    context.bot_data.pop(LAST_ANNOUNCEMENT_UPDATE_KEY, None)


async def update_announcement_timer(context: ContextTypes.DEFAULT_TYPE):
    logger.info("Running scheduled announcement update...")
    job = context.job
    await update_announcement(context, job.chat_id, force_refresh=True)


def _announcement_lock(chat_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _announcement_locks.get(loop)
    if locks is None:
        locks = _announcement_locks[loop] = weakref.WeakValueDictionary()
    lock = locks.get(chat_id)
    if lock is None:
        lock = locks[chat_id] = asyncio.Lock()
    return lock


async def update_announcement(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    force_refresh: bool = False,
    chat_data: dict | None = None,
):
    data = context.chat_data if chat_data is None else chat_data
    async with _announcement_lock(chat_id):
        await _refresh_and_publish_announcement(context, chat_id, force_refresh, data)


async def refresh_after_event_created(
    context: ContextTypes.DEFAULT_TYPE, invoking_chat_id: int
) -> None:
    targets = []
    if AnnouncementConfiguration.chat_id is not None:
        targets.append(AnnouncementConfiguration.chat_id)
    invoking = context.application.chat_data.get(invoking_chat_id) or {}
    if invoking.get("announcement_id") is not None and invoking_chat_id not in targets:
        targets.append(invoking_chat_id)
    for target in targets:
        try:
            # Index rather than .get(): PTB's chat_data mapping returns the live
            # per-chat dict, creating it for a chat seen for the first time.
            data = (
                context.chat_data
                if target == invoking_chat_id
                else context.application.chat_data[target]
            )
            await update_announcement(
                context, target, force_refresh=True, chat_data=data
            )
        except Exception as e:  # never undo the user's successful creation
            logger.error(f"Post-create announcement refresh failed: {type(e).__name__}")
        finally:
            # PTB only auto-marks the invoking chat for persistence.
            context.application.mark_data_for_update_persistence(chat_ids={target})
    if invoking_chat_id not in targets:
        try:
            await update_cache(context)
        except Exception as e:
            logger.error(f"Post-create cache refresh failed: {type(e).__name__}")


def _announcement_id(data: Mapping) -> int | None:
    value = data.get("announcement_id")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if value is not None:
        logger.warning("Ignoring a malformed announcement message id")
    return None


async def _refresh_and_publish_announcement(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, force_refresh: bool, data: dict
):
    """Runs only under the chat's announcement lock (see update_announcement)."""
    old_announcement_id = _announcement_id(data)

    cache = data.get("cache")
    if force_refresh or _cache_needs_refresh(cache):
        if not await update_cache(context, chat_data=data):
            reason = (
                "calendar fetch failed"
                if cache is None
                else "calendar fetch failed (kept cached events)"
            )
            logger.error(f"Announcement not updated: {reason}")
            record_announcement_update_status(
                context, "failure", reason, chat_data=data
            )
            return
        cache = data.get("cache")

    message = format_rave_message(cache.events)
    msg_object = None
    should_create_new_message = old_announcement_id is None

    if old_announcement_id is not None:
        try:
            logger.info("Announcement message found. Updating...")
            msg_object = await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=old_announcement_id,
                text=message,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except BadRequest as e:
            if "Message is not modified" in e.message:
                logger.info("Nothing changed. Re-pinning existing announcement...")
                try:
                    await context.bot.pin_chat_message(
                        chat_id=chat_id,
                        message_id=old_announcement_id,
                        disable_notification=True,
                    )
                except TelegramError as pin_error:
                    logger.error(
                        f"Failed to pin unchanged announcement message: {pin_error.message}"
                    )
                    record_announcement_update_status(
                        context,
                        "failure",
                        f"pin failed: {pin_error.message}",
                        chat_data=data,
                    )
                    return
                record_announcement_update_status(
                    context, "success", "message not modified", chat_data=data
                )
                return
            if is_recoverable_announcement_edit_error(e.message):
                logger.warning(f"Stored announcement message is stale: {e.message}")
                should_create_new_message = True
            else:
                logger.error(f"Failed to edit announcement message: {e.message}")
                record_announcement_update_status(
                    context, "failure", f"edit failed: {e.message}", chat_data=data
                )
                return
        except TelegramError as e:
            logger.error(f"Failed to edit announcement message: {e.message}")
            record_announcement_update_status(
                context, "failure", f"edit failed: {e.message}", chat_data=data
            )
            return

    if should_create_new_message:
        try:
            logger.info("Creating new announcement message...")
            msg_object = await context.bot.send_message(
                chat_id=chat_id,
                text=message,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except TelegramError as e:
            logger.error(f"Failed to create announcement message: {e.message}")
            record_announcement_update_status(
                context, "failure", f"create failed: {e.message}", chat_data=data
            )
            return
        # Store the new ID now so the next run edits it even if pinning fails.
        data["announcement_id"] = msg_object.message_id

    if msg_object is not None:
        # Pin defensively on every update: re-pins the message if an admin manually
        # unpinned it, and pins a freshly created replacement message.
        try:
            await msg_object.pin(disable_notification=True)
        except TelegramError as e:
            logger.error(f"Failed to pin announcement message: {e.message}")
            record_announcement_update_status(
                context, "failure", f"pin failed: {e.message}", chat_data=data
            )
            return

        data["announcement_id"] = msg_object.message_id
        record_announcement_update_status(
            context, "success", "announcement updated", chat_data=data
        )
        if (
            old_announcement_id is not None
            and msg_object.message_id != old_announcement_id
        ):
            await clean_up_old_announcement(context, chat_id, old_announcement_id)


async def clean_up_old_announcement(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int
):
    """Try to unpin and delete an old announcement message."""
    try:
        await context.bot.unpin_chat_message(chat_id=chat_id, message_id=message_id)
    except TelegramError as e:
        logger.warning(f"Failed to unpin old announcement: {e.message}")
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except TelegramError as e:
        logger.warning(f"Failed to delete old announcement: {e.message}")


def _is_aware(value: datetime.datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def _cache_needs_refresh(cache: Cache | None) -> bool:
    if cache is None:
        return True
    if not _is_aware(cache.last_update):
        return True
    try:
        return get_calendar_date(cache.last_update) != get_calendar_date()
    except (ZoneInfoNotFoundError, ValueError, TypeError, OverflowError):
        return True


async def get_rave_message(context: ContextTypes.DEFAULT_TYPE):
    cache = context.chat_data.get("cache")
    if _cache_needs_refresh(cache):
        await update_cache(context)
        cache = context.chat_data.get("cache", cache)

    if cache is None:
        return upcoming_events_header + calendar_unavailable_message
    return format_rave_message(cache.events)


def _visible_text(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text))


def _message_size(html_text: str) -> tuple[int, int]:
    raw = html_text.encode("utf-8", errors="replace")
    return len(_visible_text(html_text)), len(raw)


def _fits_telegram(html_text: str) -> bool:
    visible, raw = _message_size(html_text)
    return visible <= MessageLimit.MAX_TEXT_LENGTH and raw <= MAX_MESSAGE_HTML_BYTES


def format_rave_message(events: list[Event]) -> str:
    if not events:
        return upcoming_events_header + no_upcoming_events_message
    # A lone surrogate from stored JSON can't be encoded for Telegram.
    lines = [_LONE_SURROGATE.sub("\ufffd", str(event)) + "\n" for event in events]
    full = upcoming_events_header + "".join(lines)
    if _fits_telegram(full):
        return full

    link = html.escape(get_calendar_link(), quote=True)

    def linked_footer(remaining: int) -> str:
        return events_truncated_message.format(count=remaining, url=link)

    def unlinked_footer(remaining: int) -> str:
        return events_truncated_unlinked_message.format(count=remaining)

    # The longest footer counts every event; if even that cannot fit after the
    # header, the configured link is too big to send at all.
    if _fits_telegram(upcoming_events_header + linked_footer(len(lines))):
        footer = linked_footer
    else:
        footer = unlinked_footer

    # Tags and entities never span lines, so sizes add up piece by piece.
    visible, raw = _message_size(upcoming_events_header)
    shown = 0
    for line in lines:
        line_visible, line_raw = _message_size(line)
        tail_visible, tail_raw = _message_size(footer(len(lines) - shown - 1))
        if (
            visible + line_visible + tail_visible > MessageLimit.MAX_TEXT_LENGTH
            or raw + line_raw + tail_raw > MAX_MESSAGE_HTML_BYTES
        ):
            break
        visible += line_visible
        raw += line_raw
        shown += 1
    return upcoming_events_header + "".join(lines[:shown]) + footer(len(lines) - shown)


async def update_cache(
    context: ContextTypes.DEFAULT_TYPE, chat_data: dict | None = None
) -> bool:
    data = context.chat_data if chat_data is None else chat_data
    generation = next(_cache_fetch_sequence)
    events = await asyncio.to_thread(get_events)
    if events is None:
        logger.warning("API failure, keeping existing cache")
        return False
    cache = data.get("cache")
    if cache is not None and _cache_generations.get(cache, 0) > generation:
        logger.info("Newer cache already stored; discarding older fetch")
        return True
    if cache is None:
        cache = Cache(datetime.datetime.now(datetime.timezone.utc), [])
    cache.update(events)
    data["cache"] = cache
    _cache_generations[cache] = generation
    logger.info(f"Cache updated with {len(events)} events")
    return True


def register_handlers(application: Application) -> None:
    rave_handler = CommandHandler(
        "rave", rave_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(rave_handler)

    update_hander = CommandHandler(
        "update", update_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(update_hander)

    help_handler = CommandHandler(
        "help", help_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(help_handler)

    set_handler = CommandHandler("set", set_command, filters=filters.UpdateType.MESSAGE)
    application.add_handler(set_handler)

    unset_handler = CommandHandler(
        "unset", unset_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(unset_handler)

    register_onboarding_handlers(application)

    create_event_handler = CommandHandler(
        "createevent", create_event_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(create_event_handler)

    calendar_handler = CommandHandler(
        "calendar", calendar_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(calendar_handler)

    status_handler = CommandHandler(
        "status", status_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(status_handler)

    application.add_handler(CallbackQueryHandler(button_click_handler))


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log errors caused by updates."""
    logger.error(
        f"Exception while handling an update: {context.error}",
        exc_info=context.error,
    )


class StartupCatchupBot(ExtBot):
    """An ``ExtBot`` that records when ``getUpdates`` has fetched the backlog.

    ``caught_up`` turns true once a call has returned and decoded an empty
    page, so every update queued while the bot was down is already in PTB's
    update queue. A short page doesn't prove that: Telegram can cut a page
    short, for example at its response size cap, while more updates wait. A
    failed call, a decoding error or a page with updates leaves it as it was.
    Until then each call asks for ``timeout=0``, so Telegram answers at once
    and an empty page doesn't wait for a quiet spell in every chat.
    """

    __slots__ = ("_caught_up",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._caught_up = False

    @property
    def caught_up(self) -> bool:
        return self._caught_up

    async def get_updates(
        self, offset=None, limit=None, timeout=None, allowed_updates=None, **kwargs
    ):
        if not self._caught_up:
            timeout = 0
        updates = await super().get_updates(
            offset, limit, timeout, allowed_updates, **kwargs
        )
        if not updates:
            self._caught_up = True
        return updates


def build_application(
    persistence: BasePersistence,
    *,
    token: str | None = None,
    heartbeat_path: str | None = None,
) -> Application:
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


async def post_init(
    application: Application, *, heartbeat_path: str | None = None
) -> None:
    # Restore configured and manually enabled scheduled jobs
    register_configured_announcement_job(application)

    n_timers = 0
    update_timers = application.bot_data.get("update_timers", {})
    for chat_id, enabled in update_timers.items():
        if enabled and chat_id != AnnouncementConfiguration.chat_id:
            application.job_queue.run_repeating(
                update_announcement_timer,
                interval=1 * 60 * 60,
                first=60,
                chat_id=chat_id,
                name=f"update_{chat_id}",
            )
            logger.info(f"Restored manual hourly update timer for chat {chat_id}")
            n_timers += 1

    application.job_queue.run_once(
        restore_onboarding_job,
        when=1,
        name=RESTORE_JOB_NAME,
        job_kwargs=RESTORE_JOB_KWARGS,
    )

    if heartbeat_path:
        # The job queue only starts after post_init, so write the first beat now.
        try:
            await asyncio.to_thread(write_heartbeat, heartbeat_path)
        except OSError as exc:
            logger.warning(f"Could not write heartbeat file ({type(exc).__name__})")
        application.job_queue.run_repeating(
            _heartbeat, interval=30, first=30, name="heartbeat", data=heartbeat_path
        )

    logger.info(
        f"Startup restore: {n_timers} manual timers; onboarding restore scheduled"
    )


async def _heartbeat(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await asyncio.to_thread(write_heartbeat, context.job.data)
    except OSError as exc:
        logger.warning(f"Could not write heartbeat file ({type(exc).__name__})")


async def post_shutdown(
    application: Application, *, heartbeat_path: str | None = None
) -> None:
    if heartbeat_path:
        await asyncio.to_thread(remove_heartbeat, heartbeat_path)


def run() -> int:
    logger.info("RaveBot starting up...")
    logger.info(f"Environment: {ENVIRONMENT}")
    config = PersistenceConfiguration
    persistence = JsonPersistence(config.path, require_mount=config.require_mount)
    logger.info(
        f"State file: {canonical_path(config.path)} "
        f"(require_mount={config.require_mount})"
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
