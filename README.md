<p align="center">
  <img src="frontend/public/brand/wenye-icon.png" width="88" alt="问野标识">
</p>

<h1 align="center">问野 WENYE AI</h1>

<p align="center"><strong>面向人文社会科学研究的田野调查智能体</strong></p>

<p align="center">
  <a href="#核心功能">核心功能</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#使用示例">使用示例</a> ·
  <a href="#技术架构">技术架构</a> ·
  <a href="#可选能力">可选能力</a> ·
  <a href="#服务器部署">服务器部署</a> ·
  <a href="#常见问题">常见问题</a>
</p>

问野把研究设计、访谈与问卷整理、证据核对和报告导出放在同一个项目中。研究者可以从一个调查问题开始，逐步形成方案，再把分析结论与资料版本、原文片段和统计结果对应起来。

**第一次试用无需模型密钥。** 按照[本地安装步骤](#快速开始)启动后，可以用虚构的「社区阅读空间使用调查」完成一份方案，从两轮对话一直走到 Word、Excel 或 Markdown 导出。

![研究设计界面。左侧通过对话补充调查对象、人员和周期，右侧显示可编辑的六部分方案。](docs/images/research-design.png)

## 项目背景

一位居民说「我下班时阅览室已经关门」，能否据此写出「开放时间限制了社区居民的阅读」？这句话能说明一位受访者的经历。要判断影响范围，还需要知道其他居民如何回答、问卷覆盖了谁，以及是否存在相反的例子。

田野调查中的这些信息往往分散在访谈稿、电子表格和多版报告里。问野围绕三个研究动作组织工作。

- **保留出处。** 上传资料后保留原文件和版本，解析结果按段落、行或页等位置组织，便于回看上下文。
- **对照证据。** 将访谈主题与问卷结果放在一起，记录一致、互补或冲突的发现，注明结论适用的样本范围。
- **区分核验和判断。** 系统检查引文、数值及版本的一致性。研究者负责解释材料、判断证据是否充分，并决定哪个版本可以正式导出。

## 核心功能

| 工作区 | 可以完成的工作 | 使用条件 |
| --- | --- | --- |
| 我的项目与 AI 工作台 | 新建、切换、归档项目，围绕当前项目提问，查看关联资料与证据 | 本地可直接试用，模型回答取决于服务配置 |
| 研究设计 | 对话起草和逐节修订方案，设计访谈提纲、问卷及混合方法方案，导入 RIS、BibTeX、CSV、EndNote 题录 | 对话式方案有本地规则回退。结构化生成需启用相应技能和模型 |
| 资料管理 | 解析 TXT、Markdown、DOCX、PDF、CSV 和 XLSX，查看原文、片段与处理记录。问卷可配数据字典 | 文本和表格可在本地处理。音视频与语音识别需另行配置 |
| 访谈质性分析 | 管理编码手册，定位引文，复核、合并或拆分编码，整理主题 | 自动编码需检查模型配置和资料授权 |
| 问卷定量分析 | 检查变量与缺失值，清洗生成新版本，执行描述统计、交叉表、差异检验和回归等 | 统计计算需要[独立 Python 环境](#独立统计环境) |
| 多源综合分析 | 对照质性主题和量化结果，查看双方证据，形成混合方法报告 | 需要可用的分析结果，模型辅助环节需另行配置 |
| 成果中心 | 管理研究设计方案、访谈提纲、调查问卷及质性、定量、混合方法报告，保留修订版本 | 当前版本经人工审核通过后可正式导出 |
| 知识与案例库 | 检索研究规范、术语和授权案例，按分类字典与字段规则建立非遗档案 | 公开仓库附六份规范，专项知识库和建档资源需自行提供 |

## 快速开始

### 准备环境

安装 Git、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和 [Node.js](https://nodejs.org/)（含 npm）。后端要求 Python 3.13 或更高版本，下文使用 3.13。前端容器使用 Node.js 22。首次安装需要联网下载依赖，[`uv sync --frozen`](https://docs.astral.sh/uv/concepts/projects/sync/) 使用仓库现有的锁文件。

建议在一个干净目录中克隆。应用会读取**项目根目录和上一级目录**中的 `.env`。本地体验可保持两处都没有项目配置，使用 SQLite 和开发身份。仓库中的 [`.env.example`](.env.example) 面向服务器部署，直接复制会启用登录和 PostgreSQL 配置。

```shell
git clone https://github.com/zhupi666-create/WENYE-AI.git
cd WENYE-AI
uv sync --frozen --python 3.13
npm --prefix frontend ci
npm --prefix frontend run build
```

### 启动工作台

在仓库根目录运行与系统对应的命令。FastAPI 会初始化本地数据表并提供已构建的前端页面。

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**macOS / Linux**

```bash
./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

| 本地入口 | 启动后应看到 |
| --- | --- |
| [工作台](http://127.0.0.1:8000/) | 侧栏显示「我的项目」「研究设计」等入口，默认开发身份为 `dev-user` |
| [健康检查](http://127.0.0.1:8000/api/v1/health) | JSON 中的 `status` 为 `ok` |
| [研究规范](http://127.0.0.1:8000/api/v1/standards) | 使用仓库自带规范时，`total` 为 `6` |
| [交互式 API 文档](http://127.0.0.1:8000/docs) | 可查看接口参数、响应结构和操作说明 |

终端保持运行，按 `Ctrl+C` 停止。默认数据库为 `storage/fieldwork.db`，上传文件也在 `storage/` 下。开发身份仅供本机使用，请保持监听地址为 `127.0.0.1`。多人使用请按[服务器部署](#服务器部署)配置登录。

## 使用示例

以下演示使用虚构材料，不需要真实受访者数据、模型密钥或外部案例库。

### 1. 从问题起草方案

点击 **新建项目**，填写项目名称「社区阅读空间使用调查」，其余字段先留空。点击 **创建项目**，进入 **研究设计 → 总体研究设计 → 对话式方案**。

先发送第一条消息。

> 帮我设计一份社区阅读空间使用情况调查方案。

系统会追问调查对象、地点和人力安排。接着发送第二条消息。

> 调查对象为周边居民，3人团队，调查周期两周。

右侧会出现六部分初稿，包括研究背景与问题、研究目标与对象、调查方法与抽样、半结构化访谈提纲、问卷设计、实施计划与伦理规范。未提供的信息会标为待确认。点击 **编辑方案**，补充实际场地和招募条件，保存修改后点击 **保存成果**。

### 2. 导入资料并回查原文

将下面两行保存为 UTF-8 编码的 `访谈样例.txt`，在 **资料管理 → 文件资料** 中上传。

```text
访谈者：你什么时候来阅览室？
受访者：我周末下午来，平时下班时阅览室已经关门。
```

等待状态变为 **已就绪**，打开 **详情 → 证据片段**。这个样例会解析出两个片段。对照 **原始文本** 检查说话人和上下文，再到 **研究分析** 选择对应的资料版本。

如果继续调查，可以把「开放时间与工作时间冲突」记为候选主题，再用问卷比较不同工作时段居民的到访频率。只有一份访谈时，报告应保留这条个案的范围限制。

### 3. 核验、审核与导出

进入 **成果中心 → 研究设计方案**，打开刚才保存的版本。

1. 选择 **运行核验**，检查右侧报告涉及的引文、统计数值和输入版本。没有引文的方案也可能通过系统核验。
2. 如有需要，选择 **编辑正文 → 保存为新版本**，再对新版进行核验。旧版本保留，便于对照。
3. 人工确认内容与使用范围后，选择 **审核通过**，再点击 **导出 Markdown**、**导出 Word** 或 **导出 Excel**。仍有疑问时可选择 **标记需修订**。

<details>
<summary>查看成果中心截图 · 为什么核验通过后导出按钮仍是灰色？</summary>

下图的版本已经通过系统核验，仍在等待人工审核。两个状态分别显示在右上角。

![成果中心待审核版本，右侧为系统核验报告，上方为审核和导出按钮。](docs/images/artifact-review.png)

</details>

## 技术架构

本地模式由一个 FastAPI 服务提供页面和 API，默认在应用进程内调度任务。下图展示仓库中 [Docker Compose](docker-compose.yml) 的部署方式。实线表示主要请求和数据路径，虚线表示按需启用的能力。

```mermaid
flowchart TD
    Web["浏览器 · Vue 3 + Element Plus"] --> Nginx["Nginx · 静态文件与反向代理"]
    Nginx -->|/api/| API["FastAPI · 身份、项目与研究任务"]
    API --> DB[("PostgreSQL")]
    API --> Files["文件存储与只读研究资源"]
    API --> Queue[("Redis · 任务队列")]
    Queue --> Worker["Celery Worker"]
    Worker --> DB
    Worker --> Files
    API -.-> Stats["独立 Python 统计进程"]
    API -.-> Services["模型服务与语音识别"]
    Worker -.-> Services
```

| 代码入口 | 职责 |
| --- | --- |
| [frontend/src](frontend/src/) | Vue 3、Element Plus、Vite 工作台，提供对话、资料浏览、数据图表和成果编辑 |
| [app/main.py](app/main.py) · [app/api/routes](app/api/routes/) | FastAPI 应用入口、路由、请求校验和静态资源服务 |
| [app/agent](app/agent/) · [app/skills](app/skills/) | 对话任务分派、模型适配、技能版本管理、输入输出校验及调用记录 |
| [app/modules](app/modules/) | 文献、研究设计、资料处理、质性编码、统计、转写及成果管理等业务逻辑 |
| [app/core](app/core/) · [app/services](app/services/) | Pydantic 配置、SQLAlchemy 数据模型、身份认证、文件存储与额度控制 |
| [app/tasks](app/tasks/) · [scripts](scripts/) | 本地任务调度、Celery 队列、数据库初始化、管理员创建和资源导入 |

**从资料到成果。** 上传会生成资料版本，解析任务将可定位的片段与该版本关联。研究分析记录输入和结果，成果中心将选定的设计稿或分析结果保存为可审核版本。审阅者可以沿来源记录回看资料，修改正文时保留历史版本。

## 可选能力

### 结构化设计与模型服务

默认的开发身份没有管理员权限。要在本机配置技能，先停止服务，在仓库根目录运行以下命令。将示例邮箱替换为自己的管理邮箱，按提示输入密码。macOS 和 Linux 将 Python 路径换为 `./.venv/bin/python`。

```powershell
.\.venv\Scripts\python.exe -m scripts.create_admin --email admin@example.org
```

在项目根目录的本地 `.env` 中按需添加以下设置。这里以使用登录会话的本机开发环境为例。把三个空白的模型参数替换为服务商提供的值，只将凭据保存在服务端。

```dotenv
AUTH_REQUIRED=true
ALLOW_DEV_USER_HEADER=false
LLM_BASE_URL=
LLM_MODEL=
LLM_API_KEY=
EXTERNAL_CALLS_ENABLED=true
```

1. 重启应用，用管理员邮箱登录。原先由 `dev-user` 创建的项目仍归开发身份所有。
2. 打开 **管理员后台 → Skill 版本与许可**。如未列出技能，点击 **扫描受信任目录**。启动时默认只登记版本，管理员需选择目标版本并点击 **启用**。
3. 每项技能同时只启用一个版本。生成结构化方案前，确认对应技能版本支持所选任务。模型适配器会在 `LLM_BASE_URL` 后追加 `/chat/completions`，请填写基础地址。
4. 处理访谈或问卷时，另行确认资料的云端处理和模型使用许可。只使用允许外发的内容。需要全程离线时，请保持模型密钥为空，并关闭外部调用和语音识别。

[技能目录](skill_definitions/) 包含研究设计、访谈设计、问卷设计、质性编码、统计分析和混合方法六类技能。[`EXTERNAL_CALLS_ENABLED`](app/core/config.py) 控制技能调用外部工具的权限，普通对话还会读取模型配置。

### 独立统计环境

问卷统计在独立子进程中运行。Windows 默认查找 `.venv-stats\Scripts\python.exe`。在项目根目录创建环境后重启服务。

```powershell
uv venv --python 3.13 .venv-stats
uv pip install --python .\.venv-stats\Scripts\python.exe numpy==2.3.4 pandas==2.3.3 scipy==1.16.3 statsmodels==0.14.5
```

<details>
<summary>macOS / Linux 统计环境</summary>

```bash
uv venv --python 3.13 .venv-stats
uv pip install --python .venv-stats/bin/python numpy==2.3.4 pandas==2.3.3 scipy==1.16.3 statsmodels==0.14.5
export STATS_PYTHON_BINARY="$PWD/.venv-stats/bin/python"
./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

</details>

打开 [统计环境检查](http://127.0.0.1:8000/api/v1/statistics/environment)，确认 `ready` 为 `true`。在 **资料管理** 中上传问卷表格，建议每行一位答卷人、每列一个变量。进入 **研究分析 → 问卷定量分析**，先检查变量类型、缺失码和有效样本量，再选择统计方法。

### 媒体、案例与非遗建档

- **音视频。** 部署 FFmpeg 和 FFprobe，设置 `MEDIA_UPLOAD_ENABLED=true`。非标准安装路径可用 `FFMPEG_BINARY` 和 `FFPROBE_BINARY` 指定。转写还需要开启 `ASR_ENABLED`，配置供应商凭据、资料授权和识别额度。腾讯云模式下，`TENCENT_ASR_MONTHLY_MINUTE_CAP=0` 会阻止真实提交。
- **知识资源。** 公开仓库提供[六份研究规范与注册表](resources/knowledge/standards/)，涵盖总体规范、资料采集、定性分析、定量分析、成果生成和数据安全。案例库、方言语料、原始访谈、问卷、评分表及运行数据库未随仓库发布。
- **非遗建档。** 需另备已授权的分类字典、字段规范、建档规则和标准依据。按[非遗资源建档说明](docs/ICH_ARCHIVE.md)放置文件后，先运行 `python -m scripts.import_ich_archive --dry-run` 检查。此处的 `python` 应来自项目虚拟环境。

## 服务器部署

仓库提供五个服务的 [Compose 配置](docker-compose.yml)。以下命令适用于已安装 Docker 和 Docker Compose v2 的 Linux 主机。请从独立部署目录中的仓库根目录执行。

### 1. 配置生产环境

```bash
test -f .env || cp .env.example .env
chmod 600 .env
```

编辑服务器上的 `.env`。请先完成下表中的检查，再启动容器。

| 配置 | 部署要求 |
| --- | --- |
| `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`DATABASE_URL` | 替换模板密码。连接串与前三项保持一致，容器内数据库主机名使用 `postgres`，端口为 `5432` |
| `WEB_PORT`、`CORS_ORIGINS` | 入口默认绑定宿主机 `127.0.0.1:8080`。把允许的来源设置为浏览器实际访问的 HTTPS 地址 |
| 登录与会话 | 保留 `AUTH_REQUIRED=true`、`ALLOW_DEV_USER_HEADER=false`、`AUTH_TEST_MODE=false` 和 `COOKIE_SECURE=true` |
| 注册与评委入口 | 默认关闭。开放注册前配置 SMTP 并验证收信，检查用户协议和隐私政策。共享评委入口应先设置密码，再通过后台开启 |
| 数据目录 | `./storage` 保存运行文件，`./resources` 以只读方式挂载。PostgreSQL 与 Redis 分别使用命名卷 `postgres_data` 和 `redis_data` |

### 2. 构建、初始化和启动

```bash
docker compose config --quiet
docker compose build api worker frontend
docker compose up -d --wait postgres redis
docker compose run --rm api python -m scripts.migrate
docker compose up -d --wait
docker compose ps
curl -fsS http://127.0.0.1:8080/api/v1/health
```

[`config --quiet`](https://docs.docker.com/reference/cli/docker/compose/config/) 只校验配置，不输出展开后的密钥。[`up --wait`](https://docs.docker.com/reference/cli/docker/compose/up/) 等待服务运行或健康检查通过。若启动失败，可用 `docker compose logs --tail=100 api worker` 查看日志。

### 3. 创建首个管理员并接入 HTTPS

首次部署时，将下面的示例邮箱换成实际管理邮箱。密码由终端交互读取。

```bash
docker compose exec api python -m scripts.create_admin --email admin@example.org
```

在宿主机的 HTTPS 反向代理中，将站点请求转发至 `127.0.0.1:8080`。前端容器内的 [Nginx](docker/nginx.conf) 会把 `/api/` 请求转给 `api:8000`。通过 HTTPS 域名验证登录和文件上传。升级前请同时备份 PostgreSQL 数据库与 `storage/`，确保资料记录和原文件能一同恢复。

> **容器部署边界**
>
> 默认 [后端镜像](Dockerfile) 不包含独立统计环境或 FFmpeg。需要这些能力时，先扩展镜像，并在对应服务的 `environment` 中显式传入统计、媒体或 ASR 配置。仅修改宿主机 `.env` 不会自动为容器安装工具或传入 Compose 未声明的变量。

更多运维步骤见[部署说明](docs/DEPLOYMENT.md)和[认证、权限与账号管理](docs/AUTH_AND_SECURITY.md)。部署说明中涉及授权资料的校验数量仅适用于配备相应资源的环境。

## 开发与测试

开发前端时，保持本地 API 在 8000 端口运行，在另一个终端从仓库根目录执行 `npm --prefix frontend run dev`。打开 Vite 输出的地址，开发服务器按照 [Vite 配置](frontend/vite.config.js) 代理 `/api` 请求。若通过 8000 端口查看修改后的页面，需重新构建前端。

下面的命令验证对话式研究设计、成果中心、账号认证、技能部署和研究规范加载。它们可以在公开仓库中运行。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_research_design.py tests/test_artifact_center.py tests/test_judge_login.py tests/test_skill_deployment.py tests/test_auth.py tests/test_standards_registry.py::test_registry_loads_all_six_standards
```

完整测试集可用 `python -m pytest` 运行。部分集成测试依赖本地授权案例、问卷、知识库或独立统计环境，缺少这些条件时可能跳过或失败。测试数据库与文件隔离方式见 [tests/conftest.py](tests/conftest.py)。

## 常见问题

| 现象 | 排查方法 |
| --- | --- |
| 健康检查正常，工作台却是空白页 | 检查 `frontend/dist/index.html` 是否存在。在仓库根目录执行 `npm --prefix frontend run build` 后重启 API |
| 本地首次访问就要求登录，或连接不到 PostgreSQL | 检查当前进程、项目根目录和上一级目录的环境配置。确认当前目录用于本地开发，避免改动生产配置 |
| 能对话起草方案，结构化生成却不可用 | 检查管理员后台中的技能版本、模型服务开关、三个 `LLM_*` 参数，以及 `EXTERNAL_CALLS_ENABLED` |
| 统计任务提示 `STATS_ENV_MISSING` | 检查 `STATS_PYTHON_BINARY` 指向的解释器是否在实际运行服务的系统或容器内，并查看统计环境检查结果 |
| 系统核验通过，仍无法导出 | 检查当前选中的版本是否已经人工审核通过。保存新版本后要重新审核 |
| 案例库或专业知识库为空 | 先确认是否另行导入授权资源。六份研究规范可通过 `/api/v1/standards` 独立检查 |

## 进一步阅读

- [研究分析与成果中心](docs/RESEARCH_ANALYSIS_ARTIFACTS.md) · 接口、数据流和成果版本
- [账号与数据安全](docs/AUTH_AND_SECURITY.md) · 会话、CSRF、管理员与评委账号
- [非遗资源建档](docs/ICH_ARCHIVE.md) · 专项资源格式、字段权限、证据与编码
- [非遗建档演示材料](docs/ICH_ARCHIVE_COMPETITION_MATERIAL.md) · 模块演示流程和使用示例
- [上线前验收记录](docs/PRE_RELEASE_ACCEPTANCE.md) · 历史测试范围和仍需在部署环境验证的事项
- [研究规范注册表](resources/knowledge/standards/registry.json) · 各规范的适用任务、版本与加载方式
