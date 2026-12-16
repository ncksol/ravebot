import importlib
import os
import subprocess
import sys
import tempfile
import time

import pytest

import healthcheck

BOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bare_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ}


def test_write_then_fresh_and_no_temp_left(tmp_path):
    path = tmp_path / "hb"

    healthcheck.write_heartbeat(str(path))

    assert healthcheck.is_fresh(str(path))
    assert os.listdir(tmp_path) == ["hb"]


def test_write_heartbeat_overwrites_existing_file(tmp_path):
    path = tmp_path / "hb"
    path.write_text("0")
    os.utime(path, (1, 1))

    healthcheck.write_heartbeat(str(path))

    assert healthcheck.is_fresh(str(path))
    assert float(path.read_text()) > 1


def test_write_heartbeat_failure_removes_temp(tmp_path, mocker):
    path = tmp_path / "hb"
    mocker.patch.object(healthcheck.os, "replace", side_effect=OSError("boom"))

    with pytest.raises(OSError):
        healthcheck.write_heartbeat(str(path))

    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize(
    ("offset", "fresh"),
    [(89, True), (91, False), (-10, True), (-31, False)],
    ids=["age89", "age91", "future10", "future31"],
)
def test_is_fresh_age_bounds(tmp_path, offset, fresh):
    path = tmp_path / "hb"
    path.write_text("x")
    t = 1_700_000_000.0
    os.utime(path, (t, t))

    assert healthcheck.is_fresh(str(path), now=t + offset) is fresh


def test_missing_file_is_stale(tmp_path):
    assert healthcheck.is_fresh(str(tmp_path / "missing")) is False


def test_fresh_directory_is_not_a_heartbeat(tmp_path):
    directory = tmp_path / "hb"
    directory.mkdir()

    assert healthcheck.is_fresh(str(directory)) is False


def test_stat_permission_error_is_stale(tmp_path, mocker):
    path = tmp_path / "hb"
    path.write_text("x")
    mocker.patch.object(healthcheck.os, "stat", side_effect=PermissionError("no"))

    assert healthcheck.is_fresh(str(path)) is False


@pytest.mark.parametrize(
    ("fresh", "code"), [(True, 0), (False, 1)], ids=["fresh", "stale"]
)
def test_main_reads_env(tmp_path, monkeypatch, fresh, code):
    path = tmp_path / "hb"
    if fresh:
        healthcheck.write_heartbeat(str(path))
    monkeypatch.setenv("HEALTHCHECK_FILE", str(path))

    assert healthcheck.main() == code


def test_heartbeat_path_strips_and_falls_back(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    default = healthcheck.canonical_path(healthcheck.default_heartbeat_file())

    monkeypatch.setenv("HEALTHCHECK_FILE", "  x  ")
    assert healthcheck.heartbeat_path() == os.path.join(os.path.realpath(tmp_path), "x")

    monkeypatch.setenv("HEALTHCHECK_FILE", "   ")
    assert healthcheck.heartbeat_path() == default

    monkeypatch.delenv("HEALTHCHECK_FILE")
    assert healthcheck.heartbeat_path() == default


def _symlink_or_skip(target, link, *, directory=True):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")


def test_canonical_path_is_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    assert healthcheck.canonical_path("hb") == os.path.join(
        os.path.realpath(tmp_path), "hb"
    )
    assert healthcheck.canonical_path(str(tmp_path / "a" / ".." / "hb")) == (
        os.path.join(os.path.realpath(tmp_path), "hb")
    )


@pytest.mark.parametrize(
    "spelling",
    ["", "   ", "f" + os.sep, "f/", "f" + os.sep + ".", "f" + os.sep + "..", ".", ".."],
    ids=["empty", "blank", "sep", "slash", "dot", "dotdot", "bare-dot", "bare-dotdot"],
)
def test_canonical_path_refuses_a_directory_spelling(monkeypatch, tmp_path, spelling):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "f").write_text("x")

    with pytest.raises(ValueError):
        healthcheck.canonical_path(spelling)


def test_main_fails_cleanly_on_a_directory_spelling(monkeypatch, tmp_path):
    monkeypatch.setenv("HEALTHCHECK_FILE", str(tmp_path) + os.sep)

    assert healthcheck.main() == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX follows a symlink before ..")
def test_canonical_path_follows_a_symlink_before_dotdot(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    other = tmp_path / "other" / "subdir"
    other.mkdir(parents=True)
    _symlink_or_skip(other, base / "link")
    raw = os.path.join(str(base), "link", "..", "hb")

    resolved = healthcheck.canonical_path(raw)

    assert resolved == os.path.join(os.path.realpath(tmp_path / "other"), "hb")
    with open(raw, "w") as fh:
        fh.write("x")
    assert os.path.exists(resolved) and not (base / "hb").exists()


def test_canonical_path_keeps_a_symlinked_file_name(tmp_path):
    target = tmp_path / "target"
    target.write_text("x")
    link = tmp_path / "hb"
    _symlink_or_skip(target, link, directory=False)

    assert healthcheck.canonical_path(str(link)) == os.path.join(
        os.path.realpath(tmp_path), "hb"
    )


@pytest.mark.parametrize("os_name", ["posix", "nt"])
def test_default_heartbeat_file(monkeypatch, tmp_path, os_name):
    monkeypatch.setattr(healthcheck.os, "name", os_name)
    monkeypatch.setattr(healthcheck.tempfile, "gettempdir", lambda: str(tmp_path))

    expected = (
        "/tmp/ravebot-heartbeat"
        if os_name == "posix"
        else os.path.join(str(tmp_path), "ravebot-heartbeat")
    )
    assert healthcheck.default_heartbeat_file() == expected


def test_import_has_no_side_effects():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import healthcheck, sys; "
            "assert 'settings' not in sys.modules and 'utils' not in sys.modules",
        ],
        cwd=BOT_DIR,
        env=_bare_env(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_import_survives_gettempdir_failure(monkeypatch):
    def fail():
        raise OSError("no temp dir")

    monkeypatch.setattr(tempfile, "gettempdir", fail)
    try:
        importlib.reload(healthcheck)
    finally:
        monkeypatch.undo()
        importlib.reload(healthcheck)


def test_script_exit_code(tmp_path):
    path = tmp_path / "hb"
    env = {**_bare_env(), "HEALTHCHECK_FILE": str(path)}
    script = os.path.join(BOT_DIR, "healthcheck.py")

    stale = subprocess.run([sys.executable, script], cwd=BOT_DIR, env=env)
    path.write_text(str(time.time()))
    fresh = subprocess.run([sys.executable, script], cwd=BOT_DIR, env=env)

    assert (stale.returncode, fresh.returncode) == (1, 0)


def test_remove_missing_heartbeat_is_silent(tmp_path, mocker):
    logger = mocker.patch.object(healthcheck, "logger")

    healthcheck.remove_heartbeat(str(tmp_path / "missing"))

    logger.warning.assert_not_called()


def test_remove_deletes_heartbeat(tmp_path):
    path = tmp_path / "hb"
    healthcheck.write_heartbeat(str(path))

    healthcheck.remove_heartbeat(str(path))

    assert not path.exists()


def test_remove_error_logs_type_name(tmp_path, mocker):
    logger = mocker.patch.object(healthcheck, "logger")
    mocker.patch.object(healthcheck.os, "remove", side_effect=PermissionError("secret"))

    healthcheck.remove_heartbeat(str(tmp_path / "hb"))

    logger.warning.assert_called_once()
    args = logger.warning.call_args.args
    assert "PermissionError" in args
    assert all("secret" not in str(arg) for arg in args)
