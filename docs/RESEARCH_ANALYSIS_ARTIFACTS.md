# 研究分析与成果中心交付说明

本轮在现有 S0/M2/M3 数据层上开放了“研究分析”和“成果中心”。分析和成果都以 `project_id` 为边界，不复制一套项目或资料系统。

## 已实现能力

研究分析页面支持三类任务：

- 访谈质性分析：读取当前项目中已完成解析的最新访谈片段，保留 interviewer/respondent/unknown 角色识别；输出观点、证据、开放式编码、主轴编码、选择性编码和主题。编码默认是 `PENDING` 辅助结果，研究者可以在成果编辑器中修改，不声称理论饱和。
- 问卷定量分析：从 CSV/XLSX 创建的数据集读取实际数据，展示行数、变量、缺失、重复行和 ID 风险；使用 pandas 计算分类频数/百分比、数值均值/中位数/标准差/范围、交叉频数与行百分比，并生成可供前端图表使用的真实 labels/values。模型只接收已计算结构化结果作解释。
- 多源综合分析：将当前项目已保存的质性/定量分析结果组合，明确列出来源分析任务、证据和待核验限制。

分析结果持久化在已有 `analysis_runs.output_json` 中，无需删除旧数据库。已有的 `analysis_runs` 表足以承载本轮结构化结果；`scripts/migrate.py` 仍会执行 `create_all()` 和现有加法兼容迁移。

成果中心支持田野调查研究报告、访谈分析报告和问卷统计分析报告。成果版本保存在已有 `artifacts`/`artifact_versions` 表中，`input_versions` 保存关联分析任务 ID；历史版本不会因后续分析自动覆盖。支持编辑正文、保存待核验状态，并导出 Markdown、Word 和 Excel。Word 导出优先使用 `python-docx`，轻量本地运行环境缺少该包时使用最小合法 OOXML 回退；生产依赖仍由 `pyproject.toml` 安装。

## API

核心接口如下（均在 `/api/v1` 下）：

```text
POST /projects/{project_id}/analysis-runs
GET  /projects/{project_id}/analysis-runs
GET  /analysis-runs/{run_id}
PATCH/DELETE /analysis-runs/{run_id}
POST /analysis-runs/{run_id}/retry
GET  /projects/{project_id}/datasets
GET  /projects/{project_id}/datasets/{dataset_version_id}/preview

POST /projects/{project_id}/reports
GET  /projects/{project_id}/reports
GET  /reports/{artifact_id}
PATCH/DELETE /reports/{artifact_id}
POST /artifacts/{artifact_id}/generate
POST /artifact-versions/{version_id}/verify
GET  /artifact-versions/{version_id}/download?format=markdown|docx|xlsx
```

接口会检查当前 `X-User-ID`、项目归属、资料归属、逻辑删除状态和数据集所属项目。删除资料后，资料列表、解析、证据、数据集统计和新的分析任务都会拒绝或排除该资料；历史报告仍保留生成时的正文与输入任务 ID，并不绕过已删除资料的原文访问控制。

## 数据流

```text
项目 → Source/SourceVersion → M2 解析 → Segment/DatasetVersion
                         ↘ M3 分析 → AnalysisRun.output_json
                         ↘ Evidence 证据定位
AnalysisRun → ArtifactVersion → Markdown / Word / Excel
```

访谈分析使用 `load_interview_corpus()` 的完整已就绪片段，不用关键词 Top-K 代替全文；长资料仍按现有分批逻辑。问卷数值全部在 `app/modules/m3_analysis_artifacts/service.py` 的 pandas 路径计算，DeepSeek（如果配置）只解释结构化结果，不提供 SQL/Python，也不改写统计值。

## 本地验证

```powershell
python -m pytest -q
Push-Location frontend
npm run build
Pop-Location
```

当前验证结果：26 个后端测试通过，前端 Vite 生产构建通过。新增测试覆盖访谈观点/证据/编码、成果三种导出、问卷预览、缺失与交叉统计。测试使用明确标记的脱敏文本和小型 CSV，不读取或打包真实生产数据库。

## 服务器增量更新

不要上传 `.env`，不要覆盖服务器 `storage/` 或 PostgreSQL 数据卷。先备份数据库和 `storage/`，再生成 `wenye_ai_deploy.zip`，上传后在服务器执行：

```bash
unzip -q -o /home/ubuntu/wenye_ai_deploy.zip
docker compose -p wenye_ai --env-file .env config
docker compose -p wenye_ai --env-file .env build api frontend worker
docker compose -p wenye_ai --env-file .env run --rm api python scripts/migrate.py
docker compose -p wenye_ai --env-file .env up -d --no-deps api frontend worker
docker compose -p wenye_ai --env-file .env ps
curl -fsS http://127.0.0.1:8080/api/v1/health
```

本轮未直接连接腾讯云，也没有执行生产部署。生成部署包使用现有 `scripts/package_deploy.ps1`；它排除 `.env`、`storage`、`.data`、`node_modules`、`.venv`、缓存、字节码、历史压缩包和 `frontend/dist`。前端镜像会在 Docker 构建阶段重新生成生产静态文件。

## 已知限制

- 访问身份已统一接入服务端会话、CSRF 和用户/项目归属校验；`X-User-ID` 仅在显式本地开发模式兼容，生产环境会拒绝身份头。公开注册、SMTP、HTTPS 和管理员初始化请按 [`docs/AUTH_AND_SECURITY.md`](AUTH_AND_SECURITY.md) 配置。
- 本轮不包含探索性/验证性因子分析、回归、显著性检验、复杂 Word 在线编辑器和 PDF 转换。
- 数据字典自动映射目前保留 `field_mapping` 入口并在预览中明确显示“未配置数据字典”；没有依据时不会自动推断量表维度、反向题或填充缺失值。
- 服务器未配置 DeepSeek 时，结构化质性编码和 Python 统计仍可保存，但模型解释字段会明确提示未配置，不把原文片段冒充 AI 结论。
