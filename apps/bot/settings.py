import os
from dotenv import dotenv_values

# Python Environment Variable setup required on System or .env file
config_env = {
    **dotenv_values(),  # load local file development variables
    **os.environ,  # override loaded values with system environment variables
}

# Determine environment (default to prod if not specified)
ENVIRONMENT = config_env.get("ENVIRONMENT", "prod")


def _parse_int_env(name: str, raw: str | None, *, min_value: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer >= {min_value}") from None
    if value < min_value:
        raise ValueError(f"{name} must be an integer >= {min_value}")
    return value


class RAConfiguration:
    query_template_path = config_env["RA_QUERY_TEMPLATE_PATH"]


class BotConfiguration:
    # Use dev credentials if in dev environment, otherwise use prod
    if ENVIRONMENT == "dev":
        token = config_env.get("BOT_TOKEN_DEV") or config_env["BOT_TOKEN"]
    else:
        token = config_env["BOT_TOKEN"]
    admin_id = int(config_env["ADMIN_ID"])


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
    chat_id = int(chat_id_value) if chat_id_value else None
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
