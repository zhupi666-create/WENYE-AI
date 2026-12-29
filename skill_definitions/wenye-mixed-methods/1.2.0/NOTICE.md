# 第三方来源与许可声明（NOTICE）

本 Skill（`wenye-mixed-methods` 1.2.0）改编自：

- 项目：AlterLab Academic Skills
- 仓库：https://github.com/AlterLab-IEU/AlterLab-Academic-Skills
- Skill：`skills/research-tools/alterlab-mixed-methods`（版本 1.1.0）
- 固定提交：`ef837de0630953922228d16e20f41ca160a8c187`（2026-12-10）
- 许可：MIT License，Copyright (c) 2026 AlterLab Creative Technologies Laboratory

## 版本沿革

| 版本 | 能力 | 契约 |
|---|---|---|
| 1.0.0 | 仅研究设计 | `mixed_methods_design_*` |
| 1.1.0 | 仅实证整合 | `mixed_methods_integration_*` |
| 1.2.0 | 设计 + 整合（同一版本，按 `contracts` 分流） | 主契约 `mixed_methods_integration_*`，附加 `design` → `mixed_methods_design_*` |

1.2.0 的成因：1.1.0 把 manifest 的输入输出契约整体替换为整合契约，阶段二的
「混合方法设计」在 `run_skill` 的输入校验阶段必然被整合契约拒绝，且 SKILL.md
也不再包含设计方法学。1.2.0 把两部分正文合并、在 manifest 中同时声明两组契约，
设计链路显式点名 `contract_task="design"`，整合链路继续走主契约。

## 改编范围

1. 全文中文化；
2. 移除原作的网络检索工具与软件操作指引；
3. 设计部分保留 1.0.0 的全部内容：四种基本设计、两条链、整合点五问、质量判据、
   可行性与风险、`design_only` 硬约束；
4. 整合部分保留 1.1.0 的全部内容：联合展示表、关系分类
   （convergent/complementary/divergent/insufficient）、元推论与契约校验；
5. 设计路径沿用 1.0.0 的资料同意口径（`requires_source_consent=false`，
   与 `wenye-research-design` 1.1.0、`wenye-interview-design` 1.0.0、
   `wenye-survey-design` 1.0.0 一致）；整合路径的真实证据约束由服务层强制
   （已审核主题 + 真实 StatResult），不依赖该开关；
6. 删除了原作的软件选型推荐，仅保留方法学要点；
7. 合并两条路径共同的禁止事项：编码频次不得当总体比例、单方法发现不得包装为
   整合结论、冲突不得自动调和、不得编造数值、不得引用未审核主题。

## MIT License 原文

```
MIT License

Copyright (c) 2026 AlterLab Creative Technologies Laboratory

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

原始资源保留在 `third_party_refs/alterlab-academic-skills/`，commit 与逐文件哈希见
`third_party_refs/_meta/sources.json` 与 `source-hashes.txt`。
