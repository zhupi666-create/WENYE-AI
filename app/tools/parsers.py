from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path


@dataclass
class ParsedSegment:
    ordinal: int
    text: str
    locator: dict[str, int | str] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    segments: list[ParsedSegment]
    metadata: dict[str, str] = field(default_factory=dict)


def parse_document(file_name: str, data: bytes) -> ParsedDocument:
    extension = Path(file_name).suffix.lower()
    if extension in {".txt", ".md", ".rtf"}:
        text = data.decode("utf-8", errors="replace")
        return _from_lines(text)
    if extension == ".csv":
        import csv

        rows = csv.reader(data.decode("utf-8-sig", errors="replace").splitlines())
        return _from_lines("\n".join(" | ".join(row) for row in rows))
    if extension in {".xlsx", ".xls"}:
        from openpyxl import load_workbook

        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
        lines: list[str] = []
        for sheet in workbook.worksheets:
            lines.append(f"[工作表] {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                values = [str(value) for value in row if value is not None]
                if values:
                    lines.append(" | ".join(values))
        return _from_lines("\n".join(lines))
    if extension == ".docx":
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = Document(BytesIO(data))
        segments: list[ParsedSegment] = []
        table_count = 0

        # 必须按正文顺序遍历段落与表格：Word 问卷的量表题常常整块放在表格里
        # （百街知遗问卷的 A1–D16 共 27 题全在 9 个表格中），只读 paragraphs
        # 会把这些题一条不剩地丢掉，后续设计就会凭空补题。
        for block in _iter_docx_blocks(document):
            if isinstance(block, Paragraph):
                text = block.text.strip()
                if not text:
                    continue
                segments.append(ParsedSegment(len(segments) + 1, text, {"paragraph": len(segments) + 1}))
                continue

            table_count += 1
            for row_no, row in enumerate(block.rows, start=1):
                values: list[str] = []
                seen_cells: set = set()
                for cell in row.cells:
                    # 合并单元格会被 row.cells 重复返回，按底层 XML 元素去重。
                    if cell._tc in seen_cells:
                        continue
                    seen_cells.add(cell._tc)
                    text = cell.text.strip().replace("\r", " ").replace("\n", " ")
                    if text:
                        values.append(text)
                if not values:
                    continue
                segments.append(
                    ParsedSegment(
                        len(segments) + 1,
                        " | ".join(values),
                        {"table": table_count, "row": row_no},
                    )
                )

        return ParsedDocument(
            segments,
            {
                "parser": "python-docx",
                "table_count": str(table_count),
                "paragraph_count": str(len(document.paragraphs)),
            },
        )
    if extension == ".pdf":
        import fitz

        pdf = fitz.open(stream=data, filetype="pdf")
        segments: list[ParsedSegment] = []
        ordinal = 1
        for page_number, page in enumerate(pdf, start=1):
            for paragraph in page.get_text("text").splitlines():
                text = paragraph.strip()
                if text:
                    segments.append(
                        ParsedSegment(ordinal, text, {"page": page_number, "paragraph": ordinal})
                    )
                    ordinal += 1
        return ParsedDocument(segments, {"parser": "pymupdf", "page_count": str(len(pdf))})
    raise ValueError(f"暂不支持的文件类型：{extension or 'unknown'}")


def _from_lines(text: str) -> ParsedDocument:
    segments = [
        ParsedSegment(index, line.strip(), {"paragraph": index})
        for index, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1)
        if line.strip()
    ]
    return ParsedDocument(segments, {"parser": "text"})


def _iter_docx_blocks(document):
    """按正文顺序产出段落与表格。

    ``document.paragraphs`` 只含段落，``document.tables`` 只含表格，两者各自成
    列表，合并时顺序会乱。这里直接遍历 ``w:body`` 的子元素，保证「段落—表格—
    段落」的原始顺序不丢。
    """

    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = document.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield Table(child, document)
