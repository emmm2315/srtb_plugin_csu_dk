# Changelog

## v0.1.0

- 首个版本：把 csu-dk 的中南大学每日打卡做成 ShiritaiBot 插件。
- 指令：`/csu bind`、`list`、`run`、`records`、`on`、`off`、`remove`。
- 模型工具：`csu_list_accounts`、`csu_records`、`csu_run_checkin`、`csu_set_account_enabled`、`csu_bind_help`。
- 按学校时段自动巡检、失败重试、结果通知。
- 内置 csu-dk 打卡内核（MIT，见 `csu_dk_core/VENDORED.md`），安装后不需要额外源码。
- 兼容旧版 ZIP 安装的 `plugin.toml` 清单。
