# WENYE AI 田野调查智能体

问野为田野调查提供研究设计、访谈整理、问卷分析和成果导出功能。

- S0：项目、资料版本、权限主体、任务、会话和统一 Agent 运行时；
- M1：不依赖案例库的通用调查方法与研究设计；
- M2：访谈、文献、问卷文件解析、版本保存和来源定位；
- M3：访谈质性分析、问卷预览/描述性统计/交叉分析、多源综合分析、证据绑定、任务历史和成果生成；
- M4：成果中心支持报告编辑、核验以及 Markdown、Word、Excel 导出；
- M4：田野调查案例目录和案例文件查询（首期可接入已授权的百街知遗案例）；
- P0：非遗资源分类与建档，接入分类/字段/规则/标准四份专项资源，支持用户隔离档案、证据、核验、编码和导出；
- Vue 3 + Element Plus 工作台，以及 PostgreSQL 优先、SQLite 本地回退的数据层。

## 启动

公开仓库提供应用源码、技能定义、测试和 [6 份研究规范及注册表](resources/knowledge/standards/)。访谈与问卷原始资料、授权案例库、其他知识资源、运行数据库及内部验收记录由项目方单独保管。依赖这些资源的功能和测试需要另行配置。请勿将真实密钥或研究资料提交到仓库。

在项目根目录使用 PowerShell、Python 3.13 或更高版本、uv 和 Node.js 22 执行以下命令。首次运行先构建前端。

```powershell
uv sync --frozen
npm --prefix frontend ci
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

也可以执行 `start_server.ps1`，它会把 Uvicorn 放到后台并检查服务是否返回 200：

```powershell
powershell -ExecutionPolicy Bypass -File .\start_server.ps1
```

打开 <http://localhost:8000/> 使用工作台，打开 <http://localhost:8000/docs> 查看接口文档。

前端源代码位于 `frontend/src`。需要单独开发前端时执行：

```powershell
cd frontend
npm install
npm run dev
```

生产环境部署、服务器环境变量、Docker Compose 和部署包生成步骤见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)。

研究分析与成果中心的接口、数据流、测试结果和增量更新步骤见 [`docs/RESEARCH_ANALYSIS_ARTIFACTS.md`](docs/RESEARCH_ANALYSIS_ARTIFACTS.md)。

注册登录、会话 Cookie、CSRF、权限隔离、额度配置、数据库迁移和首个管理员初始化见 [`docs/AUTH_AND_SECURITY.md`](docs/AUTH_AND_SECURITY.md)。本地默认不开放公开注册；生产环境必须配置 SMTP、HTTPS，并显式关闭开发身份回退。

非遗资源分类与建档模块的资源位置、导入校验、API、字段权限和已知边界见 [`docs/ICH_ARCHIVE.md`](docs/ICH_ARCHIVE.md)。

比赛材料（开发介绍、功能描述、使用方法、测试结果和录屏脚本）见 [`docs/ICH_ARCHIVE_COMPETITION_MATERIAL.md`](docs/ICH_ARCHIVE_COMPETITION_MATERIAL.md)。

本轮上线前 PostgreSQL 迁移、额度、异步任务、SMTP 安全边界和未完成验收项见 [`docs/PRE_RELEASE_ACCEPTANCE.md`](docs/PRE_RELEASE_ACCEPTANCE.md)。

## 独立统计环境

定量计算使用独立的 Python 3.13 环境。Windows 下可在项目根目录运行以下命令。

```powershell
uv venv --python 3.13 .venv-stats
uv pip install --python .\.venv-stats\Scripts\python.exe numpy==2.3.4 pandas==2.3.3 scipy==1.16.3 statsmodels==0.14.5
```

其他平台或自定义安装位置请将服务端的 `STATS_PYTHON_BINARY` 设置为对应 Python 解释器的绝对路径。请勿提交整个虚拟环境。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

应用未配置数据库连接时默认使用本地 SQLite。可通过服务端环境变量配置 PostgreSQL。SQLite 数据库位于 `storage/fieldwork.db`。文件保存到受控 `storage/` 目录，Celery/Redis 配置已经预留，开发环境默认使用同一业务函数的本地异步任务执行器。

当前未配置 `LLM_API_KEY` 时，M1 和通用对话使用透明的规则回退；配置一个 OpenAI 兼容接口后，统一模型适配器会接管生成。统计接口只接受白名单参数，由 Pandas 执行，不接受模型生成的 SQL 或 Python。
