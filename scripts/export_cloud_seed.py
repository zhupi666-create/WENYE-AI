"""Export the admin project (sources, analyses, chat history...) as a cloud seed.

The cloud deployment stores data in PostgreSQL, while local development runs on
SQLite.  This script reads the local SQLite database read-only and writes a
portable seed directory::

    seed/cloud_seed.json         # rows for the project closure + admin account
    seed/files/storage/...       # the project's source / derived files
    seed/seed_summary.json       # human-readable counts for operators

Local absolute storage paths are replaced with ``{{STORAGE_ROOT}}`` /
``{{APP_ROOT}}`` tokens; ``scripts/import_cloud_seed.py`` expands them against
the target deployment's own storage root.  Nothing in the source database is
modified.

Usage (from the repository root):
    python scripts/export_cloud_seed.py --project-id prj_d6785f324375 --out-dir seed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import JSON, Boolean  # noqa: E402

from app.core import db_models  # noqa: E402,F401  (populate Base.metadata)
from app.core.database import Base  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover - only for exotic terminals
    pass

STORAGE_TOKEN = "{{STORAGE_ROOT}}"
APP_TOKEN = "{{APP_ROOT}}"

# Tables that carry project_id directly.  Zero-row tables are harmless.
PROJECT_SCOPED_TABLES = [
    "analysis_runs", "artifacts", "chat_sessions", "codebooks", "dataset_versions",
    "design_documents", "media_assets", "research_designs", "skill_runs", "sources",
    "tasks", "transcripts",
]
# Global reference tables needed by the rows above.
GLOBAL_TABLES = ["skill_versions"]


def _pk_column(table: str) -> str:
    for col in Base.metadata.tables[table].columns:
        if col.primary_key:
            return col.name
    raise RuntimeError(f"table {table} has no primary key")


def _decode_value(column, raw):
    if raw is None:
        return None
    if isinstance(column.type, JSON):
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return None
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return raw
        return raw
    if isinstance(column.type, Boolean):
        return bool(raw)
    if isinstance(raw, (bytes, bytearray)):
        return raw.decode("utf-8", "replace")
    return raw


def _make_path_fixer(storage_dir: Path, app_dir: Path):
    storage_pat = re.compile(r"(?i)[a-z]:[\\/]+田野调查智能体[\\/]+WENYE AI[\\/]+storage")
    app_pat = re.compile(r"(?i)[a-z]:[\\/]+田野调查智能体[\\/]+WENYE AI")
    # Fall back to the literal paths when the workspace lives elsewhere.
    storage_literals = {str(storage_dir), str(storage_dir).replace("\\", "/")}
    app_literals = {str(app_dir), str(app_dir).replace("\\", "/")}

    def fix_text(text: str) -> str:
        for literal in sorted(storage_literals, key=len, reverse=True):
            if literal:
                text = text.replace(literal, STORAGE_TOKEN)
        text = storage_pat.sub(STORAGE_TOKEN, text)
        for literal in sorted(app_literals, key=len, reverse=True):
            if literal:
                text = text.replace(literal, APP_TOKEN)
        text = app_pat.sub(APP_TOKEN, text)
        return text

    def walk(value):
        if isinstance(value, str):
            return fix_text(value)
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        return value

    return walk, fix_text


def _select_rows(conn: sqlite3.Connection, table: str, key: str, values: list[str]) -> list[dict]:
    if not values:
        return []
    unique = list(dict.fromkeys(values))
    model = Base.metadata.tables[table]
    columns = [col.name for col in model.columns]
    db_columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    usable = [name for name in columns if name in db_columns]
    chunks: list[dict] = []
    for start in range(0, len(unique), 500):
        part = unique[start:start + 500]
        column_sql = ", ".join(f'"{name}"' for name in usable)
        sql = (
            f'SELECT {column_sql} FROM "{table}" '
            f'WHERE "{key}" IN ({", ".join("?" for _ in part)})'
        )
        conn.row_factory = sqlite3.Row
        for row in conn.execute(sql, part):
            decoded = {}
            raw = dict(row)
            for name in usable:
                decoded[name] = _decode_value(model.columns[name], raw.get(name))
            chunks.append(decoded)
    return chunks


def _select_project(conn: sqlite3.Connection, table: str, project_id: str) -> list[dict]:
    return _select_rows(conn, table, "project_id", [project_id])


def collect_tables(db_path: Path, project_id: str) -> dict[str, list[dict]]:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        tables: dict[str, list[dict]] = {}
        tables["projects"] = _select_project(conn, "projects", project_id)
        if not tables["projects"]:
            raise SystemExit(f"project not found: {project_id}")
        for table in PROJECT_SCOPED_TABLES:
            tables[table] = _select_project(conn, table, project_id)

        def ids(table: str) -> list[str]:
            key = _pk_column(table)
            return [row[key] for row in tables.get(table, []) if row.get(key)]

        tables["artifact_versions"] = _select_rows(conn, "artifact_versions", "artifact_id", ids("artifacts"))
        tables["chat_messages"] = _select_rows(conn, "chat_messages", "session_id", ids("chat_sessions"))
        tables["codebook_versions"] = _select_rows(conn, "codebook_versions", "codebook_id", ids("codebooks"))
        tables["design_document_versions"] = _select_rows(conn, "design_document_versions", "document_id", ids("design_documents"))
        tables["source_versions"] = _select_rows(conn, "source_versions", "source_id", ids("sources"))
        tables["source_policies"] = _select_rows(conn, "source_policies", "source_id", ids("sources"))
        tables["segments"] = _select_rows(conn, "segments", "source_version_id", ids("source_versions"))
        tables["stat_results"] = _select_rows(conn, "stat_results", "dataset_version_id", ids("dataset_versions"))
        evidence = {row[_pk_column("evidence")]: row for row in _select_rows(conn, "evidence", "source_version_id", ids("source_versions"))}
        for row in _select_rows(conn, "evidence", "stat_result_id", ids("stat_results")):
            evidence[row[_pk_column("evidence")]] = row
        tables["evidence"] = list(evidence.values())
        tables["transcript_segments"] = _select_rows(conn, "transcript_segments", "transcript_id", ids("transcripts"))

        for table in GLOBAL_TABLES:
            model = Base.metadata.tables[table]
            tables[table] = [
                {col.name: _decode_value(col, dict(row)[col.name]) for col in model.columns if col.name in dict(row)}
                for row in conn.execute(f"SELECT * FROM {table}")
            ]

        # Users referenced anywhere in the closure (project owner, reviewers...).
        referenced: set[str] = {tables["projects"][0]["owner_user_id"]}
        for table, rows in tables.items():
            if table == "users":
                continue
            for col in Base.metadata.tables[table].columns:
                if col.name.endswith("_user_id") or col.name in {"owner_user_id", "created_by", "reviewed_by", "operated_by"}:
                    for row in rows:
                        val = row.get(col.name)
                        if isinstance(val, str) and val:
                            referenced.add(val)
        tables["users"] = _select_rows(conn, "users", "user_id", sorted(referenced))
        return tables
    finally:
        conn.close()


def _iter_storage_refs(value, found: list[str]) -> None:
    if isinstance(value, str):
        index = 0
        while True:
            pos = value.find(STORAGE_TOKEN, index)
            if pos == -1:
                break
            tail = value[pos + len(STORAGE_TOKEN):]
            match = re.match(r"[\\/]+([^\"'\n\r\t,;)\\]}]+(?:[\\/][^\"'\n\r\t,;)\\]}]+)*)", tail)
            if match:
                found.append(match.group(1).replace("\\", "/").strip("/"))
            index = pos + len(STORAGE_TOKEN)
    elif isinstance(value, list):
        for item in value:
            _iter_storage_refs(item, found)
    elif isinstance(value, dict):
        for item in value.values():
            _iter_storage_refs(item, found)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def export_seed(db_path: Path, project_id: str, out_dir: Path) -> dict:
    tables = collect_tables(db_path, project_id)
    fix_walk, fix_text = _make_path_fixer((ROOT / "storage").resolve(), ROOT.resolve())

    leftover: Counter = Counter()
    samples: list[str] = []
    token_counts: Counter = Counter()

    def walk(value):
        if isinstance(value, str):
            fixed = fix_text(value)
            if fixed != value:
                token_counts[STORAGE_TOKEN if STORAGE_TOKEN in fixed else APP_TOKEN] += 1
            if re.search(r"(?<![A-Za-z0-9])[A-Za-z]:(?:\\|/(?!/))", fixed):
                leftover["drive_path"] += 1
                if len(samples) < 8:
                    samples.append(fixed[:160])
            return fixed
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        return value

    fixed_tables: dict[str, list[dict]] = {}
    for table, rows in tables.items():
        fixed_tables[table] = [walk(row) for row in rows]

    out_dir = out_dir.resolve()
    files_dir = out_dir / "files" / "storage"
    if files_dir.parent.parent.exists() and (out_dir / "cloud_seed.json").exists():
        # Rebuild cleanly so removed rows/files are not left behind.
        shutil.rmtree(out_dir)
    files_dir.mkdir(parents=True, exist_ok=True)

    # 1) Copy the project's own storage directories.
    storage_root = (ROOT / "storage").resolve()
    copied_dirs: list[str] = []
    for relative in (f"projects/{project_id}", f"derived/{project_id}"):
        source = storage_root / relative
        if source.is_dir():
            shutil.copytree(source, files_dir / relative, dirs_exist_ok=True)
            copied_dirs.append(relative)

    # 2) Make sure every referenced storage path exists in the seed.
    refs: list[str] = []
    for rows in fixed_tables.values():
        _iter_storage_refs(rows, refs)
    missing: list[str] = []
    extra_copied = 0
    for relative in sorted(set(refs)):
        if not relative or ".." in Path(relative).parts:
            continue
        source = (storage_root / relative).resolve()
        if storage_root not in source.parents and source != storage_root:
            continue
        if not source.exists():
            missing.append(relative)
            continue
        target = files_dir / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            extra_copied += 1

    file_entries = []
    for path in sorted(files_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(out_dir / "files" / "storage").as_posix()
        file_entries.append({"path": relative, "size": path.stat().st_size, "sha256": _sha256(path)})

    payload = {
        "format": "wenye-cloud-seed/v1",
        "exported_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "project_id": project_id,
        "project_name": fixed_tables["projects"][0].get("name", ""),
        "admin_emails": sorted({row.get("email") for row in fixed_tables.get("users", []) if row.get("role") == "admin" and row.get("email")}),
        "tokens": {"storage_root": STORAGE_TOKEN, "app_root": APP_TOKEN},
        "tables": fixed_tables,
        "files": file_entries,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "cloud_seed.json").write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    summary = {
        "format": payload["format"],
        "exported_at": payload["exported_at"],
        "project_id": project_id,
        "project_name": payload["project_name"],
        "tables": {table: len(rows) for table, rows in fixed_tables.items()},
        "file_count": len(file_entries),
        "file_bytes": sum(entry["size"] for entry in file_entries),
        "copied_dirs": copied_dirs,
        "extra_files_copied": extra_copied,
        "missing_storage_files": missing,
        "token_replacements": dict(token_counts),
        "leftover_drive_paths": dict(leftover),
        "leftover_samples": samples,
        "admins": [{"user_id": row.get("user_id"), "email": row.get("email"), "role": row.get("role")} for row in fixed_tables.get("users", [])],
    }
    (out_dir / "seed_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the admin project as a cloud seed directory")
    parser.add_argument("--db", default=str(ROOT / "storage" / "fieldwork.db"), help="SQLite database path")
    parser.add_argument("--project-id", required=True, help="Project to export, e.g. prj_d6785f324375")
    parser.add_argument("--out-dir", required=True, help="Seed output directory (will contain cloud_seed.json and files/)")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f"database not found: {db_path}")
    summary = export_seed(db_path, args.project_id, Path(args.out_dir))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["missing_storage_files"]:
        print(f"[警告] {len(summary['missing_storage_files'])} referenced files missing: {summary['missing_storage_files'][:5]}", file=sys.stderr)
    if summary["leftover_drive_paths"]:
        print(f"[警告] {summary['leftover_drive_paths']} strings still contain a drive path; sample: {summary['leftover_samples'][:3]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
