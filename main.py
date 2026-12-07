"""ShiritaiBot 插件：把 csu-dk 的打卡功能接进聊天。

只实现功能（绑定、打卡、记录、自动重试），不迁移 csu-dk 的网页、邮箱验证码登录
和会话体系；账号数据保存在插件自己的数据目录里。
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from pathlib import Path

from shiritaibot.api import Context, MessageEvent, Plugin, PluginSettings, ToolContext, hook

from .backend import Backend, BackendError, resolve_source

_OK_STATUS = frozenset({"success", "skipped", "no_task"})


def _mask(username: str) -> str:
    value = (username or "").strip()
    if len(value) <= 6:
        return value
    return f"{value[:4]}****{value[-4:]}"


def _hhmm(value: str) -> str:
    text = str(value or "")
    if len(text) >= 16 and text[10] in "T ":
        return text[11:16]
    return text


class CsuDkPlugin(Plugin):
    def __init__(self, context: Context, config: PluginSettings):
        super().__init__(context, config)
        self._backend: Backend | None = None
        self._task: asyncio.Task | None = None
        self._sessions: dict[str, str] = {}
        self._random_windows: dict = {}

    # ------------------------------------------------------------------ 生命周期

    async def initialize(self) -> None:
        plugin_dir = Path(self.context.directory or Path(__file__).parent)
        raw_dir = str(self.config.get("data_dir") or "").strip()
        data_dir = Path(raw_dir).expanduser() if raw_dir else self.data_dir / "csu_dk"
        if not data_dir.is_absolute():
            data_dir = self.data_dir / data_dir
        try:
            source = resolve_source(str(self.config.get("csu_dk_path") or ""), plugin_dir)
            backend = Backend(
                source,
                data_dir,
                timezone=str(self.config.get("timezone") or "Asia/Shanghai"),
                checkin_start=str(self.config.get("checkin_start") or "20:00"),
                max_accounts=int(self.config.get("max_accounts") or 5),
                outbound_proxies=str(self.config.get("outbound_proxies") or ""),
            )
            self._backend = await asyncio.to_thread(backend.load)
        except BackendError as error:
            raise RuntimeError(f"csu-dk 初始化失败：{error}") from error
        except Exception as error:
            raise RuntimeError(f"csu-dk 初始化失败：{error}") from error
        self._sessions = dict(await self.get_kv_data("sessions", {}) or {})
        self._random_windows = dict(await self.get_kv_data("random_windows", {}) or {})
        try:
            await self._ensure_random_windows()
        except Exception as error:  # noqa: BLE001 - 排期失败不能阻止插件启动
            self.logger.warning(f"自动打卡随机排期失败：{error}")
        self.logger.log(self.t("started"))
        if self.config.get("auto_checkin", True):
            self._task = asyncio.create_task(self._loop(), name="csu-dk-scheduler")

    async def terminate(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _loop(self) -> None:
        interval = max(30, min(int(self.config.get("tick_seconds") or 120), 3600))
        await asyncio.sleep(min(15, interval))
        while True:
            try:
                await self._ensure_random_windows()
                results = await asyncio.to_thread(self._backend.tick)  # type: ignore[union-attr]
                await self._publish(results)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - 巡检失败不能让任务退出
                self.logger.error(f"自动打卡巡检失败：{error}", exc=error)
            await asyncio.sleep(interval)

    # ------------------------------------------------------------------ 身份

    def _identity(self, owner: bool, session: str, actor: str) -> str:
        if owner:
            return "owner"
        parts = (session or "").split(":")
        if parts and parts[0] in {"private", "group"} and len(parts) > 1:
            platform = parts[1]
        elif parts and parts[0] in {"qq", "feishu", "web"}:
            platform = parts[0]
        else:
            platform = "web"
        return f"{platform}:{actor or session or 'unknown'}"

    async def _remember(self, identity: str, session: str) -> None:
        if not session or self._sessions.get(identity) == session:
            return
        self._sessions[identity] = session
        try:
            await self.put_kv_data("sessions", self._sessions)
        except Exception as error:  # noqa: BLE001 - 记不住会话不影响打卡
            self.logger.warning(f"保存通知会话失败：{error}")

    async def _ensure_random_windows(self) -> None:
        """每天给每个账号分配一个随机的“不早于”时间，避免同一分钟集中打卡。"""
        backend = self._backend_ready()
        spread = int(self.config.get("randomize_minutes") or 0)
        now = backend.clock.local_now(backend.config.config.tz)
        today = now.date().isoformat()
        state = self._random_windows if isinstance(self._random_windows, dict) else {}
        managed = dict(state.get("accounts") or {}) if state.get("date") == today else {}

        if spread <= 0:
            previous = dict(state.get("accounts") or {})
            for account_id in previous:
                try:
                    await asyncio.to_thread(backend.set_not_before, int(account_id), None)
                except Exception:  # noqa: BLE001 - 清理失败不阻塞
                    continue
            if state:
                self._random_windows = {}
                await self.put_kv_data("random_windows", {})
            return

        accounts = await asyncio.to_thread(backend.enabled_accounts)
        enabled_ids = {str(account["id"]) for account in accounts}
        changed = state.get("date") != today
        pending = []
        for account in accounts:
            account_id = str(account["id"])
            value = managed.get(account_id)
            if value and account.get("not_before") == value and backend.not_before_valid(account, value):
                continue
            pending.append(account)
        random.shuffle(pending)
        for index, account in enumerate(pending):
            account_id = str(account["id"])
            new_value = await asyncio.to_thread(
                backend.random_not_before,
                account,
                spread,
                slot_index=index,
                slot_count=len(pending),
            )
            if not new_value:
                continue
            if await asyncio.to_thread(backend.set_not_before, int(account_id), new_value):
                managed[account_id] = new_value
                changed = True

        for account_id in list(managed):
            if account_id not in enabled_ids:
                managed.pop(account_id)
                changed = True

        new_state = {"date": today, "accounts": managed}
        if changed or new_state != state:
            self._random_windows = new_state
            await self.put_kv_data("random_windows", new_state)
            if changed:
                self.logger.log(f"已为 {len(managed)} 个账号分配今日随机打卡时间")

    def _backend_ready(self) -> Backend:
        if self._backend is None:
            raise BackendError("插件还没有初始化完成，请稍后再试")
        return self._backend

    # ------------------------------------------------------------------ 文本

    def _status_text(self, account: dict) -> str:
        status = str(account.get("last_status") or "")
        key = {
            "success": "statusSuccess",
            "skipped": "statusSkipped",
            "no_task": "statusNoTask",
            "waiting": "statusWaiting",
            "failed": "statusFailed",
        }.get(status, "statusNone")
        return self.t(key)

    def _account_line(self, account: dict, *, with_message: bool = True) -> str:
        flags = ""
        if not account.get("enabled"):
            flags += self.t("flagDisabled")
        if account.get("auth_error"):
            flags += self.t("flagAuth", label=self.t(f"auth_{account['auth_error']}"))
        elif account.get("online"):
            flags += self.t("flagOnline")
        line = self.t(
            "accountLine",
            id=account["id"],
            username=_mask(str(account.get("username") or "")),
            status=self._status_text(account),
            flags=flags,
        )
        if with_message and account.get("last_status") in {"failed", "waiting"} and account.get("last_message"):
            when = _hhmm(str(account.get("last_run_at") or ""))
            line += self.t("accountDetail", time=when, message=account["last_message"])
        return line

    def _result_text(self, item: dict) -> str:
        status = str(item.get("status") or "")
        key = {
            "success": "runSuccess",
            "skipped": "runSkipped",
            "no_task": "runNoTask",
            "waiting": "runWaiting",
            "failed": "runFailed",
        }.get(status, "runFailed")
        message = str(item.get("message") or "")
        return self.t(
            "runLine",
            id=item.get("id"),
            username=_mask(str(item.get("username") or "")),
            status=self.t(key),
            message=message,
        )

    # ------------------------------------------------------------------ 指令

    @hook.command_group("csu", aliases={"打卡"})
    def csu(self):
        """中南大学每日打卡：/csu bind 学号 密码、/csu list、/csu run、/csu records"""

    @csu.command("bind", aliases={"绑定"})
    async def bind(self, event: MessageEvent, username: str, password: str):
        """绑定中南大学学号和密码（仅私聊）"""
        blocked = self._guard(event, private=True)
        if blocked:
            yield event.plain_result(blocked)
            return
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            account = await asyncio.to_thread(self._backend_ready().bind, identity, username, password)
        except Exception as error:  # noqa: BLE001 - 绑定失败要回复原因
            yield event.plain_result(self.t("bindFailed", error=self._error(error)))
            return
        await self._remember(identity, event.session)
        window = account.get("window") or ""
        suffix = self.t("windowSuffix", window=window) if window else ""
        yield event.plain_result(
            self.t(
                "bindOk",
                id=account["id"],
                username=_mask(account["username"]),
                suffix=suffix,
            )
        )

    @csu.command("list", aliases={"列表"})
    async def list_accounts(self, event: MessageEvent):
        """查看已绑定的账号和最近状态"""
        blocked = self._guard(event, private=True)
        if blocked:
            yield event.plain_result(blocked)
            return
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            accounts = await asyncio.to_thread(self._backend_ready().list_accounts, identity)
        except Exception as error:  # noqa: BLE001
            yield event.plain_result(self.t("operationFailed", error=self._error(error)))
            return
        await self._remember(identity, event.session)
        if not accounts:
            yield event.plain_result(self.t("noAccounts"))
            return
        lines = [self.t("listHeader")]
        lines.extend(self._account_line(item) for item in accounts)
        yield event.plain_result("\n".join(lines))

    @csu.command("run", aliases={"now", "立即打卡"})
    async def run(self, event: MessageEvent, account_id: int = 0):
        """立即打卡；不填编号则运行全部启用的账号"""
        blocked = self._guard(event, private=True)
        if blocked:
            yield event.plain_result(blocked)
            return
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            results = await asyncio.to_thread(self._backend_ready().run, identity, account_id)
        except Exception as error:  # noqa: BLE001
            yield event.plain_result(self.t("operationFailed", error=self._error(error)))
            return
        await self._remember(identity, event.session)
        if not results:
            yield event.plain_result(self.t("runEmpty"))
            return
        lines = [self.t("runHeader")]
        lines.extend(self._result_text(item) for item in results)
        yield event.plain_result("\n".join(lines))

    @csu.command("records", aliases={"记录"})
    async def records(self, event: MessageEvent, account_id: int = 0, limit: int = 5):
        """查看打卡记录：/csu records [账号编号] [条数]"""
        blocked = self._guard(event, private=True)
        if blocked:
            yield event.plain_result(blocked)
            return
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            rows = await asyncio.to_thread(self._backend_ready().records, identity, account_id, limit)
        except Exception as error:  # noqa: BLE001
            yield event.plain_result(self.t("operationFailed", error=self._error(error)))
            return
        await self._remember(identity, event.session)
        if not rows:
            yield event.plain_result(self.t("recordsEmpty"))
            return
        lines = [self.t("recordsHeader")]
        for row in rows:
            lines.append(
                self.t(
                    "recordLine",
                    time=_hhmm(row["run_at"]),
                    trigger=self.t("triggerSchedule" if row["trigger"] == "schedule" else "triggerManual"),
                    status=self.t(self._status_key(row["status"])),
                    message=row["message"],
                )
            )
        yield event.plain_result("\n".join(lines))

    @csu.command("on", aliases={"启用"})
    async def enable(self, event: MessageEvent, account_id: int):
        """启用自动打卡：/csu on 账号编号"""
        yield await self._toggle(event, account_id, True)

    @csu.command("off", aliases={"停用"})
    async def disable(self, event: MessageEvent, account_id: int):
        """停用自动打卡：/csu off 账号编号"""
        yield await self._toggle(event, account_id, False)

    @csu.command("remove", aliases={"删除"})
    async def remove(self, event: MessageEvent, account_id: int):
        """删除账号和保存的密码：/csu remove 账号编号"""
        blocked = self._guard(event, private=True)
        if blocked:
            yield event.plain_result(blocked)
            return
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            removed = await asyncio.to_thread(self._backend_ready().remove, identity, account_id)
        except Exception as error:  # noqa: BLE001
            yield event.plain_result(self.t("operationFailed", error=self._error(error)))
            return
        yield event.plain_result(self.t("removedOk" if removed else "notFound", id=account_id))

    async def _toggle(self, event: MessageEvent, account_id: int, enabled: bool):
        blocked = self._guard(event, private=True)
        if blocked:
            return event.plain_result(blocked)
        identity = self._identity(event.is_owner, event.session, event.sender_id)
        try:
            await asyncio.to_thread(self._backend_ready().set_enabled, identity, account_id, enabled)
        except Exception as error:  # noqa: BLE001
            return event.plain_result(self.t("operationFailed", error=self._error(error)))
        return event.plain_result(self.t("enabledOk" if enabled else "disabledOk", id=account_id))

    def _guard(self, event: MessageEvent, *, private: bool) -> str | None:
        if private and event.is_group:
            return self.t("privateOnly")
        if not event.is_owner and not self.config.get("allow_all_users"):
            return self.t("ownerOnly")
        return None

    def _status_key(self, status: str) -> str:
        return {
            "success": "statusSuccess",
            "skipped": "statusSkipped",
            "no_task": "statusNoTask",
            "waiting": "statusWaiting",
            "failed": "statusFailed",
        }.get(status, "statusNone")

    # ------------------------------------------------------------------ 模型工具

    @hook.llm_tool("csu_list_accounts", risk="safe", chat=True)
    async def list_tool(self, ctx: ToolContext):
        """列出当前用户绑定的中南大学打卡账号、启用状态和最近一次打卡结果。"""
        denied = self._tool_denied(ctx)
        if denied:
            return denied
        identity = self._identity(ctx.owner, ctx.session, ctx.actor)
        try:
            accounts = await asyncio.to_thread(self._backend_ready().list_accounts, identity)
        except Exception as error:  # noqa: BLE001
            return self._tool_error(error)
        if not ctx.group:
            await self._remember(identity, ctx.session)
        return {"ok": True, "accounts": accounts}

    @hook.llm_tool("csu_records", risk="safe", chat=True)
    async def records_tool(self, ctx: ToolContext, account_id: int = 0, limit: int = 10):
        """查看打卡记录。account_id 为 0 时返回全部账号的记录。

        Args:
            account_id(integer): 账号编号，0 表示全部账号
            limit(integer): 最多返回多少条，默认 10
        """
        denied = self._tool_denied(ctx)
        if denied:
            return denied
        identity = self._identity(ctx.owner, ctx.session, ctx.actor)
        try:
            rows = await asyncio.to_thread(self._backend_ready().records, identity, account_id, limit)
        except Exception as error:  # noqa: BLE001
            return self._tool_error(error)
        if not ctx.group:
            await self._remember(identity, ctx.session)
        return {"ok": True, "records": rows}

    @hook.llm_tool("csu_run_checkin", risk="normal", chat=True, timeout=300)
    async def run_tool(self, ctx: ToolContext, account_id: int = 0):
        """立即打卡一次。account_id 为 0 时运行全部启用的账号。

        Args:
            account_id(integer): 账号编号，0 表示全部启用的账号
        """
        denied = self._tool_denied(ctx)
        if denied:
            return denied
        identity = self._identity(ctx.owner, ctx.session, ctx.actor)
        try:
            results = await asyncio.to_thread(self._backend_ready().run, identity, account_id)
        except Exception as error:  # noqa: BLE001
            return self._tool_error(error)
        if not ctx.group:
            await self._remember(identity, ctx.session)
        return {"ok": True, "results": results}

    @hook.llm_tool("csu_set_account_enabled", risk="normal", chat=True)
    async def enable_tool(self, ctx: ToolContext, account_id: int, enabled: bool):
        """启用或停用某个打卡账号的自动打卡。

        Args:
            account_id(integer): 账号编号
            enabled(boolean): true 启用，false 停用
        """
        denied = self._tool_denied(ctx)
        if denied:
            return denied
        identity = self._identity(ctx.owner, ctx.session, ctx.actor)
        try:
            account = await asyncio.to_thread(
                self._backend_ready().set_enabled, identity, account_id, enabled
            )
        except Exception as error:  # noqa: BLE001
            return self._tool_error(error)
        if not ctx.group:
            await self._remember(identity, ctx.session)
        return {"ok": True, "account": account}

    @hook.llm_tool("csu_bind_help", risk="safe", chat=True)
    async def bind_help_tool(self, ctx: ToolContext):
        """当用户想绑定或解绑中南大学打卡账号时，返回正确的操作指引（不要把密码当参数传给工具）。"""
        return {"ok": True, "instruction": self.t("bindHelp")}

    def _tool_denied(self, ctx: ToolContext) -> dict | None:
        if ctx.group:
            return {"ok": False, "error": self.t("privateOnly")}
        if not ctx.owner and not self.config.get("allow_all_users"):
            return {"ok": False, "error": self.t("ownerOnly")}
        return None

    def _tool_error(self, error: BaseException) -> dict:
        return {"ok": False, "error": self._error(error)}

    def _error(self, error: BaseException) -> str:
        if isinstance(error, BackendError):
            return str(error)
        text = str(error) or type(error).__name__
        return text[:300]

    # ------------------------------------------------------------------ 自动打卡通知

    def _notification_text(self, account: dict, result: dict) -> str:
        username = _mask(str(account.get("csu_username") or ""))
        status = str(result.get("status") or "")
        message = str(result.get("message") or "")
        when = _hhmm(str(result.get("dksj") or "")) or self.t("justNow")
        if status == "success":
            return self.t("autoSuccess", username=username, time=when)
        if status == "skipped":
            return self.t("autoSkipped", username=username, time=when)
        if status == "no_task":
            return self.t("autoNoTask", username=username)
        if result.get("paused"):
            return self.t("autoPaused", username=username, message=message)
        return self.t("autoFailed", username=username, message=message)

    async def _publish(self, results: list[tuple[dict, dict]]) -> None:
        policy = str(self.config.get("notify") or "failures")
        if policy == "none":
            return
        for account, result in results:
            if not isinstance(result, dict) or result.get("deferred"):
                continue
            status = str(result.get("status") or "")
            if policy == "failures" and status in _OK_STATUS:
                continue
            identity = await asyncio.to_thread(
                self._backend_ready().identity_for_user_id, int(account["user_id"])
            )
            if not identity:
                continue
            text = self._notification_text(account, result)
            session = self._sessions.get(identity)
            try:
                if session:
                    await self.context.send_message(session, text)
                elif identity == "owner":
                    await self.context.notify_owner(text)
            except Exception as error:  # noqa: BLE001 - 通知失败不影响打卡记录
                self.logger.warning(f"发送打卡通知失败：{error}")
