# 非遗资源分类与建档模块（本地 P0）

本模块以团队提供的四份专项资源为配置源，完成非遗资源草稿、规则分类、字段规范、证据关联、人工核验、内部编码、档案导出和用户隔离。原始 Excel/Markdown 文件不改写；示例行不执行。

## 资源位置与校验

资源位于 `resources/knowledge/ich_archive/`：

- `configs/01_非遗资源分类与编码字典.xlsx`：5 张表，10 个一级门类、34 个二级分类、15 条官方认定记录、12 条案例映射、30 条证据登记。
- `configs/02_非遗资源录入字段规范.xlsx`：6 张表，40 个通用字段、39 个门类专用字段、62 条枚举记录。
- `rules/03_非遗资源分类与建档规则.md`：规则版本 v2.0，更新日期 2026-11-29。
- `references/04_非遗分类与著录标准依据.md`：标准依据与获取程度说明，版本 v2.0，更新日期 2026-11-29。

校验/导入：

```powershell
.\.venv\Scripts\python.exe scripts\import_ich_archive.py --dry-run
.\.venv\Scripts\python.exe scripts\import_ich_archive.py
```

导入是幂等的，只增加模块表并更新资源哈希、文件大小、导入时间和导入结果。当前项目未随资源包提供登记的 43 个 PDF/截图附件，报告会列出缺失文件，不会创建虚假附件。

## 业务约束

- 官方案例映射优先于关键词分类；无官方映射时按二级关键词、排除说明和优先级处理，同级冲突转人工；无命中使用对应 `NN-99` 兜底。
- `uid` 永久不变；确认建档时通过数据库计数器生成唯一 `NN-NN-NNNN`，计数器考虑 TP01—TP12 已有编码，编码历史不执行 Excel 中的示例变更行。
- `allow_cloud`、`allow_llm`、`allow_display` 默认关闭，权限等级按配置计算为公开/内部/受限。未许可模型处理时接口只返回阻断状态；一次提取只允许一份授权资料。
- AI 输出只按字段 `AI写入权限` 过滤：禁止字段丢弃，仅建议字段进入候选值，直接写入字段仍需类型和规则校验。AI 证据必须由服务端在真实资料中再次定位，不能把无法定位的摘录标记为已核验。
- 私人档案仅按真实登录用户隔离；公共案例、官方认定和证据登记是共享只读参考，不会自动变成用户私人档案或公共 RAG 内容。

## API

前缀为 `/api/v1/ich-archives`，包括：

`GET /config/report`、`GET /categories`、`GET /field-schema`、`GET /references`、`GET /case-mappings`、`POST /import-resources`（管理员）、`POST /`、`GET /`、`GET /{id}`、`PATCH /{id}`、`POST /{id}/extract`、`POST /{id}/validate`、`POST /{id}/finalize`、`POST /{id}/review`、`POST /{id}/archive`、`POST /{id}/evidence`、`GET /{id}/candidates`、`POST /{id}/candidates/{candidate_id}/decision`、`GET /{id}/code-history`、`GET /{id}/export?format=markdown|json|xlsx`。

所有私人档案接口都执行服务端所有者校验；生产模式不接受 `X-User-ID` 作为身份来源。

## 页面使用

登录后从左侧“非遗资源建档”进入。页面显示当前用户可访问的档案统计、搜索和一级/二级/生命周期筛选。新建草稿时可选择当前项目的一份资料或引用 TP01—TP12 公共案例，并单独确认云端、模型和展示许可。详情页通过同一字段配置生成动态表单，支持分类/AI 提取、保存、校验、确认建档、证据提示及 Markdown/Excel 导出。

## 本地验证

当前新增自动化测试覆盖资源计数、案例分类、动态字段、权限阻断、档案编码历史和双用户隔离；全量 `pytest` 与 `frontend/npm run build` 应在本地执行后再作为交付结果记录。未提供真实 SMTP、真实外部模型或完整证据附件时，不把相应流程标记为已完成。

## 已知边界

- 证据附件缺失时只能保留登记索引，不能完成原件级核验。
- `region_code` 不由模型生成，需人工或权威行政区划表补齐。
- 批量导入、图片/音频/视频多模态著录、重复项目识别和关系网络属于后续迭代。
