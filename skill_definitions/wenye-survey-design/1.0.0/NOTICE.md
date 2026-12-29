# 第三方来源与许可声明（NOTICE）

本 Skill（`wenye-survey-design`）改编自：

- 项目：AlterLab Academic Skills
- 仓库：https://github.com/AlterLab-IEU/AlterLab-Academic-Skills
- Skill：`skills/research-tools/alterlab-survey-design`（版本 1.1.0）
- 固定提交：`ef837de0630953922228d16e20f41ca160a8c187`（2026-12-10）
- 许可：MIT License，Copyright (c) 2026 AlterLab Creative Technologies Laboratory

## 改编范围

问野 WENYE AI 在原作基础上做了以下修改，未改变原作的方法学主张：

1. 全文中文化，并按问野 Skill 契约（`survey_design_input` / `survey_design_output`）重构输出结构；
2. 移除了原作声明中的网络工具（WebFetch / WebSearch / Bash），本 Skill 只声明模型调用；
3. 将「检索已有成熟量表」改为「只使用用户提供或可核查出处的量表」，并强制
   `scale_source_type`（自编 / 公开可用成熟量表 / 用户合法提供）与出处、许可说明；
4. 将样本量计算改为必须写明公式与代入值，否则只能标 `not_calculated`；
5. 删除了在线问卷平台的开通指引，仅保留选型参考，本系统不代为开通任何平台；
6. 保留原作的常用参考书目，但明确其为「方法学参考」，不得作为本研究已读文献的证明。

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

原始资源在 `third_party_refs/alterlab-academic-skills/` 下保留，commit 与逐文件哈希见
`third_party_refs/_meta/sources.json` 与 `source-hashes.txt`。
