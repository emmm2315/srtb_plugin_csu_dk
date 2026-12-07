# Changelog

## v0.1.0

- 首个版本：把 csu-dk 的中南大学每日打卡做成 ShiritaiBot 插件。
- 指令：`/csu bind`、`list`、`run`、`records`、`on`、`off`、`remove`。
- 模型工具：`csu_list_accounts`、`csu_records`、`csu_run_checkin`、`csu_set_account_enabled`、`csu_bind_help`。
- 按学校时段自动巡检、失败重试、结果通知。
- 内置 csu-dk 打卡内核（MIT，见 `csu_dk_core/VENDORED.md`），安装后不需要额外源码。
- 兼容旧版 ZIP 安装的 `plugin.toml` 清单。

## v0.1.1

- 适配学校 2026-12 新版打卡页：`lx=0/1`（校内/校外住宿）不再要求定位校验，直接用已知坐标或基准点提交；`lx=2`（留校）在 `bxwz=1` 时允许范围外提交。
- `sfmdk=1` 视为门禁已记录、无需手动打卡，不再误报失败。
- 同步 csu-dk 的对应修复。

## v0.2.0

- 新增 `randomize_minutes`（默认 60）：每天为每个启用账号分配随机的“不早于”时间，避免所有账号在 20:00 同一分钟集中打卡。
- 窗口已经打开时才启动插件的话，从当前时间起随机，不会把当天剩余账号一次性补交。
- 排期按天写入 KV；重载插件不会重新抽签，`randomize_minutes=0` 会清理插件管理的排期。

## v0.2.1

- 随机排期改为按账号分槽：并发账号各占一个时间槽，再在槽内随机，避免独立随机导致几个账号仍扎堆在同一分钟。
