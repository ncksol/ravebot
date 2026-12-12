import asyncio
import datetime
import html
import os
from collections import defaultdict
from collections.abc import Mapping
import threading
from zoneinfo import ZoneInfoNotFoundError

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ContextTypes,
    CommandHandler,
    PicklePersistence,
    MessageHandler,
    filters,
    CallbackQueryHandler,
)
from telegram.constants import ChatType, ParseMode
from telegram.constants import MessageEntityType

from ra import process_ra_event
from dice import process_dice_event
from models import Cache
from settings import BotConfiguration, ENVIRONMENT, AnnouncementConfiguration
from events_calendar import (
    get_calendar_date,
    get_calendar_link,
    get_events,
    create_calendar_event,
    search_event,
)
from utils import (
    get_name,
    get_mention,
    logger,
    redact_url_for_log,
    validate_and_sanitize_url,
)
from text import (
    welcome_message,
    success_message,
    help_message,
    warn_message,
    kick_message,
    no_event_url_message,
    unsupported_event_url_message,
    event_created_message,
    event_creation_error_message,
    admin_access_error_message,
    queue_user_not_found_message,
    guest_list_success_message,
    kick_message,
    upcoming_events_header,
    no_upcoming_events_message,
    duplicate_event_message,
    duplicate_event_question_message,
    duplicate_event_create_button_text,
    duplicate_event_skip_button_text,
    invalid_url_scheme_message,
    malformed_url_message,
    configured_announcement_set_message,
    configured_announcement_unset_message,
)

# Track bot start time for uptime calculation
bot_start_time = datetime.datetime.now(datetime.timezone.utc)

# Announcement update tracking key
LAST_ANNOUNCEMENT_UPDATE_KEY = "last_announcement_update"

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
    await update_cache(context)
    await update_announcement(context, update.effective_chat.id)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    logger.info(f"Received /help command from user {update.effective_user.id}")
    await context.bot.send_message(chat_id=update.effective_chat.id, text=help_message)
    logger.info("Help command completed")


async def member_left_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    member = update.effective_message.left_chat_member
    if member.is_bot:
        return

    user_id = member.id
    if user_id is None:
        return

    success = remove_job_if_exists(str(user_id), context)
    if success:
        await clean_up_welcome_message(context, update.effective_chat.id, user_id)
        await clean_up_warn_message(context, update.effective_chat.id, user_id)


async def new_member_welcome_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    for member in update.effective_message.new_chat_members:
        if member.is_bot:
            return

        context.user_data["new_member"] = True
        name = get_name(member.first_name, member.last_name)
        mention = get_mention(member.id, name)

        message = welcome_message.format(name=mention)

        welcome_msg = await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=False,
        )

        context.chat_data["welcome_" + str(member.id)] = welcome_msg.message_id
        context.chat_data["joined_" + str(member.id)] = (
            update.effective_message.message_id
        )

        remove_job_if_exists(str(member.id), context)
        context.job_queue.run_once(
            warn_idle,
            when=90 * 60,
            chat_id=update.effective_chat.id,
            user_id=member.id,
            name=str(member.id),
        )
        context.chat_data[str(member.id)] = name
        context.chat_data[f"@{member.username}"] = member.id


async def whois_reply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    is_new_member = context.user_data.pop("new_member", False)
    if is_new_member == False:
        return

    member_id = context._user_id

    success = remove_job_if_exists(str(member_id), context)
    if success:
        mention = get_mention(
            member_id,
            get_name(update.effective_user.first_name, update.effective_user.last_name),
        )
        message = success_message.format(name=mention)
        await update.effective_message.reply_html(message)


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

    duplicate = await asyncio.to_thread(search_event, event)
    if duplicate is not None:
        message = duplicate_event_question_message + "\n\n" + duplicate
        await update.effective_message.reply_text(
            message,
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            duplicate_event_create_button_text,
                            callback_data="duplicate_event_create",
                        ),
                        InlineKeyboardButton(
                            duplicate_event_skip_button_text,
                            callback_data="duplicate_event_skip",
                        ),
                    ]
                ]
            ),
        )

        context.user_data["event"] = event
        return

    created = await asyncio.to_thread(create_calendar_event, event)
    if created:
        logger.info(
            f"Event created successfully by user {username} (ID: {user_id}): {event.title}"
        )
        await update.effective_message.reply_text(event_created_message)
        await update_cache(context)
    else:
        logger.error(f"Event creation failed for user {username} (ID: {user_id})")
        await update.effective_message.reply_text(event_creation_error_message)


async def button_click_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    await query.answer()
    if query.message is None:
        return
    if (
        query.message.chat.type == ChatType.PRIVATE
        and query.from_user.id != BotConfiguration.admin_id
    ):
        return
    if query.data == "duplicate_event_skip":
        message = query.message.text.replace(
            duplicate_event_question_message, duplicate_event_message
        )
        await query.edit_message_text(text=message, disable_web_page_preview=True)
    elif query.data == "duplicate_event_create":
        event = context.user_data.pop("event", None)
        if event is None:
            await query.edit_message_text(text=event_creation_error_message)
            return

        created = await asyncio.to_thread(create_calendar_event, event)
        if created:
            await query.edit_message_text(text=event_created_message)
            await update_cache(context)
        else:
            await query.edit_message_text(text=event_creation_error_message)


async def guest_list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    user_id = update.effective_user.id
    if user_id != BotConfiguration.admin_id:
        await update.effective_message.reply_text(admin_access_error_message)
        return

    mentions = update.effective_message.parse_entities(MessageEntityType.MENTION)
    usernames = list(mentions.values())
    if len(usernames) == 0:
        await update.effective_message.reply_text(queue_user_not_found_message)
        return
    username = usernames[0]
    user_id = context.chat_data.get(username, None)
    if user_id is None:
        await update.effective_message.reply_text(queue_user_not_found_message)
        return

    mention = get_mention(user_id, username)
    success = remove_job_if_exists(str(user_id), context)
    if success:
        await update.effective_message.reply_html(
            guest_list_success_message.format(name=mention)
        )
        await clean_up_welcome_message(context, update.effective_chat.id, user_id)
        await clean_up_warn_message(context, update.effective_chat.id, user_id)

        message = success_message.format(name=mention)
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=message,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=False,
        )


async def kick_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if should_ignore_command(update, context):
        return
    user_id = update.effective_user.id
    if user_id != BotConfiguration.admin_id:
        await update.effective_message.reply_text(admin_access_error_message)
        return

    mentions = update.effective_message.parse_entities(MessageEntityType.MENTION)
    usernames = list(mentions.values())
    if len(usernames) == 0:
        await update.effective_message.reply_text(queue_user_not_found_message)
        return
    username = usernames[0]
    user_id = context.chat_data.get(username, None)
    if user_id is None:
        await update.effective_message.reply_text(queue_user_not_found_message)
        return

    mention = get_mention(user_id, username)
    success = remove_job_if_exists(str(user_id), context)
    if success:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=kick_message.format(name=mention),
            parse_mode=ParseMode.HTML,
        )
        await clean_up_welcome_message(context, update.effective_chat.id, user_id)
        await clean_up_warn_message(context, update.effective_chat.id, user_id)

        # Calculate the datetime object that is one minute from now
        until_date = datetime.datetime.now() + datetime.timedelta(minutes=1)
        await context.bot.ban_chat_member(
            chat_id=update.effective_chat.id, user_id=user_id, until_date=until_date
        )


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

    announcement_id = status_chat_data.get("announcement_id")
    if announcement_id is None:
        status_message += "📌 Announcement message: Not initialized\n"
    else:
        status_message += f"📌 Announcement message: {announcement_id}\n"

    last_announcement_update = status_chat_data.get(LAST_ANNOUNCEMENT_UPDATE_KEY)
    if last_announcement_update:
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


def remove_job_if_exists(name: str, context: ContextTypes.DEFAULT_TYPE) -> bool:
    current_jobs = context.job_queue.get_jobs_by_name(name)
    if not current_jobs:
        return False
    for job in current_jobs:
        job.schedule_removal()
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
    context: ContextTypes.DEFAULT_TYPE, outcome: str, reason: str
):
    context.chat_data[LAST_ANNOUNCEMENT_UPDATE_KEY] = {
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
    await update_announcement(context, job.chat_id)


async def update_announcement(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    old_announcement_id = None
    if (
        "announcement_id" in context.chat_data
        and context.chat_data["announcement_id"] is not None
    ):
        old_announcement_id = int(context.chat_data["announcement_id"])

    message = await get_rave_message(context)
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
                        context, "failure", f"pin failed: {pin_error.message}"
                    )
                    return
                record_announcement_update_status(
                    context, "success", "message not modified"
                )
                return
            if is_recoverable_announcement_edit_error(e.message):
                logger.warning(f"Stored announcement message is stale: {e.message}")
                should_create_new_message = True
            else:
                logger.error(f"Failed to edit announcement message: {e.message}")
                record_announcement_update_status(
                    context, "failure", f"edit failed: {e.message}"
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
                context, "failure", f"create failed: {e.message}"
            )
            return
        # Store the new ID now so the next run edits it even if pinning fails.
        context.chat_data["announcement_id"] = msg_object.message_id

    if msg_object is not None:
        # Pin defensively on every update: re-pins the message if an admin manually
        # unpinned it, and pins a freshly created replacement message.
        try:
            await msg_object.pin(disable_notification=True)
        except TelegramError as e:
            logger.error(f"Failed to pin announcement message: {e.message}")
            record_announcement_update_status(
                context, "failure", f"pin failed: {e.message}"
            )
            return

        context.chat_data["announcement_id"] = msg_object.message_id
        record_announcement_update_status(context, "success", "announcement updated")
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
    except BadRequest as e:
        logger.warning(f"Failed to unpin old announcement: {e.message}")
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except BadRequest as e:
        logger.warning(f"Failed to delete old announcement: {e.message}")


def _cache_needs_refresh(cache: Cache | None) -> bool:
    if cache is None:
        return True
    if cache.last_update.tzinfo is None or cache.last_update.utcoffset() is None:
        return True
    try:
        return get_calendar_date(cache.last_update) != get_calendar_date()
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return True


async def get_rave_message(context: ContextTypes.DEFAULT_TYPE):
    cache = context.chat_data.get("cache")
    if _cache_needs_refresh(cache):
        await update_cache(context)
        cache = context.chat_data.get("cache", cache)

    message = upcoming_events_header
    if cache is None or not cache.events:
        message += no_upcoming_events_message
    else:
        for event in cache.events:
            message += str(event) + "\n"

    return message


async def update_cache(context: ContextTypes.DEFAULT_TYPE):
    events = await asyncio.to_thread(get_events)
    if events is None:
        logger.warning("API failure, keeping existing cache")
        return
    cache = context.chat_data.get("cache")
    if cache is None:
        cache = Cache(datetime.datetime.now(datetime.timezone.utc), [])
    cache.update(events)
    context.chat_data["cache"] = cache
    logger.info(f"Cache updated with {len(events)} events")


async def warn_idle(context: ContextTypes.DEFAULT_TYPE):
    user_id = context.job.user_id
    username = context.chat_data.get(str(user_id), None)
    mention = get_mention(user_id, username)

    message = warn_message.format(name=mention)
    warn_msg = await context.bot.send_message(
        chat_id=context.job.chat_id, text=message, parse_mode=ParseMode.HTML
    )

    context.chat_data["warn_" + str(user_id)] = warn_msg.message_id

    context.job_queue.run_once(
        kick_idle,
        when=30 * 60,
        chat_id=context.job.chat_id,
        user_id=user_id,
        name=str(user_id),
    )


async def kick_idle(context: ContextTypes.DEFAULT_TYPE):
    user_id = context.job.user_id
    username = context.chat_data.pop(str(user_id), None)
    mention = get_mention(user_id, username)

    message = kick_message.format(name=mention)

    kick_msg = await context.bot.send_message(
        chat_id=context.job.chat_id, text=message, parse_mode=ParseMode.HTML
    )
    await context.bot.ban_chat_member(
        chat_id=context.job.chat_id, user_id=context.job.user_id
    )
    await context.bot.unban_chat_member(
        chat_id=context.job.chat_id, user_id=context.job.user_id, only_if_banned=True
    )

    await clean_up_welcome_message(context, context.job.chat_id, user_id)
    await clean_up_warn_message(context, context.job.chat_id, user_id)
    await clean_up_joined_message(context, context.job.chat_id, user_id)

    # Schedule kick message self-deletion after 5 minutes
    context.job_queue.run_once(
        delete_kick_message,
        when=5 * 60,
        chat_id=context.job.chat_id,
        data={"message_id": kick_msg.message_id},
        name=f"kick_msg_{user_id}",
    )


async def clean_up_welcome_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
):
    welcome_msg_id = context.chat_data.pop("welcome_" + str(user_id), None)
    if welcome_msg_id is not None:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=welcome_msg_id)
        except BadRequest as e:
            logger.warning(
                f"Failed to delete welcome message for user {user_id}: {e.message}"
            )
    else:
        logger.warning(f"Welcome message for user {user_id} not found.")


async def clean_up_warn_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
):
    warn_msg_id = context.chat_data.pop("warn_" + str(user_id), None)
    if warn_msg_id is not None:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=warn_msg_id)
        except BadRequest as e:
            logger.warning(
                f"Failed to delete warn message for user {user_id}: {e.message}"
            )
    else:
        logger.warning(f"Warn message for user {user_id} not found.")


async def clean_up_joined_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
):
    joined_msg_id = context.chat_data.pop("joined_" + str(user_id), None)
    if joined_msg_id is not None:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=joined_msg_id)
        except BadRequest as e:
            logger.warning(
                f"Failed to delete joined message for user {user_id}: {e.message}"
            )


async def delete_kick_message(context: ContextTypes.DEFAULT_TYPE):
    message_id = context.job.data["message_id"]
    try:
        await context.bot.delete_message(
            chat_id=context.job.chat_id, message_id=message_id
        )
    except BadRequest as e:
        logger.warning(f"Failed to delete kick message: {e.message}")


def should_ignore_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if update.message is None:
        user = update.effective_user
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: non-message update from user {user_id}")
        return True
    user = update.effective_user
    if update.effective_chat.type == ChatType.PRIVATE and (
        user is None or user.id != BotConfiguration.admin_id
    ):
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: private chat from user {user_id}")
        return True
    if is_old_command(update, context):
        user_id = "unknown" if user is None else user.id
        logger.info(f"Ignoring command: stale message from user {user_id}")
        return True
    return False


def is_old_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return True
    difference = abs(
        update.message.date - datetime.datetime.now(update.message.date.tzinfo)
    )
    return difference.total_seconds() > 60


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

    application.add_handler(
        MessageHandler(
            filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member_welcome_command
        )
    )

    application.add_handler(
        MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, member_left_command)
    )

    whois_handler = MessageHandler(
        filters.Regex(r"(?i)(^|\s+)#whois($|\s+)") & filters.ChatType.GROUPS,
        whois_reply_command,
    )
    application.add_handler(whois_handler)

    create_event_handler = CommandHandler(
        "createevent", create_event_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(create_event_handler)

    guest_list_handler = CommandHandler(
        "guestlist", guest_list_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(guest_list_handler)

    kick_handler = CommandHandler(
        "kick", kick_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(kick_handler)

    calendar_handler = CommandHandler(
        "calendar", calendar_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(calendar_handler)

    status_handler = CommandHandler(
        "status", status_command, filters=filters.UpdateType.MESSAGE
    )
    application.add_handler(status_handler)

    application.add_handler(CallbackQueryHandler(button_click_handler))


if __name__ == "__main__":
    logger.info("RaveBot starting up...")
    logger.info(f"Environment: {ENVIRONMENT}")

    persistence = PicklePersistence("bot_data")
    application = (
        ApplicationBuilder()
        .token(BotConfiguration.token)
        .persistence(persistence)
        .build()
    )

    # Register all handlers
    register_handlers(application)

    # Add error handler to log all errors
    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Log errors caused by updates."""
        logger.error(
            f"Exception while handling an update: {context.error}",
            exc_info=context.error,
        )

    application.add_error_handler(error_handler)

    # Restore configured and manually enabled scheduled jobs
    async def post_init(application):
        register_configured_announcement_job(application)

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

    application.post_init = post_init

    logger.info("All handlers registered. Starting polling...")
    application.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
