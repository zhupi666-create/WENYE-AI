"""Skill 注册表与按需加载。

注册表只从**服务端受信任目录**读取，不提供上传接口。同一 ``skill_id + version``
的登记是不可变的：内容哈希变化必须升版本号，否则拒绝覆盖并报冲突，以免历史
SkillRun 的快照失去对应实现。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db_models import SkillVersion
from app.skills.errors import ManifestInvalid, SkillDisabled
from app.skills.manifest import SkillManifest, parse_manifest


@dataclass
class RegistrySyncResult:
    """一次扫描的结果，用于接口回显与排错。"""

    registered: list[str]
    unchanged: list[str]
    conflicts: list[str]
    invalid: list[dict[str, str]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "registered": self.registered,
            "unchanged": self.unchanged,
            "conflicts": self.conflicts,
            "invalid": self.invalid,
        }


def skills_root() -> Path:
    return settings.skills_path


def iter_skill_packages(root: Path | None = None) -> Iterable[Path]:
    """遍历 ``root/<skill_id>/<version>/`` 结构，忽略隐藏目录和缺失 manifest 的目录。"""

    base = root or skills_root()
    if not base.exists():
        return []
    packages: list[Path] = []
    for skill_dir in sorted(base.iterdir()):
        if not skill_dir.is_dir() or skill_dir.name.startswith("."):
            continue
        for version_dir in sorted(skill_dir.iterdir()):
            if not version_dir.is_dir() or version_dir.name.startswith("."):
                continue
            if (version_dir / "manifest.json").is_file():
                packages.append(version_dir)
    return packages


def compute_content_hash(package_dir: Path) -> str:
    """对包内全部文件做稳定哈希：按相对路径排序，路径与内容一起进入摘要。"""

    digest = hashlib.sha256()
    for path in sorted(p for p in package_dir.rglob("*") if p.is_file()):
        relative = path.relative_to(package_dir).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def read_manifest(package_dir: Path) -> SkillManifest:
    try:
        raw = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestInvalid(f"无法读取 manifest：{exc}") from exc
    manifest = parse_manifest(raw)
    dir_skill = package_dir.parent.name
    dir_version = package_dir.name
    if manifest.skill_id != dir_skill:
        raise ManifestInvalid(f"manifest.skill_id={manifest.skill_id} 与目录名 {dir_skill} 不一致")
    if manifest.version != dir_version:
        raise ManifestInvalid(f"manifest.version={manifest.version} 与目录名 {dir_version} 不一致")
    if not (package_dir / "SKILL.md").is_file():
        raise ManifestInvalid("Skill 包缺少 SKILL.md")
    return manifest


def register_package(db: Session, package_dir: Path, *, commit: bool = True) -> tuple[str, str]:
    """登记一个包。

    返回 ``(skill_version_id, 状态)``，状态为 ``registered`` / ``unchanged`` /
    ``conflict``。
    """

    manifest = read_manifest(package_dir)
    content_hash = compute_content_hash(package_dir)
    existing = db.scalar(
        select(SkillVersion).where(
            SkillVersion.skill_id == manifest.skill_id,
            SkillVersion.version == manifest.version,
        )
    )

    if existing is not None:
        if existing.content_hash == content_hash:
            return existing.skill_version_id, "unchanged"
        # 同版本内容变化：不覆盖，交由人工升版本，避免历史记录错位。
        return existing.skill_version_id, "conflict"

    record = SkillVersion(
        skill_version_id=f"skv_{uuid4().hex}",
        skill_id=manifest.skill_id,
        version=manifest.version,
        description=manifest.description,
        methodology=manifest.methodology,
        source_url=manifest.source_url,
        source_commit=manifest.source_commit,
        license=manifest.license,
        attribution=manifest.attribution,
        content_hash=content_hash,
        manifest_json=manifest.model_dump(),
        status="registered",
    )
    db.add(record)
    if commit:
        db.commit()
    else:
        db.flush()
    return record.skill_version_id, "registered"


def sync_registry(db: Session, *, root: Path | None = None, commit: bool = True) -> RegistrySyncResult:
    """扫描受信任目录并把新版本登记为 ``registered``（不自动启用）。"""

    result = RegistrySyncResult(registered=[], unchanged=[], conflicts=[], invalid=[])
    for package_dir in iter_skill_packages(root):
        label = f"{package_dir.parent.name}@{package_dir.name}"
        try:
            skill_version_id, status = register_package(db, package_dir, commit=False)
        except ManifestInvalid as exc:
            result.invalid.append({"package": label, "message": str(exc)})
            continue
        if status == "registered":
            result.registered.append(label)
        elif status == "unchanged":
            result.unchanged.append(label)
        else:
            result.conflicts.append(label)
    if commit:
        db.commit()
    return result


def set_status(
    db: Session,
    skill_version_id: str,
    status: str,
    *,
    reviewer: str | None = None,
    note: str = "",
    commit: bool = True,
) -> SkillVersion:
    """启用、停用或下线一个版本；同一 Skill 同时只允许一个启用版本。"""

    allowed = {"registered", "enabled", "disabled", "revoked"}
    if status not in allowed:
        raise ManifestInvalid(f"未知状态：{status}")

    record = db.get(SkillVersion, skill_version_id)
    if record is None:
        raise ManifestInvalid(f"Skill 版本不存在：{skill_version_id}")

    if status == "enabled":
        siblings = db.scalars(
            select(SkillVersion).where(
                SkillVersion.skill_id == record.skill_id,
                SkillVersion.status == "enabled",
                SkillVersion.skill_version_id != record.skill_version_id,
            )
        ).all()
        for sibling in siblings:
            sibling.status = "disabled"

    record.status = status
    record.review_note = note
    record.reviewed_by = reviewer
    record.reviewed_at = datetime.utcnow()
    if commit:
        db.commit()
    else:
        db.flush()
    return record


def enabled_version(db: Session, skill_id: str) -> SkillVersion:
    """取唯一启用版本；没有则抛 ``SkillDisabled``。"""

    if not settings.skills_enabled:
        raise SkillDisabled("Skill 功能开关未开启")

    record = db.scalar(
        select(SkillVersion).where(
            SkillVersion.skill_id == skill_id,
            SkillVersion.status == "enabled",
        )
    )
    if record is None:
        raise SkillDisabled(f"Skill {skill_id} 没有启用版本，请先由管理员启用")
    return record


def list_versions(db: Session, skill_id: str | None = None) -> list[SkillVersion]:
    statement = select(SkillVersion)
    if skill_id:
        statement = statement.where(SkillVersion.skill_id == skill_id)
    return list(db.scalars(statement.order_by(SkillVersion.skill_id, SkillVersion.created_at.desc())).all())


def status_snapshot(db: Session, *, skill_ids: Sequence[str] | None = None) -> dict[str, str]:
    """记录当前启用状态，供「临时改动 → 精确还原」使用。

    测试与验证脚本必须用快照还原，而不是把状态「还原」成固定的 ``registered``：
    管理员手工启用的版本不是测试创建的资产，测试无权改写它。
    """

    statement = select(SkillVersion.skill_version_id, SkillVersion.status)
    if skill_ids:
        statement = statement.where(SkillVersion.skill_id.in_(list(skill_ids)))
    return {row[0]: row[1] for row in db.execute(statement).all()}


def restore_status_snapshot(
    db: Session, snapshot: Mapping[str, str], *, commit: bool = True
) -> list[str]:
    """把状态逐条还原到快照值，返回实际改动的版本 id。

    这里用直接赋值而不是 :func:`set_status`：``set_status(..., "enabled")`` 会连带
    把同一 ``skill_id`` 下的其他版本置为 ``disabled``。用它来「还原」会制造新的
    偏差——这正是「测试跑完后管理员手动启用的 Skill 变回 registered」的成因。
    """

    if not snapshot:
        return []
    records = db.scalars(
        select(SkillVersion).where(SkillVersion.skill_version_id.in_(list(snapshot)))
    ).all()
    changed: list[str] = []
    for record in records:
        target = snapshot.get(record.skill_version_id)
        if target and record.status != target:
            record.status = target
            changed.append(record.skill_version_id)
    if changed and commit:
        db.commit()
    return changed


def manifest_for(record: SkillVersion) -> SkillManifest:
    return parse_manifest(record.manifest_json or {})


def package_dir(record: SkillVersion) -> Path:
    """Skill 版本对应的受信任包目录。"""

    return skills_root() / record.skill_id / record.version
