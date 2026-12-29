"""专项：Word 解析必须读到表格里的内容。

背景：`app/tools/parsers.py` 原先只遍历 `document.paragraphs`，表格整块被跳过。
百街知遗问卷的 A1–A4、B1–B4、C1–C3、D1–D16 共 27 个量表题**全部**放在 9 个
表格里，段落里一条都没有——按旧实现解析，27 题会全部丢失，下游设计就会凭空补题。

本文件锁三件事：

1. 真实问卷 27 题一题不漏，且定位符（表号/行号）能对回原文档；
2. 段落与表格按正文顺序输出，不出现「先所有段落、再所有表格」；
3. 合并单元格既不漏内容，也不重复输出。
"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

import pytest

from app.tools.parsers import parse_document

# 真实问卷仅在本地授权目录存在时读取。
_REAL_DIR = Path(__file__).resolve().parents[2] / "第二阶段人工准备资料清单"
_REAL_SURVEY = _REAL_DIR / "百街知遗_调查问卷.docx"

EXPECTED_CODES = (
    [f"A{i}" for i in range(1, 5)]
    + [f"B{i}" for i in range(1, 5)]
    + [f"C{i}" for i in range(1, 4)]
    + [f"D{i}" for i in range(1, 17)]
)

# 题项编码与题干之间可能没有空格（如「A1我完整地掌握了…」），必须容忍。
_CODE_RE = re.compile(r"^([ABCD])(\d{1,2})\s*(.+)$")


def _extract_coded(parsed) -> dict[str, tuple[str, dict]]:
    found: dict[str, tuple[str, dict]] = {}
    for segment in parsed.segments:
        match = _CODE_RE.match(segment.text.strip())
        if match:
            found.setdefault(f"{match.group(1)}{match.group(2)}", (segment.text, segment.locator))
    return found


@pytest.mark.skipif(
    not _REAL_SURVEY.exists(),
    reason="真实问卷未提供，跳过；此跳过不计入验收通过",
)
def test_real_survey_extracts_all_27_scale_items() -> None:
    parsed = parse_document(_REAL_SURVEY.name, _REAL_SURVEY.read_bytes())
    found = _extract_coded(parsed)

    missing = [code for code in EXPECTED_CODES if code not in found]
    assert not missing, f"以下量表题项未被解析出来：{missing}"
    assert len(EXPECTED_CODES) == 27

    # 27 题应当全部来自表格，而不是被段落里的「第 N 题」误命中。
    for code in EXPECTED_CODES:
        _, locator = found[code]
        assert "table" in locator, f"{code} 应定位到表格，实际 {locator}"

    assert parsed.metadata["table_count"] == "9"


@pytest.mark.skipif(
    not _REAL_SURVEY.exists(),
    reason="真实问卷未提供，跳过；此跳过不计入验收通过",
)
def test_real_survey_keeps_paragraph_questions_too() -> None:
    """正文里 1–24 题的选择题也不能丢，说明表格解析不是「替换」而是「补上」。"""

    parsed = parse_document(_REAL_SURVEY.name, _REAL_SURVEY.read_bytes())
    text = "\n".join(segment.text for segment in parsed.segments)

    for keyword in ("非遗传承人问卷", "您的性别", "受教育程度", "数字化手段"):
        assert keyword in text, f"段落内容丢失：{keyword}"


def _build_docx() -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph("第一部分：背景信息")
    document.add_paragraph("1. 您的年龄：＿＿岁")

    table = document.add_table(rows=3, cols=3)
    table.cell(0, 0).text = "题项"
    table.cell(0, 1).text = "1"
    table.cell(0, 2).text = "2"
    table.cell(1, 0).text = "Q1 第一题"
    table.cell(1, 1).text = ""
    table.cell(1, 2).text = ""
    table.cell(2, 0).text = "Q2 第二题"

    document.add_paragraph("第二部分：补充说明")

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_blocks_keep_document_order() -> None:
    parsed = parse_document("synthetic.docx", _build_docx())
    texts = [segment.text for segment in parsed.segments]

    assert texts[0] == "第一部分：背景信息"
    assert texts[1] == "1. 您的年龄：＿＿岁"
    assert any(text.startswith("Q1") for text in texts)
    assert texts[-1] == "第二部分：补充说明"

    # 表格必须在两段之间，而不是被排到全文末尾。
    q1_index = next(i for i, text in enumerate(texts) if text.startswith("Q1"))
    assert q1_index < texts.index("第二部分：补充说明")


def test_table_header_row_is_kept() -> None:
    parsed = parse_document("synthetic.docx", _build_docx())
    header = [segment.text for segment in parsed.segments if "题项" in segment.text]
    assert header, "表头行应被保留，否则看不出是几级量表"
    assert header[0] == "题项 | 1 | 2"


def test_merged_cells_are_not_duplicated() -> None:
    from docx import Document

    document = Document()
    table = document.add_table(rows=2, cols=3)
    table.cell(0, 0).merge(table.cell(0, 2))  # 首行整行合并
    table.cell(0, 0).text = "合并标题"
    table.cell(1, 0).text = "A1 题项"
    table.cell(1, 1).text = ""
    table.cell(1, 2).text = ""

    buffer = BytesIO()
    document.save(buffer)
    parsed = parse_document("merged.docx", buffer.getvalue())

    merged_rows = [segment for segment in parsed.segments if "合并标题" in segment.text]
    assert len(merged_rows) == 1
    assert merged_rows[0].text == "合并标题", "合并单元格重复输出会产生「合并标题 | 合并标题 | 合并标题」"


def test_empty_table_rows_are_dropped() -> None:
    from docx import Document

    document = Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "有内容"
    # 第 2、3 行完全空白，不应产生空 segment

    buffer = BytesIO()
    document.save(buffer)
    parsed = parse_document("blank-rows.docx", buffer.getvalue())

    empty = [segment for segment in parsed.segments if not segment.text.strip()]
    assert not empty
