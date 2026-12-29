# 1.1.0 变更说明

`wenye-qualitative-coding` 1.1.0 相对 1.0.0 的方法层优化。本版**只改 SKILL.md**，不动契约、程序代码与 NOTICE 归属声明（NOTICE 沿用 1.0.0）。

## 一、相对 1.0.0 的新增

1. 明确「只负责编码分析」的边界，补充方法选择规则与认识论立场/编码策略的执行提醒。
2. 编码手册补「新增/合并/拆分/修改/退役」五类修订判断。
3. 主题/类别/框架各自的中心概念、反例审查、跨案例比较与备忘录要求。
4. 异常处理表：缺少研究问题、未授权/未脱敏、转写未校订、定位/hash 缺失、代码冲突、反例、方法冲突等情形。
5. 输出字段与枚举的逐项硬约束 + 执行前自检清单。

## 二、对齐真实实现的关键修正（1.1.0 专属）

| 项目 | 修正内容 |
|---|---|
| SKILL.md 长度 | 从优化稿 9026 字符压到 **6000 字符**，不触发 `skill_loader_char_budget` 截断，§7/§8 硬约束完整保留 |
| references 引用 | 删除「先读取 references/xxx」悬空指令（运行时不会加载，且 manifest `required_context=[]`） |
| `segment_id` | 明确由系统切分给定，模型不得自造（否则 `segment_not_found`） |
| `quote` | 明确必须是单片段文本的连续子串，禁止跨段引用（`verify_quote` 用子串匹配） |
| `content_hash` | 明确模型留空、由后端回填校验，不得编造（模型拿不到 hash） |
| 扎根理论流程 | 与引擎 `METHOD_PROTOCOLS` 对齐为 open→focused，避免与三级编码表述冲突 |
| `codebook_id` | 补上 `CodingSessionInput` 的 `codebook_id`（演绎/混合编码的代码来源） |
| `origin` 字段 | 补上 `CodeAssignment.origin`（`ai`/`human`） |

## 三、落地步骤（未自动完成）

1. 管理员在后台对 `wenye-qualitative-coding` **启用 1.1.0**（`enabled_version` 只认 `status=enabled` 的版本，当前仍指向 1.0.0）。
2. 若希望「先读方法规范」真正生效，需在 `engine.py` 补 `load_context` 调用并给 manifest 填 `required_context`（本版暂未做，避免超预算）。
3. 在工作台跑测试案例（TC-01/02/03），重点验证：单段引文、content_hash 留空、跨段引文拒绝、长文本分窗。

## 四、未改动

- `manifest.json` 的契约、权限、网络、超时、字符上限字段；
- `NOTICE.md` 的归属、许可与来源声明；
- `qualitative.py`、`base.py`、`__init__.py` 及全部程序代码；
- 1.0.0 原文件。
