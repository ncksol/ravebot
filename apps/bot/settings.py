import os
from dotenv import dotenv_values

from healthcheck import canonical_path, default_heartbeat_file

# Python Environment Variable setup required on System or .env file
config_env = {
    **dotenv_values(),  # load local file development variables
    **os.environ,  # override loaded values with system environment variables
}

# Determine environment (default to prod if not specified)
ENVIRONMENT = config_env.get("ENVIRONMENT", "prod")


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


def _file_path(name: str, raw: str) -> str:
    try:
        return canonical_path(raw)
    except ValueError:
        raise ValueError(f"{name} must name a file, not a directory") from None


def _same_existing(path: str, other: str) -> bool:
    """Whether two paths are one existing file or directory.

    A path that isn't there is no other name for anything, so it counts as
    not the same. Any other ``OSError``, such as ``EIO`` or ``EACCES``,
    leaves the answer unknown and propagates, so startup fails closed.
    """
    try:
        return os.path.samefile(path, other)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _may_be_one_file(path: str, raw: str, other: str, raw_other: str) -> bool:
    """Whether two configured paths could open the same file."""
    if os.path.normcase(path) == os.path.normcase(other):
        return True
    if os.path.normcase(os.path.abspath(raw)) == os.path.normcase(
        os.path.abspath(raw_other)
    ):
        return True
    # A case-insensitive mount, such as Azure Files over SMB, can make two
    # names in one directory one file on any OS. The directory itself may be
    # spelled two ways, such as Group and GROUP, before either file exists.
    directory, name = os.path.split(path)
    other_directory, other_name = os.path.split(other)
    if name.casefold() == other_name.casefold() and (
        os.path.normcase(directory) == os.path.normcase(other_directory)
        or _same_existing(directory, other_directory)
    ):
        return True
    # Hard links and Windows short names are other names for an existing file.
    return _same_existing(path, other)


class RAConfiguration:
    query_template_path = config_env["RA_QUERY_TEMPLATE_PATH"]


class BotConfiguration:
    # Use dev credentials if in dev environment, otherwise use prod
    if ENVIRONMENT == "dev":
        token = config_env.get("BOT_TOKEN_DEV") or config_env["BOT_TOKEN"]
    else:
        token = config_env["BOT_TOKEN"]
    admin_id = _parse_int_env("ADMIN_ID", config_env.get("ADMIN_ID"), min_value=1)


class CalendarConfiguration:
    # Use dev credentials if in dev environment, otherwise use prod
    if ENVIRONMENT == "dev":
        api_key = config_env.get("TEAMUP_API_KEY_DEV") or config_env["TEAMUP_API_KEY"]
        calendar_key = (
            config_env.get("TEAMUP_CALENDAR_KEY_DEV")
            or config_env["TEAMUP_CALENDAR_KEY"]
        )
        calendar_reader_key = config_env["TEAMUP_CALENDAR_READER_KEY"]
    else:
        api_key = config_env["TEAMUP_API_KEY"]
        calendar_key = config_env["TEAMUP_CALENDAR_KEY"]
        calendar_reader_key = config_env["TEAMUP_CALENDAR_READER_KEY"]
    subcalendar_id = _parse_int_env(
        "TEAMUP_SUBCALENDAR_ID", config_env.get("TEAMUP_SUBCALENDAR_ID"), min_value=1
    )
    api_url = f"https://api.teamup.com/{calendar_key}"
    reader_url = f"https://teamup.com/{calendar_reader_key}"
    timezone = config_env.get("CALENDAR_TIMEZONE", "Europe/London")


class LoggingConfiguration:
    json_format = config_env.get("LOG_JSON_FORMAT", "false").lower() == "true"


class AnnouncementConfiguration:
    chat_id_value = config_env.get("ANNOUNCEMENT_CHAT_ID")
    chat_id = (
        _parse_int_env("ANNOUNCEMENT_CHAT_ID", chat_id_value, allow_zero=False)
        if chat_id_value and chat_id_value.strip()
        else None
    )
    interval_seconds = _parse_int_env(
        "ANNOUNCEMENT_INTERVAL_SECONDS",
        config_env.get("ANNOUNCEMENT_INTERVAL_SECONDS", "3600"),
        min_value=1,
    )
    first_run_seconds = _parse_int_env(
        "ANNOUNCEMENT_FIRST_RUN_SECONDS",
        config_env.get("ANNOUNCEMENT_FIRST_RUN_SECONDS", "60"),
        min_value=0,
    )
    del chat_id_value


_TRUE = {"1", "true", "yes"}
_FALSE = {"", "0", "false", "no"}


class PersistenceConfiguration:
    raw_path = (config_env.get("PERSISTENCE_PATH") or "").strip() or "bot_state.json"
    require_mount_value = (
        (config_env.get("PERSISTENCE_REQUIRE_MOUNT") or "").strip().lower()
    )
    if require_mount_value not in _TRUE | _FALSE:
        raise ValueError(
            "PERSISTENCE_REQUIRE_MOUNT must be one of 1, 0, true, false, yes, no"
        )
    require_mount = require_mount_value in _TRUE
    raw_healthcheck_file = (
        config_env.get("HEALTHCHECK_FILE") or ""
    ).strip() or default_heartbeat_file()
    # The same canonical form that JsonPersistence and the heartbeat use, plus
    # lexical, case-folded and same-file checks, so two spellings that may be
    # one file are refused too.
    path = _file_path("PERSISTENCE_PATH", raw_path)
    healthcheck_file = _file_path("HEALTHCHECK_FILE", raw_healthcheck_file)
    if _may_be_one_file(path, raw_path, healthcheck_file, raw_healthcheck_file):
        raise ValueError(
            "PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files"
        )
    del require_mount_value, raw_path, raw_healthcheck_file
