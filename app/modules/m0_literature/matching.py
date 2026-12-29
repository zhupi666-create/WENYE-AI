"""题录归一化、去重键与全文配对。

全部为确定性计算，便于单元测试；不读取网络。

相似度采用字符二元组 Dice 系数，对中文标题比词袋更稳，再叠加「标题包含」
与「第一作者出现在文件名中」两条强信号，避免把同作者的相邻论文配错。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

PUNCT_RE = re.compile(
    r"[\s\u3000!-/:-@\[-`{-~，。、；：？！（）【】《》〈〉“”‘’·—…～￥%＃＆＊＋－／＜＞＝＠＼＾＿｀｜]+"
)
FILE_SUFFIX_RE = re.compile(
    r"[_\-—－\s]*(?:[A-Za-z\u4e00-\u9fff]{1,6})?\s*(?:等)?\s*(?:著|编|主编|译)?$"
)


def normalize_text(value: str) -> str:
    """全角转半角、去标点空白、转小写，用于比较而非展示。"""

    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = PUNCT_RE.sub("", text)
    return text.lower()


def strip_extension(file_name: str) -> str:
    return Path(file_name).stem if file_name else ""


def bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index : index + 2] for index in range(len(value) - 1)}


def dice_similarity(left: str, right: str) -> float:
    """0–1 之间的 Dice 系数；任一为空返回 0。"""

    a, b = bigrams(left), bigrams(right)
    if not a or not b:
        return 0.0
    overlap = len(a & b)
    return 2 * overlap / (len(a) + len(b))


@dataclass
class DedupeKey:
    key: str
    basis: str


def build_dedupe_key(title: str, year: int | None, authors: Sequence[str], doi: str) -> DedupeKey:
    """DOI 优先；其次标题+年份；再次标题+第一作者。"""

    normalized_doi = (doi or "").strip().lower()
    if normalized_doi:
        return DedupeKey(f"doi:{normalized_doi}", "doi")
    normalized_title = normalize_text(title)
    if normalized_title and year:
        return DedupeKey(f"title:{normalized_title}|year:{year}", "title_year")
    first_author = normalize_text(authors[0]) if authors else ""
    if normalized_title:
        return DedupeKey(f"title:{normalized_title}|au:{first_author}", "title_author")
    return DedupeKey("", "none")


def find_duplicates(
    candidates: Iterable[tuple[str, str]],
    existing: Sequence[tuple[str, str]] = (),
) -> dict[str, str]:
    """在候选记录之间以及与库内已有记录之间查重。

    参数与返回值均为 ``{(record_id, dedupe_key)}`` 形式，返回
    ``{record_id: 被判定重复的对象}``；``existing`` 命中时值为 ``"existing"``。
    同一批次内先出现的记录保留为原始，后者标记重复，不静默丢弃。
    """

    seen: dict[str, str] = {}
    for key, _ in existing:
        if key:
            seen[key] = "existing"

    duplicates: dict[str, str] = {}
    for record_id, key in candidates:
        if not key:
            continue
        if key in seen:
            duplicates[record_id] = seen[key]
        else:
            seen[key] = record_id
    return duplicates


@dataclass
class FulltextCandidate:
    record_id: str
    file_name: str
    score: int
    reason: str


def score_fulltext_match(
    title: str,
    authors: Sequence[str],
    file_name: str,
) -> tuple[int, str]:
    """给一条题录与一个 PDF 文件名打分（0–100）。"""

    normalized_title = normalize_text(title)
    stem = strip_extension(file_name)
    normalized_file = normalize_text(stem)
    if not normalized_title or not normalized_file:
        return 0, "标题或文件名为空"

    score = 0
    reason = ""
    if normalized_title == normalized_file:
        score, reason = 100, "标题与文件名完全一致"
    elif normalized_title in normalized_file or normalized_file in normalized_title:
        score, reason = 92, "标题与文件名互相包含"
    else:
        similarity = dice_similarity(normalized_title, normalized_file)
        score = int(round(similarity * 88))
        reason = f"标题相似度 {similarity:.2f}"

    first_author = normalize_text(authors[0]) if authors else ""
    if first_author and first_author in normalized_file and score < 100:
        score = min(100, score + 6)
        reason = f"{reason}；文件名含第一作者"

    return score, reason


def match_fulltext(
    records: Sequence[tuple[str, str, Sequence[str]]],
    files: Sequence[str],
    *,
    auto_threshold: int = 85,
) -> list[FulltextCandidate]:
    """为每条题录寻找最佳全文文件。

    ``records`` 为 ``(record_id, title, authors)``。同一文件可以命中多条题录，
    但一条题录只取分数最高者；低于 40 分不返回，避免制造虚假配对。
    ``auto_threshold`` 以上的结果可自动标记为已配对，其余留待人工确认。
    """

    candidates: list[FulltextCandidate] = []
    for record_id, title, authors in records:
        best: FulltextCandidate | None = None
        for file_name in files:
            score, reason = score_fulltext_match(title, authors, file_name)
            if score < 40:
                continue
            if best is None or score > best.score:
                best = FulltextCandidate(record_id=record_id, file_name=file_name, score=score, reason=reason)
        if best is not None:
            candidates.append(best)
    return candidates


def is_auto_match(score: int, auto_threshold: int = 85) -> bool:
    return score >= auto_threshold
