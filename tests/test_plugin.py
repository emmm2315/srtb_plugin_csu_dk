from __future__ import annotations

import asyncio
import json

from conftest import (
    PLUGIN_DIR,
    collect_messages,
    command_handlers,
    handler_options,
    insert_account,
    run,
    tool_handlers,
)


def test_manifest_is_valid():
    from shiritaibot.plugin.core.manifest import read_manifest

    entry = read_manifest(PLUGIN_DIR)
    assert entry["error"] == ""
    assert entry["api"] == 2
    assert entry["defaults"]["timezone"] == "Asia/Shanghai"
    assert entry["defaults"]["notify"] == "failures"
    assert entry["settings_schema"]["properties"]["notify"]["enum"] == ["failures", "all", "none"]


def test_locales_have_same_keys():
    zh = json.loads((PLUGIN_DIR / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((PLUGIN_DIR / "locales" / "en.json").read_text(encoding="utf-8"))
    assert set(zh) == set(en)
    assert zh["bindOk"].count("{") == en["bindOk"].count("{") == 3


def test_commands_and_tools(plugin_module):
    commands = command_handlers(plugin_module)
    assert set(commands) == {"csu/bind", "csu/list", "csu/run", "csu/records", "csu/on", "csu/off", "csu/remove"}

    tools = tool_handlers(plugin_module)
    assert set(tools) == {
        "csu_list_accounts",
        "csu_records",
        "csu_run_checkin",
        "csu_set_account_enabled",
        "csu_bind_help",
    }
    assert tools["csu_list_accounts"][1]["risk"] == "safe"
    assert tools["csu_records"][1]["risk"] == "safe"
    assert tools["csu_run_checkin"][1]["risk"] == "normal"
    assert tools["csu_set_account_enabled"][1]["risk"] == "normal"
    assert tools["csu_bind_help"][1]["risk"] == "safe"
    # 绑定涉及密码，刻意不注册成模型工具。
    assert not any("bind" in name and name != "csu_bind_help" for name in tools)


def test_tool_schemas(plugin_module):
    from shiritaibot.api.hook import tool_spec

    tools = tool_handlers(plugin_module)
    for name, (method_name, _options) in tools.items():
        method = getattr(plugin_module.CsuDkPlugin, method_name)
        description, schema = tool_spec(method, None, None)
        assert description
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        if name == "csu_records":
            assert set(schema["properties"]) == {"account_id", "limit"}
            assert schema["required"] == []
        if name == "csu_set_account_enabled":
            assert schema["required"] == ["account_id", "enabled"]


def test_identity_mapping(plugin_module):
    plugin = object.__new__(plugin_module.CsuDkPlugin)
    assert plugin._identity(True, "private:qq:1", "1") == "owner"
    assert plugin._identity(False, "private:qq:1", "1") == "qq:1"
    assert plugin._identity(False, "group:qq:99", "1") == "qq:1"
    assert plugin._identity(False, "web:abc", "owner") == "web:owner"
    assert plugin._identity(False, "", "42") == "web:42"


def test_list_bind_validate_and_remove(make_plugin):
    from shiritaibot.api import MessageEvent

    plugin, context = make_plugin()
    event = MessageEvent(session="private:qq:10001", text="/csu list", sender_id="10001", is_owner=True)

    messages = run(collect_messages(plugin.list_accounts(event)))
    assert "还没有绑定" in messages[0]

    messages = run(collect_messages(plugin.bind(event, "20230001", "")))
    assert "密码不能为空" in messages[0]

    account = insert_account(plugin, "20230001")
    messages = run(collect_messages(plugin.list_accounts(event)))
    assert "2023****0001" in messages[0]
    assert "成功" in messages[0]
    assert context.sent == []

    messages = run(collect_messages(plugin.records(event)))
    assert "最近打卡记录" in messages[0]

    messages = run(collect_messages(plugin.disable(event, account["id"])))
    assert "已停用" in messages[0]
    assert plugin._backend.list_accounts("owner")[0]["enabled"] is False

    messages = run(collect_messages(plugin.enable(event, account["id"])))
    assert "已启用" in messages[0]

    messages = run(collect_messages(plugin.remove(event, account["id"])))
    assert "已删除" in messages[0]
    assert plugin._backend.list_accounts("owner") == []


def test_commands_require_private_chat(make_plugin):
    from shiritaibot.api import MessageEvent

    plugin, _context = make_plugin()
    group_event = MessageEvent(
        session="group:qq:99", text="/csu list", sender_id="10001", group_id="99", is_owner=True
    )
    messages = run(collect_messages(plugin.list_accounts(group_event)))
    assert "私聊" in messages[0]


def test_non_owner_is_rejected_when_disabled(make_plugin):
    from shiritaibot.api import MessageEvent

    plugin, _context = make_plugin()
    guest = MessageEvent(session="private:qq:20002", text="/csu list", sender_id="20002")
    messages = run(collect_messages(plugin.list_accounts(guest)))
    assert "仅供主人" in messages[0]


def test_tools_and_manual_checkin(make_plugin, monkeypatch):
    from shiritaibot.api import ToolContext

    plugin, _context = make_plugin()
    account = insert_account(plugin, "20230002", status="failed", message="网络错误")
    ctx = ToolContext(session="private:qq:10001", actor="10001", owner=True)

    listed = run(plugin.list_tool(ctx))
    assert listed["ok"] is True
    assert listed["accounts"][0]["tail"] == "0002"

    records = run(plugin.records_tool(ctx))
    assert records["ok"] is True

    def fake_checkin(account_row, trigger):
        return {"status": "success", "message": "打卡成功", "dksj": "18:03"}

    monkeypatch.setattr(plugin._backend.checkin, "run_checkin", fake_checkin)
    result = run(plugin.run_tool(ctx, account["id"]))
    assert result["ok"] is True
    assert result["results"][0]["status"] == "success"
    assert result["results"][0]["message"] == "打卡成功"

    toggled = run(plugin.enable_tool(ctx, account["id"], False))
    assert toggled["ok"] is True
    assert toggled["account"]["enabled"] is False


def test_guest_tool_is_rejected(make_plugin):
    from shiritaibot.api import ToolContext

    plugin, _context = make_plugin()
    ctx = ToolContext(session="private:qq:20002", actor="20002", owner=False)
    result = run(plugin.list_tool(ctx))
    assert result["ok"] is False
    assert "仅供主人" in result["error"]

    group_ctx = ToolContext(session="group:qq:99", actor="10001", group=True, owner=True)
    group_result = run(plugin.list_tool(group_ctx))
    assert group_result["ok"] is False
    assert "私聊" in group_result["error"]


def test_backend_run_isolated_from_network(make_plugin, monkeypatch):
    plugin, _context = make_plugin()
    account = insert_account(plugin, "20230003")

    monkeypatch.setattr(
        plugin._backend.checkin,
        "run_checkin",
        lambda row, trigger: {"status": "skipped", "message": "今日已打卡", "dksj": "12:00"},
    )
    results = plugin._backend.run("owner", account["id"])
    assert results[0]["status"] == "skipped"
    assert results[0]["status_label"] == "今日已打卡"
    assert results[0]["username"] == "20230003"


def test_backend_tick_uses_scheduler(make_plugin, monkeypatch):
    plugin, _context = make_plugin()
    insert_account(plugin, "20230004")
    raw = plugin._backend.db.list_accounts(plugin._backend._user("owner")["id"])[0]
    seen = []

    monkeypatch.setattr(
        plugin._backend.scheduler,
        "run_verifications",
        lambda: [(raw, {"status": "success", "message": "复核成功"})],
    )
    monkeypatch.setattr(plugin._backend.scheduler, "run_batch", lambda trigger: seen.append(trigger) or [])
    monkeypatch.setattr(plugin._backend.scheduler, "refresh_logins", lambda: [])
    results = plugin._backend.tick()
    assert len(results) == 1
    assert results[0][1]["status"] == "success"


def test_publish_notifies_bound_session(make_plugin, monkeypatch):
    plugin, context = make_plugin()
    account = insert_account(plugin, "20230005")
    plugin._sessions["owner"] = "private:qq:10001"
    monkeypatch.setattr(plugin._backend, "identity_for_user_id", lambda user_id: "owner")

    run(plugin._publish([(account, {"status": "failed", "message": "密码过期", "dksj": None})]))
    assert context.sent
    assert "密码过期" in context.sent[0][1]

    context.sent.clear()
    run(plugin._publish([(account, {"status": "success", "message": "ok", "dksj": "18:03"})]))
    assert context.sent == []


def test_publish_all_policy(make_plugin, monkeypatch):
    plugin, context = make_plugin(notify="all")
    account = insert_account(plugin, "20230006")
    plugin._sessions["owner"] = "private:qq:10001"
    monkeypatch.setattr(plugin._backend, "identity_for_user_id", lambda user_id: "owner")

    run(plugin._publish([(account, {"status": "success", "message": "ok", "dksj": "18:03"})]))
    assert context.sent
    assert "自动打卡成功" in context.sent[0][1]


def test_bind_rejects_missing_password(make_plugin):
    from shiritaibot.api import MessageEvent

    plugin, _context = make_plugin()
    event = MessageEvent(session="private:qq:10001", text="/csu bind 20230007", sender_id="10001", is_owner=True)
    messages = run(collect_messages(plugin.bind(event, "20230007", "")))
    assert "密码不能为空" in messages[0]


def test_real_collect_and_argument_binding(plugin_module, make_plugin, counter):
    from shiritaibot.plugin.core.hooks import bind_arguments, collect, usage

    plugin, _context = make_plugin()
    handlers = collect("csu_dk", plugin, counter)
    commands = {"/".join(part.primary for part in h.path): h for h in handlers if h.kind == "command"}
    assert set(commands) == {"csu/bind", "csu/list", "csu/run", "csu/records", "csu/on", "csu/off", "csu/remove"}
    assert bind_arguments(plugin.bind, "20230001 secret pass") == ["20230001", "secret pass"]
    assert bind_arguments(plugin.records, "3 20") == [3, 20]
    assert bind_arguments(plugin.enable, "4") == [4]
    assert "<student" not in usage(commands["csu/bind"])
    assert usage(commands["csu/bind"]).startswith("/csu bind")


def test_hookbus_command_dispatch(plugin_module, make_plugin, counter):
    from shiritaibot.api import MessageEvent
    from shiritaibot.plugin.core.hooks import HookBus, collect

    plugin, _context = make_plugin()
    insert_account(plugin, "20230001")

    class Store:
        async def append(self, *args, **kwargs):
            return None

        async def activity(self, *args, **kwargs):
            return None

    sent: list[str] = []

    async def send(session, text):
        sent.append(text)

    bus = HookBus(Store(), lambda handler: True)
    bus.send = send
    bus.set("csu_dk", collect("csu_dk", plugin, counter))

    async def scenario():
        event = MessageEvent(session="private:qq:10001", text="/csu list", sender_id="10001", is_owner=True)
        assert await bus.dispatch(event) is True
        await asyncio.gather(*bus.tasks)

        event = MessageEvent(session="private:qq:10001", text="/csu bind 20230001", sender_id="10001", is_owner=True)
        assert await bus.dispatch(event) is True
        await asyncio.gather(*bus.tasks)

        event = MessageEvent(session="private:qq:10001", text="/csu", sender_id="10001", is_owner=True)
        assert await bus.dispatch(event) is True

    run(scenario())
    assert sent[0].startswith("你托管的打卡账号")
    assert "/csu bind" in sent[1]
    assert "/csu run" in sent[2]


def test_proxy_resolution_order(tmp_path):
    from backend import Backend, _read_env_proxies

    source = tmp_path / "csu_dk"
    source.mkdir()
    (source / ".env").write_text(
        "PLUNK_SECRET_KEY=should-not-be-read\nCSU_DK_PROXIES=http://127.0.0.1:1091\n",
        encoding="utf-8",
    )
    assert _read_env_proxies(source) == "http://127.0.0.1:1091"

    backend = Backend(source, tmp_path / "data")
    assert backend._resolve_proxies() == "http://127.0.0.1:1091"

    backend = Backend(source, tmp_path / "data", outbound_proxies="http://127.0.0.1:1092")
    assert backend._resolve_proxies() == "http://127.0.0.1:1092"


def test_resolve_source_reports_missing(tmp_path):
    from backend import BackendError, resolve_source

    try:
        resolve_source(str(tmp_path / "missing"), tmp_path / "plugins")
    except BackendError as error:
        assert "csu_dk_path" in str(error)
    else:
        raise AssertionError("expected BackendError")


def test_vendored_core_is_default(make_plugin):
    plugin, _context = make_plugin()
    assert plugin._backend.package.endswith("csu_dk_core")
    assert plugin._backend.package_dir.name == "csu_dk_core"
    assert (plugin._backend.package_dir / "checkin.py").is_file()


def test_random_windows_spread_and_stable(make_plugin, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    plugin, _context = make_plugin(randomize_minutes=60)
    insert_account(plugin, "20230101")
    insert_account(plugin, "20230102")
    fixed = datetime(2026, 12, 7, 19, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(plugin._backend.clock, "local_now", lambda _tz: fixed)

    run(plugin._ensure_random_windows())
    values = [account["not_before"] for account in plugin._backend.enabled_accounts()]
    assert len(values) == 2
    assert all(value and "20:00" <= value <= "21:00" for value in values)

    run(plugin._ensure_random_windows())
    assert [account["not_before"] for account in plugin._backend.enabled_accounts()] == values

    plugin.config["randomize_minutes"] = 0
    run(plugin._ensure_random_windows())
    assert all(account["not_before"] is None for account in plugin._backend.enabled_accounts())


def test_random_windows_use_now_when_window_already_open(make_plugin, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    plugin, _context = make_plugin(randomize_minutes=30)
    insert_account(plugin, "20230103")
    fixed = datetime(2026, 12, 7, 21, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(plugin._backend.clock, "local_now", lambda _tz: fixed)

    run(plugin._ensure_random_windows())

    value = plugin._backend.enabled_accounts()[0]["not_before"]
    assert value and "21:00" <= value <= "21:30"


def test_plugin_has_single_plugin_subclass(plugin_module):
    from shiritaibot.api import Plugin

    subclasses = [
        value
        for value in vars(plugin_module).values()
        if isinstance(value, type) and issubclass(value, Plugin) and value is not Plugin
    ]
    assert subclasses == [plugin_module.CsuDkPlugin]
    assert handler_options(plugin_module, "bind")
    assert asyncio.iscoroutinefunction(plugin_module.CsuDkPlugin.initialize)
