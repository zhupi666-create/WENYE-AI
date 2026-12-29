"""题录解析：RIS、BibTeX、CSV、EndNote（ENW / Refer）与 CNKI 导出格式。

设计原则：

1. **只解析用户合法导入的本地文件**，不调用任何学术检索 API；
2. 解析失败不猜测：缺题名的记录标记为 rejected 并给出原因，不静默补全；
3. 保留原始字段（``raw``）供人工核对，解析结果只是「候选值」。

CNKI 的「参考文献导出」txt 并不属于 RIS/BibTeX 等国际通用格式，但它是国内
田野调查最常用的题录来源，因此作为受支持的补充格式实现。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

SUPPORTED_FORMATS = ("ris", "bibtex", "enw", "refer", "cnki", "csv")

# CSV 表头 → 标准字段。中英文都接受，未识别的列保留在 raw 中。
CSV_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "题名", "标题", "篇名", "ti", "题目"),
    "authors": ("author", "authors", "作者", "au", "第一作者"),
    "year": ("year", "年份", "年", "py", "出版年", "发表年"),
    "source_title": ("source", "journal", "来源", "期刊", "文献来源", "刊名", "jo", "出版物"),
    "volume": ("volume", "卷", "vl"),
    "issue": ("issue", "期", "期号", "is"),
    "pages": ("pages", "页码", "页", "sp"),
    "doi": ("doi", "DOI"),
    "isbn": ("isbn", "ISBN"),
    "keywords": ("keywords", "keyword", "关键词", "kw"),
    "abstract": ("abstract", "摘要", "ab"),
    "language": ("language", "语言", "语种"),
    "publication_type": ("type", "类型", "文献类型", "publication_type"),
    "organization": ("organization", "机构", "单位", "作者单位", "organ"),
}

AUTHOR_SPLIT_RE = re.compile(r"\s*(?:;|；|\band\b|&)\s*")
# CNKI 等中文导出用逗号分隔作者；英文「姓, 名」不能用逗号拆，故仅在中文
# 导出场景额外启用逗号拆分。
AUTHOR_SPLIT_WITH_COMMA_RE = re.compile(r"\s*(?:;|；|,|，|\band\b|&)\s*")
YEAR_RE = re.compile(r"(1[5-9]\d{2}|20\d{2})")


@dataclass
class ParsedRecord:
    """解析出的一条题录。字段一律可为空，由上层判断是否可入库。"""

    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    source_title: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    isbn: str = ""
    keywords: list[str] = field(default_factory=list)
    abstract: str = ""
    language: str = ""
    publication_type: str = ""
    organization: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title.strip(),
            "authors": [item.strip() for item in self.authors if item and item.strip()],
            "year": self.year,
            "source_title": self.source_title.strip(),
            "volume": self.volume.strip(),
            "issue": self.issue.strip(),
            "pages": self.pages.strip(),
            "doi": self.doi.strip(),
            "isbn": self.isbn.strip(),
            "keywords": [item.strip() for item in self.keywords if item and item.strip()],
            "abstract": self.abstract.strip(),
            "language": self.language.strip(),
            "publication_type": self.publication_type.strip(),
            "organization": self.organization.strip(),
            "raw": self.raw,
            "problems": self.problems,
        }


@dataclass
class ParseResult:
    detected_format: str
    records: list[ParsedRecord]
    warnings: list[str] = field(default_factory=list)

    @property
    def rejected(self) -> list[ParsedRecord]:
        return [item for item in self.records if item.problems]


def decode_text(raw: bytes) -> tuple[str, str]:
    """按常见中文导出编码依次尝试；返回 (文本, 使用的编码)。"""

    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            continue
    # 最后兜底：忽略错误字符，但明确告知调用方存在编码问题。
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def detect_format(text: str, file_name: str = "") -> str:
    """按内容特征检测格式，文件名只作为弱提示。"""

    stripped = text.lstrip("\ufeff \t\r\n")
    lower_name = file_name.lower()

    if re.search(r"(?m)^\s*TY\s{1,2}-", text) or re.search(r"(?m)^\s*ER\s{1,2}-", text):
        return "ris"
    if stripped.startswith("@") and re.search(r"(?m)^\s*@\w+\s*[{(]", text):
        return "bibtex"
    if re.search(r"(?m)^Title-题名\s*[:：]", text) or re.search(r"(?m)^SrcDatabase-来源库\s*[:：]", text):
        return "cnki"
    if re.search(r"(?m)^%0\s+", text):
        return "enw"
    if re.search(r"(?m)^%[AT]\s+", text):
        return "refer"
    if lower_name.endswith(".enw"):
        return "enw"
    if lower_name.endswith(".ris"):
        return "ris"
    if lower_name.endswith(".bib"):
        return "bibtex"
    if lower_name.endswith(".csv") or "," in (text.splitlines()[0] if text.splitlines() else ""):
        return "csv"
    return "csv"


def _split_authors(value: str, *, allow_comma: bool = False) -> list[str]:
    if not value:
        return []
    pattern = AUTHOR_SPLIT_WITH_COMMA_RE if allow_comma else AUTHOR_SPLIT_RE
    parts = pattern.split(value)
    return [part.strip(" .;；") for part in parts if part.strip(" .;；")]


def _parse_year(value: str) -> int | None:
    match = YEAR_RE.search(value or "")
    return int(match.group(1)) if match else None


def _clean_keywords(value: str) -> list[str]:
    if not value:
        return []
    parts = re.split(r"\s*(?:;|；|,|，)\s*", value)
    return [part.strip() for part in parts if part.strip()]


# --------------------------------------------------------------------------- #
# RIS
# --------------------------------------------------------------------------- #

RIS_TYPE_ZH = {
    "JOUR": "期刊论文",
    "BOOK": "图书",
    "CHAP": "图书章节",
    "THES": "学位论文",
    "CONF": "会议论文",
    "RPRT": "报告",
    "ELEC": "电子资源",
    "NEWS": "报纸",
    "UNPB": "未出版",
}


def parse_ris(text: str) -> list[ParsedRecord]:
    records: list[ParsedRecord] = []
    current: dict[str, list[str]] = {}
    current_raw: dict[str, list[str]] = {}

    def flush() -> None:
        if not current:
            return
        record = ParsedRecord(raw={key: list(value) for key, value in current_raw.items()})
        record.title = (current.get("TI") or current.get("T1") or [""])[0]
        record.authors = [
            name
            for tag in ("AU", "A1", "A2")
            for name in _split_authors(";".join(current.get(tag, [])))
        ]
        record.year = _parse_year((current.get("PY") or current.get("Y1") or [""])[0])
        record.source_title = (current.get("JO") or current.get("JF") or current.get("T2") or [""])[0]
        record.volume = (current.get("VL") or [""])[0]
        record.issue = (current.get("IS") or [""])[0]
        record.pages = (current.get("SP") or [""])[0]
        if current.get("EP"):
            record.pages = f"{record.pages}-{current['EP'][0]}" if record.pages else current["EP"][0]
        record.doi = (current.get("DO") or [""])[0]
        record.isbn = (current.get("SN") or [""])[0]
        record.keywords = _clean_keywords(";".join(current.get("KW", [])))
        record.abstract = (current.get("AB") or current.get("N2") or [""])[0]
        record.language = (current.get("LA") or [""])[0]
        ris_type = (current.get("TY") or [""])[0].upper()
        record.publication_type = RIS_TYPE_ZH.get(ris_type, ris_type)
        if not record.title.strip():
            record.problems.append("缺少题名")
        records.append(record)
        current.clear()
        current_raw.clear()

    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.match(r"^([A-Z][A-Z0-9])\s{1,2}-\s?(.*)$", line)
        if not match:
            continue
        tag, value = match.group(1), match.group(2).strip()
        if tag == "ER":
            flush()
            continue
        current.setdefault(tag, []).append(value)
        current_raw.setdefault(tag, []).append(value)
    flush()
    return records


# --------------------------------------------------------------------------- #
# BibTeX
# --------------------------------------------------------------------------- #

BIB_FIELD_RE = re.compile(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|[^,]+)", re.S)


def _strip_bib_wrapping(value: str) -> str:
    text = value.strip().rstrip(",").strip()
    if (text.startswith("{") and text.endswith("}")) or (text.startswith('"') and text.endswith('"')):
        text = text[1:-1]
    # 去掉 BibTeX 的 LaTeX 命令包裹与常见转义
    text = re.sub(r"\\[a-zA-Z]+\s*\{([^{}]*)\}", r"\1", text)
    text = text.replace("\\&", "&").replace("~", " ")
    text = re.sub(r"[{}]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_bibtex(text: str) -> list[ParsedRecord]:
    records: list[ParsedRecord] = []
    for match in re.finditer(r"@(\w+)\s*\{\s*([^,]*),(.*?)\n\}", text, re.S):
        entry_type = match.group(1).lower()
        body = match.group(3)
        fields: dict[str, str] = {}
        for field_match in BIB_FIELD_RE.finditer(body):
            key = field_match.group(1).lower()
            if key in {"author", "editor", "title", "year", "journal", "booktitle", "volume", "number",
                       "pages", "doi", "keywords", "abstract", "language", "publisher", "school",
                       "institution", "note", "isbn", "url", "month"}:
                fields[key] = _strip_bib_wrapping(field_match.group(2))
        record = ParsedRecord(raw={"entry_type": entry_type, **fields})
        record.title = fields.get("title", "")
        record.authors = _split_authors(fields.get("author", "").replace(" and ", ";"))
        record.year = _parse_year(fields.get("year", ""))
        record.source_title = fields.get("journal") or fields.get("booktitle") or ""
        record.volume = fields.get("volume", "")
        record.issue = fields.get("number", "")
        record.pages = fields.get("pages", "").replace("--", "-")
        record.doi = fields.get("doi", "")
        record.isbn = fields.get("isbn", "")
        record.keywords = _clean_keywords(fields.get("keywords", ""))
        record.abstract = fields.get("abstract", "")
        record.language = fields.get("language", "")
        if entry_type in {"article"}:
            record.publication_type = "期刊论文"
        elif entry_type in {"book"}:
            record.publication_type = "图书"
        elif entry_type in {"inproceedings", "conference"}:
            record.publication_type = "会议论文"
        elif entry_type in {"phdthesis", "mastersthesis"}:
            record.publication_type = "学位论文"
        elif entry_type:
            record.publication_type = entry_type
        record.organization = fields.get("publisher") or fields.get("school") or fields.get("institution") or ""
        if not record.title.strip():
            record.problems.append("缺少题名")
        records.append(record)
    return records


# --------------------------------------------------------------------------- #
# EndNote（ENW / Refer）
# --------------------------------------------------------------------------- #

ENW_TYPE_ZH = {
    "journal article": "期刊论文",
    "book": "图书",
    "book section": "图书章节",
    "thesis": "学位论文",
    "conference paper": "会议论文",
    "report": "报告",
    "web page": "电子资源",
    "newspaper article": "报纸",
}


def parse_endnote(text: str) -> list[ParsedRecord]:
    """ENW（%0 开头）与 Refer（%A/%T 开头）共用一套标签解析。"""

    records: list[ParsedRecord] = []
    current: dict[str, list[str]] = {}

    def flush() -> None:
        if not current:
            return
        record = ParsedRecord(raw={key: list(value) for key, value in current.items()})
        record.title = (current.get("T") or [""])[0]
        record.authors = _split_authors(";".join(current.get("A", [])))
        record.year = _parse_year((current.get("D") or [""])[0])
        record.source_title = (
            (current.get("J") or current.get("B") or current.get("T2") or [""])[0]
        )
        record.volume = (current.get("V") or [""])[0]
        record.issue = (current.get("N") or [""])[0]
        record.pages = (current.get("P") or [""])[0]
        record.doi = (current.get("R") or [""])[0]
        record.isbn = (current.get("@") or [""])[0]
        record.keywords = _clean_keywords(";".join(current.get("K", [])))
        record.abstract = (current.get("X") or [""])[0]
        record.language = (current.get("G") or [""])[0]
        type_value = (current.get("0") or [""])[0].strip().lower()
        record.publication_type = ENW_TYPE_ZH.get(type_value, type_value)
        record.organization = (current.get("I") or current.get("+") or [""])[0]
        if not record.title.strip():
            record.problems.append("缺少题名")
        records.append(record)
        current.clear()

    previous_tag = ""
    for line in text.splitlines():
        if not line.strip():
            # 空行通常表示记录结束；ENW 也会用空行分隔。
            if current:
                flush()
            previous_tag = ""
            continue
        match = re.match(r"^%(\S)\s?(.*)$", line)
        if match:
            tag, value = match.group(1), match.group(2).strip()
            current.setdefault(tag, []).append(value)
            previous_tag = tag
            continue
        # 续行：归属上一个标签
        if previous_tag and current.get(previous_tag):
            current[previous_tag][-1] = f"{current[previous_tag][-1]} {line.strip()}".strip()
    flush()
    return records


# --------------------------------------------------------------------------- #
# CNKI 参考文献导出（Title-题名: …）
# --------------------------------------------------------------------------- #

CNKI_FIELDS: dict[str, str] = {
    "Title-题名": "title",
    "Author-作者": "authors",
    "Organ-单位": "organization",
    "Source-文献来源": "source_title",
    "Keyword-关键词": "keywords",
    "Summary-摘要": "abstract",
    "PubTime-发表时间": "pubtime",
    "Year-年": "year",
    "Volume-卷": "volume",
    "Period-期": "issue",
    "PageCount-页码": "pages",
    "DOI-DOI": "doi",
    "ISSN-国际标准刊号": "isbn",
    "SrcDatabase-来源库": "database",
    "Type-文献类型": "publication_type",
}


def parse_cnki(text: str) -> list[ParsedRecord]:
    records: list[ParsedRecord] = []
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if current:
                blocks.append(current)
                current = {}
            continue
        match = re.match(r"^([^:：]+)[:：]\s*(.*)$", stripped)
        if not match:
            continue
        key = match.group(1).strip()
        value = match.group(2).strip()
        if key.startswith("SrcDatabase") and current:
            blocks.append(current)
            current = {}
        current[key] = value
    if current:
        blocks.append(current)

    for block in blocks:
        record = ParsedRecord(raw=dict(block))
        record.title = block.get("Title-题名", "")
        record.authors = _split_authors(block.get("Author-作者", ""), allow_comma=True)
        pubtime = block.get("PubTime-发表时间", "")
        record.year = _parse_year(block.get("Year-年", "") or pubtime)
        record.source_title = block.get("Source-文献来源", "")
        record.volume = block.get("Volume-卷", "")
        record.issue = block.get("Period-期", "")
        record.pages = block.get("PageCount-页码", "")
        record.doi = block.get("DOI-DOI", "")
        record.isbn = block.get("ISSN-国际标准刊号", "")
        record.keywords = _clean_keywords(block.get("Keyword-关键词", ""))
        record.abstract = block.get("Summary-摘要", "")
        record.organization = block.get("Organ-单位", "")
        database = block.get("SrcDatabase-来源库", "")
        record.publication_type = block.get("Type-文献类型", "") or database
        if not record.title.strip():
            record.problems.append("缺少题名")
        records.append(record)
    return records


# --------------------------------------------------------------------------- #
# CSV
# --------------------------------------------------------------------------- #

def parse_csv(text: str) -> list[ParsedRecord]:
    records: list[ParsedRecord] = []
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        return records
    header_map: dict[str, str] = {}
    for raw_header in reader.fieldnames:
        normalized = re.sub(r"\s+", "", (raw_header or "")).lower()
        for canonical, aliases in CSV_ALIASES.items():
            if normalized in {alias.lower().replace(" ", "") for alias in aliases}:
                header_map[raw_header] = canonical
                break
    for row in reader:
        mapped: dict[str, str] = {}
        for raw_key, value in row.items():
            canonical = header_map.get(raw_key)
            if canonical and value:
                mapped[canonical] = str(value).strip()
        record = ParsedRecord(raw={str(k): str(v) for k, v in row.items() if k and v})
        record.title = mapped.get("title", "")
        record.authors = _split_authors(mapped.get("authors", ""))
        record.year = _parse_year(mapped.get("year", ""))
        record.source_title = mapped.get("source_title", "")
        record.volume = mapped.get("volume", "")
        record.issue = mapped.get("issue", "")
        record.pages = mapped.get("pages", "")
        record.doi = mapped.get("doi", "")
        record.isbn = mapped.get("isbn", "")
        record.keywords = _clean_keywords(mapped.get("keywords", ""))
        record.abstract = mapped.get("abstract", "")
        record.language = mapped.get("language", "")
        record.publication_type = mapped.get("publication_type", "")
        record.organization = mapped.get("organization", "")
        if not record.title.strip():
            record.problems.append("缺少题名")
        records.append(record)
    return records


def parse_records(raw: bytes, file_name: str = "") -> ParseResult:
    """把上传文件解析为统一题录结构。"""

    text, encoding = decode_text(raw)
    fmt = detect_format(text, file_name)
    warnings: list[str] = []
    if encoding == "utf-8-replace":
        warnings.append("文件编码无法可靠识别，个别字符可能已被替换，请核对原文。")
    elif encoding == "gb18030":
        warnings.append("按 GB18030 编码读取，若出现乱码请另存为 UTF-8 后重试。")

    parsers = {
        "ris": parse_ris,
        "bibtex": parse_bibtex,
        "enw": parse_endnote,
        "refer": parse_endnote,
        "cnki": parse_cnki,
        "csv": parse_csv,
    }
    records = parsers[fmt](text)
    if not records:
        warnings.append(f"按 {fmt} 格式未解析出任何题录，请确认文件内容与所选格式一致。")
    for record in records:
        if not record.authors:
            record.problems.append("缺少作者")
    return ParseResult(detected_format=fmt, records=records, warnings=warnings)


def iter_valid(records: Iterable[ParsedRecord]) -> Iterable[ParsedRecord]:
    for record in records:
        if not record.problems:
            yield record
