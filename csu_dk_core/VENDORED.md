# 内置内核来源

本插件直接内置了 csu-dk 的打卡内核，没有在运行时下载或执行外部代码。

- 上游项目：https://github.com/barkure/csu_dk
- 上游提交：`b52d90f8aa16cdac802e06aad6737648e7436d6d`（2026-10-26）
- 插件补丁：`checkin.py` 叠加了 2026-12 学校新版打卡规则适配（住宿类型免定位、`sfmdk` 门禁免打卡、留校 `bxwz` 范围外允许），详见 `CHANGELOG.md`
- 上游许可证：MIT，Copyright (c) 2026 Barkure（见本目录 `LICENSE`）

内置的是「打卡功能」所需的子集：

```text
csu_dk_core/
├── accounts.py / checkin.py / db.py / schema.sql   账号、登录、打卡、记录
├── config.py / crypto.py / permissions.py          配置与密码加密
├── clock.py / domain.py / errors.py / locks.py     领域类型与并发
├── log.py / redaction.py / validate.py             日志与脱敏
├── exits.py / ratelimit.py                         校园网出口与限流
├── notifications.py / mailer.py                    认证失败通知（插件内默认关闭邮件）
├── buildings.py / data/buildings.json              楼栋定位
├── templates/mail/                                 通知邮件模板
└── csu/                                            CAS / DES / OCR / 智慧学工客户端
```

没有内置 csu-dk 的 FastAPI 服务、网页模板、邮箱验证码登录、会话管理和统计页面；这些不属于打卡功能。

同步上游时，把 `app/` 下对应文件覆盖到 `csu_dk_core/`（保持相对导入不变），然后更新上面的提交号并重跑测试。
