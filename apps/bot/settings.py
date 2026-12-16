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
    # a lexical check so two spellings that look like one file are refused too.
    path = canonical_path(raw_path)
    healthcheck_file = canonical_path(raw_healthcheck_file)
    if os.path.normcase(path) == os.path.normcase(healthcheck_file) or (
        os.path.normcase(os.path.abspath(raw_path))
        == os.path.normcase(os.path.abspath(raw_healthcheck_file))
    ):
        raise ValueError(
            "PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files"
        )
    del require_mount_value, raw_path, raw_healthcheck_file
