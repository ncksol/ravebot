import asyncio
import contextlib
import datetime
import enum
import json
import os
import subprocess
import sys
import threading
from unittest.mock import AsyncMock, patch

import pytest
from telegram.constants import ChatType
from telegram.ext import ApplicationBuilder, CallbackContext, ExtBot

import persistence
from models import Cache, Event
from persistence import JsonPersistence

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
        assert logger.warning.call_count == 4 * len(bad)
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
        for name, type_name in [
            ("t", "tuple"),
            ("s", "set"),
            ("d", "datetime"),
            ("o", "object"),
            ("n", "float"),
        ]:
            assert f"bot_data/{name}" in text and type_name in text
        for leaked in ("(1, 2)", "{3, 4}", "2026", "nan", "object at"):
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
        assert "chat_data/5" in message and "TypeError" in message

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

        assert store.filepath == os.path.join(str(tmp_path), "bot_state.json")
        assert store.last_commit_failed is False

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
