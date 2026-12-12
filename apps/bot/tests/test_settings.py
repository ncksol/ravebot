import importlib

import pytest


def reload_settings(
    monkeypatch,
    announcement_chat_id=None,
    interval=None,
    first_run=None,
    subcalendar_id="12345",
):
    required_env = {
        "BOT_TOKEN": "dummy-token",
        "ADMIN_ID": "123456",
        "TEAMUP_API_KEY": "dummy-teamup-api-key",
        "TEAMUP_CALENDAR_KEY": "dummy-calendar-key",
        "TEAMUP_CALENDAR_READER_KEY": "dummy-reader-key",
        "RA_QUERY_TEMPLATE_PATH": "graphql_query_template.json",
    }
    for key, value in required_env.items():
        monkeypatch.setenv(key, value)

    if subcalendar_id is None:
        monkeypatch.delenv("TEAMUP_SUBCALENDAR_ID", raising=False)
        monkeypatch.setattr("dotenv.dotenv_values", lambda *a, **k: {})
    else:
        monkeypatch.setenv("TEAMUP_SUBCALENDAR_ID", subcalendar_id)

    if announcement_chat_id is None:
        monkeypatch.delenv("ANNOUNCEMENT_CHAT_ID", raising=False)
    else:
        monkeypatch.setenv("ANNOUNCEMENT_CHAT_ID", announcement_chat_id)

    if interval is None:
        monkeypatch.delenv("ANNOUNCEMENT_INTERVAL_SECONDS", raising=False)
    else:
        monkeypatch.setenv("ANNOUNCEMENT_INTERVAL_SECONDS", interval)

    if first_run is None:
        monkeypatch.delenv("ANNOUNCEMENT_FIRST_RUN_SECONDS", raising=False)
    else:
        monkeypatch.setenv("ANNOUNCEMENT_FIRST_RUN_SECONDS", first_run)

    import settings

    return importlib.reload(settings)


def test_announcement_configuration_defaults_when_chat_not_configured(monkeypatch):
    settings = reload_settings(monkeypatch)

    assert settings.AnnouncementConfiguration.chat_id is None
    assert settings.AnnouncementConfiguration.interval_seconds == 3600
    assert settings.AnnouncementConfiguration.first_run_seconds == 60


def test_announcement_configuration_parses_environment(monkeypatch):
    settings = reload_settings(
        monkeypatch,
        announcement_chat_id="-1001234567890",
        interval="1800",
        first_run="15",
    )

    assert settings.AnnouncementConfiguration.chat_id == -1001234567890
    assert settings.AnnouncementConfiguration.interval_seconds == 1800
    assert settings.AnnouncementConfiguration.first_run_seconds == 15


def test_announcement_configuration_chat_id_empty_string_results_in_none(monkeypatch):
    settings = reload_settings(monkeypatch, announcement_chat_id="")

    assert settings.AnnouncementConfiguration.chat_id is None


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_subcalendar_id_is_positive_integer(monkeypatch, environment):
    monkeypatch.setenv("ENVIRONMENT", environment)

    settings = reload_settings(monkeypatch)

    id_value = settings.CalendarConfiguration.subcalendar_id
    assert type(id_value) is int and id_value == 12345


def test_announcement_bounds_accept_minimums(monkeypatch):
    settings = reload_settings(monkeypatch, interval="1", first_run="0")

    assert settings.AnnouncementConfiguration.interval_seconds == 1
    assert settings.AnnouncementConfiguration.first_run_seconds == 0


@pytest.mark.parametrize(
    ("name", "minimum", "option", "raw"),
    [
        ("TEAMUP_SUBCALENDAR_ID", 1, "subcalendar_id", None),
        ("TEAMUP_SUBCALENDAR_ID", 1, "subcalendar_id", "0"),
        ("TEAMUP_SUBCALENDAR_ID", 1, "subcalendar_id", "-1"),
        ("TEAMUP_SUBCALENDAR_ID", 1, "subcalendar_id", "abc"),
        ("ANNOUNCEMENT_INTERVAL_SECONDS", 1, "interval", "0"),
        ("ANNOUNCEMENT_INTERVAL_SECONDS", 1, "interval", "-5"),
        ("ANNOUNCEMENT_INTERVAL_SECONDS", 1, "interval", "private-junk"),
        ("ANNOUNCEMENT_FIRST_RUN_SECONDS", 0, "first_run", "-1"),
        ("ANNOUNCEMENT_FIRST_RUN_SECONDS", 0, "first_run", "private-junk"),
    ],
)
def test_invalid_bounded_env(monkeypatch, name, minimum, option, raw):
    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, **{option: raw})

    assert str(exc.value) == f"{name} must be an integer >= {minimum}"
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None or exc.value.__suppress_context__
