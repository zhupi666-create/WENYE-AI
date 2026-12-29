"""Non-reusing NN-NN-NNNN resource code allocation."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db_models import ICHArchive, ICHCaseMapping, ICHCodeCounter, ICHCodeHistory
from app.services.ich_archive.resource_loader import category_config


CODE_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")


def _existing_next_value(db: Session, category_l2: str) -> int:
    max_value = 0
    for code in db.scalars(select(ICHArchive.resource_code).where(ICHArchive.resource_code.is_not(None))).all():
        match = CODE_RE.match(str(code or ""))
        if match and f"{match.group(1)}-{match.group(2)}" == category_l2:
            max_value = max(max_value, int(match.group(3)))
    for code in db.scalars(select(ICHCaseMapping.resource_code)).all():
        match = CODE_RE.match(str(code or ""))
        if match and f"{match.group(1)}-{match.group(2)}" == category_l2:
            max_value = max(max_value, int(match.group(3)))
    return max_value + 1


def seed_counters(db: Session) -> dict[str, int]:
    """Create counters from imported case mappings without consuming numbers."""

    category_codes = {str(row.get("二级编码")) for row in category_config()["二级分类"] if row.get("二级编码")}
    created: dict[str, int] = {}
    for category_l2 in sorted(category_codes):
        row = db.get(ICHCodeCounter, category_l2)
        if row is None:
            row = ICHCodeCounter(category_l2=category_l2, next_value=_existing_next_value(db, category_l2))
            db.add(row)
            created[category_l2] = row.next_value
        else:
            # A previous import may have created a counter before the case
            # mapping was loaded. Never move it backwards or reuse a code.
            minimum_next = _existing_next_value(db, category_l2)
            if int(row.next_value or 1) < minimum_next:
                row.next_value = minimum_next
                created[category_l2] = minimum_next
    db.flush()
    return created


def allocate_resource_code(db: Session, category_l2: str) -> str:
    if not CODE_RE.match(f"{category_l2}-0001"):
        raise ValueError("二级分类编码格式不正确")
    row = db.execute(select(ICHCodeCounter).where(ICHCodeCounter.category_l2 == category_l2).with_for_update()).scalar_one_or_none()
    if row is None:
        row = ICHCodeCounter(category_l2=category_l2, next_value=_existing_next_value(db, category_l2))
        db.add(row)
        db.flush()
    number = int(row.next_value)
    if number > 9999:
        raise ValueError(f"{category_l2} 的内部编码流水号已超过四位容量")
    code = f"{category_l2}-{number:04d}"
    row.next_value = number + 1
    db.flush()
    return code


def record_code_history(db: Session, *, archive: ICHArchive, new_code: str, operator: str, reason: str) -> ICHCodeHistory:
    previous = archive.resource_code
    now = datetime.utcnow()
    previous_row = db.scalars(select(ICHCodeHistory).where(ICHCodeHistory.archive_id == archive.archive_id, ICHCodeHistory.effective_end.is_(None)).order_by(ICHCodeHistory.effective_start.desc())).first()
    if previous_row is not None:
        previous_row.effective_end = now
    row = ICHCodeHistory(
        history_id=f"ichh_{uuid4().hex[:16]}",
        archive_id=archive.archive_id,
        old_code=previous,
        new_code=new_code,
        effective_start=now,
        reason=reason,
        operator=operator,
    )
    db.add(row)
    archive.resource_code = new_code
    return row
