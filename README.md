# srtb_plugin_csu_dk

把 [csu-dk](https://github.com/barkure/csu_dk) 的「中南大学每日打卡」做成 ShiritaiBot 插件。

**只迁移打卡功能，不迁移整个项目。** csu-dk 的 FastAPI 网页、邮箱验证码登录、浏览器会话、管理界面和部署脚本都没有搬过来；插件只保留「绑定学号 → 登录学校 → 打卡 → 记录 → 自动重试」这条功能链，并把这条链需要的 csu-dk 内核内置在 `csu_dk_core/` 里，安装后不需要再准备一份 csu-dk 源码。

## 功能

| 功能 | 说明 |
|---|---|
| 绑定账号 | 私聊 `/csu bind 学号 密码`，插件真实登录一次 CAS 验证账号 |
| 立即打卡 | `/csu run` 或模型工具 `csu_run_checkin` |
| 自动打卡 | 按学校返回的打卡时段巡检，失败自动重试，每个账号每天最多 3 次调度尝试；已适配 2026-12 新版规则（住宿类型免定位、门禁免打卡） |
| 记录与状态 | `/csu list`、`/csu records`，或模型工具查询 |
| 启停 / 删除 | `/csu on`、`/csu off`、`/csu remove` |
| 通知 | 自动打卡失败/结果推回最近一次使用的私聊会话 |

## 工作方式

```text
ShiritaiBot 进程
├── main.py           指令、模型工具、巡检任务、通知
├── backend.py        适配层：把内置 csu_dk_core 挂到插件数据目录
└── csu_dk_core/      内置的 csu-dk 打卡内核（MIT）
    ├── checkin.py / accounts.py / db.py
    ├── csu/          CAS / DES / OCR / 智慧学工客户端
    └── data/buildings.json

插件数据目录 <home>/plugin_data/<插件ID>/csu_dk/
├── csu_dk.db          账号、密码密文、打卡记录
└── master.key         AES-256-GCM 主密钥
```

学校接口、密码加密、打卡时段判断、失败重试、验证码复核都直接复用 csu-dk 的实现；插件绕开它的 FastAPI 服务、邮箱登录和网页界面。内置内核只包含打卡功能所需的模块，来源与提交号见 `csu_dk_core/VENDORED.md`。

## 前置条件

- ShiritaiBot 0.5+（插件 API v2）。
- Python 3.12+。内置内核按 Python 3.13 验证过；csu-dk 上游声明 3.14，但内核代码本身没有使用 3.14 专有语法。
- 一个可用的校园网 HTTP 代理。csu-dk 的所有学校请求都必须经过 `CSU_DK_PROXIES` 里的代理出口，未配置时登录和打卡都会失败；插件会从配置、环境变量或外部 csu-dk 的 `.env` 读取这一项。
- 可选：`ddddocr`。学校登录偶尔要求图形验证码，装了这个依赖才能自动识别；不装时遇到验证码会明确报错，等下次重试。

## 安装

1. 把本目录复制为 `<home>/plugins/srtb_plugin_csu_dk/`，或在 WebUI「插件 → 安装插件」上传打包好的 ZIP（也可以从 [Releases](https://github.com/emmm2315/srtb_plugin_csu_dk/releases/latest) 下载 ZIP）。
2. 在插件列表里启用「中南大学每日打卡」并保存配置。
3. 重载插件。宿主会按 `pyproject.toml` 安装依赖；如果宿主版本较旧、不会自动装依赖，在 ShiritaiBot 目录执行：

   ```bash
   uv pip install -r data/plugins/srtb_plugin_csu_dk/requirements.txt
   ```

4. 在私聊里发送：

   ```text
   /csu bind 你的学号 你的密码
   ```

   插件会真实登录一次学校 CAS 验证账号，成功后开始按学校时段自动打卡。

> 兼容说明：仓库同时带 `metadata.yaml`（API v2）和最小的 `plugin.toml`（API v1）。旧版 WebUI 的 ZIP 安装只识别 `plugin.toml`，运行时发现 `metadata.yaml` 后会优先按 v2 加载；两份清单的版本号保持一致。

## 网络接入：aTrust 还是校园代理？

插件和 csu-dk 只认一个东西：**能访问学校域名的 HTTP 代理**（`outbound_proxies` / `CSU_DK_PROXIES`）。它不关心代理背后是校园服务器上的 squid/tinyproxy、SSH 隧道，还是 aTrust 客户端。

- **Bot 在校内，或已有校园代理**：不需要 aTrust。校内机器上跑一个只监听本机的 tinyproxy/3proxy 直连即可，填 `http://127.0.0.1:端口`。
- **Bot 在校外，只有学校 VPN**：用官方 aTrust 客户端登录，再在本机跑一个 HTTP 代理（3proxy/privoxy），让代理进程的出站流量走 aTrust 的隧道；插件仍然填本地代理地址。不需要重写 aTrust。
- **不建议自己实现 aTrust 协议**：它是深信服的私有零信任协议，带设备指纹、CAS/短信二次认证和版本升级；学校也明确规定 VPN 账号仅限本人、最多两个终端、严禁转借。自己实现既难维护，也有账号被停用和违反校规的风险。

aTrust 有隧道模式和应用模式；只有能接管本机路由的隧道模式才能让本地代理进程的流量进入校园网，应用模式只代理指定应用，可能抓不到代理进程。配置完先用 `curl -x http://127.0.0.1:端口 -I https://ca.csu.edu.cn/authserver/login` 验证，再回插件里绑定。

另外，csu-dk 的代理池是为了 CAS 冻结出口 IP 时能轮换；aTrust 通常只有一个出口，被冻结时插件会按 csu-dk 的逻辑冷却后重试，但稳定性不如多个校园代理。

## 配置

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `csu_dk_path` | 空 | 高级：用外部 csu-dk 源码替换内置内核（填包含 `app/checkin.py` 的目录）。普通使用留空。 |
| `data_dir` | 空 | 数据目录；留空用 `<home>/plugin_data/<插件ID>/csu_dk/`。 |
| `timezone` | `Asia/Shanghai` | 学校时区。 |
| `checkin_start` | `20:00` | 自动打卡开始时间（HH:MM）；实际仍受学校返回的打卡时段约束。 |
| `randomize_minutes` | `60` | 每个账号在打卡窗口开始后随机等待 0–N 分钟再打卡，避免同一分钟集中提交；0 表示不随机。 |
| `outbound_proxies` | 空 | 逗号分隔的 `http://host:port`。留空时依次读取环境变量 `CSU_DK_PROXIES` 和外部 `csu_dk_path` 的 `.env`；都没有时无法登录学校。 |
| `auto_checkin` | `true` | 关闭后只能手动 `/csu run`。 |
| `tick_seconds` | `120` | 巡检间隔，最短 30 秒。 |
| `notify` | `failures` | 自动打卡通知：`failures` 仅失败、`all` 全部、`none` 关闭。 |
| `allow_all_users` | `false` | 关闭时只有主人能用；开启后其他人可在私聊绑定自己的账号。 |
| `max_accounts` | `5` | 每个聊天用户最多几个学号。 |

修改 `csu_dk_path`、`data_dir`、`timezone`、`checkin_start`、`outbound_proxies`、`max_accounts` 后需要重启 ShiritaiBot 才能完全生效（内核配置在导入时读取）。

## 使用

### 指令

| 指令 | 说明 |
|---|---|
| `/csu bind 学号 密码` | 绑定账号，仅私聊。 |
| `/csu list` | 查看账号、启用状态、最近打卡结果。 |
| `/csu run [编号]` | 立即打卡；不填编号则运行全部启用的账号。 |
| `/csu records [编号] [条数]` | 查看最近记录。 |
| `/csu on 编号` / `/csu off 编号` | 启用 / 停用自动打卡。 |
| `/csu remove 编号` | 删除账号和保存的密码。 |
| `/csu` | 列出子指令。 |

账号相关指令一律要求在私聊里使用；群聊只提示去私聊，不显示学号。

### 模型工具

| 工具 | risk | 说明 |
|---|---|---|
| `csu_list_accounts` | safe | 列出当前用户的账号和状态。 |
| `csu_records` | safe | 查看打卡记录。 |
| `csu_run_checkin` | normal | 立即打卡。 |
| `csu_set_account_enabled` | normal | 启用 / 停用账号。 |
| `csu_bind_help` | safe | 返回绑定指引；**绑定本身刻意不做成工具**。 |

绑定不做成模型工具，是为了让密码只经过私聊指令，不进入模型上下文。用户自然语言问「怎么绑定」时，模型会调用 `csu_bind_help` 并让用户自己发送 `/csu bind ...`。

### 自动打卡

- 每 `tick_seconds` 秒执行一轮与网页版相同的巡检：复核待验证的打卡、到点后批量打卡、刷新登录态、每天清理一次过期记录。
- 每天按 `randomize_minutes` 给每个账号分配随机“不早于”时间，并按账号分槽，避免所有人在 20:00 同一分钟集中提交；当天重载/重启不会重新抽签，`0` 表示关闭随机。
- 每个账号每天最多 3 次调度尝试，失败后约 10 分钟再试；学校返回「未到时间 / 今日已打卡 / 无需打卡」都会按 csu-dk 原有逻辑处理。
- 结果通知发给最近一次使用该账号的私聊会话；如果主人还没建立过私聊会话，失败时退回 `notify_owner`。

## 安全说明

- 密码只通过 `/csu bind 学号 密码` 私聊指令提交，不注册为模型工具，不会作为工具参数进入模型上下文。
- 密码用 csu-dk 的 AES-256-GCM 保存在插件数据目录，主密钥是 `master.key`；文件权限沿用 csu-dk 的 `harden_*`。
- 指令文本会作为一条带 `_command` 标记的记录进入会话历史，但宿主不会把它放进模型上下文；能读 WebUI 历史或数据目录的人仍可以看到它。不要把 Bot 账号借给不可信的人。也请不要在群聊里发送带密码的绑定指令：插件会拒绝执行，但这条指令仍会写进该群会话的历史记录。
- 插件与宿主同进程运行，属于可信本地代码；工具调用仍受 ShiritaiBot 的 risk / 会话权限 / 审批控制。
- 默认 `allow_all_users=false`：陌生人不能让 Bot 代为登录学校账号，也不能读取别人的打卡状态。
- 默认数据目录只给本插件用。不要把 `data_dir` 指向正在运行的 csu-dk 网页版数据目录：两边会各跑一套调度，可能重复打卡。

## 已知限制

- 只支持中南大学，依赖 csu-dk 里的 CAS / 智慧学工接口；学校改版时需要更新 csu-dk 并同步 `csu_dk_core/`。
- 必须有可用的校园网代理。csu-dk 的设计是不直连学校，缺少 `CSU_DK_PROXIES` 时会明确报「未配置校园网代理」或「网络出口重试失败」。
- 不装 `ddddocr` 时，遇到 CAS 验证码会失败并返回明确错误；可以稍后重试，或把它加进 `pyproject.toml` 的 `dependencies` 后重载。
- 一个学号在同一个数据目录里只能绑定一次（csu-dk 的全局唯一约束）。
- 内置内核是 csu-dk 的代码快照（提交号见 `csu_dk_core/VENDORED.md`），不是实时跟随上游；需要新行为时把 `csu_dk_path` 指向新版源码，或同步内置目录。
- 没有实现网页版的邮箱验证码登录、多会话管理、统计页和捐赠页——这些不属于「打卡功能」。

## 开发与测试

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e <ShiritaiBot 源码目录>
.\.venv\Scripts\python -m pip install -r requirements.txt pytest ruff
.\.venv\Scripts\python -m pytest tests -q
.\.venv\Scripts\python -m ruff check .
```

测试会直接加载真实 `shiritaibot.api`、校验插件清单和工具 schema，并用内置 csu-dk 内核在临时数据目录里跑账号/记录/启停/删除流程；所有网络操作都被替换掉，不会登录学校。

目录：

```text
.
├── main.py              插件入口（指令、工具、巡检、通知）
├── backend.py           内核适配层
├── csu_dk_core/         内置的 csu-dk 打卡内核（MIT）
├── metadata.yaml        插件清单（API v2）
├── plugin.toml          旧版 ZIP 安装兼容清单（API v1）
├── _conf_schema.json    配置表单
├── pyproject.toml       插件依赖（宿主自动安装）
├── requirements.txt     依赖清单（旧版宿主/手动安装）
├── locales/             中英文文案
└── tests/               测试
```

## 许可证

插件代码与内置内核都沿用 csu-dk 的 MIT 许可证（见 `LICENSE` 和 `csu_dk_core/LICENSE`）。ShiritaiBot 本体是 AGPL-3.0，本插件通过公开的 `shiritaibot.api` 边界运行。
