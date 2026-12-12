from typing import TypedDict

from telegram.error import TelegramError
from telegram.ext import ContextTypes, Job

from handler_utils import remove_job_if_exists
from utils import logger

PENDING_KEY = "pending_onboarding"

_LEGACY_MESSAGE_PREFIXES = ("welcome_", "warn_", "joined_")
_MESSAGE_ROLES = (
    ("welcome_msg_id", "welcome_"),
    ("warn_msg_id", "warn_"),
    ("joined_msg_id", "joined_"),
)


class Entry(TypedDict):
    generation: str
    name: str
    username: str | None
    welcome_msg_id: int | None
    warn_msg_id: int | None
    joined_msg_id: int | None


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
    return _unique_ids(candidates)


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
