# WENYE AI 注册、登录与多用户安全说明

本轮认证实现默认保持公开注册关闭，仅用于本地开发和验收。生产环境使用服务端会话：认证令牌只放在 `HttpOnly` Cookie，CSRF 双提交令牌放在非 `HttpOnly` Cookie，并由后端校验；前端不把认证凭据写入 `localStorage`。

## 评委体验登录

共享评委入口默认关闭。管理员可在后台设置体验账号密码，再开启入口。请通过独立渠道向评委发送密码。前端不会展示或复制共享密码。关闭入口会阻止该共享账号登录并撤销它的会话，独立邀请的个人账号不受影响。

如需在新环境初始化体验账号，请仅在服务端配置 `JUDGE_LOGIN_ENABLED=true`、`JUDGE_LOGIN_NAME` 和 `JUDGE_LOGIN_PASSWORD`，然后运行 `python -m scripts.migrate`。初始化仅创建缺失的账号。后续请在管理后台改密，重新启动服务不会重置已有密码。建议初始化后移除环境中的初始密码。

从旧版升级前请备份数据库，关闭体验入口并更换所有曾在前端展示的密码。迁移会移除 `system_settings` 中旧版明文密码副本，保留用户表中的密码哈希。请同步更新前端构建并清理旧缓存。

## 本地验证

在项目目录执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
cd frontend
npm run build
```

未配置 SMTP 时，可在一个独立的本地测试进程中设置：

```powershell
$env:REGISTRATION_ENABLED='true'
$env:AUTH_TEST_MODE='true'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

测试模式接口响应会返回一次性验证/重置凭证，生产环境 `AUTH_TEST_MODE=false` 时绝不会返回固定或伪造验证码。生产环境若未配置 SMTP，注册/验证邮件接口会返回错误而不是声称发送成功。

## 数据库迁移

`scripts/migrate.py` 调用 SQLAlchemy 元数据创建新表，并通过 `ensure_schema_compatibility()` 对已有 `users`、`sources`、`tasks` 表执行非破坏性增量迁移。新增表包括：

- `auth_sessions`：会话、过期时间、撤销时间和 CSRF 哈希；
- `auth_tokens`：邮箱验证和密码重置的一次性凭证；
- `usage_counters`：按用户、日期、额度类型计数及 Token 记录；
- `global_usage_counters`：按日期记录全站模型调用次数和 Token；
- `system_settings`：管理员控制的公开注册和模型服务开关。

任务表新增 `request_payload`、`phase`、`attempt_count` 三个可空/默认字段，旧的资料处理任务可以继续读取。迁移只添加字段、索引和表，不会清空数据或分配历史项目。

历史用户、项目和资料不会被删除，也不会自动分配给新注册用户。首次生产启动前应备份 PostgreSQL，并在副本上先执行迁移。

## 首个管理员

不设置公开默认密码，也不会让第一个注册用户自动成为管理员。使用服务器上的受控命令初始化：

```powershell
.\.venv\Scripts\python.exe scripts/create_admin.py --email admin@example.org
```

命令默认交互式读取密码；`--password` 仅建议用于隔离的本地测试。管理员后台可以查看账号状态、每日模型调用统计和公开注册开关，但不提供无审计的私人访谈全文浏览。

## 关键环境变量

生产模板位于 `.env.example`。至少应配置：

- `APP_ENV=production`、`AUTH_REQUIRED=true`、`ALLOW_DEV_USER_HEADER=false`；
- `COOKIE_SECURE=true`，并通过 HTTPS 反向代理提供服务；
- `REGISTRATION_ENABLED=false`，安全验收完成后再由管理员后台开启；
- `SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM`；QQ 邮箱可使用 `SMTP_PORT=465`、`SMTP_STARTTLS=false`（隐式 TLS），587 端口使用 `SMTP_STARTTLS=true`（STARTTLS）。授权码只放在服务端 `.env` 或密钥管理服务中。
- `DAILY_AI_REQUEST_LIMIT=20`、`DAILY_DEEP_ANALYSIS_LIMIT=3`、`DAILY_REPORT_LIMIT=3`、`USER_STORAGE_LIMIT_MB=200`；
- `DAILY_GLOBAL_MODEL_CALL_LIMIT=1000`、`DAILY_GLOBAL_TOKEN_BUDGET=2000000`、`MAX_CONCURRENT_HEAVY_TASKS=1`；
- `TASK_EXECUTION_MODE=celery`、`ASYNC_ANALYSIS_ENABLED=true`、`TASK_TIMEOUT_SECONDS=900`、`TASK_MAX_RETRIES=2`；
- PostgreSQL、Redis、LLM 凭据等既有服务端变量。

用户协议和隐私政策的版本化技术入口为 `GET /api/v1/auth/legal/terms` 与 `GET /api/v1/auth/legal/privacy`；当前返回的是待负责人替换的占位文本，不能直接作为正式法律条款发布。

Argon2id（`argon2-cffi`）用于密码哈希。密码重置、账号禁用和退出登录会撤销相关会话。登录、注册和重置接口有服务端限流；文件上传同时受扩展名、单文件 20 MB 和用户 200 MB 存储额度约束。

## 邮件与测试模式

注册验证和密码找回都通过 `SMTP_HOST`、`SMTP_PORT`、`SMTP_STARTTLS`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM` 发送。465 端口使用证书校验的隐式 TLS，587 端口使用证书校验的 STARTTLS；未加密连接会被拒绝。生产/演示环境未配置 SMTP 时，接口返回明确的 `503`，不会返回成功或伪造验证码。网络连接、TLS 握手、SMTP 认证和收件地址/发送失败会返回不同的安全提示，但不会记录密码、授权码或验证凭证。`AUTH_TEST_MODE=true` 仅在 `APP_ENV` 为 `development`、`dev`、`local` 或 `test` 且未启用生产认证时生效；在 production、staging、demo 等环境即使误设为 true，也不会把测试凭证返回给客户端。

## 当前边界与上线前事项

- 访谈质性分析、多源综合分析和报告生成支持 `ASYNC_ANALYSIS_ENABLED=true` 时提交任务并轮询；任务状态包含排队、阶段、重试、超时、失败和取消，Celery Worker 默认并发 1。未配置 Celery/Redis 的本地验收环境使用同一业务函数的本地后台线程执行，不改变结果和权限校验。
- 每次重型任务提交使用服务端幂等键；服务端先锁定用户和全站额度，再创建任务。管理员可以暂停模型服务；暂停只影响新的模型额度预留，不会伪造完成结果。
- SMTP 邮件正文目前提供凭证，正式产品应替换为带 HTTPS 验证页面的短链接模板并配置品牌域名。
- 用户协议和隐私政策正文及版本由项目负责人确认后再发布；接口已强制记录同意版本。
- 真实 PostgreSQL 和双账号 API 隔离已在本地独立测试环境复测；真实 SMTP 投递、两个独立浏览器的完整注册流程以及 Celery/Redis 真实 worker 仍需在上线前环境完成最后验收。
