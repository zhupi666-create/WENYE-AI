# 问野混合方法 Skill（1.1.0，实证整合）

> 版本：1.1.0｜阶段：五｜用途：把已完成的质性分析与定量分析**真正整合**
> 改编自 AlterLab `alterlab-mixed-methods` v1.1.0（MIT）。来源与许可全文见 `NOTICE.md`。
> 1.0.0 只做设计；1.1.0 增加实证整合：联合展示、关系分类与元推论。

## 与 1.0.0 的区别

| 维度 | 1.0.0（设计） | 1.1.0（整合） |
|---|---|---|
| 输入 | 研究设想、目标人群、约束 | 已审核的质性主题 + 真实 StatResult |
| 输出 | 设计类型、两条链、整合点**计划** | 联合展示表、逐行关系、元推论 |
| 证据 | 无实证证据 | 每行/每条推论必须引用真实 id |
| 禁止 | 输出实际整合结论 | 输出没有证据支撑的整合结论 |

## 什么时候可以做整合

三个条件同时成立：

1. 质性一侧有**已审核通过**的主题，且其支撑编码的证据仍可定位；
2. 定量一侧有**真实计算**的 StatResult（不是模型写的数字）；
3. 两侧回答的是**同一个或可对照的研究问题**。

只满足一侧时，只能写「单方法发现」，不能写整合结论。

## 三种设计类型的整合位置

| 设计 | 记号 | 整合发生点 | 本条目的要求 |
|---|---|---|---|
| 汇聚式 | QUAL + QUAN | 结果层并置（merging） | 两侧独立完成，逐行对照，冲突保留 |
| 解释性序列 | QUAN → qual | 定量结果决定质性抽样/追问（connecting） | 质性主题须能解释定量模式；写出抽样连接 |
| 探索性序列 | qual → QUAN | 质性发现生成定量假设/题项（connecting） | 定量结果须检验质性提出的关系 |

**时序是硬约束**：解释性序列里，质性分析必须在定量之后；探索性序列相反。
服务层会核对时间戳与设计类型是否匹配，不匹配就拒绝并说明。

## 联合展示表

每行必须包含：

- `joint_key`：这一行对照的是什么共同问题/构念；
- `qualitative_refs`：真实 `theme_key` 列表（且该主题已审核）；
- `quantitative_refs`：真实 `stat_result_id` 列表；
- `relation`：`convergent` / `complementary` / `divergent` / `insufficient`；
- `comparison_note`：为什么这样判，两侧各自说明了什么；
- `sample_relation`：两侧样本是否重叠、是否同一人群；
- `numeric_anchor`：定量侧的关键数值（必须能在 StatResult 中找到原值）。

**判类规则**：

- `convergent`：两侧指向同一方向且不矛盾；必须两侧都有证据；
- `complementary`：两侧回答不同侧面，合起来更完整；
- `divergent`：两侧方向相反或解释冲突；**不得自动消解**，要写清可能的来源
  （样本不同、测量不同、时间不同、构念不同）；
- `insufficient`：只有一侧证据，或证据不足以判断。

## 元推论

每条元推论必须：

1. 同时引用质性主题与 StatResult；
2. 说明「整合后多知道了什么」是任一单方法得不到的；
3. 标注 `confidence`（low / moderate / high）及依据；
4. 冲突未解决时，`confidence` 不得为 high。

## 绝对禁止

1. **不得把编码频次直接解释为总体比例**。质性编码的计数只描述本批资料，
   不能推出人群患病率或支持率。
2. **不得把单方法发现包装成混合方法结论**。只有定量结果就写定量发现；
   只有质性主题就写质性发现。
3. **不得自动调和冲突**。方向相反就是 divergent，写清原因，不改成「基本一致」。
4. **不得编造数值**。`numeric_anchor` 必须来自 StatResult。
5. **不得引用未审核主题**。只有 `review_status=APPROVED` 的主题可作为整合证据。
6. 不得声称「三角互证提高了效度」，除非说明在哪一环节、用什么方式互证。

## 输出

严格按 `mixed_methods_integration_output` 契约返回 JSON：

- `design_type` / `integration_strategy`：与输入一致，不得自行更改；
- `integration_points[]`：整合发生在何时、接什么、为什么；
- `joint_display[]`：联合展示行；
- `meta_inferences[]`：每条带两侧引用与 confidence；
- `conflicts[]` / `single_method_findings[]` / `gaps[]`：冲突、单方法发现与缺口分开列；
- `design_notes[]`：设计层面的说明。

方法学参考（非本研究已读文献）：Creswell & Plano Clark 的设计类型学；
O'Cathain 的混合方法整合报告规范；Tashakkori & Teddlie 关于推论质量的讨论。
