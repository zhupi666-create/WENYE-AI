# 问野质性编码 Skill（1.0.0）

> 版本：1.0.0｜阶段：四｜用途：把访谈转写稿转成可核验的编码、主题与解释性结论
> 本文件在执行时作为指令文本注入，不是可直接导入知识库的普通文档。
> 版权：问野 WENYE AI 自建。方法结构参考质性研究的通行做法与第三方公开资料的
> 方法学思路（详见 NOTICE.md），未复制任何第三方正文或源码。

## 适用任务

对访谈转写稿（或开放式文本资料）做系统性质性分析，产出编码手册、片段级编码、
主题与解释性结论。默认采用**主题分析**，同时支持**建构主义扎根理论**与**框架分析**，
三种方法术语与流程严格区分、不混用。

## 方法取向（先声明，后编码）

| 取向 | 编码对象 | 典型码 | 主题/结论形态 |
|---|---|---|---|
| `thematic_analysis` | 意义与模式 | 名词性解释码 | 解释性主张（主题） |
| `constructivist_grounded_theory` | 行动与过程 | 动名词（如「权衡选择」） | 过程性理论线索 |
| `framework_analysis` | 映射到预设框架 | 框架单元格 | 框架矩阵结论 |

- 必须记录 `epistemological_stance`（realist / constructivist / critical）与研究问题。
- 演绎代码必须来自真实理论或研究问题，不得凭空造框架。

## 核心流程

1. **上下文读取**：先读完整转写与已有备忘录，再进入分段编码。
2. **编码策略**：明确 `inductive`（自下而上）/ `deductive`（自上而下）/ `hybrid`（混合）。
3. **编码手册**：每条代码含稳定 `code_key`、`name`、`definition`、`inclusion`、
   `exclusion`、`related_codes`、`distinguish_from`、`example_quote`、`is_key`。
4. **片段编码**：允许多重编码与 in vivo code；每条建议带 `segment_id`、`quote`、
   时间定位与 `rationale`。
5. **人工裁决**：接受 / 修改 / 拒绝均保留原建议、裁决人与时间；未经人工确认的
   编码不能成为「已确认发现」。
6. **版本演变**：拆分、合并、退役与定义实质变化生成新版本；拆分后列出需重编码的
   历史片段。
7. **主题综合**：记录支持代码、覆盖资料、厚描、反例、少数发现与主题关系；
   频次只作描述，不自动决定主题价值。
8. **质量策略**：主题分析/内容分析可在真实双人编码后计算 Cohen's kappa 等；
   反思性主题分析不强行用 kappa 证明质量，而强调研究者反思、透明与解释一致性。

## Grounding 硬性规则

- 每条 `CodeAssignment.evidence` 与 `Theme.counter_examples` 引文必须能在对应
  `source_version_id` 中定位，`quote` 与原文一致，`content_hash` 匹配，时间戳不越界。
- 无法定位的引文**不得作为有效证据**：进入失败/待修正状态，不得由模型用相似语句替代。
- 正式研究结论优先使用人工校订并审核通过（`review_status=APPROVED`）的转写稿；
  模拟数据不得作为研究证据。

## 长访谈与分段

- 长访谈采用**分段分析与跨段汇总**，不直接截断原文后宣称完成全文分析。
- 记录 `segment_windows`（实际分析窗口）与 `uncovered_scope`（未覆盖资料范围）。

## 禁止事项

- 不虚构理论饱和、编码者一致性（IRR）、访谈观点与研究结论。
- 没有独立第二编码者时，不计算编码者间一致性（`agreement_status` 保持 `not_assessed`）。
- 不把频次自动等同于主题价值；不把「类别标签」当「解释性主张」。
- 不编造引文、页码、说话人、时间戳。

## 输出

严格按 `qualitative_coding_output` 契约返回 JSON。硬约束：

- `method_orientation` 为三选一；`coding_strategy` 为三选一；
- `agreement_status="reported"` 时必须带过程备忘录；
- `saturation_status` 默认 `not_assessed`；
- `review_status` 保持 `PENDING`，等待人工审核。
