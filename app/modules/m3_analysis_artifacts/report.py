"""Shared report projection. Keep evidence tokens in the verifier's copy only."""
import re


def table(headers, rows):
    def line(values):
        return "| " + " | ".join(str(v).replace("|", "｜").replace("\n", " ") for v in values) + " |"
    return [line(headers), "|" + "---|" * len(headers), *(line(row) for row in rows), ""]


def source(row):
    loc = row.get("locator") or {}
    return " · ".join(str(x) for x in (row.get("file_name") or row.get("source_title"),
                                        loc.get("page"), loc.get("row_id") or loc.get("line")) if x)


def public_copy(content):
    return re.sub(r"\s*\[ev_[\w-]+\]", "", content)


def render_analysis(run):
    out = run.output_json or {}
    title = {"qualitative": "质性分析报告", "multi_source": "多源综合分析报告",
             "quantitative": "问卷定量分析报告"}.get(run.analysis_type, "研究分析报告")
    lines = [f"# {title}", "", out.get("name") or "", "",
             "分析方法：" + (out.get("method") or run.method or title),
             "", "研究问题：" + out.get("research_question", ""), "",
             "分析已人工审核" if run.review_status == "APPROVED" else "分析草案，待人工核验", ""]
    if out.get("coding_version"):
        lines.extend([f"编码版本 · 第 {out['coding_version']} 版", ""])
    scope = out.get("scope") or {}
    metrics = [("资料", "source_count"), ("处理片段", "segment_count"), ("有效回答", "valid_answer_count"),
               ("语义单元", "unit_count"), ("概念", "concept_count"), ("编码", "code_count"), ("主范畴", "category_count"), ("子范畴", "subcategory_count")]
    lines.extend([" · ".join(f"{label} {scope[key]}" for label, key in metrics if key in scope), ""])
    legacy = not out.get("result_version") and any("同一访谈资料" in row.get("basis", "") for row in out.get("axial_codes", []))
    if legacy:
        lines.extend(["旧版结果按文件归组，未核验语义编码。以下解读仅供核对，请重新分析。", ""])
    elif out.get("core_findings"):
        lines.extend(["## 核心发现", ""])
        for item in out["core_findings"]:
            ids = "、".join(item.get("open_code_ids", []))
            lines.extend([f"### {item['title']}", "", item.get("detail", ""), "",
                          f"关联编码：{ids}" if ids else "", ""])
    if out.get("open_codes") and not legacy:
        lines.extend(["## 开放式编码" if out.get("selective_code") else "## 片段编码", ""])
        lines.extend(table(["编号", "初始概念", "原文摘录", "来源", "裁决"], (
            [c["code_id"], c["initial_concept"], c["raw_quote"], f"{source(c)} [{c['evidence_id']}]",
             "已确认" if c.get("review_status") == "ACCEPTED" else "待核验"]
            for c in out["open_codes"])))
    if out.get("axial_codes") and not legacy:
        lines.extend(["## 主轴编码", ""])
        lines.extend(table(["主范畴", "子范畴", "关联编码", "依据"], (
            [a["main_category"], a["sub_category"], "、".join(a["open_code_ids"]), a.get("basis", "")]
            for a in out["axial_codes"])))
    core = out.get("selective_code")
    if core and not legacy:
        lines.extend(["## 选择性编码", "", "核心范畴：" + core["core_category"], "", core["relationships"], ""])
        for edge in core.get("relations", []):
            lines.append(f"- {edge['source']} → {edge['target']}（{edge['label']}）")
    if out.get("framework_matrix"):
        lines.extend(["", "## 框架矩阵", ""])
        lines.extend(table(["案例资料", "维度", "摘要", "编码"], (
            [m["case"], m["dimension"], m["summary"], m["code_id"]] for m in out["framework_matrix"])))
    if out.get("status") == "extracted":
        lines.extend(["## 来源证据", "", *(f"- {source(v)}：{v['quote']} [{v['evidence_id']}]" for v in out["views"])])
    for t in out.get("tables") or []:
        lines.extend(["", "## " + t.get("title", "统计表"), "", *table(t["headers"], t["rows"])])
    if out.get("descriptive"):
        lines.extend(["", "## 描述性统计", ""])
        lines.extend(table(["变量", "有效记录", "缺失", "均值或频数"], (
            [name, row.get("valid_n", ""), row.get("missing", ""),
             row.get("mean", "、".join(f"{f['label']} {f['count']}" for f in row.get("frequencies") or []))]
            for name, row in out["descriptive"].items())))
    for group in out.get("group_findings") or []:
        lines.extend(["", f"## {group['group']}", "", f"资料 {group['source_count']} 份，片段 {group['segment_count']} 条。"])
    if out.get("ai_summary"):
        lines.extend(["", "## AI 解读", "", str(out["ai_summary"])])
    if out.get("conclusion") and not legacy:
        conclusion = out["conclusion"]
        lines.extend(["", "## 核验提示", "", "\n".join(conclusion) if isinstance(conclusion, list) else conclusion])
    lines.extend(["", "## 研究局限", "", *["- " + item for item in out.get("limitations", [])], ""])
    return "\n".join(lines)
