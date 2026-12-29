"""按审计计划执行开发库清理。

设计原则：
- 默认只在副本上演练（不碰主库）；
- 加 --apply 才写主库，且执行前强制校验备份存在；
- 全程单事务：任一语句失败即整体回滚；
- 先在事务内导出被删 source_versions 的 storage_key 清单，再执行 DELETE；
- 删除后校验悬空引用（任何仍指向待删用户/项目的行）；
- 磁盘文件默认不删，只移动到 storage/_cleanup_trash_<ts>/，可原样还原。

用法：
    python scripts/apply_db_cleanup.py                  # 副本演练
    python scripts/apply_db_cleanup.py --apply           # 主库执行
    python scripts/apply_db_cleanup.py --apply --move-files --trash-tag 20261212_222755
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "storage" / "fieldwork.db"
BACKUP_DIR = PROJECT_ROOT / "backups"

# 统计用的表顺序（与计划里的删除顺序一致，子表在前）
TABLES = [
    "usage_counters", "auth_tokens", "auth_sessions",
    "ich_review_records", "ich_field_evidence", "ich_field_candidates", "ich_code_history", "ich_archives",
    "external_call_audits", "skill_runs",
    "tasks", "literature_records", "literature_import_batches",
    "design_document_versions", "design_documents", "research_designs",
    "chat_messages", "chat_sessions",
    "artifact_versions", "artifacts",
    "analysis_runs", "stat_results", "dataset_versions",
    "evidence", "segments", "source_policies", "source_versions", "sources",
    "projects", "users",
]


def split_statements(sql: str) -> list[str]:
    """按 sqlite3.complete_statement 切分，避免中文书名/冒号里的分号误切。"""
    out: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        candidate = "\n".join(buf)
        if sqlite3.complete_statement(candidate):
            out.append(candidate.strip().rstrip(";").strip())
            buf.clear()
    tail = "\n".join(buf).strip()
    if tail:
        out.append(tail.rstrip(";").strip())
    return out


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    result: dict[str, int] = {}
    for table in TABLES:
        try:
            result[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.Error:
            pass
    return result


def run_plan(conn: sqlite3.Connection, stmts: list[str]) -> dict:
    conn.execute("PRAGMA foreign_keys = ON")
    before = counts(conn)
    deleted: dict[str, int] = {}
    file_rows: list[tuple[str, str]] = []
    captured = False
    failed: str | None = None

    conn.execute("BEGIN")
    try:
        for stmt in stmts:
            upper = stmt.upper()
            if upper.startswith(("PRAGMA", "BEGIN", "COMMIT", "END")):
                continue
            # 第一条 DELETE 之前：此时临时表已建好、数据尚未删，正是取清单的时机
            if not captured and upper.startswith("DELETE"):
                rows = conn.execute(
                    "SELECT source_version_id, storage_key FROM source_versions "
                    "WHERE storage_key IS NOT NULL "
                    "AND source_version_id IN (SELECT source_version_id FROM _c_source_versions)"
                ).fetchall()
                file_rows = [(r[0], r[1]) for r in rows]
                captured = True
            cur = conn.execute(stmt)
            if upper.startswith("DELETE"):
                table = upper.split("FROM", 1)[1].strip().split()[0].lower()
                deleted[table] = cur.rowcount
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        failed = f"{type(exc).__name__}: {exc}"
        return {"ok": False, "error": failed, "before": before, "after": counts(conn)}

    return {
        "ok": True,
        "before": before,
        "after": counts(conn),
        "deleted": deleted,
        "file_rows": file_rows,
    }


def check_dangling(conn: sqlite3.Connection) -> list[str]:
    """删除后不应有任何行仍引用已不存在的用户/项目。"""
    problems: list[str] = []
    users = {r[0] for r in conn.execute("SELECT user_id FROM users")}
    projects = {r[0] for r in conn.execute("SELECT project_id FROM projects")}

    for table, col in (
        ("sources", "owner_user_id"), ("chat_sessions", "owner_user_id"),
        ("tasks", "owner_user_id"), ("skill_runs", "created_by"),
        ("research_designs", "owner_user_id"), ("design_documents", "owner_user_id"),
        ("literature_records", "owner_user_id"), ("literature_import_batches", "owner_user_id"),
        ("ich_archives", "owner_user_id"),
    ):
        try:
            left = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {col} IS NOT NULL AND {col} NOT IN (SELECT user_id FROM users)"
            ).fetchone()[0]
        except sqlite3.Error:
            continue
        if left:
            problems.append(f"{table}.{col} 有 {left} 行引用不存在的用户")

    for table in ("sources", "chat_sessions", "tasks", "analysis_runs", "artifacts",
                  "research_designs", "design_documents", "literature_records",
                  "literature_import_batches", "ich_archives", "skill_runs", "dataset_versions"):
        try:
            left = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id IS NOT NULL AND project_id NOT IN (SELECT project_id FROM projects)"
            ).fetchone()[0]
        except sqlite3.Error:
            continue
        if left:
            problems.append(f"{table}.project_id 有 {left} 行引用不存在的项目")

    return problems


def newest_backup() -> Path | None:
    items = sorted(BACKUP_DIR.glob("fieldwork_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return items[0] if items else None


def move_files(file_rows: list[tuple[str, str]], trash_root: Path, dry_run: bool) -> dict:
    """把 storage 内的文件移到回收目录，保留相对层级；跨出 storage 的只记录不动。"""
    storage_root = (PROJECT_ROOT / "storage").resolve()
    moved, outside, missing = 0, [], 0
    moved_rows: list[dict] = []

    for version_id, key in file_rows:
        p = Path(key)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        try:
            resolved = p.resolve()
        except OSError:
            missing += 1
            continue
        if not resolved.exists():
            missing += 1
            continue
        if storage_root not in resolved.parents:
            outside.append(str(resolved))
            continue
        rel = resolved.relative_to(storage_root)
        target = trash_root / rel
        if dry_run:
            moved += 1
            moved_rows.append({"source_version_id": version_id, "from": str(resolved), "to": str(target), "action": "dry"})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target = target.with_name(target.name + ".dup")
        shutil.move(str(resolved), str(target))
        moved += 1
        moved_rows.append({"source_version_id": version_id, "from": str(resolved), "to": str(target), "action": "moved"})

    return {"moved": moved, "outside": outside, "missing": missing, "rows": moved_rows}


def main() -> int:
    parser = argparse.ArgumentParser(description="按审计计划执行开发库清理")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--plan", default="", help="计划 SQL；默认取 storage/audit 下最新一份")
    parser.add_argument("--apply", action="store_true", help="写主库；不加则只在副本演练")
    parser.add_argument("--move-files", action="store_true", help="把待删版本的文件移到回收目录")
    parser.add_argument("--trash-tag", default="", help="回收目录后缀，默认用当前时间")
    parser.add_argument("--backup", default="", help="指定本次清理前的备份文件，用于校验")
    args = parser.parse_args()

    db_path = Path(args.db)
    if args.plan:
        plan_path = Path(args.plan)
    else:
        plans = sorted((PROJECT_ROOT / "storage" / "audit").glob("db_cleanup_plan_*.sql"))
        if not plans:
            print("找不到清理计划 SQL", file=sys.stderr)
            return 2
        plan_path = plans[-1]

    tag = args.trash_tag or time.strftime("%Y%m%d_%H%M%S")
    plan_sql = plan_path.read_text(encoding="utf-8")
    stmts = split_statements(plan_sql)
    print(f"计划文件: {plan_path}")
    print(f"语句数: {len(stmts)}（其中 DELETE {sum(1 for s in stmts if s.upper().startswith('DELETE'))} 条）")

    if args.apply:
        backup = Path(args.backup) if args.backup else newest_backup()
        if not backup or not backup.exists():
            print("拒绝执行：找不到清理前备份。请先备份主库。", file=sys.stderr)
            return 2
        print(f"备份校验: {backup} ({backup.stat().st_size/1024/1024:.1f} MB)")
        target = db_path
    else:
        rehearsal = PROJECT_ROOT / "storage" / "audit" / "_rehearsal.db"
        shutil.copy2(db_path, rehearsal)
        target = rehearsal
        print(f"演练副本: {rehearsal}")

    conn = sqlite3.connect(str(target))
    conn.row_factory = sqlite3.Row
    try:
        result = run_plan(conn, stmts)
        if not result["ok"]:
            print("执行失败，已回滚:", result["error"], file=sys.stderr)
            return 1

        problems = check_dangling(conn)
        before, after = result["before"], result["after"]
        total_before = sum(before.values())
        total_after = sum(after.values())
        print(f"\n总行数: {total_before} → {total_after}（删 {total_before-total_after}）")
        print(f"{'表':<26}{'前':>8}{'后':>8}{'删':>8}")
        for table in TABLES:
            if table not in before:
                continue
            b, a = before[table], after.get(table, 0)
            if b or a:
                print(f"{table:<26}{b:>8}{a:>8}{b-a:>8}")

        print(f"\n被删版本的存储文件引用: {len(result['file_rows'])} 条")
        print(f"悬空引用检查: {'通过' if not problems else '发现问题'}")
        for p in problems:
            print("  -", p)

        out_dir = PROJECT_ROOT / "storage" / "audit"
        report = {
            "timestamp": tag,
            "mode": "apply" if args.apply else "rehearsal",
            "plan": str(plan_path),
            "db": str(target),
            "backup": str(args.backup) if args.backup else None,
            "ok": True,
            "before": before,
            "after": after,
            "deleted": result["deleted"],
            "dangling": problems,
            "files": {"total_refs": len(result["file_rows"])},
        }

        if args.move_files:
            trash_root = PROJECT_ROOT / "storage" / f"_cleanup_trash_{tag}"
            info = move_files(result["file_rows"], trash_root, dry_run=not args.apply)
            report["files"].update({"moved": info["moved"], "outside": len(info["outside"]),
                                    "missing": info["missing"], "trash_root": str(trash_root)})
            csv_path = out_dir / f"db_cleanup_files_{tag}.csv"
            with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=["source_version_id", "from", "to", "action"])
                writer.writeheader()
                writer.writerows(info["rows"])
            print(f"\n文件处理: 移动 {info['moved']}，缺失 {info['missing']}，目录外 {len(info['outside'])}（未动）")
            if info["outside"]:
                print("  目录外文件（仅记录，未移动）:")
                for p in info["outside"][:10]:
                    print("   ", p)
            print(f"  文件清单: {csv_path}")

        json_path = out_dir / f"db_cleanup_applied_{tag}.json"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n执行记录: {json_path}")
        return 0
    finally:
        conn.close()
        if not args.apply:
            rehearsal.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
