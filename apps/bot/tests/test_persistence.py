import asyncio
import contextlib
import datetime
import enum
import errno
import json
import os
import re
import subprocess
import sys
import threading
from unittest.mock import AsyncMock, patch

import pytest
from telegram.constants import ChatType
from telegram.ext import ApplicationBuilder, CallbackContext, ExtBot

import healthcheck
import persistence
from models import Cache, Event
from persistence import JsonPersistence, PersistenceLoadError

BOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAT = -100123
USER = 7
AWARE = datetime.datetime(2026, 12, 14, 12, 0, 0, 123456, tzinfo=datetime.timezone.utc)
EVENT_FIELDS = (
    "event_id",
    "title",
    "start_time",
    "end_time",
    "location",
    "url",
    "description",
)


class Level(enum.IntEnum):
    HIGH = 2


def _event(event_id="77", title="Night", **overrides):
    fields = {
        "title": title,
        "start_time": "2026-12-19T23:00:00",
        "end_time": "2026-12-20T06:00:00",
        "location": "Venue",
        "url": "https://ra.co/events/1",
        "description": "",
        "event_id": event_id,
    }
    fields.update(overrides)
    return Event(**fields)


def _envelope(**sections) -> dict:
    document = {"schema_version": 1, "bot_data": {}, "chat_data": {}, "user_data": {}}
    document.update(sections)
    return document


def _write_state(path, document) -> None:
    path.write_bytes(json.dumps(document).encode("ascii"))


def _read_state(path) -> dict:
    return json.loads(path.read_bytes())


def _logged(mock_method) -> str:
    return " ".join(str(call) for call in mock_method.call_args_list)


@contextlib.asynccontextmanager
async def running_app(path):
    app = (
        ApplicationBuilder()
        .token("123:ABC")
        .persistence(JsonPersistence(path))
        .updater(None)
        .build()
    )
    with (
        patch.object(ExtBot, "initialize", new_callable=AsyncMock),
        patch.object(ExtBot, "shutdown", new_callable=AsyncMock),
    ):
        await app.initialize()
        try:
            yield app
        finally:
            await app.shutdown()


def _onboarding_entry(name="First Last") -> dict:
    return {
        "generation": "9f",
        "name": name,
        "username": None,
        "welcome_msg_id": 61,
        "warn_msg_id": 62,
        "joined_msg_id": 100,
        "joined_at": 1765713600.25,
        "chat_type": "supergroup",
        "warned_at": 1765719000.5,
    }


def _populate(app) -> CallbackContext:
    context = CallbackContext(app, chat_id=CHAT, user_id=USER)
    app.bot_data["update_timers"] = {CHAT: True}
    context.chat_data["cache"] = Cache(
        AWARE, [_event("77", "Night"), _event("78", "Day", location="Club")]
    )
    context.chat_data["announcement_id"] = 4321
    context.chat_data["pending_onboarding"] = {USER: _onboarding_entry()}
    context.chat_data["known_members"] = {
        "carol": {"user_id": 3, "name": "Carol"},
        "alice": {"user_id": 1, "name": "Alice"},
        "bob": {"user_id": 2, "name": "Bob"},
    }
    context.user_data["event"] = {"title": "Pending"}
    return context


class TestRoundTrip:
    async def test_real_application_round_trip(self, tmp_path):
        path = tmp_path / "bot_state.json"
        async with running_app(path) as app:
            context = _populate(app)
            expected_chat = {k: v for k, v in context.chat_data.items() if k != "cache"}
            expected_events = [vars(e) for e in context.chat_data["cache"].events]
            app.mark_data_for_update_persistence(chat_ids=CHAT, user_ids=USER)
            await app.update_persistence()

        reader = JsonPersistence(path)
        chats = await reader.get_chat_data()
        users = await reader.get_user_data()
        bot = await reader.get_bot_data()

        assert path.read_bytes().startswith(b'{"schema_version":1,')
        assert list(chats) == [CHAT]
        assert list(users) == [USER]
        assert bot["update_timers"] == {CHAT: True}
        assert list(chats[CHAT]["pending_onboarding"]) == [USER]
        assert {k: v for k, v in chats[CHAT].items() if k != "cache"} == expected_chat
        assert users[USER] == {"event": {"title": "Pending"}}
        cache = chats[CHAT]["cache"]
        assert isinstance(cache, Cache)
        assert cache.last_update == AWARE
        assert [vars(e) for e in cache.events] == expected_events
        assert list(chats[CHAT]["known_members"]) == ["carol", "alice", "bob"]

    async def test_unmarked_chat_is_not_written(self, tmp_path):
        path = tmp_path / "bot_state.json"
        async with running_app(path) as app:
            _populate(app)
            await app.update_persistence()

        document = _read_state(path)
        assert str(CHAT) not in document["chat_data"]
        assert document["bot_data"] == {"update_timers": {str(CHAT): True}}

    async def test_int_keys_round_trip(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        ids = [-1001897698612, 0, 7]
        writer = JsonPersistence(path)
        await writer.update_bot_data({"update_timers": {i: True for i in ids}})
        for i in ids:
            await writer.update_chat_data(
                i, {"pending_onboarding": {j: {"generation": "g"} for j in ids}}
            )
            await writer.update_user_data(i, {"x": 1})

        reader = JsonPersistence(path)
        chats = await reader.get_chat_data()
        assert list((await reader.get_bot_data())["update_timers"]) == ids
        assert list(chats) == ids
        assert all(list(chats[i]["pending_onboarding"]) == ids for i in ids)
        assert list(await reader.get_user_data()) == ids

        bad = ["01", "+1", " 1", "1_0", "-0", "x"]
        chat = {k: {} for k in bad}
        chat["5"] = {
            "pending_onboarding": {k: {"generation": "g"} for k in bad},
            "plain": {"123": 1},
        }
        _write_state(
            path,
            _envelope(
                bot_data={"update_timers": {k: True for k in bad}},
                chat_data=chat,
                user_data={k: {} for k in bad},
            ),
        )
        logger = mocker.patch.object(persistence, "logger")

        reader = JsonPersistence(path)
        chats = await reader.get_chat_data()

        assert chats == {5: {"pending_onboarding": {}, "plain": {"123": 1}}}
        assert (await reader.get_bot_data()) == {"update_timers": {}}
        assert (await reader.get_user_data()) == {}
        dropped = [
            call
            for call in logger.warning.call_args_list
            if call.args[0].startswith("Dropped non-canonical key")
        ]
        assert len(dropped) == 4 * len(bad)
        assert len(_corrupt_files(tmp_path)) == 1
        text = _logged(logger.warning)
        assert "1_0" not in text and "+1" not in text

    async def test_encoder_key_rules(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        writer = JsonPersistence(path)

        await writer.update_bot_data(
            {
                "update_timers": {True: True, "5": True, 6: True},
                5: "x",
                ChatType.GROUP: "g",
            }
        )

        assert _read_state(path)["bot_data"] == {
            "update_timers": {"6": True},
            "group": "g",
        }
        assert b'"group":"g"' in path.read_bytes()
        assert logger.warning.call_count == 3


class TestCacheCodec:
    @pytest.mark.parametrize("variant", ["aware", "naive", "none", "invalid"])
    async def test_cache_round_trip(self, tmp_path, variant):
        import main

        path = tmp_path / "bot_state.json"
        naive = datetime.datetime(2026, 12, 14, 12, 0, 0)
        events = [_event("1", "One"), _event("2", 123, url=None), _event("3", "Three")]
        stamp = {"aware": AWARE, "naive": naive, "none": None, "invalid": AWARE}
        writer = JsonPersistence(path)
        await writer.update_chat_data(
            -1, {"cache": Cache(stamp[variant], events), "other": Cache(AWARE, [])}
        )
        if variant == "invalid":
            document = _read_state(path)
            document["chat_data"]["-1"]["cache"]["last_update"] = "nope"
            _write_state(path, document)

        cache = (await JsonPersistence(path).get_chat_data())[-1]["cache"]

        if variant == "aware":
            assert cache.last_update == AWARE
            assert cache.last_update.tzinfo is not None
        elif variant == "naive":
            assert cache.last_update == naive
            assert cache.last_update.tzinfo is None
        else:
            assert cache.last_update == datetime.datetime(1970, 1, 1)
            assert main._cache_needs_refresh(cache) is True
        assert [e.event_id for e in cache.events] == ["1", "2", "3"]
        assert vars(cache.events[0]) == vars(events[0])
        assert cache.events[1].title is None and cache.events[1].url is None
        assert "other" not in (await JsonPersistence(path).get_chat_data())[-1]

    async def test_non_event_items_dropped(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        writer = JsonPersistence(path)

        await writer.update_chat_data(-1, {"cache": Cache(AWARE, [_event(), "x"])})

        stored = _read_state(path)["chat_data"]["-1"]["cache"]
        assert [e["event_id"] for e in stored["events"]] == ["77"]
        assert list(stored["events"][0]) == list(EVENT_FIELDS)
        assert logger.warning.call_count == 1


class TestEncoding:
    async def test_known_members_order_preserved(self, tmp_path):
        path = tmp_path / "bot_state.json"
        members = {
            "c": {"user_id": 3, "name": "C"},
            "a": {"user_id": 1, "name": "A"},
            "b": {"user_id": 2, "name": "B"},
        }
        members["a"] = members.pop("a")
        writer = JsonPersistence(path)

        await writer.update_chat_data(CHAT, {"known_members": members})

        reloaded = (await JsonPersistence(path).get_chat_data())[CHAT]
        assert list(reloaded["known_members"]) == ["c", "b", "a"]
        raw = _read_state(path)["chat_data"][str(CHAT)]["known_members"]
        assert list(raw) == ["c", "b", "a"]

    async def test_unsupported_values_dropped(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        writer = JsonPersistence(path)

        await writer.update_bot_data(
            {
                "t": (1, 2),
                "s": {3, 4},
                "d": datetime.datetime(2026, 1, 2, 3, 4, 5),
                "o": object(),
                "n": float("nan"),
                "kind": ChatType.SUPERGROUP,
                "level": Level.HIGH,
                "ok": 1,
            }
        )

        bot = await JsonPersistence(path).get_bot_data()
        assert bot == {"kind": "supergroup", "level": 2, "ok": 1}
        assert type(bot["kind"]) is str and type(bot["level"]) is int
        assert logger.warning.call_count == 5
        text = _logged(logger.warning)
        assert text.count("bot_data/<unknown_key>") == 5
        for type_name in ("tuple", "set", "datetime", "object", "float"):
            assert type_name in text
        for leaked in ("bot_data/t", "bot_data/o", "(1, 2)", "{3, 4}", "2026", "nan"):
            assert leaked not in text

    async def test_depth_limit(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        deep = []
        current = deep
        for _ in range(32):
            current.append([])
            current = current[0]
        writer = JsonPersistence(path)

        await writer.update_bot_data({"deep": deep, "ok": 1})

        def depth(value):
            if isinstance(value, dict):
                return 1 + max((depth(v) for v in value.values()), default=0)
            if isinstance(value, list):
                return 1 + max((depth(v) for v in value), default=0)
            return 0

        document = _read_state(path)
        assert document["bot_data"]["ok"] == 1
        assert depth(document) <= persistence.MAX_DEPTH
        assert logger.warning.call_count == 1

    async def test_serialise_fallback_drops_only_bad_entry(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        writer = JsonPersistence(path)
        await writer.update_chat_data(5, {"x": 1})
        await writer.update_chat_data(6, {"y": 2})
        writer._tree["chat_data"]["5"]["x"] = {1, 2}
        logger = mocker.patch.object(persistence, "logger")

        await writer.update_bot_data({"k": 1})

        assert "5" not in writer._tree["chat_data"]
        document = _read_state(path)
        assert document["chat_data"] == {"6": {"y": 2}}
        assert document["bot_data"] == {"k": 1}
        logger.error.assert_called_once()
        message = _logged(logger.error)
        assert "chat_data/<id>:" in message and "TypeError" in message
        assert "5" not in message

        await writer.update_bot_data({"k": 2})
        assert _read_state(path)["bot_data"] == {"k": 2}

    async def test_lone_surrogate_round_trip(self, tmp_path):
        path = tmp_path / "bot_state.json"
        name = "a\ud83db"
        writer = JsonPersistence(path)

        await writer.update_chat_data(
            CHAT, {"pending_onboarding": {USER: _onboarding_entry(name)}}
        )

        chats = await JsonPersistence(path).get_chat_data()
        assert chats[CHAT]["pending_onboarding"][USER]["name"] == name
        assert path.read_bytes().isascii()

    @pytest.mark.parametrize(
        ("name", "key", "title"),
        [
            ("Алиса Иванова", "алиса", "Ночь техно"),
            ("🎧 DJ", "🎧", "Rave 🔊"),
        ],
        ids=["cyrillic", "emoji"],
    )
    async def test_non_ascii_text_round_trip(self, tmp_path, name, key, title):
        path = tmp_path / "bot_state.json"
        chat = {
            "pending_onboarding": {USER: _onboarding_entry(name)},
            "known_members": {key: {"user_id": USER, "name": name}},
            "cache": Cache(AWARE, [_event("1", title)]),
        }
        writer = JsonPersistence(path)

        await writer.update_chat_data(CHAT, chat)

        reloaded = (await JsonPersistence(path).get_chat_data())[CHAT]
        assert reloaded["pending_onboarding"][USER]["name"] == name
        assert reloaded["known_members"] == {key: {"user_id": USER, "name": name}}
        assert reloaded["cache"].events[0].title == title
        assert path.read_bytes().isascii()


class TestMethods:
    async def test_conversation_and_callback_methods(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)

        assert await store.get_conversations("x") == {}
        assert await store.get_callback_data() is None
        await store.update_conversation("x", (1, 2), "state")
        await store.update_callback_data(([], {}))
        await store.refresh_user_data(1, {})
        await store.refresh_chat_data(1, {})
        await store.refresh_bot_data({})

        assert not path.exists()

    async def test_drop_chat_and_user_data(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        await store.update_chat_data(1, {"a": 1})
        await store.update_chat_data(2, {"b": 2})
        await store.update_user_data(3, {"c": 3})

        await store.drop_chat_data(1)
        await store.drop_user_data(3)

        document = _read_state(path)
        assert document["chat_data"] == {"2": {"b": 2}}
        assert document["user_data"] == {}
        version = store._version
        await store.drop_chat_data(99)
        await store.drop_user_data(99)
        assert store._version == version

    async def test_empty_data_removes_entry(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        await store.update_chat_data(1, {"a": 1})

        await store.update_chat_data(1, {})

        assert _read_state(path)["chat_data"] == {}

    async def test_get_returns_independent_copies(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        await store.update_chat_data(
            1, {"items": [1], "cache": Cache(AWARE, [_event()])}
        )

        first = await store.get_chat_data()
        first[1]["items"].append(2)
        first[1]["cache"].events.clear()
        second = await store.get_chat_data()

        assert second[1]["items"] == [1]
        assert len(second[1]["cache"].events) == 1
        assert first[1]["cache"] is not second[1]["cache"]
        assert store._tree["chat_data"]["1"]["items"] == [1]

    async def test_update_does_not_alias_input(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        data = {"items": [1], "nested": {"k": "v"}}

        await store.update_chat_data(1, data)
        data["items"].append(2)
        data["nested"]["k"] = "changed"

        assert (await store.get_chat_data())[1] == {
            "items": [1],
            "nested": {"k": "v"},
        }

    async def test_mutation_during_write_is_written_next(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        await store.update_chat_data(1, {"v": 1})
        started = threading.Event()
        release = threading.Event()
        payloads = []
        real_write = store._write_atomic

        def gated(payload):
            payloads.append(payload)
            if len(payloads) == 1:
                started.set()
                assert release.wait(5)
            real_write(payload)

        store._write_atomic = gated
        first = asyncio.create_task(store.update_chat_data(1, {"v": 2}))
        assert await asyncio.to_thread(started.wait, 5)
        second = asyncio.create_task(store.update_chat_data(1, {"v": 3}))
        for _ in range(3):
            await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)

        assert json.loads(payloads[0])["chat_data"]["1"] == {"v": 2}
        assert len(payloads) == 2
        assert _read_state(path)["chat_data"]["1"] == {"v": 3}

    async def test_cancelled_write_cannot_overwrite_a_newer_one(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        started, release, finished = (threading.Event() for _ in range(3))
        written = []
        real_write = store._write_atomic

        def gated(payload):
            value = json.loads(payload)["bot_data"]["k"]
            if value == 1:
                started.set()
                assert release.wait(5)
            real_write(payload)
            written.append(value)
            if value == 1:
                finished.set()

        store._write_atomic = gated
        first = asyncio.create_task(store.update_bot_data({"k": 1}))
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(store.update_bot_data({"k": 2}))
        await asyncio.sleep(0.1)
        release.set()
        await second
        assert await asyncio.to_thread(finished.wait, 5)

        assert written == [1, 2]
        assert _read_state(path)["bot_data"] == {"k": 2}
        await store.flush()
        assert store._written_version == store._version
        assert store.last_commit_failed is False
        assert _read_state(path)["bot_data"] == {"k": 2}

    async def test_cancelled_write_failure_is_settled(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        started, release = threading.Event(), threading.Event()
        real_write = store._write_atomic
        calls = []

        def gated(payload):
            calls.append(payload)
            if len(calls) == 1:
                started.set()
                assert release.wait(5)
                raise OSError(5, "x")
            real_write(payload)

        store._write_atomic = gated
        logger = mocker.patch.object(persistence, "logger")
        first = asyncio.create_task(store.update_bot_data({"k": 1}))
        assert await asyncio.to_thread(started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()

        await store.flush()

        logger.error.assert_any_call("State write failed: OSError")
        assert len(calls) == 2
        assert _read_state(path)["bot_data"] == {"k": 1}
        assert store.last_commit_failed is False

    async def test_bool_and_non_int_ids_are_ignored(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        await store.update_chat_data(1, {"a": 1})
        await store.update_user_data(1, {"b": 1})
        logger = mocker.patch.object(persistence, "logger")
        version = store._version

        await store.update_chat_data(True, {"x": 1})
        await store.update_user_data("1", {"x": 1})
        await store.drop_chat_data(True)
        await store.drop_user_data(1.0)

        assert store._version == version
        document = _read_state(path)
        assert document["chat_data"] == {"1": {"a": 1}}
        assert document["user_data"] == {"1": {"b": 1}}
        assert logger.warning.call_count == 4
        assert "bool" in _logged(logger.warning)

    async def test_missing_file_starts_empty(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        store = JsonPersistence(path)

        assert await store.get_bot_data() == {}
        assert await store.get_chat_data() == {}
        assert await store.get_user_data() == {}

        logger.info.assert_any_call("No state file; starting empty")
        assert not path.exists()

    def test_filepath_is_absolute(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        store = JsonPersistence("bot_state.json")

        expected = os.path.join(os.path.realpath(tmp_path), "bot_state.json")
        assert store.filepath == expected
        assert store.last_commit_failed is False

    def test_filepath_resolves_a_symlinked_directory(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        try:
            os.symlink(real, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available")

        store = JsonPersistence(link / "sub" / ".." / "bot_state.json")

        assert store.filepath == os.path.join(os.path.realpath(real), "bot_state.json")

    @pytest.mark.skipif(os.name == "nt", reason="POSIX follows a symlink before ..")
    def test_filepath_follows_a_symlink_before_dotdot(self, tmp_path):
        base = tmp_path / "base"
        base.mkdir()
        other = tmp_path / "other" / "subdir"
        other.mkdir(parents=True)
        try:
            os.symlink(other, base / "link", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available")
        raw = os.path.join(str(base), "link", "..", "hb")

        store = JsonPersistence(raw)

        expected = os.path.join(os.path.realpath(tmp_path / "other"), "hb")
        assert store.filepath == expected == healthcheck.canonical_path(raw)
        with open(raw, "w") as fh:
            fh.write("x")
        assert os.path.exists(expected) and not (base / "hb").exists()

    def test_persistence_imports_without_settings(self):
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ}
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import persistence, sys; "
                "assert 'settings' not in sys.modules and 'utils' not in sys.modules",
            ],
            cwd=BOT_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


CORRUPT_NAME = r"bot_state\.json\.corrupt\.\d{8}T\d{6}Z-[0-9a-f]{8}"
VALID = b'{"schema_version":1,"bot_data":{"k":1},"chat_data":{},"user_data":{}}'
SECTIONS = ',"bot_data":{},"chat_data":{},"user_data":{}}'


def _corrupt_files(directory) -> list:
    return sorted(p for p in directory.iterdir() if re.fullmatch(CORRUPT_NAME, p.name))


def _fail_backup_open(mocker, code):
    """Fail only the os.open that creates the .corrupt.* copy."""
    real_open = os.open

    def open_(target, *args, **kwargs):
        if ".corrupt." in os.fspath(target):
            raise OSError(code, "x")
        return real_open(target, *args, **kwargs)

    return mocker.patch.object(persistence.os, "open", side_effect=open_)


def _symlink_or_skip(target, link):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")


class TestLoadPolicy:
    async def test_missing_directory_is_fatal(self, tmp_path):
        path = tmp_path / "state" / "bot_state.json"
        store = JsonPersistence(path)

        with pytest.raises(PersistenceLoadError, match="^state directory missing$"):
            await store.get_bot_data()

        assert not store._loaded
        path.parent.mkdir()
        assert await store.get_bot_data() == {}

    async def test_require_mount_not_mounted_is_fatal(self, tmp_path, mocker):
        ismount = mocker.patch.object(
            persistence.os.path, "ismount", return_value=False
        )
        store = JsonPersistence(tmp_path / "bot_state.json", require_mount=True)

        with pytest.raises(
            PersistenceLoadError, match="^state directory is not a mount point$"
        ):
            await store.get_chat_data()

        ismount.assert_called_once_with(str(tmp_path))
        assert os.listdir(tmp_path) == []

    async def test_require_mount_mounted_loads(self, tmp_path, mocker):
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)

        store = JsonPersistence(path, require_mount=True)

        assert await store.get_bot_data() == {"k": 1}
        assert sorted(os.listdir(tmp_path)) == ["bot_state.json"]

    async def test_require_mount_probes_that_the_mount_is_writable(
        self, tmp_path, mocker
    ):
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        probe = mocker.spy(persistence.tempfile, "mkstemp")
        store = JsonPersistence(tmp_path / "bot_state.json", require_mount=True)

        assert await store.get_bot_data() == {}

        probe.assert_called_once()
        assert probe.call_args.kwargs["dir"] == os.path.dirname(store.filepath)
        assert os.listdir(tmp_path) == []

    async def test_no_write_probe_without_require_mount(self, tmp_path, mocker):
        probe = mocker.spy(persistence.tempfile, "mkstemp")

        assert await JsonPersistence(tmp_path / "bot_state.json").get_bot_data() == {}

        probe.assert_not_called()

    async def test_require_mount_probe_that_cannot_be_removed_is_fatal(
        self, tmp_path, mocker
    ):
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)
        real_unlink = os.unlink

        def refuse_probe(target, *args, **kwargs):
            if os.fspath(target).endswith(".tmp"):
                raise PermissionError(errno.EACCES, "x")
            return real_unlink(target, *args, **kwargs)

        mocker.patch.object(persistence.os, "unlink", side_effect=refuse_probe)
        store = JsonPersistence(path, require_mount=True)

        with pytest.raises(
            PersistenceLoadError,
            match="^state directory does not allow removing files: PermissionError$",
        ):
            await store.get_bot_data()

        assert path.read_bytes() == VALID
        assert not store._loaded
        mocker.stopall()
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        assert await JsonPersistence(path, require_mount=True).get_bot_data() == {
            "k": 1
        }
        assert sorted(os.listdir(tmp_path)) == ["bot_state.json"]

    @pytest.mark.parametrize(
        ("code", "kind"),
        [(errno.EROFS, "OSError"), (errno.EACCES, "PermissionError")],
        ids=["read-only", "denied"],
    )
    async def test_require_mount_read_only_is_fatal(self, tmp_path, mocker, code, kind):
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        mocker.patch.object(
            persistence.tempfile, "mkstemp", side_effect=OSError(code, "x")
        )
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)
        store = JsonPersistence(path, require_mount=True)

        with pytest.raises(
            PersistenceLoadError, match=f"^state directory is not writable: {kind}$"
        ):
            await store.get_bot_data()

        assert path.read_bytes() == VALID
        assert sorted(os.listdir(tmp_path)) == ["bot_state.json"]
        assert not store._loaded

    @pytest.mark.skipif(
        os.name == "nt" or os.geteuid() == 0, reason="POSIX modes as non-root"
    )
    async def test_require_mount_unwritable_directory_is_fatal(self, tmp_path, mocker):
        mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        directory = tmp_path / "data"
        directory.mkdir()
        os.chmod(directory, 0o555)
        try:
            with pytest.raises(
                PersistenceLoadError, match="^state directory is not writable"
            ):
                await JsonPersistence(
                    directory / "bot_state.json", require_mount=True
                ).get_bot_data()
        finally:
            os.chmod(directory, 0o755)
        assert os.listdir(directory) == []

    @pytest.mark.parametrize("failure", ["permission", "isdir", "oserror"])
    async def test_unreadable_file_is_fatal(self, tmp_path, mocker, failure):
        path = tmp_path / "bot_state.json"
        if failure == "isdir":
            path.mkdir()
        else:
            path.write_bytes(VALID)
            error = PermissionError() if failure == "permission" else OSError(5, "x")
            mocker.patch.object(persistence, "_read_state_file", side_effect=error)
        before = sorted(os.listdir(tmp_path))

        with pytest.raises(PersistenceLoadError):
            await JsonPersistence(path).get_bot_data()

        assert sorted(os.listdir(tmp_path)) == before

    @pytest.mark.parametrize(
        ("data", "reason"),
        [
            (b"\xff\xfe{", "utf8"),
            (b"{", "json"),
            (b"", "json"),
            (b"[]", "schema"),
            (b'{"bot_data":{},"chat_data":{},"user_data":{}}', "schema"),
            (b'{"schema_version":"1"' + SECTIONS.encode(), "schema"),
            (b'{"schema_version":true' + SECTIONS.encode(), "schema"),
            (b'{"schema_version":0' + SECTIONS.encode(), "schema"),
            (
                b'{"schema_version":1,"bot_data":{},"chat_data":[],"user_data":{}}',
                "schema",
            ),
            (b'{"schema_version":1,"bot_data":{"x":NaN}}', "nan"),
            (b'{"schema_version":1,"bot_data":{"x":Infinity}}', "nan"),
            (b'{"schema_version":1,"bot_data":{"x":-Infinity}}', "nan"),
            (b'{"schema_version":1,"bot_data":{"x":1e400}}', "nan"),
            (b"[" * 100_000 + b"]" * 100_000, "depth"),
        ],
        ids=[
            "invalid_utf8",
            "invalid_json",
            "empty",
            "top_level_list",
            "schema_missing",
            "schema_str",
            "schema_bool",
            "schema_zero",
            "section_list",
            "nan",
            "infinity",
            "neg_infinity",
            "huge_float",
            "deep_nesting",
        ],
    )
    async def test_corrupt_file_is_quarantined(self, tmp_path, mocker, data, reason):
        path = tmp_path / "bot_state.json"
        path.write_bytes(data)
        logger = mocker.patch.object(persistence, "logger")
        store = JsonPersistence(path)

        assert await store.get_bot_data() == {}
        assert await store.get_chat_data() == {}
        assert await store.get_user_data() == {}

        quarantined = _corrupt_files(tmp_path)
        assert len(quarantined) == 1
        assert quarantined[0].read_bytes() == data
        assert not path.exists()
        logger.error.assert_called_once()
        message = logger.error.call_args.args[0]
        assert quarantined[0].name in message and f"({reason})" in message
        if data:
            assert data.decode("latin-1") not in message

    async def test_quarantine_names_are_unique(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        fixed = datetime.datetime(2026, 12, 14, 0, 0, 0, tzinfo=datetime.timezone.utc)
        mocker.patch.object(persistence, "_utcnow", return_value=fixed)

        for _ in range(2):
            path.write_bytes(b"{")
            assert await JsonPersistence(path).get_bot_data() == {}

        names = [p.name for p in _corrupt_files(tmp_path)]
        assert len(names) == 2
        assert all(
            n.startswith("bot_state.json.corrupt.20261214T000000Z-") for n in names
        )

    @pytest.mark.parametrize("stage", ["copy", "unlink"])
    async def test_quarantine_failure_is_fatal(self, tmp_path, mocker, stage):
        path = tmp_path / "bot_state.json"
        path.write_bytes(b"{")
        store = JsonPersistence(path)
        if stage == "copy":
            _fail_backup_open(mocker, errno.EACCES)
        else:
            real_unlink = os.unlink

            def unlink(target, *args, **kwargs):
                if os.fspath(target) == store.filepath:
                    raise OSError(13, "x")
                real_unlink(target, *args, **kwargs)

            mocker.patch.object(persistence.os, "unlink", side_effect=unlink)

        with pytest.raises(PersistenceLoadError):
            await store.get_bot_data()

        mocker.stopall()
        assert path.read_bytes() == b"{"
        assert _corrupt_files(tmp_path) == []

    @pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
    async def test_quarantine_copy_is_private(self, tmp_path):
        path = tmp_path / "bot_state.json"
        path.write_bytes(b"{")
        os.chmod(path, 0o644)

        assert await JsonPersistence(path).get_bot_data() == {}

        quarantined = _corrupt_files(tmp_path)
        assert len(quarantined) == 1 and quarantined[0].read_bytes() == b"{"
        assert quarantined[0].stat().st_mode & 0o777 == 0o600
        assert not path.exists()

    async def test_quarantine_refuses_symlink(self, tmp_path):
        target = tmp_path / "elsewhere.json"
        target.write_bytes(b"{")
        path = tmp_path / "bot_state.json"
        try:
            os.symlink(target, path)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available")

        with pytest.raises(PersistenceLoadError):
            await JsonPersistence(path).get_bot_data()

        assert path.is_symlink() and target.read_bytes() == b"{"
        assert _corrupt_files(tmp_path) == []

    async def test_symlink_to_valid_state_is_refused(self, tmp_path):
        target = tmp_path / "elsewhere.json"
        target.write_bytes(VALID)
        path = tmp_path / "bot_state.json"
        _symlink_or_skip(target, path)
        store = JsonPersistence(path)

        with pytest.raises(
            PersistenceLoadError, match="^state file is not a regular file$"
        ):
            await store.get_bot_data()

        assert path.is_symlink() and target.read_bytes() == VALID
        assert _corrupt_files(tmp_path) == []
        assert not store._loaded

    async def test_dangling_symlink_is_refused(self, tmp_path):
        missing = tmp_path / "missing.json"
        path = tmp_path / "bot_state.json"
        _symlink_or_skip(missing, path)

        with pytest.raises(
            PersistenceLoadError, match="^state file is not a regular file$"
        ):
            await JsonPersistence(path).get_bot_data()

        assert path.is_symlink() and not missing.exists()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
    async def test_fifo_is_refused_without_blocking(self, tmp_path):
        path = tmp_path / "bot_state.json"
        os.mkfifo(path)

        with pytest.raises(
            PersistenceLoadError, match="^state file is not a regular file$"
        ):
            await asyncio.wait_for(JsonPersistence(path).get_bot_data(), 5)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs os.mkfifo")
    async def test_fifo_swapped_in_after_lstat_is_refused(self, tmp_path, mocker):
        regular = tmp_path / "regular.json"
        regular.write_bytes(VALID)
        path = tmp_path / "bot_state.json"
        os.mkfifo(path)
        real_lstat = os.lstat
        mocker.patch.object(
            persistence.os,
            "lstat",
            side_effect=lambda p: real_lstat(
                regular if os.fspath(p) == str(path) else p
            ),
        )

        with pytest.raises(
            PersistenceLoadError, match="^state file is not a regular file$"
        ):
            await asyncio.wait_for(JsonPersistence(path).get_bot_data(), 5)

    @pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs O_NOFOLLOW")
    async def test_symlink_swapped_in_after_lstat_is_refused(self, tmp_path, mocker):
        target = tmp_path / "elsewhere.json"
        target.write_bytes(VALID)
        path = tmp_path / "bot_state.json"
        _symlink_or_skip(target, path)
        real_lstat = os.lstat
        mocker.patch.object(
            persistence.os,
            "lstat",
            side_effect=lambda p: real_lstat(
                target if os.fspath(p) == str(path) else p
            ),
        )

        with pytest.raises(PersistenceLoadError, match="^state file unreadable"):
            await JsonPersistence(path).get_bot_data()

        assert path.is_symlink() and target.read_bytes() == VALID

    @staticmethod
    def _swap_before_open(mocker, store, swap):
        real_open = os.open
        swapped = []

        def swap_then_open(target, flags, *args, **kwargs):
            if os.fspath(target) == store.filepath and not swapped:
                swapped.append(True)
                swap()
            return real_open(target, flags, *args, **kwargs)

        mocker.patch.object(persistence.os, "open", side_effect=swap_then_open)
        return swapped

    async def test_file_swapped_between_lstat_and_open_is_refused(
        self, tmp_path, mocker
    ):
        path = tmp_path / "bot_state.json"
        path.write_bytes(b"{")
        other = tmp_path / "other.json"
        other.write_bytes(VALID)
        store = JsonPersistence(path)
        swapped = self._swap_before_open(mocker, store, lambda: os.replace(other, path))

        with pytest.raises(
            PersistenceLoadError, match="^state file changed while being opened$"
        ):
            await store.get_bot_data()

        assert swapped == [True]
        assert path.read_bytes() == VALID
        assert _corrupt_files(tmp_path) == []
        assert not store._loaded

    async def test_symlink_swapped_in_without_o_nofollow_is_refused(
        self, tmp_path, mocker
    ):
        # Windows has no O_NOFOLLOW, so the open follows a symlink swapped in
        # after the lstat; the identity check is what refuses it.
        target = tmp_path / "elsewhere.json"
        target.write_bytes(VALID)
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)
        link = tmp_path / "link.json"
        _symlink_or_skip(target, link)
        mocker.patch.object(
            persistence,
            "_READ_FLAGS",
            persistence._READ_FLAGS & ~getattr(os, "O_NOFOLLOW", 0),
        )
        store = JsonPersistence(path)
        swapped = self._swap_before_open(mocker, store, lambda: os.replace(link, path))

        with pytest.raises(
            PersistenceLoadError, match="^state file changed while being opened$"
        ):
            await store.get_bot_data()

        assert swapped == [True]
        assert path.is_symlink() and target.read_bytes() == VALID
        assert not store._loaded

    async def test_quarantine_keeps_a_file_replaced_before_unlink(
        self, tmp_path, mocker
    ):
        path = tmp_path / "bot_state.json"
        path.write_bytes(b"{")
        real_backup = JsonPersistence._write_backup

        def backup_then_replace(store, data):
            target = real_backup(store, data)
            fresh = tmp_path / "fresh.json"
            fresh.write_bytes(VALID)
            os.replace(fresh, path)
            return target

        mocker.patch.object(JsonPersistence, "_write_backup", backup_then_replace)
        logger = mocker.patch.object(persistence, "logger")
        store = JsonPersistence(path)

        with pytest.raises(
            PersistenceLoadError, match="^state file changed while being quarantined$"
        ):
            await store.get_bot_data()

        assert path.read_bytes() == VALID
        assert _corrupt_files(tmp_path) == []
        logger.warning.assert_called_once()
        assert "left in place" in logger.warning.call_args.args[0]
        logger.error.assert_not_called()
        mocker.stopall()
        assert await JsonPersistence(path).get_bot_data() == {"k": 1}

    async def test_oversize_file_is_fatal_and_untouched(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID + b" ")
        mocker.patch.object(persistence, "MAX_STATE_FILE_BYTES", len(VALID))
        before = sorted(os.listdir(tmp_path))

        with pytest.raises(PersistenceLoadError, match="larger than"):
            await JsonPersistence(path).get_bot_data()

        assert path.read_bytes() == VALID + b" "
        assert sorted(os.listdir(tmp_path)) == before
        path.write_bytes(VALID)
        assert await JsonPersistence(path).get_bot_data() == {"k": 1}

    async def test_loaded_state_logs_counts(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        _write_state(
            path,
            _envelope(
                bot_data={"a": 1, "b": 2},
                chat_data={"5": {"x": 1}},
                user_data={"7": {"y": 1}, "8": {"z": 1}},
            ),
        )
        logger = mocker.patch.object(persistence, "logger")

        await JsonPersistence(path).get_bot_data()

        logger.info.assert_any_call(
            "Loaded bot state (bot_data_keys=2, chats=1, users=2)"
        )

    async def test_unknown_top_level_key_is_not_logged(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        data = json.dumps(_envelope(secret_name=1)).encode("ascii")
        path.write_bytes(data)
        logger = mocker.patch.object(persistence, "logger")

        await JsonPersistence(path).get_bot_data()

        assert "secret_name" not in _logged(logger.warning)
        assert "<unknown_key>" in _logged(logger.warning)
        assert [p.read_bytes() for p in _corrupt_files(tmp_path)] == [data]

    @pytest.mark.parametrize(
        "cache",
        [
            {"last_update": None, "events": [], "extra": 1},
            {"last_update": None, "events": [{"event_id": "1", "secret": "x"}]},
            {"last_update": None, "events": [{"event_id": "1", "title": 5}]},
            {"last_update": 5, "events": []},
            {"last_update": "nope", "events": []},
        ],
        ids=["cache_key", "event_key", "event_field", "update_type", "update_text"],
    )
    async def test_lossy_cache_decode_keeps_a_copy(self, tmp_path, mocker, cache):
        path = tmp_path / "bot_state.json"
        data = json.dumps(_envelope(chat_data={"5": {"cache": cache}})).encode()
        path.write_bytes(data)
        logger = mocker.patch.object(persistence, "logger")
        store = JsonPersistence(path)

        loaded = (await store.get_chat_data())[5]["cache"]

        assert isinstance(loaded, Cache)
        copies = _corrupt_files(tmp_path)
        assert [p.read_bytes() for p in copies] == [data]
        text = _logged(logger.warning)
        assert "Dropped invalid cache fields at chat_data/<id>/cache" in text
        assert "secret" not in text and "nope" not in text
        assert path.read_bytes() == data
        await store.flush()
        stored = _read_state(path)["chat_data"]["5"]["cache"]
        assert set(stored) == {"last_update", "events"}
        assert all(list(event) == list(EVENT_FIELDS) for event in stored["events"])

    async def test_newer_schema_is_fatal_and_untouched(self, tmp_path):
        path = tmp_path / "bot_state.json"
        data = b'{"schema_version":2' + SECTIONS.encode()
        path.write_bytes(data)

        with pytest.raises(
            PersistenceLoadError, match="^state schema 2 is newer than supported 1$"
        ):
            await JsonPersistence(path).get_bot_data()

        assert path.read_bytes() == data
        assert _corrupt_files(tmp_path) == []

    @pytest.mark.parametrize(
        ("sections", "cleaned", "where", "type_name"),
        [
            (
                {"bot_data": {"update_timers": [], "keep": 1}},
                {"bot_data": {"keep": 1}},
                "bot_data/update_timers",
                "list",
            ),
            (
                {"chat_data": {"5": {"pending_onboarding": "x", "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/pending_onboarding",
                "str",
            ),
            (
                {"chat_data": {"5": {"known_members": {"alice": 3, "bob": {}}}}},
                {"chat_data": {"5": {"known_members": {"bob": {}}}}},
                "chat_data/<id>/known_members/<key>",
                "int",
            ),
            (
                {"chat_data": {"5": {"cache": {"events": {}}, "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/cache",
                "dict",
            ),
            (
                {"chat_data": {"5": {"cache": [], "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/cache",
                "list",
            ),
            (
                {"bot_data": {"update_timers": {"5": "false", "6": True}}},
                {"bot_data": {"update_timers": {"6": True}}},
                "bot_data/update_timers/<id>",
                "str",
            ),
            (
                {"chat_data": {"5": {"announcement_id": "9", "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/announcement_id",
                "str",
            ),
            (
                {"chat_data": {"5": {"announcement_id": True, "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/announcement_id",
                "bool",
            ),
            (
                {"chat_data": {"5": {"last_announcement_update": "x", "keep": 1}}},
                {"chat_data": {"5": {"keep": 1}}},
                "chat_data/<id>/last_announcement_update",
                "str",
            ),
        ],
        ids=[
            "update_timers_list",
            "pending_string",
            "known_member_int",
            "events_object",
            "cache_list",
            "timer_string",
            "announcement_id_string",
            "announcement_id_bool",
            "last_update_string",
        ],
    )
    async def test_wrong_container_types_degrade(
        self, tmp_path, mocker, sections, cleaned, where, type_name
    ):
        path = tmp_path / "bot_state.json"
        data = json.dumps(_envelope(**sections)).encode("ascii")
        path.write_bytes(data)
        logger = mocker.patch.object(persistence, "logger")
        store = JsonPersistence(path)

        await store.get_bot_data()

        messages = [call.args[0] for call in logger.warning.call_args_list]
        dropped = [m for m in messages if m.startswith("Dropped")]
        assert len(dropped) == 1
        assert where in dropped[0] and dropped[0].endswith(f": {type_name}")
        copies = _corrupt_files(tmp_path)
        assert len(copies) == 1 and copies[0].read_bytes() == data
        assert any(copies[0].name in m for m in messages)
        assert path.read_bytes() == data
        await store.flush()
        assert _read_state(path) == _envelope(**cleaned)

    async def test_decode_drop_copy_failure_is_fatal(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        data = json.dumps(_envelope(bot_data={"update_timers": []})).encode("ascii")
        path.write_bytes(data)
        _fail_backup_open(mocker, errno.ENOSPC)

        with pytest.raises(PersistenceLoadError):
            await JsonPersistence(path).get_bot_data()

        assert path.read_bytes() == data
        assert _corrupt_files(tmp_path) == []

    async def test_stale_temp_cleanup(self, tmp_path, mocker):
        stale = tmp_path / ".bot_state.json.ab_c9.tmp"
        kept = [
            "bot_state.json.corrupt.20261214T000000Z-0123abcd",
            "other.tmp",
            ".bot_state.json.x.y.tmp",
        ]
        for name in [stale.name, *kept]:
            (tmp_path / name).write_bytes(b"x")
        logger = mocker.patch.object(persistence, "logger")

        assert await JsonPersistence(tmp_path / "bot_state.json").get_bot_data() == {}

        assert sorted(os.listdir(tmp_path)) == sorted(kept)
        assert any(
            "1" in str(call.args[0]) and "temp" in str(call.args[0])
            for call in logger.info.call_args_list
        )


def _temps(directory) -> list:
    return [p.name for p in directory.iterdir() if p.name.endswith(".tmp")]


async def _loaded_store(path, data=None) -> JsonPersistence:
    store = JsonPersistence(path)
    if data is None:
        await store.get_bot_data()
    else:
        await store.update_bot_data(data)
    return store


def _counting(store, fail_on=()):
    real_write = store._write_atomic
    calls = []

    def write(payload):
        calls.append(payload)
        if len(calls) in fail_on:
            raise OSError(5, "x")
        real_write(payload)

    store._write_atomic = write
    return calls


class _FailingWriter:
    def __init__(self, fh):
        self._fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._fh.close()

    def write(self, payload):
        raise OSError(28, "x")


class TestCommit:
    async def test_concurrent_updates_are_serialised_and_coalesced(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path)
        calls = _counting(store)

        await asyncio.gather(
            store.update_bot_data({"k": 1}),
            store.update_chat_data(1, {"a": 1}),
            store.update_chat_data(2, {"b": 2}),
            store.update_chat_data(3, {"c": 3}),
        )

        assert len(calls) <= 1
        document = _read_state(path)
        assert document["bot_data"] == {"k": 1}
        assert document["chat_data"] == {"1": {"a": 1}, "2": {"b": 2}, "3": {"c": 3}}
        assert _temps(tmp_path) == []

    async def test_unchanged_payload_skips_write(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path)
        calls = _counting(store)

        await store.update_bot_data({"k": 1})
        await store.update_bot_data({"k": 1})

        assert len(calls) == 1
        assert store.last_commit_failed is False

    async def test_write_failure_keeps_dirty_and_retries(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        before = path.read_bytes()
        calls = _counting(store, fail_on=(1,))
        fake_time = mocker.patch.object(persistence, "time")
        logger = mocker.patch.object(persistence, "logger")
        fake_time.monotonic.return_value = 1000.0

        with pytest.raises(OSError):
            await store.update_bot_data({"k": 1})

        assert path.read_bytes() == before
        assert store.last_commit_failed is True
        logger.error.assert_called_once_with("State write failed: OSError")
        fake_time.monotonic.return_value = 1004.0
        await store.update_bot_data({"k": 1})
        assert len(calls) == 1 and path.read_bytes() == before
        fake_time.monotonic.return_value = 1006.0
        await store.update_bot_data({"k": 1})
        assert len(calls) == 2
        assert _read_state(path)["bot_data"] == {"k": 1}
        assert store.last_commit_failed is False

    async def test_flush_failure_is_recorded_not_raised(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        _counting(store, fail_on=(1,))
        logger = mocker.patch.object(persistence, "logger")
        store._tree["bot_data"]["k"] = 1
        store._version += 1

        await store.flush()

        assert store.last_commit_failed is True
        logger.error.assert_called_once()
        assert "Final state write failed" in logger.error.call_args.args[0]

    async def test_flush_failure_does_not_break_application_shutdown(
        self, tmp_path, mocker
    ):
        path = tmp_path / "bot_state.json"
        logger = mocker.patch.object(persistence, "logger")
        failing = mocker.patch.object(
            JsonPersistence, "_write_atomic", side_effect=OSError(5, "x")
        )
        async with running_app(path) as app:
            app.bot_data["k"] = 1

        assert app.persistence.last_commit_failed is True
        assert failing.call_count == 2
        assert any(
            "Final state write failed" in call.args[0]
            for call in logger.error.call_args_list
        )
        assert not path.exists()

    async def test_flush_ignores_retry_window(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        calls = _counting(store, fail_on=(1,))
        fake_time = mocker.patch.object(persistence, "time")
        fake_time.monotonic.return_value = 1000.0
        with pytest.raises(OSError):
            await store.update_bot_data({"k": 1})
        fake_time.monotonic.return_value = 1001.0

        await store.flush()

        assert len(calls) == 2
        assert _read_state(path)["bot_data"] == {"k": 1}
        assert store.last_commit_failed is False

    async def test_save_now_ignores_retry_window(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        calls = _counting(store, fail_on=(1,))
        fake_time = mocker.patch.object(persistence, "time")
        logger = mocker.patch.object(persistence, "logger")
        fake_time.monotonic.return_value = 1000.0
        with pytest.raises(OSError):
            await store.update_bot_data({"k": 1})
        fake_time.monotonic.return_value = 1001.0
        await store.update_bot_data({"k": 2})
        assert len(calls) == 1

        assert await store.save_now() is True

        assert len(calls) == 2
        assert _read_state(path)["bot_data"] == {"k": 2}
        assert store.last_commit_failed is False
        assert not any(
            "Final state write failed" in call.args[0]
            for call in logger.error.call_args_list
        )

    async def test_save_now_reports_a_failed_write(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        before = path.read_bytes()
        calls = _counting(store, fail_on=(1, 2))
        logger = mocker.patch.object(persistence, "logger")
        store._tree["bot_data"]["k"] = 1
        store._version += 1

        assert await store.save_now() is False

        assert len(calls) == 1
        assert path.read_bytes() == before
        assert store.last_commit_failed is True
        logger.error.assert_called_once_with("State write failed: OSError")
        assert await store.save_now() is False
        assert len(calls) == 2

    async def test_save_now_without_changes_is_true_and_writes_nothing(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        calls = _counting(store)

        assert await store.save_now() is True

        assert calls == []

    async def test_save_now_waits_for_a_write_in_flight(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        real_write = store._write_atomic
        started = threading.Event()
        release = threading.Event()

        def gated(payload):
            started.set()
            assert release.wait(5)
            real_write(payload)

        store._write_atomic = gated
        update = asyncio.create_task(store.update_bot_data({"k": 1}))
        assert await asyncio.to_thread(started.wait, 5)
        save = asyncio.create_task(store.save_now())
        await asyncio.sleep(0.05)
        assert not save.done()
        release.set()

        assert await save is True
        await update
        assert _read_state(path)["bot_data"] == {"k": 1}

    @pytest.mark.parametrize("stage", ["write", "fsync", "replace"])
    def test_atomic_write_cleans_temp_on_error(self, tmp_path, mocker, stage):
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)
        store = JsonPersistence(path)
        if stage == "write":
            real_fdopen = os.fdopen
            mocker.patch.object(
                persistence.os,
                "fdopen",
                side_effect=lambda fd, mode: _FailingWriter(real_fdopen(fd, mode)),
            )
        else:
            mocker.patch.object(persistence.os, stage, side_effect=OSError(5, "x"))

        with pytest.raises(OSError):
            store._write_atomic(b'{"schema_version":1}')

        mocker.stopall()
        assert _temps(tmp_path) == []
        assert path.read_bytes() == VALID

    async def test_write_requires_the_mount(self, tmp_path, mocker):
        ismount = mocker.patch.object(persistence.os.path, "ismount", return_value=True)
        path = tmp_path / "bot_state.json"
        path.write_bytes(VALID)
        store = JsonPersistence(path, require_mount=True)
        await store.get_bot_data()
        ismount.return_value = False
        logger = mocker.patch.object(persistence, "logger")

        with pytest.raises(OSError):
            await store.update_bot_data({"k": 2})

        assert path.read_bytes() == VALID and _temps(tmp_path) == []
        assert store.last_commit_failed is True
        logger.error.assert_called_once_with("State write failed: StateNotMountedError")
        ismount.return_value = True
        await store.flush()
        assert _read_state(path)["bot_data"] == {"k": 2}

    async def test_oversize_state_is_not_written(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": 0})
        before = path.read_bytes()
        mocker.patch.object(persistence, "MAX_STATE_FILE_BYTES", len(before))

        with pytest.raises(OSError):
            await store.update_bot_data({"k": "x" * 10})

        assert path.read_bytes() == before
        assert store.last_commit_failed is True

    async def test_failed_write_forgets_the_last_payload(self, tmp_path):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path, {"k": "A"})
        real_write = store._write_atomic

        def partial(payload):
            real_write(payload)
            raise OSError(5, "x")

        store._write_atomic = partial
        with pytest.raises(OSError):
            await store.update_bot_data({"k": "B"})
        assert _read_state(path)["bot_data"] == {"k": "B"}
        store._write_atomic = real_write

        await store.update_bot_data({"k": "A"})
        await store.flush()

        assert _read_state(path)["bot_data"] == {"k": "A"}
        assert store.last_commit_failed is False

    @pytest.mark.skipif(os.name == "nt", reason="directory fsync is POSIX only")
    @pytest.mark.parametrize("stage", ["fsync", "close"])
    async def test_directory_fsync_failure_is_logged_not_raised(
        self, tmp_path, mocker, stage
    ):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path)
        directory = os.path.dirname(store.filepath)
        real_open, real_fsync, real_close = os.open, os.fsync, os.close
        directory_fds, closed = [], []

        def open_(target, *args, **kwargs):
            fd = real_open(target, *args, **kwargs)
            if os.fspath(target) == directory:
                directory_fds.append(fd)
            return fd

        def fsync(fd):
            if stage == "fsync" and fd in directory_fds:
                raise OSError(5, "x")
            real_fsync(fd)

        def close(fd):
            real_close(fd)
            if fd in directory_fds:
                closed.append(fd)
                if stage == "close":
                    raise OSError(5, "x")

        mocker.patch.object(persistence.os, "open", side_effect=open_)
        mocker.patch.object(persistence.os, "fsync", side_effect=fsync)
        mocker.patch.object(persistence.os, "close", side_effect=close)
        logger = mocker.patch.object(persistence, "logger")

        await store.update_bot_data({"k": 1})

        mocker.stopall()
        assert _read_state(path)["bot_data"] == {"k": 1}
        assert store.last_commit_failed is False
        logger.error.assert_not_called()
        logger.warning.assert_called_once()
        assert "OSError" in logger.warning.call_args.args[0]
        assert len(directory_fds) == 1 and closed == directory_fds

    async def test_directory_fsync_skipped_on_windows(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = await _loaded_store(path)
        mocker.patch.object(persistence.os, "name", "nt")
        opened = mocker.spy(persistence.os, "open")

        store._write_atomic(b'{"schema_version":1}')

        mocker.stopall()
        assert path.read_bytes() == b'{"schema_version":1}'
        assert all(call.args[0] != str(tmp_path) for call in opened.call_args_list)

    @pytest.mark.parametrize(
        "error",
        [PermissionError(13, "x"), OSError(errno.EBUSY, "x")],
        ids=["permission", "ebusy"],
    )
    def test_replace_retries_permission_error(self, tmp_path, mocker, error):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        real_replace = os.replace
        attempts = []

        def replace(source, target):
            attempts.append(source)
            if len(attempts) <= 2:
                raise error
            real_replace(source, target)

        mocker.patch.object(persistence.os, "replace", side_effect=replace)
        fake_time = mocker.patch.object(persistence, "time")

        store._write_atomic(b"{}")

        assert path.read_bytes() == b"{}"
        assert fake_time.sleep.call_args_list == [mocker.call(0.05)] * 2

    def test_replace_gives_up_after_five_attempts(self, tmp_path, mocker):
        path = tmp_path / "bot_state.json"
        store = JsonPersistence(path)
        replace = mocker.patch.object(
            persistence.os, "replace", side_effect=PermissionError(13, "x")
        )
        fake_time = mocker.patch.object(persistence, "time")

        with pytest.raises(PermissionError):
            store._write_atomic(b"{}")

        mocker.stopall()
        assert replace.call_count == 5
        assert fake_time.sleep.call_count == 4
        assert not path.exists() and _temps(tmp_path) == []
