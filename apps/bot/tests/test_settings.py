import errno
import importlib
import os

import pytest

import healthcheck

PERSISTENCE_ENV = ("PERSISTENCE_PATH", "PERSISTENCE_REQUIRE_MOUNT", "HEALTHCHECK_FILE")


def reload_settings(
    monkeypatch,
    announcement_chat_id=None,
    interval=None,
    first_run=None,
    subcalendar_id="12345",
    admin_id="123456",
    env: dict[str, str | None] | None = None,
):
    required_env = {
        "BOT_TOKEN": "dummy-token",
        "TEAMUP_API_KEY": "dummy-teamup-api-key",
        "TEAMUP_CALENDAR_KEY": "dummy-calendar-key",
        "TEAMUP_CALENDAR_READER_KEY": "dummy-reader-key",
        "RA_QUERY_TEMPLATE_PATH": "graphql_query_template.json",
    }
    for key, value in required_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("dotenv.dotenv_values", lambda *a, **k: {})

    extra = {name: None for name in PERSISTENCE_ENV}
    extra.update(env or {})
    extra["ADMIN_ID"] = admin_id
    for key, value in extra.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    if subcalendar_id is None:
        monkeypatch.delenv("TEAMUP_SUBCALENDAR_ID", raising=False)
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


@pytest.mark.parametrize("raw", ["42", " 42 "], ids=["plain", "padded"])
def test_admin_id_valid(monkeypatch, raw):
    settings = reload_settings(monkeypatch, admin_id=raw)

    assert settings.BotConfiguration.admin_id == 42


@pytest.mark.parametrize(
    "raw",
    ["0", "-5", "abc", "", "   ", None],
    ids=["zero", "negative", "alpha", "empty", "blank", "unset"],
)
def test_admin_id_invalid(monkeypatch, raw):
    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, admin_id=raw)

    assert str(exc.value) == "ADMIN_ID must be an integer >= 1"
    if raw and raw.strip():
        assert raw not in str(exc.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("-1001897698612", -1001897698612), ("12345", 12345)],
    ids=["supergroup", "positive"],
)
def test_announcement_chat_id_valid(monkeypatch, raw, expected):
    settings = reload_settings(monkeypatch, announcement_chat_id=raw)

    assert settings.AnnouncementConfiguration.chat_id == expected


def test_announcement_chat_id_blank_is_none(monkeypatch):
    settings = reload_settings(monkeypatch, announcement_chat_id="   ")

    assert settings.AnnouncementConfiguration.chat_id is None


@pytest.mark.parametrize("raw", ["0", "abc", "1.5"], ids=["zero", "alpha", "float"])
def test_announcement_chat_id_invalid(monkeypatch, raw):
    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, announcement_chat_id=raw)

    assert str(exc.value) == "ANNOUNCEMENT_CHAT_ID must be a non-zero integer"
    assert raw not in str(exc.value)


def test_parse_int_env_messages(monkeypatch):
    settings = reload_settings(monkeypatch)

    with pytest.raises(ValueError, match=r"^X must be an integer >= 1$"):
        settings._parse_int_env("X", "0", min_value=1)
    with pytest.raises(ValueError, match=r"^X must be a non-zero integer$"):
        settings._parse_int_env("X", "0", allow_zero=False)
    with pytest.raises(ValueError, match=r"^X must be an integer$"):
        settings._parse_int_env("X", "zz-private")
    assert settings._parse_int_env("X", "0") == 0
    assert settings._parse_int_env("X", "-7", allow_zero=False) == -7


def test_parse_int_env_suppresses_context(monkeypatch):
    settings = reload_settings(monkeypatch)

    with pytest.raises(ValueError) as exc:
        settings._parse_int_env("X", "zz-private", allow_zero=False)

    assert "zz-private" not in str(exc.value)
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__


def test_persistence_defaults(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = reload_settings(monkeypatch)

    config = settings.PersistenceConfiguration
    assert config.path == os.path.join(os.path.realpath(tmp_path), "bot_state.json")
    assert config.require_mount is False
    assert config.healthcheck_file == healthcheck.canonical_path(
        healthcheck.default_heartbeat_file()
    )
    assert not hasattr(config, "require_mount_value")
    assert not hasattr(config, "raw_path")
    assert not hasattr(config, "raw_healthcheck_file")


def test_persistence_overrides_strip_whitespace(monkeypatch):
    settings = reload_settings(
        monkeypatch,
        env={"PERSISTENCE_PATH": " /x/state.json ", "HEALTHCHECK_FILE": " /y/hb "},
    )

    assert settings.PersistenceConfiguration.path == healthcheck.canonical_path(
        "/x/state.json"
    )
    assert settings.PersistenceConfiguration.healthcheck_file == (
        healthcheck.canonical_path("/y/hb")
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", True),
        ("true", True),
        ("YES", True),
        ("0", False),
        ("no", False),
        ("", False),
    ],
    ids=["1", "true", "YES", "0", "no", "empty"],
)
def test_require_mount_values(monkeypatch, raw, expected):
    settings = reload_settings(monkeypatch, env={"PERSISTENCE_REQUIRE_MOUNT": raw})

    assert settings.PersistenceConfiguration.require_mount is expected


def test_require_mount_rejects_unknown(monkeypatch):
    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, env={"PERSISTENCE_REQUIRE_MOUNT": "ture"})

    assert str(exc.value) == (
        "PERSISTENCE_REQUIRE_MOUNT must be one of 1, 0, true, false, yes, no"
    )


def test_persistence_and_heartbeat_paths_must_differ(monkeypatch, tmp_path):
    env = {
        "PERSISTENCE_PATH": str(tmp_path / "x"),
        "HEALTHCHECK_FILE": str(tmp_path) + "/./x",
    }

    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, env=env)

    assert str(exc.value) == (
        "PERSISTENCE_PATH and HEALTHCHECK_FILE must be different files"
    )


def test_persistence_paths_resolve_relative_to_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError):
        reload_settings(
            monkeypatch,
            env={"HEALTHCHECK_FILE": os.path.join(str(tmp_path), "bot_state.json")},
        )


@pytest.mark.parametrize(
    ("first", "second"),
    [("bot_state.json", "BOT_STATE.JSON"), ("straße", "STRASSE")],
    ids=["ascii", "casefold"],
)
def test_same_directory_names_that_differ_only_in_case_clash(
    monkeypatch, tmp_path, first, second
):
    env = {
        "PERSISTENCE_PATH": str(tmp_path / first),
        "HEALTHCHECK_FILE": str(tmp_path / second),
    }

    with pytest.raises(ValueError, match="must be different files"):
        reload_settings(monkeypatch, env=env)


def test_names_differing_in_case_in_different_directories_are_allowed(
    monkeypatch, tmp_path
):
    settings = reload_settings(
        monkeypatch,
        env={
            "PERSISTENCE_PATH": str(tmp_path / "a" / "hb"),
            "HEALTHCHECK_FILE": str(tmp_path / "b" / "HB"),
        },
    )

    assert settings.PersistenceConfiguration.path.endswith("hb")


def test_two_names_for_one_existing_file_clash(monkeypatch, tmp_path):
    first = tmp_path / "state"
    first.write_text("{}")
    second = tmp_path / "other-name"
    try:
        os.link(first, second)
    except (OSError, NotImplementedError):
        pytest.skip("hard links are not available")
    env = {"PERSISTENCE_PATH": str(first), "HEALTHCHECK_FILE": str(second)}

    with pytest.raises(ValueError, match="must be different files"):
        reload_settings(monkeypatch, env=env)


@pytest.mark.parametrize("parents", ["same", "vanished"])
def test_names_differing_in_case_under_one_directory_spelled_twice(
    monkeypatch, tmp_path, parents
):
    # Stands in for /mnt/share/Group and /mnt/share/GROUP on a case-insensitive
    # SMB mount, before either file exists.
    group, upper = tmp_path / "Group", tmp_path / "GROUP-alias"
    group.mkdir()
    upper.mkdir()
    pair = {os.path.normcase(os.path.realpath(p)) for p in (group, upper)}
    real_samefile = os.path.samefile

    def samefile(a, b):
        if {os.path.normcase(os.path.realpath(p)) for p in (a, b)} == pair:
            if parents == "vanished":
                raise FileNotFoundError(a)
            return True
        return real_samefile(a, b)

    monkeypatch.setattr(os.path, "samefile", samefile)
    env = {
        "PERSISTENCE_PATH": str(group / "state.json"),
        "HEALTHCHECK_FILE": str(upper / "STATE.JSON"),
    }

    if parents == "same":
        with pytest.raises(ValueError, match="must be different files"):
            reload_settings(monkeypatch, env=env)
    else:
        settings = reload_settings(monkeypatch, env=env)
        assert settings.PersistenceConfiguration.path.endswith("state.json")
    assert not (group / "state.json").exists()
    assert not (upper / "STATE.JSON").exists()


@pytest.mark.parametrize("check", ["file", "directory"])
def test_a_same_file_check_that_cannot_stat_fails_closed(monkeypatch, tmp_path, check):
    # An I/O error leaves it unknown whether the two paths are one file, so
    # startup stops instead of guessing that they aren't.
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    if check == "file":
        state, heartbeat = first / "state.json", second / "hb"
        state.write_text("{}")
        heartbeat.write_text("")
        expected = {state, heartbeat}
    else:
        state, heartbeat = first / "state.json", second / "STATE.JSON"
        expected = {first, second}
    real_samefile = os.path.samefile
    calls = []

    def samefile(a, b):
        calls.append({os.path.normcase(os.path.realpath(p)) for p in (a, b)})
        if len(calls) == 1:
            raise OSError(errno.EIO, os.strerror(errno.EIO), a)
        return real_samefile(a, b)

    monkeypatch.setattr(os.path, "samefile", samefile)
    env = {"PERSISTENCE_PATH": str(state), "HEALTHCHECK_FILE": str(heartbeat)}

    with pytest.raises(OSError) as exc:
        reload_settings(monkeypatch, env=env)

    assert exc.value.errno == errno.EIO
    assert calls == [{os.path.normcase(os.path.realpath(p)) for p in expected}]


def test_a_path_under_a_regular_file_is_not_another_name(monkeypatch, tmp_path):
    # stat raises NotADirectoryError on POSIX and FileNotFoundError on Windows:
    # no file is there, so it can't be another name for the heartbeat.
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    heartbeat = tmp_path / "hb"
    heartbeat.write_text("")

    settings = reload_settings(
        monkeypatch,
        env={
            "PERSISTENCE_PATH": str(blocker / "state.json"),
            "HEALTHCHECK_FILE": str(heartbeat),
        },
    )

    assert settings.PersistenceConfiguration.path.endswith("state.json")


@pytest.mark.parametrize("name", ["PERSISTENCE_PATH", "HEALTHCHECK_FILE"])
@pytest.mark.parametrize(
    "suffix",
    [os.sep, "/", os.sep + ".", os.sep + ".."],
    ids=["sep", "slash", ".", ".."],
)
def test_persistence_paths_must_name_a_file(monkeypatch, tmp_path, name, suffix):
    existing = tmp_path / "README.md"
    existing.write_text("x")

    with pytest.raises(ValueError) as exc:
        reload_settings(monkeypatch, env={name: str(existing) + suffix})

    assert str(exc.value) == f"{name} must name a file, not a directory"
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_persistence_and_heartbeat_paths_through_a_symlink_clash(monkeypatch, tmp_path):
    target = tmp_path / "real" / "sub"
    target.mkdir(parents=True)
    link = tmp_path / "link"
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    env = {
        "PERSISTENCE_PATH": os.path.join(str(link), "..", "hb"),
        "HEALTHCHECK_FILE": str(tmp_path / "real" / "hb"),
    }

    with pytest.raises(ValueError, match="must be different files"):
        reload_settings(monkeypatch, env=env)


def _link_to_other_subdir(tmp_path):
    """/base/link -> /other/subdir, as in the round-3 review."""
    base = tmp_path / "base"
    base.mkdir()
    other = tmp_path / "other" / "subdir"
    other.mkdir(parents=True)
    try:
        os.symlink(other, base / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    return base


def test_persistence_and_heartbeat_paths_that_look_the_same_clash(
    monkeypatch, tmp_path
):
    base = _link_to_other_subdir(tmp_path)
    env = {
        "PERSISTENCE_PATH": os.path.join(str(base), "link", "..", "hb"),
        "HEALTHCHECK_FILE": os.path.join(str(base), "hb"),
    }

    with pytest.raises(ValueError, match="must be different files"):
        reload_settings(monkeypatch, env=env)


@pytest.mark.skipif(os.name == "nt", reason="POSIX follows a symlink before ..")
def test_persistence_path_resolves_like_the_state_store(monkeypatch, tmp_path):
    from persistence import JsonPersistence

    base = _link_to_other_subdir(tmp_path)
    raw = os.path.join(str(base), "link", "..", "bot_state.json")
    settings = reload_settings(
        monkeypatch,
        env={"PERSISTENCE_PATH": raw, "HEALTHCHECK_FILE": str(base / "hb")},
    )

    expected = os.path.join(os.path.realpath(tmp_path / "other"), "bot_state.json")
    assert settings.PersistenceConfiguration.path == expected
    assert JsonPersistence(raw).filepath == expected
    assert settings.PersistenceConfiguration.healthcheck_file == os.path.join(
        os.path.realpath(base), "hb"
    )
