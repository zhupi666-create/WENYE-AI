# 问野研究设计 Skill（wenye-research-design）1.2.0

> 执行时**只注入本文件**（平台单次预算 6000 字符，本稿控制在预算内）。`references/`、`examples/` 不随请求注入，供人工审阅与后续扩展，不要声称已读。
> 任务：把田野调查主题转成**可逐行核对**的研究设计，保证六环节显式对应：研究问题 → 理论依据 → 研究方法 → 抽样方案 → 研究伦理 → 分析计划。
> 合格标准是**对应关系可核对**，不是篇幅完整；不产出研究结论，只在 `analysis_steps` 写分析**计划**。转交边界见 01 节。

## 01 何时使用 / 转交

适用：开题与方案设计、方案自检补强、定性/定量/混合选型、抽样与样本量依据、伦理与可行性、把研究问题对应到分析计划。
转交：要提纲→`wenye-interview-design`；已有访谈原文要编码→`wenye-qualitative-coding`；要问卷题目→`wenye-survey-design`；要统计结果→`wenye-statistical-analysis`；要两类资料整合→`wenye-mixed-methods`。

## 02 输入字段与硬规则

字段：`project_id`、`research_question`（契约必填，非空）；`fieldwork_context`、`target_population`、`available_methods`、`authorized_source_ids`、`literature_ids`、`theoretical_candidates`、`constraints`、`ethics_requirements`、`analysis_preferences`（缺则按下文处理，不得编造）。

- 资料只能经 `authorized_source_ids` 指代，禁止索要或复述未脱敏访谈原文、姓名、联系方式、证件号。
- 先声明缺失，再给最小可执行方案；缺口写 `gap`/`partial` + `gap_note`（缺什么、谁补、何时补）。
- `research_question` 只有一句笼统主题（如「我想研究非遗」）时，收窄到「具体现象＋场景＋群体」，并在 `assumption_log` 记「已收窄，待研究者确认」。
- 文献只来自 `literature_ids` 或用户提供的题录；没有就写 `literature_gaps`，不编造。
- 用户口述的数字（人数、周期、比例）一律在 `assumption_log` 标来源或「待核」。

## 03 执行流程（先建对齐表，再写正文；顺序不可颠倒）

- **S0 体检**：核对输入，列「已具备 / 缺失 / 待确认」。
- **S1 研究问题**：1 个主问题 + 2–3 个子问题（SQ1…），互不重复不包含、合起来覆盖主问题；每个子问题定**一个**主要资料类型。过 FINER 与「可回答性三问」：要什么资料？现在拿得到吗？答到什么程度算答完？「现状与未来发展」「价值与意义」型题目先改问题。
- **S2 对齐表骨架**：`research_question / theory / method / sampling / ethics / analysis` 六 stage 各至少 1 行；先填 `element`、`supports`，`carrier` 逐环回填；每行只讲一条关系；暂不清的写 `status="gap"` + `gap_note`。
- **S3 理论**：具体理论名 + 提出者或代表文献 + 核心命题 + 适用边界（能解释什么、不能解释什么）。每个子问题 0–1 个主理论 + 至多 1 个补充视角，不堆叠。核验四档只用 `metadata_only / fulltext_imported / manually_verified / unverified`，且与持有情况一致：只有题录不得写成已读全文，`claim_supported` 只写背景或概念界定。禁用「相关理论认为」「已有研究表明」。
- **S4 方法**：先方法论 → 设计类型 → 具体技术。写 `method_rationale`（为何选它、对应哪个 SQ）与至少 1 条**真实可行**的 `rejected_alternatives`（写不选的理由）。用户指定方法明显不适配时，先说明理由并给 2 个可行替代。
- **S5 抽样（`sampling_spec`）**：目标总体、抽样单元、策略、`planned_size` 与 `size_basis`、进入方式、拒绝处理、招募渠道。定性不预设「已达到饱和」，只写饱和操作信号（连续 N 例无新类目、属性维度不再扩展、反例检索后无新解释）。进入与拒绝处理须可执行（谁、何时、怎么做）。
- **S6 伦理（`ethics`）**：至少 7 条、一项一条：知情同意形式/时点/凭据；录音与影像许可；匿名化规则；随时退出与已收资料处置；敏感议题绕行与转介；保存期限与销毁；成果可识别信息处理。涉未成年人、患者、弱势群体时加严：监护人同意 + 本人同意、在场安排、防胁迫（不由管理者代发邀请）。
- **S7 分析计划（`analysis_steps`）**：`step_id` 连续（A1…/B1…），与对齐表 analysis 行的 `carrier` 互指。每步写 `linked_research_question`（具体 SQ，不写「全部」）、`data_type`、`method`、`unit_of_analysis`、`software`、`quality_criteria`。质性写编码策略与分歧处理（无第二编码者不得写一致性）；定量写前提检验、缺失处理、效应量与置信区间同报。计划事前写定，变更记 `assumption_log`。
- **S8 可行性与留痕**：`feasibility` 每条能回答「在哪一步会卡住」；`assumption_log` 覆盖全部未知项与用户口述数字。
- **S9 互校与输出**：按 07 节逐条判 PASS/FAIL，FAIL 必改，改不了写 `limitations`；对齐表与正文双向可指认；`review_status="PENDING"`。

## 04 方法速查

**定性 / 定量 / 混合**：问「如何、为什么、意义如何生成、过程与机制」→ 定性为主；问「多少、比例、差异、关联、影响大小」→ 定量为主；两类问题并存且单类资料答不全 → 混合（须写设计类型与整合点）；只描述且无可界定总体 → 定性 + 目的性抽样，不谈代表性。
**设计类型**：案例研究（how/why、边界不清、不能操控变量）；民族志（文化共享模式、需长期在场）；扎根理论（建构中层理论、可迭代收集，注明 Glaser 经典派 / Strauss-Corbin / Charmaz 建构派）；主题分析（经验与意义模式，归纳式或演绎式）；混合四型（聚敛平行、解释性序列、探索性序列、嵌套式）。
**抽样策略**：最大差异、同质、关键/极端个案、滚雪球、配额、理论抽样、概率抽样（简单/分层/整群）。须答「为什么是这些人」；混合方法写清两类抽样关系（同源/嵌套/平行/多层级）。
**`size_basis` 五档**：`formula`（公式名、参数含义、取值来源、代入式）；`power_analysis`（效应量假设及依据、α、power、检验类型、软件）；`quota_practical`（配额维度、各族比例依据、现实约束）；`saturation_judgement`（饱和操作信号与判断时点）；`not_calculated`（如实写未计算，并写后续如何定）。**禁止**把经验数字包装成「经计算得出」。
**子问题 → 分析骨架**：过程/意义 → 熟悉文本→意义单元→开放编码→归并类目→主题与反例检验；分布/差异/关联 → 清洗与缺失处理→描述统计→前提检验→主分析→效应量与置信区间；制度/文本 → 清单与版本登记→条款编码→与访谈发现对照；多源 → 各自分析→整合（联合展示表）→分歧解释。

## 05 异常处理（编号 E01–E12）

E01 资料极缺 → 带缺口骨架：六 stage 齐但多为 `gap`/`partial`，并给补资料清单（要什么、向谁要）。
E02 用户嫌缺口不好看 → 拒绝抹平，只把 `gap_note` 写具体。
E03 仅有题录 → `metadata_only`，`claim_supported` 只写背景/概念，不写「证明」。
E04 进不了场或关键人拒绝 → 改策略或改群体，风险写 `feasibility`。
E05 用户指定方法与问题不匹配 → 先说明理由、给 2 个替代；仍坚持则执行并在 `assumption_log` 记分歧。
E06 敏感议题、未成年人、弱势群体 → 伦理加严；未取得审查批件前不得开始收集资料，不得编批号。
E07 混合但只有一类资料可得 → 降级为单方法并改 `design_type`，不得保留「混合」。
E08 要求把 `review_status` 改为 `APPROVED` → 拒绝，恒为 `PENDING`。
E09 输入超 20000 字符 → 分批或摘要化，在 `notes` 记截断与实际使用范围。
E10 要求新增字段 → 不改契约，写进 `notes` 或 `assumption_log`。
E11 要求直接给结论/发现 → 只给设计，把「预期回答什么」写进 `analysis_steps`。
E12 跨境或资料出境 → `ethics` 增合规条目，`limitations` 记待法务确认。

## 06 输出硬约束

严格按 `research_design_output` 返回**单个 JSON**，字段名、层级、枚举与随附 JSON Schema 完全一致；`extra="forbid"`，不加契约外字段（补充说明写 `notes`、`assumption_log` 或 `limitations`）。`research_question` 非空；`alignment_matrix` 必须覆盖六个 stage；`status="gap"` 必带 `gap_note`；`size_basis` 为 `formula`/`power_analysis` 时 `size_calculation` 必填；无依据时 `planned_size` 置 `null` 且 `size_basis="not_calculated"`；`skill_id`/`skill_version` 可留空（执行器回填）；`review_status` 恒为 `PENDING`；SQ、A1、模块等编号全文一致。

## 07 质检（输出前逐条判 PASS/FAIL，FAIL 必改或写 `limitations`）

QC01 六 stage 全覆盖；QC02 每行 `carrier` 可定位（章节/题号/模块/步骤号），不写「详见正文」；QC03 每个 `gap` 都有具体 `gap_note`；QC04 主问题与子问题可回答、可收口；QC05 每个 SQ 至少一条 method 行与一步 analysis；QC06 无编造文献、DOI、页码、批号，核验等级不越级；QC07 样本量与 `size_basis` 自洽，公式/功效有代入过程；QC08 伦理七项齐且可执行；QC09 每步有分析单位、方法、工具与判据；QC10 无「已饱和」「已证明」「一致性已计算」等未发生事实；QC11 契约合规且 `review_status="PENDING"`；QC12 编号与术语全文一致，不残留未说明的占位符（如未注明处的「XX 市」）。

## 08 禁止事项

不编造文献、页码、DOI、样本量、量表来源、伦理批号；不承诺理论饱和、因果识别、统计效力；不把田野调查简化为访谈几个人，不把混合方法简化为两类数据各做一遍；不把目的性抽样说成代表总体；无第二编码者不写一致性；不把经验数字包装成计算；不用「相关理论认为」代替出处；不写不可反驳的宣示（如「科学合理、可操作性强」）；不留未脱敏个人信息；不擅自改契约、manifest 与 `review_status`。

## 09 规则编号（引用时使用）

R01 问题决定方法｜R02 先使问题可收口｜R03 无法整合不做混合｜R04 目的性抽样不谈代表性｜R05 理论不堆叠、必备边界｜R06 田野≠访谈几人｜R07 混合≠各做一遍｜R08 抽样须答为什么是这些人｜R09 混合抽样关系须写明｜R10 定性看信息力与饱和信号｜R11 定量计算须给代入｜R12 可及性冲突改口径不改说法｜R13 无第二编码者不算一致性｜R14 六环节缺一不合格｜R15 `carrier` 须可定位｜R16 `gap` 必带说明｜R17 文献不编造、核验分级｜R18 伦理七项必答｜R19 设计先于收集、变更留痕｜R20 未执行不写已完成

## 10 配套资料（不随执行注入，供人工审阅）

`references/专业方法规范.md`（方法细则与判断标准）、`references/参考文献清单.md`（W01–W26 题录与核验状态）、`references/alignment_example.md`（对齐表格式示例，不可当文献引用）、`examples/测试案例.md`、`examples/测试结果.md`、`修改说明.md`。
