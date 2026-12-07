"""csu-dk 打卡内核适配层。

只复用 csu_dk 的学校接口、账号存储与调度判断，不启动它的 FastAPI 服务、
邮箱验证码登录或网页界面。所有阻塞操作都是同步函数，由插件放到线程里执行。
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import random
import re
import sys
import threading
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

CORE_PACKAGE = "csu_dk_core_app"
VENDORED_NAME = "csu_dk_core"
_ENV_MARK = "_csu_dk_plugin_env"
_LOCK = threading.RLock()

STATUS_LABELS = {
    "success": "成功",
    "skipped": "今日已打卡",
    "no_task": "无需打卡",
    "waiting": "等待",
    "failed": "失败",
}
AUTH_LABELS = {
    "bad_credentials": "密码错误，需要重新绑定",
    "locked": "账号被锁定",
    "other": "登录异常，需要重新绑定",
}


class BackendError(RuntimeError):
    """可以直接展示给用户的适配层错误。"""


def resolve_source(configured: str, plugin_dir: Path) -> Path | None:
    """解析可选的 csu_dk 源码目录；返回 None 表示使用插件自带的 csu_dk_core。"""
    raw = (configured or "").strip() or os.environ.get("CSU_DK_PATH", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    path = path if path.is_absolute() else plugin_dir / path
    try:
        path = path.resolve()
    except OSError as error:
        raise BackendError(f"csu_dk_path 无法解析：{raw}（{error}）") from error
    if not (path / "app" / "checkin.py").is_file() or not (path / "app" / "schema.sql").is_file():
        raise BackendError(
            f"csu_dk_path 不是有效的 csu-dk 源码目录：{path}（需要包含 app/checkin.py 和 app/schema.sql）"
        )
    return path


def _vendored_package() -> str:
    parent = __package__ or ""
    return f"{parent}.{VENDORED_NAME}" if parent else VENDORED_NAME


def _purge_core_modules(package: str) -> None:
    """丢掉加载失败的 csu-dk 模块，下一次重试才能读到新的环境变量。"""
    for name in list(sys.modules):
        if name == package or name.startswith(package + "."):
            del sys.modules[name]


def _import_package(package: str, package_dir: Path) -> Any:
    """以独立包名加载 csu-dk 内核，避免和宿主的顶层 app 冲突。"""
    existing = sys.modules.get(package)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        package,
        package_dir / "__init__.py",
        submodule_search_locations=[str(package_dir)],
    )
    if spec is None or spec.loader is None:
        raise BackendError(f"无法加载 csu-dk 内核：{package_dir}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[package] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        _purge_core_modules(package)
        raise
    return module


def _read_env_proxies(source: Path) -> str:
    """只从 csu_dk 的 .env 里读代理，避免把邮件密钥等配置带进插件。"""
    path = source / ".env"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return ""
    for line in lines:
        text = line.strip()
        if text.startswith("CSU_DK_PROXIES="):
            return text.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


class Backend:
    """一个绑定到插件私有数据目录的 csu-dk 内核实例。"""

    def __init__(
        self,
        source: Path | None,
        data_dir: Path,
        *,
        timezone: str = "Asia/Shanghai",
        checkin_start: str = "20:00",
        max_accounts: int = 5,
        outbound_proxies: str = "",
    ) -> None:
        self.source = Path(source) if source is not None else None
        self.package = CORE_PACKAGE if self.source is not None else _vendored_package()
        base = Path(__file__).resolve().parent
        self.package_dir = (self.source / "app") if self.source is not None else (base / VENDORED_NAME)
        self.data_dir = Path(data_dir)
        self.timezone = timezone
        self.checkin_start = checkin_start
        self.max_accounts = max_accounts
        self.outbound_proxies = str(outbound_proxies or "").strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", str(checkin_start or "")):
            raise BackendError(f"打卡开始时间格式必须是 HH:MM，收到 {checkin_start!r}")
        self._ready = False
        self._last_maintenance = ""
        self._checkin_minutes = 20 * 60

    # ------------------------------------------------------------------ 初始化

    def load(self) -> Backend:
        with _LOCK:
            if self._ready:
                return self
            if not (self.package_dir / "checkin.py").is_file():
                raise BackendError(f"找不到 csu-dk 内核目录：{self.package_dir}")
            ZoneInfo(self.timezone)
            self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._prepare_env()
            try:
                self.config = importlib.import_module(f"{self.package}.config")
                self.db = importlib.import_module(f"{self.package}.db")
                self.checkin = importlib.import_module(f"{self.package}.checkin")
                self.accounts = importlib.import_module(f"{self.package}.accounts")
                self.scheduler = importlib.import_module(f"{self.package}.scheduler")
                self.clock = importlib.import_module(f"{self.package}.clock")
                self.domain = importlib.import_module(f"{self.package}.domain")
                self.errors = importlib.import_module(f"{self.package}.errors")
                self.redaction = importlib.import_module(f"{self.package}.redaction")
                self.validate = importlib.import_module(f"{self.package}.validate")
                self.crypto = importlib.import_module(f"{self.package}.crypto")
            except Exception as error:
                _purge_core_modules(self.package)
                raise BackendError(f"加载 csu-dk 内核失败：{error}") from error
            if Path(self.config.DATA_DIR).resolve() != self.data_dir.resolve():
                raise BackendError("csu-dk 内核使用了另一个数据目录，需要重启 ShiritaiBot 后再试。")
            self.config.ensure_master_key()
            self._checkin_minutes = self.validate.to_minutes(self.config.config.checkin_start)
            self._ready = True
            return self

    def _resolve_proxies(self) -> str:
        raw = self.outbound_proxies.strip()
        if raw:
            return raw
        raw = os.environ.get("CSU_DK_PROXIES", "").strip()
        if raw:
            return raw
        if self.source is not None:
            return _read_env_proxies(self.source)
        return ""

    def _prepare_env(self) -> None:
        proxies = self._resolve_proxies()
        signature = {
            "data_dir": str(self.data_dir.resolve()),
            "timezone": self.timezone,
            "checkin_start": self.checkin_start,
            "max_accounts": self.max_accounts,
            "proxies": proxies,
        }
        existing = sys.modules.get(self.package)
        if existing is not None:
            if getattr(existing, _ENV_MARK, None) != signature:
                raise BackendError(
                    "csu-dk 内核已经按另一份配置加载过。请恢复原来的配置，"
                    "或重启 ShiritaiBot 让新的 data_dir / 代理 / 打卡时间生效。"
                )
            return
        # 必须在导入 csu-dk 之前写入：它的 Settings 在 import 时读取环境变量。
        env_file = self.data_dir / "csu_dk.env"
        env = {
            "CSU_DK_DATA_DIR": str(self.data_dir),
            "CSU_DK_ENV_FILE": str(env_file),
            "CSU_DK_TZ": self.timezone,
            "CSU_DK_CHECKIN_START": self.checkin_start,
            "CSU_DK_MAX_ACCOUNTS": str(max(1, int(self.max_accounts))),
            "CSU_DK_PROXIES": proxies,
            # 插件自己负责通知，禁止 csu-dk 再发邮件。
            "PLUNK_SECRET_KEY": "",
            "MAIL_FROM": "",
        }
        os.environ.update(env)
        package = _import_package(self.package, self.package_dir)
        setattr(package, _ENV_MARK, signature)

    # ------------------------------------------------------------------ 用户

    def _user(self, identity: str) -> dict:
        key = (identity or "owner").strip()[:200]
        return self.db.upsert_user(key, self.db.now_iso())

    def identity_for_user_id(self, user_id: int) -> str | None:
        found = self.db.find_user_by_id(int(user_id))
        return str(found["email"]) if found else None

    # ------------------------------------------------------------------ 账号

    def _public(self, account: dict) -> dict:
        auth = str(account.get("auth_error") or "")
        status = str(account.get("last_status") or "")
        window = ""
        if account.get("checkin_start") and account.get("checkin_end"):
            window = f"{account['checkin_start']}-{account['checkin_end']}"
        username = str(account.get("csu_username") or "")
        return {
            "id": int(account["id"]),
            "username": username,
            "tail": username[-4:],
            "enabled": bool(account.get("enabled")),
            "auth_error": auth,
            "auth_label": AUTH_LABELS.get(auth, ""),
            "last_status": status,
            "status_label": STATUS_LABELS.get(status, "未打卡"),
            "last_message": str(account.get("last_message") or ""),
            "last_run_at": str(account.get("last_run_at") or ""),
            "not_before": str(account.get("not_before") or ""),
            "window": window,
            "online": bool(self.checkin.has_fresh_login(account)),
        }

    def list_accounts(self, identity: str) -> list[dict]:
        user = self._user(identity)
        return [self._public(item) for item in self.db.list_accounts(user["id"])]

    def enabled_accounts(self) -> list[dict]:
        """所有用户已启用的账号；只给随机排期使用，不对外展示。"""
        return self.db.all_enabled_accounts()

    def not_before_valid(self, account: dict, value: str) -> bool:
        return bool(value) and not self.validate.not_before_error({**account, "not_before": value})

    def random_not_before(self, account: dict, spread_minutes: int, *,
                          slot_index: int = 0, slot_count: int = 1,
                          rng: random.Random | None = None) -> str:
        """给账号挑一个“不早于”时间；窗口开始前按 20:00+随机，窗口内按现在+随机。"""
        rng = rng or random
        now = self.clock.local_now(self.config.config.tz)
        now_minutes = now.hour * 60 + now.minute
        window = self.validate.account_checkin_window(account)
        global_start = self.validate.to_minutes(self.config.config.checkin_start)
        start_text, end_text = window if window else (self.config.config.checkin_start, "23:59")
        try:
            start = max(global_start, self.validate.to_minutes(start_text))
            end = self.validate.to_minutes(end_text)
        except Exception:  # noqa: BLE001 - 配置或时段异常时放弃本次随机排期
            return ""
        if end <= start:
            return ""
        base = max(start, now_minutes)
        if base > end - 5:
            return ""
        max_offset = min(max(0, int(spread_minutes)), max(0, end - 5 - base))
        slot_count = max(1, min(int(slot_count), max_offset + 1))
        slot_index = max(0, min(int(slot_index), slot_count - 1))
        if max_offset <= 0:
            offset = 0
        else:
            width = max(1, (max_offset + 1) // slot_count)
            low = slot_index * width
            high = max_offset if slot_index == slot_count - 1 else min(max_offset, low + width - 1)
            offset = rng.randint(low, max(low, high))
        value = base + offset
        return f"{value // 60:02d}:{value % 60:02d}"

    def set_not_before(self, account_id: int, value: str | None) -> bool:
        account = self.db.get_account_by_id(int(account_id))
        if not account:
            return False
        if value and self.validate.not_before_error({**account, "not_before": value}):
            return False
        self.db.update_account(int(account_id), {
            "not_before": value,
            "updated_at": self.db.now_iso(),
        })
        return True

    def own_account(self, identity: str, account_id: int) -> dict | None:
        user = self._user(identity)
        for item in self.db.list_accounts(user["id"]):
            if int(item["id"]) == int(account_id):
                return item
        return None

    def bind(self, identity: str, username: str, password: str) -> dict:
        username = (username or "").strip()
        password = password or ""
        if not username:
            raise BackendError("学号不能为空")
        if not password:
            raise BackendError("密码不能为空")
        user = self._user(identity)
        try:
            result = self.accounts.create_or_update(
                user,
                {"csuUsername": username, "password": password, "enabled": True},
            )
        except Exception as error:
            raise BackendError(self._message(error)) from error
        account = self.db.get_account(user["id"], int(result["account_id"]))
        if account is None:
            raise BackendError("账号已提交，但读取不到保存结果，请稍后用 /csu list 查看")
        return self._public(account)

    def set_enabled(self, identity: str, account_id: int, enabled: bool) -> dict:
        user = self._user(identity)
        account = self.own_account(identity, account_id)
        if account is None:
            raise BackendError("账号不存在")
        changed = self.accounts.set_enabled(user, int(account_id), bool(enabled), source="api")
        if not changed:
            raise BackendError("账号不存在")
        updated = self.db.get_account(user["id"], int(account_id))
        return self._public(updated or account)

    def remove(self, identity: str, account_id: int) -> bool:
        user = self._user(identity)
        if self.own_account(identity, account_id) is None:
            raise BackendError("账号不存在")
        return bool(self.accounts.delete(user, int(account_id)))

    # ------------------------------------------------------------------ 打卡

    def run(self, identity: str, account_id: int = 0) -> list[dict]:
        user = self._user(identity)
        raw = self.db.list_accounts(user["id"])
        if account_id:
            selected = [item for item in raw if int(item["id"]) == int(account_id)]
            if not selected:
                raise BackendError("账号不存在")
        else:
            selected = [item for item in raw if item.get("enabled")]
            if not selected:
                raise BackendError("还没有启用中的打卡账号")
        results: list[dict] = []
        for account in selected:
            try:
                outcome = self.checkin.run_checkin(account, self.domain.Trigger.MANUAL)
            except Exception as error:  # noqa: BLE001 - 一个账号失败不影响其他账号
                outcome = {"status": "failed", "message": self._message(error), "dksj": None}
            results.append({**self._public(account), **self._outcome(outcome)})
        return results

    def tick(self) -> list[tuple[dict, dict]]:
        """执行一轮与网页版一致的巡检：复核、打卡或刷新登录态、清理。"""
        results: list[tuple[dict, dict]] = []
        results.extend(self.scheduler.run_verifications())
        now = self.clock.local_now(self.config.config.tz)
        if now.hour * 60 + now.minute >= self._checkin_minutes:
            results.extend(self.scheduler.run_batch(self.domain.Trigger.SCHEDULE))
        else:
            self.scheduler.refresh_logins()
        self._maintenance(now)
        return results

    def _maintenance(self, now) -> None:
        day = now.date().isoformat()
        if now.hour >= 3 and self._last_maintenance != day:
            try:
                self.scheduler.maintenance()
            except Exception:  # noqa: BLE001 - 清理失败不阻塞打卡
                return
            self._last_maintenance = day

    def records(self, identity: str, account_id: int = 0, limit: int = 10) -> list[dict]:
        user = self._user(identity)
        raw = self.db.list_accounts(user["id"])
        if account_id:
            selected = [item for item in raw if int(item["id"]) == int(account_id)]
            if not selected:
                raise BackendError("账号不存在")
        else:
            selected = raw
        limit = max(1, min(int(limit), 50))
        rows: list[dict] = []
        for account in selected:
            for record in self.db.list_records(int(account["id"]), limit):
                rows.append(
                    {
                        "account_id": int(account["id"]),
                        "username": str(account.get("csu_username") or ""),
                        "run_at": str(record.get("run_at") or ""),
                        "trigger": str(record.get("trigger") or ""),
                        "status": str(record.get("status") or ""),
                        "message": self._scrub(str(record.get("message") or "")),
                        "dksj": str(record.get("dksj") or ""),
                    }
                )
        rows.sort(key=lambda item: item["run_at"], reverse=True)
        return rows[:limit]

    def _outcome(self, result: dict) -> dict:
        status = str(result.get("status") or "")
        return {
            "status": status,
            "status_label": STATUS_LABELS.get(status, status or "未知"),
            "message": self._scrub(str(result.get("message") or "")),
            "dksj": str(result.get("dksj") or ""),
            "deferred": bool(result.get("deferred")),
            "paused": bool(result.get("paused_until")),
        }

    def _message(self, error: BaseException) -> str:
        text = str(error) or type(error).__name__
        return self._scrub(text)

    def _scrub(self, text: str) -> str:
        try:
            return str(self.redaction.scrub_detail(text))
        except Exception:  # noqa: BLE001 - 脱敏失败时至少截断
            return text[:300]
