"""文献题录导入模块（阶段二）。

只处理用户合法导入的本地题录与全文，不接入任何外部学术检索 API。
"""

from app.modules.m0_literature.service import (
    LiteratureError,
    cancel_import,
    confirm_fulltext_match,
    confirm_import,
    delete_record,
    list_batches,
    list_records,
    literature_summary_for_prompt,
    match_fulltext,
    preview_import,
    update_record,
)

__all__ = [
    "LiteratureError",
    "cancel_import",
    "confirm_fulltext_match",
    "confirm_import",
    "delete_record",
    "list_batches",
    "list_records",
    "literature_summary_for_prompt",
    "match_fulltext",
    "preview_import",
    "update_record",
]
