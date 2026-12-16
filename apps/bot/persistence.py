"""Schema-versioned JSON persistence for the bot's PTB state.

The bot has no persistent ConversationHandler and uses string callback
payloads, so conversations and callback data are not stored.
"""

import asyncio
import contextlib
import datetime
import errno
import json
import logging
import math
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

from telegram.ext import BasePersistence, PersistenceInput

from healthcheck import canonical_path
from models import Cache, Event

if TYPE_CHECKING:
    from telegram.ext._utils.types import CDCData, ConversationDict, ConversationKey

logger = logging.getLogger("utils.persistence")

SCHEMA_VERSION = 1
MAX_DEPTH = 32
MAX_STATE_FILE_BYTES = 32 * 1024 * 1024

_RETRY_BACKOFF_SECONDS = 5
_REPLACE_ATTEMPTS = 5
_REPLACE_RETRY_SECONDS = 0.05
_SECTIONS = ("bot_data", "chat_data", "user_data")
_ITEM = "[]"
_DROP = object()
_EVENT_FIELDS = (
    "event_id",
    "title",
    "start_time",
    "end_time",
    "location",
    "url",
    "description",
)
_CACHE_FIELDS = frozenset({"last_update", "events"})
_OBJECT_MAPS = frozenset(
    {"pending_onboarding", "known_members", "pending_duplicate_events"}
)
_FREE_FORM_MAPS = frozenset({"known_members", "pending_duplicate_events"})
# Key names that may appear in logs. Anything else is shown as <unknown_key>.
_LABELS = frozenset(
    {
        "update_timers",
        "cache",
        "announcement_id",
        "last_announcement_update",
        "pending_onboarding",
        "known_members",
        "pending_duplicate_events",
        "last_update",
        "events",
        *_EVENT_FIELDS,
        "timestamp",
        "outcome",
        "reason",
        "generation",
        "name",
        "username",
        "welcome_msg_id",
        "warn_msg_id",
        "joined_msg_id",
        "joined_at",
        "chat_type",
        "warned_at",
        "user_id",
        "owner_user_id",
        "message_id",
        "created_at",
        "event",
        "new_member",
    }
)
_STALE_UPDATE = datetime.datetime(1970, 1, 1)


class PersistenceLoadError(RuntimeError):
    """State exists or is expected but cannot be read safely.

    Starting empty would risk overwriting it.
    """


class StateNotMountedError(OSError):
    """The state directory stopped being a mount point."""


class StateTooLargeError(OSError):
    """The state would exceed MAX_STATE_FILE_BYTES and could not be loaded."""


class _NonFiniteError(ValueError):
    pass


class _Rejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _reject_constant(name: str) -> float:
    raise _NonFiniteError("non-finite number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise _NonFiniteError("non-finite number")
    return value


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _corrupt_suffix() -> str:
    return f"{_utcnow():%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def _empty_tree() -> dict[str, dict[str, Any]]:
    return {section: {} for section in _SECTIONS}


def _remove_stale_temps(directory: str, name: str) -> None:
    pattern = re.compile(rf"\.{re.escape(name)}\.[a-z0-9_]+\.tmp")
    try:
        entries = os.listdir(directory)
    except OSError as exc:
        logger.warning(f"Could not list the state directory: {type(exc).__name__}")
        return
    removed = 0
    for entry in entries:
        if not pattern.fullmatch(entry):
            continue
        try:
            os.unlink(os.path.join(directory, entry))
        except OSError as exc:
            logger.warning(f"Could not remove a stale temp file: {type(exc).__name__}")
            continue
        removed += 1
    if removed:
        logger.info(f"Removed {removed} stale temp file(s)")


def _probe_writable(directory: str, name: str) -> None:
    """Create and remove a temp file, so a read-only mount fails at startup.

    A directory that lets the bot create files but not remove them fails too:
    every atomic save renames over the state file. The name matches the
    stale-temp pattern, so a probe left by a crash is removed at the next
    start.
    """
    try:
        fd, probe = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    except OSError as exc:
        raise PersistenceLoadError(
            f"state directory is not writable: {type(exc).__name__}"
        ) from exc
    try:
        try:
            os.write(fd, b"0")
        finally:
            os.close(fd)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(probe)
        raise PersistenceLoadError(
            f"state directory is not writable: {type(exc).__name__}"
        ) from exc
    try:
        os.unlink(probe)
    except OSError as exc:
        raise PersistenceLoadError(
            f"state directory does not allow removing files: {type(exc).__name__}"
        ) from exc


def _parse_document(data: bytes) -> dict[str, Any]:
    """Parse and validate the envelope; raise _Rejected to quarantine."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _Rejected("utf8") from None
    try:
        document = json.loads(
            text, parse_constant=_reject_constant, parse_float=_finite_float
        )
    except _NonFiniteError:
        raise _Rejected("nan") from None
    except RecursionError:
        raise _Rejected("depth") from None
    except ValueError:
        raise _Rejected("json") from None
    if not isinstance(document, dict):
        raise _Rejected("schema")
    version = document.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise _Rejected("schema")
    if version > SCHEMA_VERSION:
        raise PersistenceLoadError(
            f"state schema {version} is newer than supported {SCHEMA_VERSION}"
        )
    for section in _SECTIONS:
        if section not in document:
            logger.warning(f"State file has no {section}; starting it empty")
            document[section] = {}
        elif not isinstance(document[section], dict):
            raise _Rejected("schema")
    return document


_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


def _read_state_file(path: str) -> tuple[bytes, tuple[int, int]]:
    """Read a regular state file; return its bytes and (st_dev, st_ino).

    Symlinks, FIFOs, sockets, devices and directories are refused before they
    are opened. O_NOFOLLOW and O_NONBLOCK, with a regular-file check on the
    open descriptor, cover a swap between the lstat and the open. Windows has
    no O_NOFOLLOW, so the open descriptor must also be the file the lstat saw.
    """
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise PersistenceLoadError("state file is not a regular file")
    fd = os.open(path, _READ_FLAGS)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise PersistenceLoadError("state file is not a regular file")
        if (st.st_dev, st.st_ino) != (before.st_dev, before.st_ino):
            raise PersistenceLoadError("state file changed while being opened")
        data = fh.read(MAX_STATE_FILE_BYTES + 1)
    if len(data) > MAX_STATE_FILE_BYTES:
        raise PersistenceLoadError(
            f"state file is larger than {MAX_STATE_FILE_BYTES} bytes"
        )
    return data, (st.st_dev, st.st_ino)


def _retrieve(job: "asyncio.Future[Any]") -> None:
    """Mark a worker's outcome as seen, even if its awaiter was cancelled."""
    if not job.cancelled():
        job.exception()


def _valid_id(key: object, section: str) -> bool:
    if isinstance(key, int) and not isinstance(key, bool):
        return True
    logger.warning(f"Ignored a {section} id of type {type(key).__name__}")
    return False


def _dumps(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")


def _canonical_int(key: str) -> bool:
    try:
        return str(int(key)) == key
    except ValueError:
        return False


def _int_key_path(path: tuple[str, ...]) -> bool:
    if len(path) == 1:
        return path[0] in ("chat_data", "user_data")
    if len(path) == 2:
        return path == ("bot_data", "update_timers")
    return len(path) == 3 and path[0] == "chat_data" and path[2] == "pending_onboarding"


def _cache_path(path: tuple[str, ...]) -> bool:
    return len(path) == 3 and path[0] == "chat_data" and path[2] == "cache"


def _object_path(path: tuple[str, ...]) -> bool:
    """Paths whose value must be a JSON object when loaded."""
    if path == ("bot_data", "update_timers"):
        return True
    if path[0] not in ("chat_data", "user_data"):
        return False
    if len(path) == 2:
        return True
    if path[0] != "chat_data":
        return False
    if len(path) == 3 and path[2] == "last_announcement_update":
        return True
    return (len(path) == 3 and path[2] in _OBJECT_MAPS) or (
        len(path) == 4 and path[2] in _OBJECT_MAPS
    )


def _valid_scalar(path: tuple[str, ...], value: object) -> bool:
    """Type rules for the loaded scalars the bot relies on."""
    if len(path) == 3 and path[:2] == ("bot_data", "update_timers"):
        return value is True
    if len(path) == 3 and path[0] == "chat_data" and path[2] == "announcement_id":
        return value is None or (isinstance(value, int) and not isinstance(value, bool))
    return True


def _display(path: tuple[str, ...]) -> str:
    """A log-safe path: ids, member names and unknown keys are never shown."""
    parts = []
    for index, part in enumerate(path):
        parent = path[:index]
        if index == 0 or part == _ITEM:
            parts.append(part)
        elif _int_key_path(parent):
            parts.append("<id>")
        elif parent[-1] in _FREE_FORM_MAPS:
            parts.append("<key>")
        elif part in _LABELS:
            parts.append(part)
        else:
            parts.append("<unknown_key>")
    return "/".join(parts)


def _text_or_none(value: object) -> str | None:
    return str.__str__(value) if isinstance(value, str) else None


def _iso_or_none(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        datetime.datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _parse_last_update(value: object) -> datetime.datetime:
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(value)
        except ValueError:
            pass
    return _STALE_UPDATE


class JsonPersistence(BasePersistence[dict[Any, Any], dict[Any, Any], dict[Any, Any]]):
    """Stores bot, chat and user data in one atomically replaced JSON file.

    There is no persistent ConversationHandler, so conversation state is never
    stored: ``get_conversations`` returns ``{}`` and ``update_conversation`` is
    a no-op.
    """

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
        # Same form as settings and the heartbeat; the file name is kept, so a
        # symlinked state file is still seen (and refused) when it is read.
        self.filepath: str = canonical_path(filepath)
        self.last_commit_failed = False
        self._require_mount = require_mount
        self._tree = _empty_tree()
        self._loaded = False
        self._lock: asyncio.Lock | None = None
        # Serialises every filesystem operation, including a worker thread
        # whose awaiting coroutine was cancelled.
        self._io_lock = threading.Lock()
        self._loading: asyncio.Future[None] | None = None
        self._inflight: asyncio.Future[None] | None = None
        self._version = 0
        self._written_version = 0
        self._last_payload: bytes | None = None
        self._retry_not_before = 0.0
        self._decode_dropped = False
        self._directory_fsync_warned = False

    # PTB interface

    async def get_user_data(self) -> dict[int, dict[Any, Any]]:
        await self._ensure_loaded()
        return self._materialise(self._tree["user_data"], ("user_data",))

    async def get_chat_data(self) -> dict[int, dict[Any, Any]]:
        await self._ensure_loaded()
        return self._materialise(self._tree["chat_data"], ("chat_data",))

    async def get_bot_data(self) -> dict[Any, Any]:
        await self._ensure_loaded()
        return self._materialise(self._tree["bot_data"], ("bot_data",))

    async def get_callback_data(self) -> "CDCData | None":
        return None

    async def get_conversations(self, name: str) -> "ConversationDict":
        return {}

    async def update_conversation(
        self, name: str, key: "ConversationKey", new_state: object | None
    ) -> None:
        return None

    async def update_user_data(self, user_id: int, data: dict[Any, Any]) -> None:
        if not _valid_id(user_id, "user_data"):
            return
        await self._ensure_loaded()
        self._store("user_data", user_id, data)
        self._version += 1
        await self._commit()

    async def update_chat_data(self, chat_id: int, data: dict[Any, Any]) -> None:
        if not _valid_id(chat_id, "chat_data"):
            return
        await self._ensure_loaded()
        self._store("chat_data", chat_id, data)
        self._version += 1
        await self._commit()

    async def update_bot_data(self, data: dict[Any, Any]) -> None:
        await self._ensure_loaded()
        encoded = self._encode(data, ("bot_data",), 1)
        self._tree["bot_data"] = encoded if isinstance(encoded, dict) else {}
        self._version += 1
        await self._commit()

    async def update_callback_data(self, data: "CDCData") -> None:
        return None

    async def drop_chat_data(self, chat_id: int) -> None:
        await self._drop("chat_data", chat_id)

    async def drop_user_data(self, user_id: int) -> None:
        await self._drop("user_data", user_id)

    async def refresh_user_data(self, user_id: int, user_data: dict[Any, Any]) -> None:
        return None

    async def refresh_chat_data(self, chat_id: int, chat_data: dict[Any, Any]) -> None:
        return None

    async def refresh_bot_data(self, bot_data: dict[Any, Any]) -> None:
        return None

    async def flush(self) -> None:
        await self._commit(final=True)

    async def save_now(self) -> bool:
        """Write every change made so far, ignoring the failure back-off.

        Returns whether those changes are on disk, so a handler can avoid
        acknowledging a change that a restart would lose.
        """
        target = self._version
        try:
            await self._commit(force=True)
        except OSError:
            pass
        return self._written_version >= target

    # Tree updates

    def _store(self, section: str, key: int, data: dict[Any, Any]) -> None:
        name = str(int(key))
        encoded = self._encode(data, (section, name), 2)
        if isinstance(encoded, dict) and encoded:
            self._tree[section][name] = encoded
        else:
            self._tree[section].pop(name, None)

    async def _drop(self, section: str, key: int) -> None:
        if not _valid_id(key, section):
            return
        await self._ensure_loaded()
        name = str(int(key))
        if name in self._tree[section]:
            del self._tree[section][name]
            self._version += 1
        await self._commit()

    # Codec

    def _encode(self, value: object, path: tuple[str, ...], depth: int) -> Any:
        if isinstance(value, str):
            return str.__str__(value)
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float):
            if math.isfinite(value):
                return float(value)
            return self._drop_value(path, value)
        if not isinstance(value, (dict, list, Cache)):
            return self._drop_value(path, value)
        if depth >= MAX_DEPTH:
            return self._drop_deep(path, value)
        if isinstance(value, Cache):
            if _cache_path(path):
                return self._encode_cache(value, path)
            return self._drop_value(path, value)
        if isinstance(value, list):
            items = (self._encode(item, path + (_ITEM,), depth + 1) for item in value)
            return [item for item in items if item is not _DROP]
        int_keys = _int_key_path(path)
        encoded = {}
        for key, item in value.items():
            if int_keys:
                valid = isinstance(key, int) and not isinstance(key, bool)
            else:
                valid = isinstance(key, str)
            if not valid:
                logger.warning(
                    f"Dropped unsupported key at {_display(path)}: "
                    f"{type(key).__name__}"
                )
                continue
            name = str(int(key)) if int_keys else str.__str__(key)
            item = self._encode(item, path + (name,), depth + 1)
            if item is not _DROP:
                encoded[name] = item
        return encoded

    def _encode_cache(self, cache: Cache, path: tuple[str, ...]) -> dict[str, Any]:
        last_update = cache.last_update
        events = []
        items = cache.events if isinstance(cache.events, list) else []
        if not isinstance(cache.events, list):
            self._drop_value(path + ("events",), cache.events)
        for item in items:
            if not isinstance(item, Event):
                self._drop_value(path + ("events", _ITEM), item)
                continue
            events.append(
                {
                    field: _text_or_none(getattr(item, field, None))
                    for field in _EVENT_FIELDS
                }
            )
        return {
            "last_update": (
                last_update.isoformat()
                if isinstance(last_update, datetime.datetime)
                else None
            ),
            "events": events,
        }

    def _decode(self, value: object, path: tuple[str, ...], depth: int) -> Any:
        if isinstance(value, (dict, list)) and depth >= MAX_DEPTH:
            self._decode_dropped = True
            return self._drop_deep(path, value)
        if _cache_path(path):
            return self._decode_cache(value, path)
        if _object_path(path) and not isinstance(value, dict):
            self._decode_dropped = True
            return self._drop_value(path, value)
        if not _valid_scalar(path, value):
            self._decode_dropped = True
            return self._drop_value(path, value)
        if isinstance(value, list):
            items = (self._decode(item, path + (_ITEM,), depth + 1) for item in value)
            return [item for item in items if item is not _DROP]
        if not isinstance(value, dict):
            return value
        int_keys = _int_key_path(path)
        decoded = {}
        for key, item in value.items():
            if int_keys and not _canonical_int(key):
                self._decode_dropped = True
                logger.warning(f"Dropped non-canonical key at {_display(path)}")
                continue
            item = self._decode(item, path + (key,), depth + 1)
            if item is not _DROP:
                decoded[key] = item
        return decoded

    def _decode_cache(self, value: object, path: tuple[str, ...]) -> Any:
        if not isinstance(value, dict) or not isinstance(value.get("events"), list):
            self._decode_dropped = True
            logger.warning(
                f"Dropped malformed cache at {_display(path)}: {type(value).__name__}"
            )
            return _DROP
        lossy = any(key not in _CACHE_FIELDS for key in value)
        events = []
        for item in value["events"]:
            if not isinstance(item, dict):
                self._decode_dropped = True
                self._drop_value(path + ("events", _ITEM), item)
                continue
            if any(key not in _EVENT_FIELDS for key in item):
                lossy = True
            event = {}
            for field in _EVENT_FIELDS:
                text = item.get(field)
                if text is not None and not isinstance(text, str):
                    lossy = True
                    text = None
                event[field] = text
            events.append(event)
        last_update = value.get("last_update")
        if not _iso_or_none(last_update):
            lossy = True
            last_update = None
        if lossy:
            self._decode_dropped = True
            logger.warning(f"Dropped invalid cache fields at {_display(path)}")
        return {"last_update": last_update, "events": events}

    def _materialise(self, value: Any, path: tuple[str, ...]) -> Any:
        if _cache_path(path):
            return Cache(
                _parse_last_update(value["last_update"]),
                [Event(**event) for event in value["events"]],
            )
        if isinstance(value, list):
            return [self._materialise(item, path + (_ITEM,)) for item in value]
        if isinstance(value, dict):
            int_keys = _int_key_path(path)
            return {
                (int(key) if int_keys else key): self._materialise(item, path + (key,))
                for key, item in value.items()
            }
        return value

    @staticmethod
    def _drop_value(path: tuple[str, ...], value: object) -> object:
        logger.warning(
            f"Dropped unsupported value at {_display(path)}: {type(value).__name__}"
        )
        return _DROP

    @staticmethod
    def _drop_deep(path: tuple[str, ...], value: object) -> object:
        logger.warning(
            f"Dropped value nested too deeply at {_display(path)}: "
            f"{type(value).__name__}"
        )
        return _DROP

    # Load and commit

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        async with self._get_lock():
            if self._loaded:
                return
            job = self._loading
            if job is None:
                job = asyncio.ensure_future(asyncio.to_thread(self._load_sync))
                job.add_done_callback(_retrieve)
                self._loading = job
            try:
                await asyncio.shield(job)
            except BaseException:
                # A cancelled caller leaves the load running for the next one.
                if job.done():
                    self._loading = None
                raise
            self._loading = None
            self._loaded = True

    def _load_sync(self) -> None:
        with self._io_lock:
            self._load_locked()

    def _load_locked(self) -> None:
        directory, name = os.path.split(self.filepath)
        if self._require_mount and not os.path.ismount(directory):
            raise PersistenceLoadError("state directory is not a mount point")
        if not os.path.isdir(directory):
            raise PersistenceLoadError("state directory missing")
        if self._require_mount:
            _probe_writable(directory, name)
        _remove_stale_temps(directory, name)
        self._last_payload = None
        try:
            data, identity = _read_state_file(self.filepath)
        except FileNotFoundError:
            logger.info("No state file; starting empty")
            self._tree = _empty_tree()
            return
        except OSError as exc:
            raise PersistenceLoadError(
                f"state file unreadable: {type(exc).__name__}"
            ) from exc
        try:
            document = _parse_document(data)
        except _Rejected as rejected:
            self._quarantine(rejected.reason, data, identity)
            return
        self._decode_dropped = False
        tree = {
            section: self._decode(document[section], (section,), 1)
            for section in _SECTIONS
        }
        unknown = [
            key for key in document if key != "schema_version" and key not in _SECTIONS
        ]
        if unknown:
            self._decode_dropped = True
            logger.warning(
                f"Dropped {len(unknown)} unknown top-level key(s): <unknown_key>"
            )
        if self._decode_dropped:
            self._keep_copy(data)
            self._version += 1
        self._tree = tree
        logger.info(
            f"Loaded bot state (bot_data_keys={len(tree['bot_data'])}, "
            f"chats={len(tree['chat_data'])}, users={len(tree['user_data'])})"
        )

    def _write_backup(self, data: bytes) -> str:
        """Write data to a new private {path}.corrupt.* file and return its path."""
        target = f"{self.filepath}.corrupt.{_corrupt_suffix()}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(target, flags, 0o600)
        except OSError as exc:
            raise PersistenceLoadError(
                f"could not copy the state file: {type(exc).__name__}"
            ) from exc
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise PersistenceLoadError(
                f"could not copy the state file: {type(exc).__name__}"
            ) from exc
        return target

    def _keep_copy(self, data: bytes) -> None:
        target = self._write_backup(data)
        logger.warning(
            "State file had invalid entries; the original is kept as "
            f"{os.path.basename(target)}"
        )

    def _quarantine(self, reason: str, data: bytes, identity: tuple[int, int]) -> None:
        target = self._write_backup(data)
        try:
            st = os.lstat(self.filepath)
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise PersistenceLoadError(
                f"state file could not be quarantined: {type(exc).__name__}"
            ) from exc
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != identity:
            # Someone replaced the file after it was read; keep their copy.
            with contextlib.suppress(OSError):
                os.unlink(target)
            logger.warning(
                "State file was replaced while being quarantined; "
                "the new file is left in place"
            )
            raise PersistenceLoadError("state file changed while being quarantined")
        try:
            os.unlink(self.filepath)
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(target)
            raise PersistenceLoadError(
                f"state file could not be quarantined: {type(exc).__name__}"
            ) from exc
        logger.error(
            f"State file quarantined as {os.path.basename(target)} ({reason}); "
            "starting empty"
        )
        self._tree = _empty_tree()

    def _envelope(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, **self._tree}

    def _serialise(self) -> bytes:
        try:
            return _dumps(self._envelope())
        except (ValueError, TypeError, RecursionError):
            pass
        for section in _SECTIONS:
            entries = self._tree[section]
            for key in list(entries):
                try:
                    _dumps({key: entries[key]})
                except (ValueError, TypeError, RecursionError) as exc:
                    del entries[key]
                    logger.error(
                        f"Dropped unserialisable state at {_display((section, key))}: "
                        f"{type(exc).__name__}"
                    )
        return _dumps(self._envelope())

    async def _commit(self, *, final: bool = False, force: bool = False) -> None:
        async with self._get_lock():
            await self._settle_inflight()
            # Let the other gathered update_* calls land first.
            await asyncio.sleep(0)
            if self._version == self._written_version:
                return
            if not (final or force) and time.monotonic() < self._retry_not_before:
                return
            version = self._version
            payload = self._serialise()
            if payload == self._last_payload:
                self._written_version = version
                self.last_commit_failed = False
                return
            job = asyncio.ensure_future(
                asyncio.to_thread(self._write_job, version, payload)
            )
            job.add_done_callback(_retrieve)
            # Kept until settled, so a cancelled caller can't let a newer
            # write start while this worker thread is still running.
            self._inflight = job
            try:
                await asyncio.shield(job)
            except OSError as exc:
                self._inflight = None
                self._record_failure(exc, final)
                if final:
                    return
                raise
            except BaseException:
                if job.done():
                    self._inflight = None
                raise
            self._inflight = None
            self.last_commit_failed = False

    async def _settle_inflight(self) -> None:
        """Wait for a write whose caller was cancelled, and record its outcome."""
        job = self._inflight
        if job is None:
            return
        try:
            await asyncio.shield(job)
        except asyncio.CancelledError:
            if not job.cancelled():
                raise
            self._inflight = None
            self._last_payload = None
            self.last_commit_failed = True
            return
        except OSError as exc:
            self._inflight = None
            self._record_failure(exc, False)
            return
        except BaseException:
            self._inflight = None
            raise
        self._inflight = None
        self.last_commit_failed = False

    def _record_failure(self, exc: BaseException, final: bool) -> None:
        self.last_commit_failed = True
        self._last_payload = None
        self._retry_not_before = time.monotonic() + _RETRY_BACKOFF_SECONDS
        if final:
            logger.error(
                f"Final state write failed: {type(exc).__name__}; "
                "changes since the last successful write are not persisted"
            )
        else:
            logger.error(f"State write failed: {type(exc).__name__}")

    def _write_job(self, version: int, payload: bytes) -> None:
        """Worker thread: write payload unless a newer version is on disk."""
        with self._io_lock:
            if version <= self._written_version:
                return
            try:
                if len(payload) > MAX_STATE_FILE_BYTES:
                    raise StateTooLargeError(
                        f"state is larger than {MAX_STATE_FILE_BYTES} bytes"
                    )
                directory = os.path.dirname(self.filepath)
                if self._require_mount and not os.path.ismount(directory):
                    raise StateNotMountedError("state directory is not a mount point")
                self._write_atomic(payload)
            except BaseException:
                # The disk may now hold this payload, the old one or neither.
                self._last_payload = None
                raise
            self._last_payload = payload
            self._written_version = version

    def _write_atomic(self, payload: bytes) -> None:
        directory, name = os.path.split(self.filepath)
        fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            _replace_with_retry(tmp, self.filepath)
            tmp = None
            self._fsync_directory(directory)
        finally:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)

    def _fsync_directory(self, directory: str) -> None:
        """Best effort only: the new bytes may already be visible."""
        if os.name == "nt":
            return
        try:
            dfd = os.open(directory, os.O_RDONLY)
        except OSError as exc:
            self._warn_directory_fsync(exc)
            return
        try:
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            self._warn_directory_fsync(exc)

    def _warn_directory_fsync(self, exc: OSError) -> None:
        if not self._directory_fsync_warned:
            self._directory_fsync_warned = True
            logger.warning(f"State directory fsync failed: {type(exc).__name__}")


def _replace_with_retry(source: str, target: str) -> None:
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            retryable = isinstance(exc, PermissionError) or exc.errno == errno.EBUSY
            if not retryable or attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_RETRY_SECONDS)
