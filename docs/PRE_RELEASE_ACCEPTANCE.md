# WENYE AI 上线前技术完善与综合验收报告

验收范围：本地项目和独立测试环境。未连接腾讯云生产服务器，未覆盖项目 `.env`，未删除历史 SQLite/PostgreSQL 数据或 Docker 数据卷。

## 1. 本轮实际修改

- `app/core/config.py`：增加全站调用/Token 预算、重型任务并发、异步开关、超时和重试配置。
- `app/core/db_models.py`：增加 `GlobalUsageCounter`；为 `Task` 增加请求载荷、执行阶段和尝试次数。
- `app/core/database.py`：增加任务字段的幂等增量迁移。
- `app/services/quota.py`：增加全站每日调用和 Token 预算、行级锁、并发首次创建重试及模型服务暂停检查。
- `app/services/auth.py`、`app/api/routes/auth.py`：限制 `AUTH_TEST_MODE` 只在显式本地环境生效；SMTP 未配置时注册和找回密码均返回明确错误；新增管理员模型服务开关。
- `app/tasks/heavy.py`、`app/tasks/dispatcher.py`、`app/tasks/celery_app.py`：接入质性/多源分析和报告生成的异步任务、阶段、取消、超时、有限重试和幂等提交；本地无 Celery 时使用后台线程执行同一业务函数。
- `app/modules/m3_analysis_artifacts/service.py`、`app/agent/adapter.py`、`app/agent/runtime.py`：统一记录模型实际 Token 用量，并兼容无参数测试适配器。
- `app/api/routes/v2.py`、`app/schemas/v2.py`：异步提交、任务查询/取消/逻辑删除、用户/项目权限校验及任务阶段返回。
- `frontend/src/App.vue`、`frontend/src/style.css`：异步任务轮询、成果/分析结果回读、管理员全站额度及模型开关展示。
- `.env.example`、`docker-compose.yml`、`docs/AUTH_AND_SECURITY.md`：补充 SMTP、全站预算和异步任务配置说明。

## 2. PostgreSQL 实际迁移结果

使用 PostgreSQL 18.3，在项目目录下创建临时集群（端口 `55432`），测试完成后已停止并删除临时集群目录；系统 `postgresql-x64-18` 服务保持停止状态。

| 场景 | 结果 |
|---|---|
| 空库首次初始化 | 通过；创建 22 张业务表，用户/项目/知识条目初始计数均为 0 |
| 空库重复迁移 | 通过；连续执行 `scripts/migrate.py` 两次均输出 `database schema ready (postgresql)` |
| 合成旧版数据库迁移 | 通过；历史 `legacy-dev` 用户行保留，`users.email/password_hash/role/status/email_verified`、`sources.deleted_at` 及 `tasks.request_payload/phase/attempt_count` 补齐 |
| 旧库重复迁移 | 通过；第二次执行没有重复字段或重复索引错误 |
| 知识库 dry-run | 通过：8 个资源、299 条有效记录、276 条可公开/授权记录、23 条待核验/受限记录 |
| 知识库首次及重复导入 | 两次均通过；最终 8 个资源、299 条条目，`entry_id` 去重后仍为 299；保留父资源先 `flush()` 的外键修复 |

临时库使用独立数据目录和端口，没有读写生产 PostgreSQL 数据目录。

## 3. 双账号与权限隔离

现有自动化测试已覆盖两个独立账号 A/B 的注册、邮箱测试环境验证、登录、CSRF、退出、项目隔离、伪造 `X-User-ID`（生产模式 401）、禁用账号会话失效、密码重置凭证一次性使用。资料、来源版本、任务、分析结果、成果和下载路由均以会话用户和项目归属为后端判断条件。

本地 API 回归：`38 passed`（含生产环境强制关闭 `AUTH_TEST_MODE`、管理员暂停模型服务、全站调用预算和 A/B 文件/成果越权回归用例，以及 SMTP 465/587/未加密连接测试）。

Chrome headless 已完成本地页面冒烟：通过 `http://127.0.0.1:8765/` 返回 `AI 田野调查智能体` 页面和生产构建资源。真实浏览器双账号注册和真实 SMTP 投递没有在本机完成：本机没有配置可用邮件凭据，也没有安装 Playwright/Selenium。上线前必须在独立验收环境补做两个浏览器配置文件的完整流程，并保存截图；不能以页面冒烟或 API 测试替代该验收项。

## 4. SMTP 配置和安全行为

服务端仅从环境变量读取邮件凭据：

```dotenv
SMTP_HOST=smtp.example.org
SMTP_PORT=587
SMTP_STARTTLS=true
SMTP_USERNAME=mailer@example.org
SMTP_PASSWORD=<server-only-secret>
SMTP_FROM=mailer@example.org
```

注册验证和密码重置都调用 SMTP；未配置 SMTP 时返回 `503`，不会伪造“已发送”。465 端口使用 `SMTP_SSL` 隐式 TLS，587 端口使用证书校验的 STARTTLS，未加密连接会被拒绝；网络、TLS、认证和发送失败均有分类提示。`AUTH_TEST_MODE` 只有在 `APP_ENV=development|dev|local|test` 且非生产认证时允许返回一次性测试凭证；生产、共享演示或 staging 环境即使误设也不会绕过邮箱验证。

## 5. 额度控制

- 用户额度默认：普通 AI 请求 20/日、深度分析 3/日、报告生成 3/日、存储 200 MB、单文件 20 MB。
- 全站额度默认：模型调用 1000 次/日、预估 Token 预算 2,000,000/日。
- `reserve_quota()` 在同一事务中锁定用户日计数和全站计数；首次并发创建遇到唯一键冲突会回滚重试。
- 统一 LLM 适配器读取供应商返回的 `usage.total_tokens` 写入用户和全站 Token 计数；管理员可暂停模型服务或关闭公开注册。
- 重型任务全站默认并发 1、单用户并发 1；提交使用内容哈希幂等键，重复请求返回原任务而不会重复扣额度。

## 6. 异步任务

启用 `ASYNC_ANALYSIS_ENABLED=true` 后，访谈质性分析、多源综合分析和报告生成接口立即返回 `202 + task_id`。任务可通过 `GET /api/v1/tasks/{task_id}` 查询，返回 `QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED`、实际阶段、尝试次数和结果 ID。

Celery 模式使用 `fieldwork.run_heavy_task`，软超时默认 900 秒，最多重试 2 次，服务器建议 `--concurrency=1`。任务执行和结果读取都会再次校验用户/项目归属；取消或逻辑删除后，worker 在提交结果前检查状态，避免无效结果写回。未运行 Redis/Celery 的本地验收已验证后台线程执行路径和任务轮询路径。

## 7. 回归结果

- 后端：`38 passed`；仅有依赖和 `datetime.utcnow()` 弃用警告，无失败。
- 前端：`frontend/npm run build` 通过；Vite 生成生产构建，只有 chunk size 提示。
- OpenAPI：应用导入成功，58 个 API path 可生成。
- 已覆盖：AI 工作台/对话、项目、资料上传解析和逻辑删除、知识库/案例库、访谈编码、问卷统计、综合分析、成果历史版本和导出、注册登录/CSRF/管理员/额度。
- 本机未安装 Docker，无法在本轮启动 Compose Redis/Celery 容器；因此真实 broker/worker 的验收保留在上线前清单中，未把本地线程结果冒充为 Celery 验收。
- 未在本轮本地完成：真实 DeepSeek 费用调用、真实 SMTP 投递、真实 Redis/Celery worker、完整双浏览器截图验收。

## 8. 法律与隐私事实清单（供负责人定稿）

- 账号信息：规范化邮箱、显示名、Argon2id 密码哈希、会话和一次性凭证哈希、同意的协议/隐私版本。
- 私人资料：存储在服务端受控 `storage/`，按用户和项目归属隔离；下载通过后端权限接口，不暴露公共静态路径。
- 外部模型：仅在配置 LLM 后向服务端供应商发送工作台问题、选定资料形成的必要分析上下文；应由负责人根据脱敏和授权情况确认可发送范围。
- 保留/删除：资料逻辑删除后不再出现在项目、检索、证据和下载接口；原始受控文件暂保留，账号注销申请由管理员按正式流程处理。
- 管理员：默认查看账号状态、额度和任务运营信息，不提供无审计的私人访谈全文浏览能力。
- AI 结果：分析和报告是需研究者核验的辅助草稿，不代表理论饱和、因果结论或法律意见；额度和模型预算会限制调用次数。

正式协议、隐私政策、运营主体、联系方式、备案和跨境处理结论均未在代码中编造，须由项目负责人确认后发布。确认前保持 `REGISTRATION_ENABLED=false`。

## 9. 腾讯云增量部署（本轮未执行）

1. 备份 PostgreSQL 和 `storage/`，保留服务器 `.env`。
2. 上传 `wenye_ai_update.zip` 或新版部署包，解压到现有目录，不上传 `.env`。
3. 执行 `docker compose --env-file .env config`，确认 PostgreSQL/Redis 服务未暴露公网。
4. `docker compose run --rm api python scripts/migrate.py`，再按需运行知识库 `--dry-run` 和目标 mode 导入。
5. 重新构建并启动 `api worker frontend`；worker 并发设为 1，检查日志和 `/api/v1/health`。
6. 保持公开注册关闭，配置 HTTPS、SMTP、`AUTH_REQUIRED=true`、`ALLOW_DEV_USER_HEADER=false`，完成双账号浏览器验收后再由管理员开启注册。

禁止执行 `docker compose down -v`、删除数据库卷或把服务器 `.env` 回传本地。

## 10. 上线前检查清单

- [ ] 正式 PostgreSQL 备份和副本迁移通过，重复迁移无错误。
- [ ] SMTP 实际收发验证邮件和重置邮件；凭据只存在服务端密钥环境变量。
- [ ] HTTPS、Secure/HttpOnly/SameSite Cookie、CSRF、反向代理和日志脱敏检查通过。
- [ ] 两个独立浏览器账号完成注册、验证、退出、找回、切换和缓存清理。
- [ ] A/B 对全部 v1/v2 私人数据、文件、证据、任务、分析、成果、历史版本和导出接口执行越权测试。
- [ ] X-User-ID 在生产模式拒绝；普通用户无法调用管理员接口；禁用用户旧会话失效。
- [ ] 全站/用户额度、并发、重复提交、管理员暂停模型服务测试通过。
- [ ] Celery/Redis worker=1 的排队、重试、超时、取消和重启后轮询测试通过。
- [ ] 用户协议/隐私政策正式文本和数据处理授权确认；公开注册仍按负责人指示开启。
- [ ] 生产部署包不含 `.env`、`storage/`、`.venv`、`node_modules`、测试数据和历史压缩包。
