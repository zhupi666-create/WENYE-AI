# 第三方来源与许可声明（NOTICE）

本 Skill（`wenye-statistical-analysis`）改编自：

- 项目：K-Dense scientific-agent-skills
- 仓库：https://github.com/K-Dense-AI/scientific-agent-skills
- Skill：`skills/statistical-analysis`（版本 2.0，frontmatter `metadata.version`）
- 固定提交：`06ce43d059369d7e1d7c3dad9f9df57c120f9368`（2026-12-07）
- 许可：MIT License，Copyright (c) 2025 K-Dense Inc.

## 改编范围

1. 全文改写为中文，并按问野契约 `statistical_interpretation_output` 组织输出；
2. **移除全部计算代码与 `Bash(python:*)` 工具声明**：原作直接调用 pingouin 计算，
   问野要求统计量只来自受控执行器，且明确不引入 pingouin（GPL-3.0）；
3. 移除贝叶斯章节与 PyMC/ArviZ 依赖指引（首期不实现贝叶斯模型），仅在
   「暂缓方法」中说明；
4. 移除 matplotlib/seaborn 绘图指引（图表由前端渲染，不在 Skill 内生成文件）；
5. 补充问野的硬约束：解释中的数值必须能在 `StatResult` 中找到，服务端逐一对账；
6. KMO/Bartlett/EFA 的操作细节**不是**本 Skill 提供的：原技能未覆盖，
   问野按 scipy/numpy 的标准公式实现，并已与独立计算结果交叉核验（见阶段五报告）。

## 未复制的部分

原作 `references/` 下 5 篇参考文档与 `scripts/assumption_checks.py` 未逐字复制；
问野只吸收其方法学要点（检验选择、前提检查、效应量、报告规范），重新表述后写入
本 SKILL.md 与 `references/method_selection.md`。原脚本依赖 matplotlib 且会在用户
目录写字体缓存，问野未采用。

## MIT License 原文

```
MIT License

Copyright (c) 2025 K-Dense Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

原始资料保留在 `third_party_refs/k-dense-scientific-agent-skills/`，commit 与逐文件
哈希见 `third_party_refs/_meta/sources.json` 与 `source-hashes.txt`。
