from __future__ import annotations

import asyncio
import importlib.util
import itertools
import json
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))


def _load_plugin_module():
    name = "csu_dk_plugin_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "main.py", submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeLogger:
    def __init__(self):
        self.lines: list[str] = []

    def log(self, *args, **kwargs):
        self.lines.append(" ".join(str(item) for item in args))

    def warning(self, *args, **kwargs):
        self.lines.append("WARN " + " ".join(str(item) for item in args))

    def error(self, *args, **kwargs):
        self.lines.append("ERROR " + " ".join(str(item) for item in args))


class FakeContext:
    def __init__(self, data_dir: Path):
        self.id = "csu_dk_shiritaibot"
        self.data_dir = data_dir
        self.directory = PLUGIN_DIR
        self.logger = FakeLogger()
        self.locale = json.loads((PLUGIN_DIR / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
        self.sent: list[tuple[str, str]] = []
        self.notified: list[str] = []

    def t(self, key: str, /, **params) -> str:
        text = self.locale.get(key, key)
        return text.format(**params) if params else text

    async def send_message(self, session: str, text: str) -> None:
        self.sent.append((session, text))

    async def notify_owner(self, text: str) -> None:
        self.notified.append(text)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_plugin_module()


@pytest.fixture(scope="session")
def shared_data_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("plugin-data")


@pytest.fixture
def make_plugin(plugin_module, shared_data_dir):
    from shiritaibot.api import PluginSettings

    manifest = json.loads((PLUGIN_DIR / "_conf_schema.json").read_text(encoding="utf-8"))
    defaults = {
        key: value.get("default")
        for key, value in manifest.items()
        if isinstance(value, dict)
    }

    def factory(**overrides):
        settings = dict(defaults)
        settings.update({"auto_checkin": False})
        settings.update(overrides)
        context = FakeContext(shared_data_dir / "plugin-data")
        context.data_dir.mkdir(parents=True, exist_ok=True)
        plugin = plugin_module.CsuDkPlugin(context, PluginSettings(settings))
        store: dict = {}
        plugin.get_kv_data = lambda key, default=None: _value(store.get(key, default))
        plugin.put_kv_data = lambda key, value: _store(store, key, value)
        plugin._test_store = store
        plugin.loaded = None
        return plugin, context

    async def initialize(plugin):
        await plugin.initialize()
        return plugin

    def build(**overrides):
        plugin, context = factory(**overrides)
        asyncio.run(initialize(plugin))
        plugin.loaded = True
        user = plugin._backend._user("owner")
        for account in plugin._backend.db.list_accounts(user["id"]):
            plugin._backend.db.delete_account(user["id"], account["id"])
        return plugin, context

    return build


async def _value(value):
    return value


async def _store(store, key, value):
    store[key] = value


def run(coro):
    return asyncio.run(coro)


async def collect_messages(generator: AsyncGenerator):
    return [item.text async for item in generator]


def insert_account(plugin, username: str, *, enabled: bool = True, status: str = "success",
                   message: str = "打卡成功", run_at: str = "2026-12-05T18:03:00+08:00"):
    backend = plugin._backend
    user = backend._user("owner")
    now = backend.db.now_iso()
    account = backend.db.insert_account(
        {
            "user_id": user["id"],
            "csu_username": username,
            "password_enc": backend.crypto.encrypt_secret("test-password"),
            "enabled": int(enabled),
            "created_at": now,
            "updated_at": now,
            "checkin_start": "18:00",
            "checkin_end": "23:00",
        }
    )
    backend.db.update_account(
        account["id"],
        {"last_run_at": run_at, "last_status": status, "last_message": message},
    )
    backend.db.add_record(
        account["id"],
        run_at,
        "manual" if status != "success" else "schedule",
        status,
        message,
        None,
    )
    return backend.db.get_account(user["id"], account["id"])


def handler_options(module, method_name: str):
    method = module.CsuDkPlugin.__dict__[method_name]
    return method.__dict__.get("__shiritai_handlers__", [])


def tool_handlers(module):
    found = {}
    for name, value in vars(module.CsuDkPlugin).items():
        if not callable(value):
            continue
        for registration in value.__dict__.get("__shiritai_handlers__", []):
            if registration.kind == "llm_tool":
                found[registration.options["name"]] = (name, registration.options)
    return found


def command_handlers(module):
    found = {}
    for name, value in vars(module.CsuDkPlugin).items():
        if not callable(value):
            continue
        for registration in value.__dict__.get("__shiritai_handlers__", []):
            if registration.kind == "command":
                path = registration.options["path"]
                found["/".join(part.primary for part in path)] = name
    return found


@pytest.fixture(scope="session")
def counter():
    return itertools.count().__next__
