"""Deterministic extraction of already-aggregated statistics from Markdown reports.

A Markdown report that a research team produced outside this system contains
*summary* numbers, not respondent-level records.  This module therefore only

* reads numbers that are literally present in the report (tables and statements),
* keeps a line-level locator for every value so the researcher can verify it,
* and never derives a new statistic that the report itself did not state.

If a value cannot be read literally it is reported as missing instead of being
guessed.  The parser deliberately produces no respondent rows at all, so an
aggregated report can never be presented as raw questionnaire data.
"""

from __future__ import annotations

import re
from typing import Any

MAX_TABLES = 40
MAX_ROWS_PER_TABLE = 200
MAX_CHART_ITEMS = 24

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_SENTENCE_SPLIT = re.compile(r"[。；;！!？?\n]+")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$")
_MEAN = re.compile(r"均值\s*[:：]?\s*(\d+(?:\.\d+)?)")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_DISTRIBUTION = re.compile(r"(\d+(?:\.\d+)?)\s*分\s*[×xX*＊]\s*(\d+)")


def parse_statistics_markdown(text: str, *, file_name: str = "", source_title: str = "") -> dict[str, Any]:
    """Parse an aggregated statistics report into verifiable structures."""

    raw_lines = text.splitlines()
    sections: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    heading_stack: list[tuple[int, str]] = []

    index = 0
    while index < len(raw_lines):
        line = raw_lines[index]
        heading = re.match(r"^(#{1,6})\s+(.*)$", line.strip())
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            heading_stack = [(item_level, item_title) for item_level, item_title in heading_stack if item_level < level]
            heading_stack.append((level, title))
            sections.append({"level": level, "title": title, "line": index + 1})
            index += 1
            continue
        if _is_table_header(raw_lines, index):
            headers = _split_row(line)
            body: list[dict[str, Any]] = []
            row_start = index + 2
            cursor = index + 2
            while cursor < len(raw_lines) and raw_lines[cursor].strip().startswith("|") and raw_lines[cursor].strip():
                cells = _split_row(raw_lines[cursor])
                if len(cells) == len(headers):
                    body.append({"line": cursor + 1, "cells": cells})
                cursor += 1
                if len(body) >= MAX_ROWS_PER_TABLE:
                    break
            tables.append(
                {
                    "table_id": f"tb_{len(tables) + 1:02d}",
                    "title": (heading_stack[-1][1] if heading_stack else f"表格 {len(tables) + 1}"),
                    "section": _current_section(heading_stack),
                    "header_line": index + 1,
                    "row_start_line": row_start,
                    "headers": headers,
                    "rows": body,
                    "row_count": len(body),
                }
            )
            index = cursor
            continue
        index += 1

    tables = tables[:MAX_TABLES]
    metrics = _extract_metrics(tables)
    charts = _build_charts(tables)
    core_findings = _build_findings(tables, metrics, charts)
    conclusion = _extract_conclusion(raw_lines)
    evidence = _build_evidence(tables, file_name=file_name, source_title=source_title)

    limitations: list[str] = [
        "本结果来自研究者已有的汇总统计报告，不含受访者级原始数据，系统未重新统计、未补算未列明指标。",
        "所有数字均取自报告原文；报告未列出的样本量、频数或百分比不以推测方式补齐。",
    ]
    if not tables:
        limitations.append("未在报告中识别到 Markdown 统计表格，请确认报告使用标准表格格式。")
    if not metrics:
        limitations.append("未识别到可核验的统计指标，图表与核心发现仅依据表格文字生成。")

    return {
        "data_basis": "aggregated_report",
        "document": {
            "file_name": file_name,
            "source_title": source_title,
            "char_count": len(text),
            "section_count": len(sections),
            "table_count": len(tables),
            "metric_count": len(metrics),
        },
        "sections": sections,
        "tables": [
            {
                "table_id": table["table_id"],
                "title": table["title"],
                "section": table["section"],
                "headers": table["headers"],
                "rows": [row["cells"] for row in table["rows"]],
                "row_lines": [row["line"] for row in table["rows"]],
                "row_count": table["row_count"],
            }
            for table in tables
        ],
        "metrics": metrics,
        "charts": charts,
        "core_findings": core_findings,
        "conclusion": conclusion,
        "evidence": evidence,
        "limitations": limitations,
    }


def _is_table_header(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    head = lines[index].strip()
    separator = lines[index + 1].strip()
    if not head.startswith("|") or "|" not in head[1:]:
        return False
    if not separator.startswith("|"):
        return False
    if not _TABLE_SEPARATOR.match(separator):
        return False
    return len(_split_row(head)) >= 2


def _split_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [cell.strip().replace("`", "") for cell in value.split("|")]


def _current_section(stack: list[tuple[int, str]]) -> str:
    return " · ".join(title for _level, title in stack)


def _numeric(value: str) -> float | None:
    match = _NUMBER.search(str(value or ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _extract_metrics(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    metrics: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for table in tables:
        headers = table["headers"]
        mean_index = next((i for i, header in enumerate(headers) if "均值" in header or "统计值" in header or "频数" in header), None)
        n_index = next((i for i, header in enumerate(headers) if "样本量" in header or "分母" in header), None)
        label_index = next((i for i, header in enumerate(headers) if "选项" in header or "组别" in header), None)
        if label_index is None:
            label_index = next((i for i, header in enumerate(headers) if "题项" in header or "指标" in header), None)
        for row in table["rows"]:
            cells = row["cells"]
            if mean_index is None or mean_index >= len(cells):
                continue
            text = cells[mean_index]
            mean_match = _MEAN.search(text)
            percent_match = _PERCENT.search(" ".join(cells))
            if not mean_match and not percent_match:
                continue
            code = cells[0] if cells else ""
            label = cells[label_index] if label_index is not None and label_index < len(cells) else ""
            n_value = _numeric(cells[n_index]) if n_index is not None and n_index < len(cells) else None
            key = (str(code), str(mean_match.group(1) if mean_match else percent_match.group(1)), row["line"])
            if key in seen:
                continue
            seen.add(key)
            metrics.append(
                {
                    "metric_id": f"mt_{len(metrics) + 1:03d}",
                    "name": f"{code} {label}".strip(),
                    "value": float(mean_match.group(1)) if mean_match else float(percent_match.group(1)),
                    "unit": "分" if mean_match else "%",
                    "valid_n": int(n_value) if n_value is not None else None,
                    "source": table["title"],
                    "line": row["line"],
                    "raw": text,
                }
            )
    return metrics


def _build_charts(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    charts: list[dict[str, Any]] = []
    for table in tables:
        headers = table["headers"]
        label_index = next((i for i, header in enumerate(headers) if "选项" in header or "组别" in header), 1 if len(headers) > 1 else 0)
        means: list[tuple[str, float]] = []
        distributions: list[dict[str, Any]] = []
        percents: list[tuple[str, float]] = []
        for row in table["rows"]:
            cells = row["cells"]
            label = cells[label_index] if label_index < len(cells) else cells[0]
            joined = " ".join(cells)
            mean_match = _MEAN.search(joined)
            if mean_match:
                means.append((label or cells[0], float(mean_match.group(1))))
            points = [(float(score), int(count)) for score, count in _DISTRIBUTION.findall(joined)]
            if points:
                distributions.append({"label": label or cells[0], "points": points})
            percent_match = _PERCENT.search(joined)
            if percent_match and not mean_match:
                percents.append((label or cells[0], float(percent_match.group(1))))
        if len(means) >= 3:
            charts.append(
                {
                    "chart_id": f"ch_{len(charts) + 1:02d}",
                    "field": table["title"] or "各题均值",
                    "title": f"{table['title'] or '各题'} · 均值对比",
                    "type": "bar",
                    "labels": [label for label, _value in means[:MAX_CHART_ITEMS]],
                    "values": [round(value, 4) for _label, value in means[:MAX_CHART_ITEMS]],
                    "unit": "分",
                    "source": table["title"],
                    "note": "数值取自报告表格中写明的“均值”，系统未重新计算。",
                }
            )
            ordered = sorted(means, key=lambda item: item[1])
            for caption, target in (("均值最高题项", ordered[-1]), ("均值最低题项", ordered[0])):
                points = next((item["points"] for item in distributions if item["label"] == target[0]), None)
                if not points:
                    continue
                charts.append(
                    {
                        "chart_id": f"ch_{len(charts) + 1:02d}",
                        "field": target[0],
                        "title": f"{caption}「{target[0]}」· 分值分布",
                        "type": "bar",
                        "labels": [f"{score:g}分" for score, _count in points],
                        "values": [count for _score, count in points],
                        "unit": "人",
                        "source": table["title"],
                        "note": "数值取自报告表格中的“分值×人数”频数描述。",
                    }
                )
        if len(percents) >= 2:
            charts.append(
                {
                    "chart_id": f"ch_{len(charts) + 1:02d}",
                    "field": table["title"] or "比例",
                    "title": f"{table['title'] or '比例'} · 百分比",
                    "type": "bar",
                    "labels": [label for label, _value in percents[:MAX_CHART_ITEMS]],
                    "values": [round(value, 4) for _label, value in percents[:MAX_CHART_ITEMS]],
                    "unit": "%",
                    "source": table["title"],
                    "note": "数值取自报告表格中写明的百分比。",
                }
            )
    return charts


def _build_findings(tables: list[dict[str, Any]], metrics: list[dict[str, Any]], charts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    score_metrics = [item for item in metrics if item["unit"] == "分" and item["value"] is not None]
    by_table: dict[str, list[dict[str, Any]]] = {}
    for item in score_metrics:
        by_table.setdefault(str(item["source"]), []).append(item)
    for source, items in list(by_table.items())[:3]:
        highest = max(items, key=lambda item: item["value"])
        lowest = min(items, key=lambda item: item["value"])
        findings.append(
            {
                "title": f"{source} · 均值最高题项",
                "detail": f"{highest['name']}：均值 {highest['value']:.2f} 分"
                + (f"（有效样本量 {highest['valid_n']}）" if highest["valid_n"] else "")
                + "。该数值直接取自报告表格。",
                "source": source,
                "line": highest["line"],
            }
        )
        if lowest["metric_id"] != highest["metric_id"]:
            findings.append(
                {
                    "title": f"{source} · 均值最低题项",
                    "detail": f"{lowest['name']}：均值 {lowest['value']:.2f} 分"
                    + (f"（有效样本量 {lowest['valid_n']}）" if lowest["valid_n"] else "")
                    + "。与最高题项的差距需结合原报告口径理解。",
                    "source": source,
                    "line": lowest["line"],
                }
            )
        findings.append(
            {
                "title": f"{source} · 可核验题项",
                "detail": f"该表可读取均值的题项共 {len(items)} 个，题项均值区间 "
                f"{lowest['value']:.2f}–{highest['value']:.2f} 分（由报告所列均值取范围，未重新统计）。",
                "source": source,
                "line": items[0]["line"],
            }
        )
    percent_metrics = [item for item in metrics if item["unit"] == "%"]
    for item in percent_metrics[:4]:
        findings.append(
            {
                "title": f"比例指标 · {item['name']}",
                "detail": f"报告给出的比例为 {item['value']:g}%"
                + (f"（有效样本量 {item['valid_n']}）" if item["valid_n"] else "")
                + "。",
                "source": item["source"],
                "line": item["line"],
            }
        )
    if not findings:
        for table in tables[:2]:
            findings.append(
                {
                    "title": f"统计表 · {table['title']}",
                    "detail": f"该表共 {table['row_count']} 行、{len(table['headers'])} 列，具体数值见下方原始表格。",
                    "source": table["title"],
                    "line": table["header_line"],
                }
            )
    if charts and not any("图表" in item["title"] for item in findings):
        findings.append(
            {
                "title": "可视化依据",
                "detail": "图表由报告表格中写明的均值、频数与百分比生成，未引入报告之外的数字。",
                "source": charts[0]["source"],
                "line": None,
            }
        )
    return findings[:8]


def _extract_conclusion(lines: list[str]) -> list[str]:
    """Only sentences that the report itself states, kept verbatim."""

    collected: list[str] = []
    in_section = False
    for line in lines:
        stripped = line.strip()
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            title = heading.group(2)
            in_section = any(key in title for key in ("发现", "结论", "讨论", "小结", "局限"))
            continue
        if not in_section or not stripped:
            continue
        if stripped.startswith("|"):
            continue
        cleaned = re.sub(r"^[-*]\s+|^\d+[.、]\s*", "", stripped)
        for sentence in _SENTENCE_SPLIT.split(cleaned):
            value = sentence.strip()
            if len(value) >= 8 and value not in collected:
                collected.append(value)
    if not collected:
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith(("|", "#")):
                continue
            cleaned = re.sub(r"^[-*]\s+", "", stripped)
            if "均值" in cleaned or "百分比" in cleaned or "%" in cleaned:
                collected.append(cleaned[:200])
            if len(collected) >= 4:
                break
    return collected[:10]


def _build_evidence(tables: list[dict[str, Any]], *, file_name: str, source_title: str) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    for table in tables:
        header = " | ".join(table["headers"])
        for row in table["rows"]:
            quote = "| " + " | ".join(row["cells"]) + " |"
            evidence.append(
                {
                    "evidence_id": f"evr_{len(evidence) + 1:04d}",
                    "quote": quote,
                    "table_title": table["title"],
                    "header": header,
                    "source_title": source_title or file_name or "已有统计报告",
                    "file_name": file_name,
                    "locator": {"line": row["line"], "section": table["title"]},
                }
            )
            if len(evidence) >= 400:
                return evidence
    return evidence
