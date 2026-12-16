"""Member onboarding: welcome, #whois completion, idle warning and kick.

Pending entries survive restarts in the persisted chat_data. A bootstrap job
(``restore_onboarding_job``) re-creates the lost warn/kick timers once the job
queue has started and getUpdates has returned an empty page, so the startup
backlog is already queued. Accepted edges:

- A warning that failed to send is sent again after a restart, and the kick
  follows a full 30 minutes after it.
- Kick-notice deletion jobs are not restored, so a notice posted just before a
  restart can stay visible.
- Members who left while the bot was down are cleaned up by kick_idle's live
  check.
- After an outage longer than Telegram keeps updates (24 hours), a #whois sent
  during the gap may be lost and that member can be kicked.
- At the Phase 4 cutover the state starts empty, so there is nothing to
  restore until the second deploy.
"""

import datetime
import enum
import math
import re
import time
import uuid
import weakref
from collections.abc import Callable
from typing import NamedTuple, NotRequired, TypedDict

from telegram import Message, MessageEntity, Update, User
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    BasePersistence,
    CommandHandler,
    ContextTypes,
    Job,
    MessageHandler,
    filters,
)

from handler_utils import remove_job_if_exists, should_ignore_command
from settings import BotConfiguration
from text import (
    admin_access_error_message,
    event_creation_error_message,
    group_only_command_message,
    guest_list_success_message,
    kick_failed_message,
    kick_forbidden_target_message,
    kick_message,
    kick_not_member_message,
    kick_stale_username_message,
    kick_target_not_found_message,
    queue_user_not_found_message,
    success_message,
    warn_message,
    welcome_message,
)
from utils import get_mention, get_name, logger

PENDING_KEY = "pending_onboarding"
KNOWN_MEMBERS_KEY = "known_members"
KNOWN_MEMBERS_LIMIT = 2000
BAN_WINDOW = datetime.timedelta(minutes=2)
KICK_NOTICE_TTL_SECONDS = 300
KICK_RETRY_SECONDS = 60
KICK_QUEUE_DEFER_SECONDS = 10
KICK_QUEUE_WARN_DEFERRALS = 6
KICK_DELAY_SECONDS = 1800
WARN_DELAY_SECONDS = 5400
JOB_KWARGS = {"misfire_grace_time": 300}
RESTORE_MIN_DELAY_SECONDS = 60
RESTORE_RETRY_SECONDS = 5
RESTORE_JOB_NAME = "onboarding-restore"
MAX_CLOCK_SKEW_SECONDS = 300
RESTORE_JOB_KWARGS = {"misfire_grace_time": None}
DEFER_JOB_KWARGS = {"misfire_grace_time": None}
WHOIS_PATTERN = re.compile(r"(?i)(?:^|(?<!\w))#whois(?!\w)")

_RESTORABLE_CHAT_TYPES = ("group", "supergroup")

_LEGACY_MESSAGE_PREFIXES = ("welcome_", "warn_", "joined_")
_MESSAGE_ROLES = (
    ("welcome_msg_id", "welcome_"),
    ("warn_msg_id", "warn_"),
    ("joined_msg_id", "joined_"),
)

# (chat_id, user_id) pairs with a removal in flight; process-local by design.
_active_removals: set[tuple[int, int]] = set()

# Whether each application's getUpdates has fetched the startup backlog;
# never persisted.
_first_polls: "weakref.WeakKeyDictionary[Application, Callable[[], bool]]" = (
    weakref.WeakKeyDictionary()
)


def watch_first_poll(application: Application, polled: Callable[[], bool]) -> None:
    """Make the restore wait until ``polled()`` is true for ``application``."""
    _first_polls[application] = polled


def _has_polled(application) -> bool:
    try:
        polled = _first_polls.get(application)
    except TypeError:
        return True
    return polled is None or bool(polled())


class Entry(TypedDict):
    generation: str
    name: str
    username: str | None
    welcome_msg_id: int | None
    warn_msg_id: int | None
    joined_msg_id: int | None
    joined_at: NotRequired[float]
    chat_type: NotRequired[str]
    warned_at: NotRequired[float]


class KnownMember(TypedDict):
    user_id: int
    name: str


class Resolved(NamedTuple):
    user_id: int
    name: str
    via_usernames: tuple[str, ...] = ()


class Failure(enum.Enum):
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"


def onboarding_job_name(chat_id: int, user_id: int) -> str:
    return f"onboarding:{chat_id}:{user_id}"


def kick_notice_job_name(chat_id: int, user_id: int) -> str:
    return f"kick_msg:{chat_id}:{user_id}"


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _unique_ids(values) -> list[int]:
    ids = []
    for value in values:
        if _is_int(value) and value not in ids:
            ids.append(value)
    return ids


def _pending_view(chat_data: dict) -> dict[int, Entry]:
    pending = chat_data.get(PENDING_KEY)
    return pending if isinstance(pending, dict) else {}


def _entry_matches(chat_data: dict, user_id: int, job: Job) -> Entry | None:
    data = job.data
    if not isinstance(data, dict):
        return None
    generation = data.get("generation")
    if not isinstance(generation, str):
        return None
    entry = _pending_view(chat_data).get(user_id)
    if not isinstance(entry, dict) or entry.get("generation") != generation:
        return None
    return entry


def _legacy_jobs(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> list[Job]:
    return [
        job
        for job in context.job_queue.get_jobs_by_name(str(user_id))
        if job.chat_id == chat_id
    ]


def _has_live_job(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> bool:
    if context.job_queue.get_jobs_by_name(onboarding_job_name(chat_id, user_id)):
        return True
    return bool(_legacy_jobs(context, chat_id, user_id))


def _cancel_onboarding_jobs(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    remove_job_if_exists(onboarding_job_name(chat_id, user_id), context)
    for job in _legacy_jobs(context, chat_id, user_id):
        job.schedule_removal()


async def _persist_now(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int | None = None
) -> bool:
    """Save the chat right away; ``False`` if the change isn't on disk.

    Without this, a crash before the next periodic save would restore the
    member's timer and kick someone who has already been let in.
    """
    application = getattr(context, "application", None)
    persistence = getattr(application, "persistence", None)
    if not isinstance(persistence, BasePersistence):
        return True
    application.mark_data_for_update_persistence(chat_ids=chat_id, user_ids=user_id)
    await application.update_persistence()
    # update_persistence() hands write errors to the error handlers and skips
    # writes during the failure back-off, so ask the store itself.
    save_now = getattr(persistence, "save_now", None)
    if save_now is None or await save_now():
        return True
    logger.error(
        f"Could not save onboarding state for chat {chat_id}; "
        "the next periodic save will retry"
    )
    return False


def _pop_legacy_keys(chat_data: dict, user_id: int) -> list[int]:
    ids = []
    for prefix in _LEGACY_MESSAGE_PREFIXES:
        value = chat_data.pop(f"{prefix}{user_id}", None)
        if _is_int(value):
            ids.append(value)
    chat_data.pop(str(user_id), None)
    aliases = [
        key
        for key, value in chat_data.items()
        if isinstance(key, str)
        and key.startswith("@")
        and _is_int(value)
        and value == user_id
    ]
    for key in aliases:
        del chat_data[key]
    return ids


def _take_message_ids(
    chat_data: dict, user_id: int, entry: Entry | None, *, include_joined: bool
) -> list[int]:
    roles = _MESSAGE_ROLES if include_joined else _MESSAGE_ROLES[:2]
    candidates = []
    for field, prefix in roles:
        if isinstance(entry, dict):
            candidates.append(entry.get(field))
        candidates.append(chat_data.get(f"{prefix}{user_id}"))
    _pop_legacy_keys(chat_data, user_id)
    ids = _unique_ids(candidates)
    if include_joined:
        # Only the last record referencing a join message may take it, so two
        # removals that overlap across awaits never both delete it.
        shared = {
            other.get("joined_msg_id")
            for other_id, other in _pending_view(chat_data).items()
            if other_id != user_id and isinstance(other, dict)
        }
        ids = [message_id for message_id in ids if message_id not in shared]
    return ids


def _join_still_shared(chat_data: dict, message_id: int) -> bool:
    return any(
        isinstance(entry, dict) and entry.get("joined_msg_id") == message_id
        for entry in _pending_view(chat_data).values()
    )


async def _delete_ids(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, ids: list[int]
) -> None:
    for message_id in ids:
        # Checked right before each await: another join may now share this ID.
        if _join_still_shared(context.chat_data, message_id):
            logger.info(
                f"Keeping join message {message_id} in chat {chat_id}: "
                "still shared with a pending member"
            )
            continue
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramError as e:
            logger.warning(
                f"Failed to delete message {message_id} in chat {chat_id}: "
                f"{e.message}"
            )


async def _clean_up_role(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    field: str,
    prefix: str,
) -> None:
    candidates = []
    entry = _pending_view(context.chat_data).get(user_id)
    if isinstance(entry, dict):
        candidates.append(entry.get(field))
        entry[field] = None
    candidates.append(context.chat_data.pop(f"{prefix}{user_id}", None))
    await _delete_ids(context, chat_id, _unique_ids(candidates))


async def clean_up_welcome_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    await _clean_up_role(context, chat_id, user_id, "welcome_msg_id", "welcome_")


async def clean_up_warn_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    await _clean_up_role(context, chat_id, user_id, "warn_msg_id", "warn_")


async def clean_up_joined_message(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int
) -> None:
    await _clean_up_role(context, chat_id, user_id, "joined_msg_id", "joined_")


def _forget_member(chat_data: dict, user_id: int) -> None:
    known = chat_data.get(KNOWN_MEMBERS_KEY)
    if not isinstance(known, dict):
        return
    stale = [
        key
        for key, record in known.items()
        if isinstance(record, dict) and record.get("user_id") == user_id
    ]
    for key in stale:
        del known[key]


def _remember_member(chat_data: dict, user: User) -> None:
    _forget_member(chat_data, user.id)
    username = user.username
    pending = _pending_view(chat_data)
    if username is not None:
        key = username.lower()
        known = chat_data.get(KNOWN_MEMBERS_KEY)
        if not isinstance(known, dict):
            known = chat_data[KNOWN_MEMBERS_KEY] = {}
        known.pop(key, None)
        known[key] = KnownMember(
            user_id=user.id, name=get_name(user.first_name, user.last_name)
        )
        while len(known) > KNOWN_MEMBERS_LIMIT:
            known.pop(next(iter(known)))
        for other_id, other in pending.items():
            if other_id == user.id or not isinstance(other, dict):
                continue
            other_username = other.get("username")
            if isinstance(other_username, str) and other_username.lower() == key:
                other["username"] = None
    entry = pending.get(user.id)
    if isinstance(entry, dict):
        entry["username"] = username


async def track_group_member(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    user = update.effective_user
    message = update.message
    if user is None or user.is_bot or message is None:
        return
    if message.sender_chat is not None or message.left_chat_member is not None:
        return
    if message.new_chat_members:
        return
    _remember_member(context.chat_data, user)


def _user_name(user: User) -> str:
    return get_name(user.first_name, user.last_name)


def _resolve_unique(ids: list[int], name, req: str) -> Resolved | Failure:
    distinct = list(dict.fromkeys(ids))
    if not distinct:
        return Failure.NOT_FOUND
    if len(distinct) > 1:
        return Failure.AMBIGUOUS
    return Resolved(distinct[0], name(distinct[0]), (req,))


def _resolve_username(chat_data: dict, handle: str) -> Resolved | Failure:
    req = handle.removeprefix("@").lower()

    known = chat_data.get(KNOWN_MEMBERS_KEY)
    record = known.get(req) if isinstance(known, dict) else None
    if isinstance(record, dict) and _is_int(record.get("user_id")):
        name = record.get("name")
        name = name if isinstance(name, str) else ""
        return Resolved(record["user_id"], name, (req,))

    pending = _pending_view(chat_data)
    pending_ids = [
        user_id
        for user_id, entry in pending.items()
        if isinstance(entry, dict)
        and isinstance(entry.get("username"), str)
        and entry["username"].lower() == req
    ]
    if pending_ids:
        return _resolve_unique(
            pending_ids, lambda uid: pending[uid].get("name", ""), req
        )

    legacy_ids = [
        value
        for key, value in chat_data.items()
        if isinstance(key, str)
        and key.startswith("@")
        and key != "@None"
        and key[1:].lower() == req
        and _is_int(value)
    ]
    return _resolve_unique(legacy_ids, lambda uid: "@" + req, req)


def _resolve_reply(
    reply: Message | None, context: ContextTypes.DEFAULT_TYPE
) -> Resolved | Failure:
    if reply is None or getattr(reply, "forum_topic_created", None) is not None:
        return Failure.NOT_FOUND
    # The sender of a departure notice is whoever removed the member, or the member.
    if getattr(reply, "left_chat_member", None) is not None:
        return Failure.NOT_FOUND
    if reply.sender_chat is not None or reply.from_user is None:
        return Failure.NOT_FOUND
    if reply.new_chat_members:
        humans = [member for member in reply.new_chat_members if not member.is_bot]
        if len(humans) != 1:
            return Failure.NOT_FOUND
        return Resolved(humans[0].id, _user_name(humans[0]))
    sender = reply.from_user
    if sender.id == context.bot.id:
        for user_id, entry in _pending_view(context.chat_data).items():
            if isinstance(entry, dict) and reply.message_id in (
                entry.get("welcome_msg_id"),
                entry.get("warn_msg_id"),
            ):
                return Resolved(user_id, entry.get("name", ""))
        return Resolved(sender.id, _user_name(sender))
    if sender.is_bot:
        return Failure.NOT_FOUND
    return Resolved(sender.id, _user_name(sender))


def _command_arguments(message: Message) -> str:
    text = message.text or ""
    commands = message.parse_entities([MessageEntity.BOT_COMMAND])
    for command_entity, command in commands.items():
        if command_entity.offset == 0:
            return text[len(command) :]
    parts = text.split(maxsplit=1)
    return parts[1] if len(parts) > 1 else ""


def _resolve_mentions(
    message: Message, context: ContextTypes.DEFAULT_TYPE
) -> list[Resolved | Failure]:
    kinds = [MessageEntity.TEXT_MENTION, MessageEntity.MENTION]
    results = []
    for mention, value in message.parse_entities(kinds).items():
        if mention.type == MessageEntity.MENTION:
            results.append(_resolve_username(context.chat_data, value))
        elif mention.user is not None:
            user = mention.user
            results.append(Resolved(user.id, _user_name(user)))
    return results


def _resolve_target_user(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> Resolved | Failure:
    message = update.effective_message
    mentioned = _resolve_mentions(message, context)
    if not mentioned:
        # Any argument text means the admin named someone we can't identify.
        if _command_arguments(message).strip():
            return Failure.NOT_FOUND
        return _resolve_reply(message.reply_to_message, context)

    # Several mentions or a disagreeing reply never fall back to a guess.
    if Failure.AMBIGUOUS in mentioned:
        return Failure.AMBIGUOUS
    if Failure.NOT_FOUND in mentioned:
        return Failure.NOT_FOUND
    if len({target.user_id for target in mentioned}) > 1:
        return Failure.AMBIGUOUS
    # Every handle the admin typed must be live-checked, not just the first.
    handles = dict.fromkeys(h for target in mentioned for h in target.via_usernames)
    target = mentioned[0]._replace(via_usernames=tuple(handles))
    replied = _resolve_reply(message.reply_to_message, context)
    if isinstance(replied, Resolved) and replied.user_id != target.user_id:
        return Failure.AMBIGUOUS
    return target


async def _remove_member(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, chat_type: str, user_id: int
) -> bool:
    if chat_type == ChatType.SUPERGROUP:
        until_date = datetime.datetime.now(datetime.timezone.utc) + BAN_WINDOW
        ban_kwargs = {"until_date": until_date}
    elif chat_type == ChatType.GROUP:
        ban_kwargs = {}
    else:
        logger.warning(
            f"Cannot remove user {user_id} from chat {chat_id} of type {chat_type}"
        )
        return False

    try:
        await context.bot.ban_chat_member(
            chat_id=chat_id, user_id=user_id, **ban_kwargs
        )
    except TelegramError as e:
        logger.error(f"Failed to remove user {user_id} from chat {chat_id}: {e}")
        return False
    # Never unban: the bounded ban lapses by itself, so it cannot lift a ban
    # that an admin or another bot placed meanwhile.
    return True


async def _post_kick_notice(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int, name: str
) -> None:
    try:
        notice = await context.bot.send_message(
            chat_id=chat_id,
            text=kick_message.format(name=get_mention(user_id, name)),
            parse_mode=ParseMode.HTML,
        )
    except TelegramError as e:
        logger.warning(f"Failed to post kick notice in chat {chat_id}: {e}")
        return

    context.job_queue.run_once(
        delete_kick_message,
        when=KICK_NOTICE_TTL_SECONDS,
        chat_id=chat_id,
        user_id=user_id,
        data={"message_id": notice.message_id},
        name=kick_notice_job_name(chat_id, user_id),
        job_kwargs=JOB_KWARGS,
    )


async def delete_kick_message(context: ContextTypes.DEFAULT_TYPE) -> None:
    job = context.job
    try:
        await context.bot.delete_message(
            chat_id=job.chat_id, message_id=job.data["message_id"]
        )
    except TelegramError as e:
        logger.warning(f"Failed to delete kick notice in chat {job.chat_id}: {e}")


def _is_absent(member) -> bool:
    status = member.status
    return status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED) or (
        status == ChatMemberStatus.RESTRICTED and not getattr(member, "is_member", True)
    )


def _is_privileged(member) -> bool:
    return member.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)


def _updates_waiting(context: ContextTypes.DEFAULT_TYPE) -> bool:
    application = getattr(context, "application", None)
    queue = getattr(application, "update_queue", None)
    empty = getattr(queue, "empty", None)
    return callable(empty) and not empty()


def _defer_for_queued_updates(context: ContextTypes.DEFAULT_TYPE, job: Job) -> bool:
    # Updates are handled one at a time, so a #whois may be waiting behind a
    # slow handler or a startup backlog; nobody is removed until it drains.
    if not _updates_waiting(context):
        return False
    deferrals = job.data.get("queue_deferrals", 0)
    if not _is_int(deferrals) or deferrals < 0:
        deferrals = 0
    if deferrals and deferrals % KICK_QUEUE_WARN_DEFERRALS == 0:
        logger.warning(
            f"Kick of user {job.user_id} in chat {job.chat_id} is still waiting for "
            f"queued updates after {deferrals} deferrals"
        )
    context.job_queue.run_once(
        kick_idle,
        when=KICK_QUEUE_DEFER_SECONDS,
        chat_id=job.chat_id,
        user_id=job.user_id,
        data={**job.data, "queue_deferrals": deferrals + 1},
        name=onboarding_job_name(job.chat_id, job.user_id),
        job_kwargs=DEFER_JOB_KWARGS,
    )
    return True


async def kick_idle(context: ContextTypes.DEFAULT_TYPE) -> None:
    job = context.job
    chat_id, user_id = job.chat_id, job.user_id
    entry = _entry_matches(context.chat_data, user_id, job)
    if entry is None:
        return
    if _defer_for_queued_updates(context, job):
        return

    key = (chat_id, user_id)
    if key in _active_removals:
        context.job_queue.run_once(
            kick_idle,
            when=KICK_RETRY_SECONDS,
            chat_id=chat_id,
            user_id=user_id,
            data=job.data,
            name=onboarding_job_name(chat_id, user_id),
            job_kwargs=JOB_KWARGS,
        )
        return

    _active_removals.add(key)
    try:
        await _kick_idle_after_live_check(context, job, chat_id, user_id)
    finally:
        _active_removals.discard(key)


async def _kick_idle_after_live_check(
    context: ContextTypes.DEFAULT_TYPE, job: Job, chat_id: int, user_id: int
) -> None:
    try:
        member = await context.bot.get_chat_member(chat_id=chat_id, user_id=user_id)
    except TelegramError as e:
        logger.error(f"Failed to check idle user {user_id} in chat {chat_id}: {e}")
        return

    # #whois, /guestlist, a departure or a rejoin may have run during the lookup.
    entry = _entry_matches(context.chat_data, user_id, job)
    if entry is None:
        return
    # A #whois may also have been queued while the lookup was in flight.
    removable = not _is_privileged(member) and not _is_absent(member)
    if removable and _defer_for_queued_updates(context, job):
        return

    _pending_view(context.chat_data).pop(user_id, None)
    context.user_data.pop("new_member", None)
    if _is_privileged(member):
        logger.info(f"Idle user {user_id} in chat {chat_id} is now an admin")
        _pop_legacy_keys(context.chat_data, user_id)
        return
    if _is_absent(member):
        logger.info(f"Idle user {user_id} already left chat {chat_id}")
        ids = _take_message_ids(context.chat_data, user_id, entry, include_joined=False)
        _forget_member(context.chat_data, user_id)
        await _delete_ids(context, chat_id, ids)
        return

    ids = _take_message_ids(context.chat_data, user_id, entry, include_joined=True)
    _forget_member(context.chat_data, user_id)
    removed = await _remove_member(context, chat_id, job.data.get("chat_type"), user_id)
    if not removed:
        logger.error(f"Idle user {user_id} was not removed from chat {chat_id}")
        return
    name = entry.get("name") or _user_name(member.user) or None
    await _post_kick_notice(context, chat_id, user_id, name)
    await _delete_ids(context, chat_id, ids)


async def warn_idle(context: ContextTypes.DEFAULT_TYPE) -> None:
    job = context.job
    chat_id, user_id = job.chat_id, job.user_id
    entry = _entry_matches(context.chat_data, user_id, job)
    if entry is None:
        return

    warn_msg = None
    try:
        warn_msg = await context.bot.send_message(
            chat_id=chat_id,
            text=warn_message.format(name=get_mention(user_id, entry.get("name"))),
            parse_mode=ParseMode.HTML,
        )
    except TelegramError as e:
        logger.warning(f"Failed to warn user {user_id} in chat {chat_id}: {e}")

    # The member may have introduced themselves, left or rejoined during the send.
    entry = _entry_matches(context.chat_data, user_id, job)
    if entry is None:
        if warn_msg is not None:
            await _delete_ids(context, chat_id, [warn_msg.message_id])
        return

    if warn_msg is not None:
        entry["warn_msg_id"] = warn_msg.message_id
        entry["warned_at"] = time.time()
    context.job_queue.run_once(
        kick_idle,
        when=KICK_DELAY_SECONDS,
        chat_id=chat_id,
        user_id=user_id,
        data=job.data,
        name=onboarding_job_name(chat_id, user_id),
        job_kwargs=JOB_KWARGS,
    )


def _valid_timestamp(value, now: float) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        # A huge JSON integer can't become a float.
        value = float(value)
    except (OverflowError, TypeError, ValueError):
        return False
    return math.isfinite(value) and 0 < value <= now + MAX_CLOCK_SKEW_SECONDS


def _restorable(user_id, entry) -> bool:
    return (
        _is_int(user_id)
        and isinstance(entry, dict)
        and isinstance(entry.get("generation"), str)
        and isinstance(entry.get("chat_type"), str)
        and entry["chat_type"] in _RESTORABLE_CHAT_TYPES
    )


async def restore_onboarding_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    # The restore floor gives a startup backlog time to be handled, so it must
    # not start counting before getUpdates has fetched all of it. The updater
    # counts as running before its first call, which can retry for minutes.
    application = context.application
    updater = getattr(application, "updater", None)
    if updater is not None and not (updater.running and _has_polled(application)):
        context.job_queue.run_once(
            restore_onboarding_job,
            when=RESTORE_RETRY_SECONDS,
            name=RESTORE_JOB_NAME,
            job_kwargs=RESTORE_JOB_KWARGS,
        )
        return
    count = restore_onboarding_jobs(application, now=time.time())
    logger.info(f"Restored {count} onboarding timers")


def restore_onboarding_jobs(application: Application, *, now: float) -> int:
    """Re-create warn/kick timers lost in a restart; synchronous by design."""
    scheduled = skipped = 0
    for chat_id, chat_data in list(application.chat_data.items()):
        if not isinstance(chat_data, dict):
            continue
        pending = chat_data.get(PENDING_KEY)
        if not isinstance(pending, dict):
            continue
        for user_id, entry in list(pending.items()):
            if not _restorable(user_id, entry):
                skipped += 1
                continue
            # _has_live_job only reads .job_queue, which the application has too.
            if _has_live_job(application, chat_id, user_id):
                continue

            changed = False
            joined_at = entry.get("joined_at")
            if not _valid_timestamp(joined_at, now):
                joined_at = entry["joined_at"] = now
                changed = True
            if _is_int(entry.get("warn_msg_id")):
                callback = kick_idle
                warned_at = entry.get("warned_at")
                if _valid_timestamp(warned_at, now):
                    remaining = warned_at + KICK_DELAY_SECONDS - now
                    when = max(RESTORE_MIN_DELAY_SECONDS, remaining)
                else:
                    entry["warned_at"] = now
                    when = KICK_DELAY_SECONDS
                    changed = True
            else:
                callback = warn_idle
                remaining = joined_at + WARN_DELAY_SECONDS - now
                when = max(RESTORE_MIN_DELAY_SECONDS, remaining)
            if changed:
                application.mark_data_for_update_persistence(chat_ids=chat_id)

            application.job_queue.run_once(
                callback,
                when=when,
                chat_id=chat_id,
                user_id=user_id,
                data={
                    "generation": entry["generation"],
                    "chat_type": entry["chat_type"],
                },
                name=onboarding_job_name(chat_id, user_id),
                job_kwargs=RESTORE_JOB_KWARGS,
            )
            scheduled += 1
    if skipped:
        logger.warning(f"Skipped {skipped} onboarding entries that cannot be restored")
    return scheduled


async def new_member_welcome_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    chat_data = context.chat_data

    # Pass 1 has no awaits, so a stale timer can never see a half-enrolled batch.
    enrolled = []
    for member in message.new_chat_members:
        if member.is_bot:
            continue
        _remember_member(chat_data, member)

        pending = chat_data.get(PENDING_KEY)
        if not isinstance(pending, dict):
            pending = chat_data[PENDING_KEY] = {}
        previous = pending.get(member.id)
        if isinstance(previous, dict):
            old_ids = _take_message_ids(
                chat_data, member.id, previous, include_joined=True
            )
        else:
            # A returning established member keeps their historical welcome.
            _pop_legacy_keys(chat_data, member.id)
            old_ids = []
        generation = uuid.uuid4().hex
        name = get_name(member.first_name, member.last_name)
        pending[member.id] = Entry(
            generation=generation,
            name=name,
            username=member.username,
            welcome_msg_id=None,
            warn_msg_id=None,
            joined_msg_id=message.message_id,
            joined_at=time.time(),
            chat_type=str(chat.type),
        )
        _cancel_onboarding_jobs(context, chat.id, member.id)
        context.job_queue.run_once(
            warn_idle,
            when=WARN_DELAY_SECONDS,
            chat_id=chat.id,
            user_id=member.id,
            data={"generation": generation, "chat_type": chat.type},
            name=onboarding_job_name(chat.id, member.id),
            job_kwargs=JOB_KWARGS,
        )
        enrolled.append((member.id, name, generation, old_ids))

    for user_id, name, generation, old_ids in enrolled:
        await _delete_ids(context, chat.id, old_ids)
        try:
            welcome = await context.bot.send_message(
                chat_id=chat.id,
                text=welcome_message.format(name=get_mention(user_id, name)),
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=False,
            )
        except TelegramError as e:
            logger.warning(f"Failed to welcome user {user_id} in chat {chat.id}: {e}")
            continue
        entry = _pending_view(chat_data).get(user_id)
        if isinstance(entry, dict) and entry.get("generation") == generation:
            entry["welcome_msg_id"] = welcome.message_id


async def whois_reply_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    user = update.effective_user
    message = update.effective_message
    if user is None or message is None or user.is_bot:
        return
    pending = _pending_view(context.chat_data)
    if user.id not in pending:
        return

    chat_id = update.effective_chat.id
    pending.pop(user.id)
    _cancel_onboarding_jobs(context, chat_id, user.id)
    _pop_legacy_keys(context.chat_data, user.id)
    context.user_data.pop("new_member", None)
    if not await _persist_now(context, chat_id, user.id):
        # Still removed in memory, so this process won't kick them. No thanks
        # until it's saved: a restart now would restore their timer.
        return

    mention = get_mention(user.id, get_name(user.first_name, user.last_name))
    try:
        await message.reply_html(success_message.format(name=mention))
    except TelegramError as e:
        logger.warning(f"Failed to thank user {user.id} in chat {chat_id}: {e}")


async def member_left_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.effective_message
    member = None if message is None else message.left_chat_member
    if member is None or member.is_bot or member.id is None:
        return

    chat_id = update.effective_chat.id
    _forget_member(context.chat_data, member.id)
    pending = _pending_view(context.chat_data)
    if member.id not in pending and not _has_live_job(context, chat_id, member.id):
        return

    entry = pending.pop(member.id, None)
    _cancel_onboarding_jobs(context, chat_id, member.id)
    ids = _take_message_ids(context.chat_data, member.id, entry, include_joined=False)
    await _delete_ids(context, chat_id, ids)


async def _reply_text(message: Message, text: str) -> None:
    try:
        await message.reply_text(text)
    except TelegramError as e:
        logger.warning(f"Failed to reply in chat {message.chat_id}: {e}")


async def _admin_in_group(update: Update) -> bool:
    message = update.effective_message
    user = update.effective_user
    if user is None or user.id != BotConfiguration.admin_id:
        await _reply_text(message, admin_access_error_message)
        return False
    if update.effective_chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await _reply_text(message, group_only_command_message)
        return False
    return True


async def guest_list_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if should_ignore_command(update, context):
        return
    if not await _admin_in_group(update):
        return

    message = update.effective_message
    chat_id = update.effective_chat.id
    target = _resolve_target_user(update, context)
    pending = _pending_view(context.chat_data)
    if not isinstance(target, Resolved) or (
        target.user_id not in pending
        and not _has_live_job(context, chat_id, target.user_id)
    ):
        await _reply_text(message, queue_user_not_found_message)
        return

    user_id = target.user_id
    entry = pending.pop(user_id, None)
    _cancel_onboarding_jobs(context, chat_id, user_id)
    ids = _take_message_ids(context.chat_data, user_id, entry, include_joined=False)
    if not await _persist_now(context, chat_id):
        await _reply_text(message, event_creation_error_message)
        await _delete_ids(context, chat_id, ids)
        return
    stored = entry.get("name") if isinstance(entry, dict) else None
    mention = get_mention(user_id, stored or target.name or None)

    try:
        await message.reply_html(guest_list_success_message.format(name=mention))
    except TelegramError as e:
        logger.warning(f"Failed to confirm guestlist in chat {chat_id}: {e}")
    await _delete_ids(context, chat_id, ids)
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=success_message.format(name=mention),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=False,
        )
    except TelegramError as e:
        logger.warning(f"Failed to welcome guestlisted user {user_id}: {e}")


def _evict_stale_handle(
    chat_data: dict, username: str, user_id: int, live_username: str | None
) -> None:
    known = chat_data.get(KNOWN_MEMBERS_KEY)
    if isinstance(known, dict):
        record = known.get(username)
        if isinstance(record, dict) and record.get("user_id") == user_id:
            del known[username]
    entry = _pending_view(chat_data).get(user_id)
    if isinstance(entry, dict):
        entry["username"] = live_username
    stale_key = f"@{username}"
    aliases = [
        key
        for key, value in chat_data.items()
        if isinstance(key, str)
        and key.lower() == stale_key
        and _is_int(value)
        and value == user_id
    ]
    for key in aliases:
        del chat_data[key]


def _release_handle(chat_data: dict, handle: str, owner_id: int) -> None:
    # Telegram usernames are unique, so any other user's claim on it is stale.
    known = chat_data.get(KNOWN_MEMBERS_KEY)
    if isinstance(known, dict):
        record = known.get(handle)
        if isinstance(record, dict) and record.get("user_id") != owner_id:
            del known[handle]
    for other_id, other in _pending_view(chat_data).items():
        if other_id == owner_id or not isinstance(other, dict):
            continue
        other_username = other.get("username")
        if isinstance(other_username, str) and other_username.lower() == handle:
            other["username"] = None
    aliases = [
        key
        for key, value in chat_data.items()
        if isinstance(key, str) and key.lower() == f"@{handle}" and value != owner_id
    ]
    for key in aliases:
        del chat_data[key]


def _reconcile_live_identity(chat_data: dict, target: Resolved, member) -> bool:
    # The live record is the truth: drop every handle it disproves and every
    # other user's claim on the live handle. Only a human still in the chat is
    # re-indexed under it.
    user = member.user
    live_username = (user.username or "").lower()
    absent = _is_absent(member)
    indexed_username = None if absent else user.username
    stale = [handle for handle in target.via_usernames if handle != live_username]
    for handle in stale:
        _evict_stale_handle(chat_data, handle, target.user_id, indexed_username)
    if live_username:
        _release_handle(chat_data, live_username, target.user_id)
    if not absent and not user.is_bot:
        _remember_member(chat_data, user)
    return bool(stale)


async def _kick_after_live_check(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target: Resolved
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user_id = target.user_id
    try:
        member = await context.bot.get_chat_member(chat_id=chat.id, user_id=user_id)
    except TelegramError as e:
        logger.error(f"Failed to check user {user_id} in chat {chat.id}: {e}")
        await _reply_text(message, kick_failed_message)
        return

    stale = _reconcile_live_identity(context.chat_data, target, member)
    if _is_absent(member):
        await _reply_text(message, kick_not_member_message)
        return
    if _is_privileged(member):
        await _reply_text(message, kick_forbidden_target_message)
        return
    if stale:
        await _reply_text(message, kick_stale_username_message)
        return

    if not await _remove_member(context, chat.id, chat.type, user_id):
        await _reply_text(message, kick_failed_message)
        return

    pending = _pending_view(context.chat_data)
    was_pending = user_id in pending or _has_live_job(context, chat.id, user_id)
    entry = pending.pop(user_id, None)
    _cancel_onboarding_jobs(context, chat.id, user_id)
    ids = _take_message_ids(context.chat_data, user_id, entry, include_joined=True)
    _forget_member(context.chat_data, user_id)

    stored = entry.get("name") if isinstance(entry, dict) else None
    name = stored or _user_name(member.user) or target.name or None
    await _post_kick_notice(context, chat.id, user_id, name)
    if was_pending:
        await _delete_ids(context, chat.id, ids)


async def kick_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if should_ignore_command(update, context):
        return
    if not await _admin_in_group(update):
        return

    message = update.effective_message
    chat_id = update.effective_chat.id
    target = _resolve_target_user(update, context)
    if target is Failure.AMBIGUOUS:
        await _reply_text(message, kick_stale_username_message)
        return
    if not isinstance(target, Resolved):
        await _reply_text(message, kick_target_not_found_message)
        return
    if target.user_id in (context.bot.id, update.effective_user.id):
        await _reply_text(message, kick_forbidden_target_message)
        return

    key = (chat_id, target.user_id)
    if key in _active_removals:
        logger.info(
            f"Removal of user {target.user_id} in chat {chat_id} already in progress"
        )
        return
    _active_removals.add(key)
    try:
        await _kick_after_live_check(update, context, target)
    finally:
        _active_removals.discard(key)


def register_onboarding_handlers(application: Application) -> None:
    application.add_handler(
        MessageHandler(
            filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member_welcome_command
        )
    )
    application.add_handler(
        MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, member_left_command)
    )
    # Commands come before #whois so "/kick @spammer no #whois" still kicks.
    application.add_handler(
        CommandHandler(
            "guestlist", guest_list_command, filters=filters.UpdateType.MESSAGE
        )
    )
    application.add_handler(
        CommandHandler("kick", kick_command, filters=filters.UpdateType.MESSAGE)
    )
    application.add_handler(
        MessageHandler(
            (filters.Regex(WHOIS_PATTERN) | filters.CaptionRegex(WHOIS_PATTERN))
            & filters.ChatType.GROUPS,
            whois_reply_command,
        )
    )
    application.add_handler(
        MessageHandler(
            filters.UpdateType.MESSAGE
            & filters.ChatType.GROUPS
            & ~filters.StatusUpdate.ALL,
            track_group_member,
        ),
        group=1,
    )
