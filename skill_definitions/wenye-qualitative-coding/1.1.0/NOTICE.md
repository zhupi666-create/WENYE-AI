# 第三方来源与许可声明（NOTICE）

本 Skill（`wenye-qualitative-coding`）为**问野 WENYE AI 自建**，未复制任何第三方
正文或源码。方法结构参考了以下公开资料的方法学思路（仅作方法参考，不构成来源
依赖，亦不触发其许可的再分发义务）：

## 方法参考来源

1. **Murage / qualitative-coding**（Ferrox Labs）
   - 仓库：https://github.com/ferroxlabs/murage
   - 子目录：`skills-library/qualitative-coding`（版本 1.0.0）
   - 固定提交：`fa55ef18fd7c36d367ee476df156aa49faac81a0`
   - 参考点：编码手册要素（定义/纳入/排除/边界引文/相近代码区别）、编码策略
     （归纳/演绎/混合）、主题综合、反例检索、饱和度判定方法。
   - 许可核验结论：仓库根 AGPL-3.0 与子库 Apache-2.0 存在层级冲突，标记
     `legal_review_required`；本 Skill **仅参考方法思路，不复制其正文**。

2. **OpenVerbatim**（Vellum Works）
   - 仓库：https://github.com/Vellum-Works/openverbatim
   - 固定提交：`01d8dd70faf54f16a322f8275e61cb4ea20a52e0`
   - 许可：Apache-2.0
   - 参考点（四个设计思路）：证据定位（编码结论绑定转写片段与字符偏移）、
     人工审核状态机（PENDING → ACCEPTED / EDITED / REJECTED 并保留操作者与时间）、
     审核动作 append-only 与撤回级联、前端乐观更新与回滚。
   - 本项目仅借鉴设计思路，未复制其代码。

## 自建范围

本 Skill 的全部正文（SKILL.md）、契约（`qualitative.py`）与实现均为问野团队编写。
若未来需要正式改编上述任一来源的实现，须先取得版权人确认并按相应许可补充归属
与 NOTICE 记录。
