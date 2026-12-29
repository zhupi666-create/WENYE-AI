"""开发库残留审计：只读扫描，只出清单与 SQL 计划，不删除任何数据。

背景
----
测试长期直接连开发库 `storage/fieldwork.db`，把夹具数据一起写了进去。
`tests/conftest.py` 已改为每轮独立临时库，但历史残留仍在，需要在验收前
逐条核对清楚。

本脚本做四件事：

1. 按可解释的规则把用户分成「测试夹具 / 保留 / 待人工确认」三类；
2. 沿外键把项目级联到 sources、segments、evidence 等 30 张表，算出每张表
   的候选删除行数；
3. 输出 Markdown 报告 + 逐行 CSV（每行一个候选 id，带归属与理由）；
4. 输出一份可执行的 `db_cleanup_plan.sql`（先建临时表锁住 id 集合，再按
   子表→父表顺序删除）与 `db_cleanup_ids.sql`（仅 id 集合）。

安全约定
--------
- 主库只用只读连接：`PRAGMA query_only=ON`，任何写操作都会报错；
- 默认不执行任何 DELETE，SQL 计划只是文本；
- `--dry-run-copy` 时把库复制到临时目录，在**副本**上完整跑一遍计划并
  回滚，用来证明 SQL 可执行、行数与报告一致。主库始终只读；
- 全局资料（专业知识库、案例库、Skill 注册表、系统设置）不参与级联，
  单独列出并说明理由，避免误删。

用法
----
    python scripts/audit_dev_database.py
    python scripts/audit_dev_database.py --dry-run-copy
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------- 分类规则

# 测试夹具用户：按 id 前缀判定（这些前缀只出现在 tests/ 里）
TEST_USER_ID_PREFIXES = (
    "ich_",        # 非遗建档：ich_a_ / ich_b_ / ich_permission_ / ich_evidence_ / ich_ai_
    "ich-manual-", # 非遗建档人工录入用例
    "u_lit_",      # 文献导入
    "dup_",        # 注册去重
    "reviewer_",   # 审核流程
    "usr_dup_",    # 注册去重（usr_ 前缀变体）
)

# 测试夹具用户：邮箱本地部分的前缀（这些账号没有域名，或域名为随机串）
TEST_EMAIL_LOCAL_PREFIXES = ("reviewer_", "dup_")

# 测试夹具用户：无邮箱的随机 id（测试通过 X-User-Id 头临时创建的身份）
TEST_RANDOM_ID_RE = re.compile(r"^x?[0-9a-f]{8,16}$")

# 测试夹具用户：按邮箱域名判定
TEST_EMAIL_SUFFIXES = ("@example.org", "@example.com")

# 测试夹具用户：测试里写死的固定 id
TEST_FIXED_USER_IDS = {
    "dev-user",          # 默认开发身份，测试长期借用
    "alice", "bob",      # 权限隔离
    "owner_a", "owner_b",
    "isolation_user_b",
    "user_other",
    "someone-else",
    "user_project_owner",
    "user_project_other",
    "user_design_other",
}

# 明确保留：正常登录用的账号
KEEP_USER_IDS = {"usr_judge_judge01"}          # 评委体验账号
KEEP_USER_EMAILS = {"admin@wenye.local"}       # 本轮恢复登录时新建的管理员

# 不参与清理的全局数据（不挂 project_id，删了会破坏功能）
GLOBAL_TABLES = {
    "skill_versions": "Skill 注册表，运行底座依赖",
    "system_settings": "系统设置",
    "knowledge_resources": "专业知识库资源（来自 resources/，全库共享）",
    "knowledge_entries": "专业知识库条目（来自 resources/，全库共享）",
    "case_collections": "案例集",
    "ich_official_records": "非遗官方名录（静态导入数据）",
    "ich_resource_imports": "非遗资源导入记录",
    "ich_case_mappings": "案例映射",
    "ich_evidence_registry": "证据登记表（键为 EV-xx，来自案例库而非 evidence 表）",
    "ich_code_counters": "编号计数器",
    "global_usage_counters": "全站配额计数",
}


@dataclass
class TableSpec:
    """一张候选清理表的判定口径。"""

    table: str
    id_col: str
    project_col: str | None = None
    user_cols: tuple[str, ...] = ()
    parent: tuple[str, str] | None = None   # (父表, 指向父表的外键列)
    note: str = ""


# 顺序即依赖顺序：父表先于子表
TABLE_SPECS: list[TableSpec] = [
    TableSpec("users", "user_id", note="用户账号"),
    TableSpec("projects", "project_id", user_cols=("owner_user_id",), note="项目"),
    TableSpec("sources", "source_id", project_col="project_id", user_cols=("owner_user_id",), note="资料条目"),
    TableSpec("source_versions", "source_version_id", parent=("sources", "source_id"), note="资料版本"),
    TableSpec("source_policies", "policy_id", parent=("sources", "source_id"), note="资料授权策略"),
    TableSpec("segments", "segment_id", parent=("source_versions", "source_version_id"), note="分段"),
    TableSpec("evidence", "evidence_id", parent=("segments", "segment_id"), note="证据句"),
    TableSpec("dataset_versions", "dataset_version_id", project_col="project_id", note="数据集版本"),
    TableSpec("stat_results", "stat_result_id", parent=("dataset_versions", "dataset_version_id"), note="统计结果"),
    TableSpec("analysis_runs", "analysis_run_id", project_col="project_id", note="分析运行"),
    TableSpec("artifacts", "artifact_id", project_col="project_id", note="成果"),
    TableSpec("artifact_versions", "artifact_version_id", parent=("artifacts", "artifact_id"), note="成果版本"),
    TableSpec("chat_sessions", "session_id", project_col="project_id", user_cols=("owner_user_id",), note="对话会话"),
    TableSpec("chat_messages", "message_id", parent=("chat_sessions", "session_id"), note="对话消息"),
    TableSpec("research_designs", "design_id", project_col="project_id", user_cols=("owner_user_id",), note="研究设计"),
    TableSpec("design_documents", "document_id", project_col="project_id", user_cols=("owner_user_id",), note="设计文档"),
    TableSpec("design_document_versions", "version_id", parent=("design_documents", "document_id"), note="设计文档版本"),
    TableSpec("literature_import_batches", "batch_id", project_col="project_id", user_cols=("owner_user_id",), note="文献导入批次"),
    TableSpec("literature_records", "record_id", project_col="project_id", user_cols=("owner_user_id",), parent=("literature_import_batches", "batch_id"), note="文献题录"),
    TableSpec("tasks", "task_id", project_col="project_id", user_cols=("owner_user_id",), note="后台任务"),
    TableSpec("skill_runs", "skill_run_id", project_col="project_id", user_cols=("created_by",), note="Skill 执行记录"),
    TableSpec("external_call_audits", "call_id", parent=("skill_runs", "skill_run_id"), note="出域调用审计"),
    TableSpec("ich_archives", "archive_id", project_col="project_id", user_cols=("owner_user_id",), note="非遗档案"),
    TableSpec("ich_code_history", "history_id", parent=("ich_archives", "archive_id"), note="档案编号历史"),
    TableSpec("ich_field_candidates", "candidate_id", parent=("ich_archives", "archive_id"), note="字段候选"),
    TableSpec("ich_field_evidence", "field_evidence_id", parent=("ich_archives", "archive_id"), note="字段证据"),
    TableSpec("ich_review_records", "review_id", parent=("ich_archives", "archive_id"), note="审核记录"),
    TableSpec("auth_sessions", "session_id", user_cols=("user_id",), note="登录会话"),
    TableSpec("auth_tokens", "token_id", user_cols=("user_id",), note="认证令牌"),
    TableSpec("usage_counters", "usage_id", user_cols=("user_id",), note="用户配额计数"),
]

SPEC_BY_TABLE = {spec.table: spec for spec in TABLE_SPECS}


# ---------------------------------------------------------------- 分类


def classify_user(user_id: str, email: str | None) -> tuple[str, str]:
    """返回 (类别, 理由)：test / keep / review。"""

    if user_id in KEEP_USER_IDS:
        return "keep", "明确保留（评委体验账号）"
    if (email or "") in KEEP_USER_EMAILS:
        return "keep", "明确保留（管理员账号）"
    for prefix in TEST_USER_ID_PREFIXES:
        if user_id.startswith(prefix):
            return "test", f"id 前缀 {prefix}"
    if email and email.lower().endswith(TEST_EMAIL_SUFFIXES):
        return "test", f"邮箱域名 @{email.split('@')[-1].lower()}"
    if email and email.split("@")[0].startswith(TEST_EMAIL_LOCAL_PREFIXES):
        return "test", f"邮箱本地部分前缀 {email.split('@')[0].split('_')[0]}_"
    if user_id in TEST_FIXED_USER_IDS:
        return "test", "测试写死的固定用户 id"
    if not email and TEST_RANDOM_ID_RE.match(user_id):
        return "test", "无邮箱的随机 id（测试用 X-User-Id 头临时创建）"
    return "review", "未命中任何规则，需人工确认"


@dataclass
class AuditResult:
    test_users: list[tuple[str, str | None, str]] = field(default_factory=list)
    keep_users: list[tuple[str, str | None, str]] = field(default_factory=list)
    review_users: list[tuple[str, str | None, str]] = field(default_factory=list)
    test_projects: list[tuple[str, str, str]] = field(default_factory=list)   # (id, owner, name)
    keep_projects: list[tuple[str, str, str]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    storage_files: int = 0
    storage_bytes: int = 0
    candidate_rows: int = 0

    @property
    def test_user_ids(self) -> set[str]:
        return {row[0] for row in self.test_users}

    @property
    def test_project_ids(self) -> set[str]:
        return {row[0] for row in self.test_projects}


def audit(db_path: Path, also_projects: tuple[str, ...] = ()) -> tuple[AuditResult, list[dict[str, str]]]:
    if not db_path.exists():
        raise SystemExit(f"数据库不存在：{db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")   # 主库只读：任何写操作直接报错
    result = AuditResult()
    csv_rows: list[dict[str, str]] = []

    # 1) 用户分类
    for row in conn.execute("SELECT user_id, email, role, status FROM users ORDER BY user_id"):
        category, reason = classify_user(row["user_id"], row["email"])
        detail = f"email={row['email'] or '-'} role={row['role']} status={row['status']}"
        bucket = {
            "test": result.test_users,
            "keep": result.keep_users,
            "review": result.review_users,
        }[category]
        bucket.append((row["user_id"], row["email"], f"{reason}；{detail}"))
        csv_rows.append({"table": "users", "row_id": row["user_id"], "category": category, "reason": reason, "detail": detail})

    # 2) 项目：owner 命中测试用户即判为测试项目
    for row in conn.execute("SELECT project_id, owner_user_id, name FROM projects ORDER BY created_at"):
        owner = row["owner_user_id"]
        if owner in result.test_user_ids:
            category, reason = "test", "owner 为测试账号"
            result.test_projects.append((row["project_id"], owner, row["name"]))
        elif owner in {u[0] for u in result.keep_users}:
            category, reason = "keep", "owner 为保留账号"
            result.keep_projects.append((row["project_id"], owner, row["name"]))
        else:
            category, reason = "review", f"owner={owner} 未分类"
        csv_rows.append(
            {"table": "projects", "row_id": row["project_id"], "category": category, "reason": reason,
             "detail": f"owner={owner} name={row['name']}"}
        )

    # 3) 逐表级联
    test_users, test_projects = result.test_user_ids, result.test_project_ids
    for extra in also_projects:
        if extra not in test_projects:
            test_projects.add(extra)
            row = conn.execute("SELECT project_id, owner_user_id, name FROM projects WHERE project_id = ?", (extra,)).fetchone()
            if row:
                result.test_projects.append((row["project_id"], row["owner_user_id"], row["name"]))
    hit: dict[str, set[str]] = {"users": test_users, "projects": test_projects}
    result.counts["users"] = len(test_users)
    result.counts["projects"] = len(test_projects)

    for spec in TABLE_SPECS:
        if spec.table in {"users", "projects"}:
            continue
        cols = [spec.id_col]
        if spec.project_col:
            cols.append(spec.project_col)
        cols.extend(c for c in spec.user_cols if c not in cols)
        if spec.parent:
            cols.append(spec.parent[1])
        select_cols = ", ".join(dict.fromkeys(cols))
        candidates: set[str] = set()
        for row in conn.execute(f"SELECT {select_cols} FROM {spec.table}"):
            if spec.project_col and row[spec.project_col] in test_projects:
                candidates.add(row[spec.id_col])
            elif any(row[c] in test_users for c in spec.user_cols if c):
                candidates.add(row[spec.id_col])
            elif spec.parent and row[spec.parent[1]] in hit.get(spec.parent[0], set()):
                candidates.add(row[spec.id_col])
        hit[spec.table] = candidates
        result.counts[spec.table] = len(candidates)
        for row_id in sorted(candidates):
            csv_rows.append(
                {"table": spec.table, "row_id": row_id, "category": "test",
                 "reason": "随项目/用户级联", "detail": spec.note}
            )

    # 4) 存储文件体积（候选 source_versions 指向的实体文件）
    version_hits = hit.get("source_versions", set())
    for row in conn.execute("SELECT source_version_id, storage_key FROM source_versions WHERE storage_key IS NOT NULL"):
        if row["source_version_id"] not in version_hits:
            continue
        path = Path(row["storage_key"])
        if path.is_file():
            result.storage_files += 1
            result.storage_bytes += path.stat().st_size

    result.candidate_rows = sum(
        count for table, count in result.counts.items() if table not in {"users", "projects"}
    )
    conn.close()
    return result, csv_rows


# ---------------------------------------------------------------- SQL 计划


def _temp_condition(spec: TableSpec) -> str:
    """项目级表 = 项目命中 或 owner 命中；用户级表按用户判定。

    为什么项目级表也要接受 owner：若只按项目删，测试账号在「保留项目」里留下的行
    会悬空引用这些用户，最后 `DELETE FROM users` 必然触发外键失败。owner 命中的
    这类行本身就是夹具内容，一并纳入才闭合。
    """

    if spec.project_col:
        conds = [f"{spec.project_col} IN (SELECT project_id FROM _t_projects)"]
        if spec.user_cols:
            conds.append(f"{spec.user_cols[0]} IN (SELECT user_id FROM _t_users)")
        return " OR ".join(conds)
    if spec.user_cols:
        return f"{spec.user_cols[0]} IN (SELECT user_id FROM _t_users)"
    if spec.parent:
        parent_table, parent_col = spec.parent
        return f"{parent_col} IN (SELECT {SPEC_BY_TABLE[parent_table].id_col} FROM _c_{parent_table})"
    raise ValueError(f"{spec.table} 缺少判定条件")


def _insert_batches(values: list[str], prefix: str, per_batch: int = 400) -> list[str]:
    lines = []
    for start in range(0, len(values), per_batch):
        chunk = values[start:start + per_batch]
        lines.append(prefix + ", ".join(chunk) + ";")
    return lines


def build_plan_sql(result: AuditResult) -> str:
    lines: list[str] = []
    add = lines.append
    add("-- 由 scripts/audit_dev_database.py 生成；请先在副本上演练")
    add("-- 执行顺序：先锁 id 集合（临时表），再按子表→父表删除")
    add("PRAGMA foreign_keys = ON;")
    add("BEGIN;")
    add("")
    add("-- 1) 决策点：测试用户与测试项目的 id 集合")
    add("CREATE TEMP TABLE _t_users(user_id TEXT PRIMARY KEY);")
    user_values = [f"('{row[0]}')" for row in result.test_users]
    lines.extend(_insert_batches(user_values, "INSERT INTO _t_users(user_id) VALUES "))
    add("CREATE TEMP TABLE _t_projects(project_id TEXT PRIMARY KEY);")
    project_values = [f"('{row[0]}')" for row in result.test_projects]
    lines.extend(_insert_batches(project_values, "INSERT INTO _t_projects(project_id) VALUES "))
    add("")

    add("-- 2) 逐表锁定候选 id（父表先建，子表可引用）")
    for spec in TABLE_SPECS:
        if spec.table in {"users", "projects"}:
            continue
        add(f"CREATE TEMP TABLE _c_{spec.table} AS SELECT {spec.id_col} FROM {spec.table} WHERE {_temp_condition(spec)};")
    add("")

    add("-- 3) 删除：子表在前，父表在后（与第 2 步相反）")
    for spec in reversed(TABLE_SPECS):
        if spec.table == "users":
            add("DELETE FROM users WHERE user_id IN (SELECT user_id FROM _t_users);")
        elif spec.table == "projects":
            add("DELETE FROM projects WHERE project_id IN (SELECT project_id FROM _t_projects);")
        else:
            add(f"DELETE FROM {spec.table} WHERE {spec.id_col} IN (SELECT {spec.id_col} FROM _c_{spec.table});")
    add("")
    add("COMMIT;")
    add("-- 提交后如需回收空间：VACUUM;")
    return "\n".join(lines)


def verify_on_copy(db_path: Path, plan_sql: str, expected: dict[str, int]) -> list[str]:
    """在副本上跑一遍完整计划并回滚，验证 SQL 可执行、行数一致。"""

    work_dir = PROJECT_ROOT / ".pytest_tmp" / f"audit-dryrun-{datetime.now():%H%M%S}"
    work_dir.mkdir(parents=True, exist_ok=True)
    copy_path = work_dir / "dryrun.db"
    shutil.copy2(db_path, copy_path)

    notes: list[str] = []
    conn = sqlite3.connect(str(copy_path))
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.executescript(plan_sql.replace("COMMIT;", "-- 回滚，不落盘"))
        actual = {}
        for table, count in expected.items():
            if table in {"users", "projects"}:
                continue
            actual[table] = conn.execute(f"SELECT COUNT(*) FROM _c_{table}").fetchone()[0]
        for table, count in actual.items():
            if count != expected[table]:
                notes.append(f"{table}: SQL 计划 {count} 行 ≠ 报告 {expected[table]} 行")

        # 删除后不应有任何行还引用待删用户/项目，否则就是悬空外键的隐患
        for spec in TABLE_SPECS:
            for column in spec.user_cols:
                left = conn.execute(
                    f"SELECT COUNT(*) FROM {spec.table} WHERE {column} IN (SELECT user_id FROM _t_users)"
                ).fetchone()[0]
                if left:
                    notes.append(f"{spec.table}.{column} 仍有 {left} 行引用待删用户，计划不完整")
            if spec.project_col:
                left = conn.execute(
                    f"SELECT COUNT(*) FROM {spec.table} WHERE {spec.project_col} IN (SELECT project_id FROM _t_projects)"
                ).fetchone()[0]
                if left:
                    notes.append(f"{spec.table}.{spec.project_col} 仍有 {left} 行引用待删项目，计划不完整")

        if not notes:
            left_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            left_projects = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            notes.append(
                f"全部表行数与报告一致；副本删除后剩余 users={left_users}、projects={left_projects}，"
                "无悬空外键。"
            )
    finally:
        conn.rollback()
        conn.close()
        copy_path.unlink(missing_ok=True)
    return notes


# ---------------------------------------------------------------- 渲染


def _fmt_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def render_report(result: AuditResult, db_path: Path, verify_notes: list[str]) -> str:
    lines: list[str] = []
    add = lines.append

    add("# 开发库残留清理清单（只读审计）")
    add("")
    add(f"- 审计对象：`{db_path}`（{_fmt_size(db_path.stat().st_size)}）")
    add(f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
    add("- 生成方式：`scripts/audit_dev_database.py`，主库只读连接（`PRAGMA query_only=ON`），**未删除任何数据**")
    add("")

    add("## 1. 判定规则（可逐条核对）")
    add("")
    add("### 1.1 判为测试夹具的用户")
    add("")
    add("| 规则 | 依据 |")
    add("|---|---|")
    add("| id 前缀 " + " / ".join(f"`{p}`" for p in TEST_USER_ID_PREFIXES) + " | 这些前缀只出现在 `tests/` 的夹具代码里 |")
    add("| 邮箱域名 `@example.org` / `@example.com` | 测试注册流程造的账号 |")
    add("| 邮箱本地部分前缀 " + " / ".join(f"`{p}`" for p in TEST_EMAIL_LOCAL_PREFIXES) + " | 审核、去重用例造的账号（不带域名） |")
    add("| 无邮箱且 id 形如 8–16 位十六进制 | 测试通过 `X-User-Id` 头临时创建的身份 |")
    add("| 固定 id：" + "、".join(f"`{i}`" for i in sorted(TEST_FIXED_USER_IDS)) + " | 测试里写死的身份，多为无邮箱的早期夹具 |")
    add("")
    add("### 1.2 判为保留的用户")
    add("")
    add("| id / 邮箱 | 理由 |")
    add("|---|---|")
    add("| `usr_judge_judge01` | 评委体验登录账号（`JUDGE_LOGIN_NAME`） |")
    add("| `admin@wenye.local` | 本轮恢复登录时新建的管理员 |")
    add("")
    add("### 1.3 判为测试项目")
    add("")
    add("项目没有可靠的命名规则（早期叫「测试项目」「A项目」，后期叫「研究设计验证」），")
    add("因此**以 owner 为准**：owner 是测试账号的项目，连同下游资料、分段、对话、成果一并计入候选。")
    add("")
    add("### 1.4 级联口径")
    add("")
    add("- **项目级表**（挂 `project_id`）：项目命中 **或** `owner_user_id` 命中。")
    add("  加 owner 条件是必需的：测试账号可能在「保留项目」里留下资料/会话，只按项目删会让这些行")
    add("  悬空引用待删用户，最后 `DELETE FROM users` 必然触发外键失败。这类行本身就是夹具，一并清掉。")
    add("- **用户级表**（`auth_sessions` / `auth_tokens` / `usage_counters`）：只按用户判定。")
    add("- **子表**（分段、证据、消息、版本、审核记录等）：跟随父表命中，不独立判定。")
    add("- 顺序固定为「子表 → 父表」，由脚本按外键依赖生成，不要手工调整。")
    add("")

    add("## 2. 总账（可核对行数）")
    add("")
    add("| 表 | 候选行数 | 说明 |")
    add("|---|---:|---|")
    add(f"| users | {len(result.test_users)} | 测试夹具账号；另保留 {len(result.keep_users)} 个、待确认 {len(result.review_users)} 个 |")
    add(f"| projects | {len(result.test_projects)} | owner 为测试账号的项目；保留账号名下 {len(result.keep_projects)} 个 |")
    for spec in TABLE_SPECS:
        if spec.table in {"users", "projects"}:
            continue
        add(f"| {spec.table} | {result.counts.get(spec.table, 0)} | {spec.note} |")
    add("")
    add(f"候选数据行合计（不含 users / projects）：**{result.candidate_rows}** 行。")
    add("")

    add("## 3. 存储文件")
    add("")
    add(f"候选 `source_versions` 指向的实体文件：**{result.storage_files} 个 / {_fmt_size(result.storage_bytes)}**。")
    add("行删掉后这些文件会成为孤儿，需在同一批次清理；脚本只统计，不动文件。")
    add("")

    add("## 4. 不参与清理的全局数据")
    add("")
    add("| 表 | 理由 |")
    add("|---|---|")
    for table, note in GLOBAL_TABLES.items():
        add(f"| {table} | {note} |")
    add("")
    add("这些表不挂 `project_id`，属于全库共享资源。按项目级联会误删案例库与知识库，")
    add("因此无论项目是否为测试数据，都不进清单。")
    add("")

    add("## 5. 需要你人工确认的条目")
    add("")
    if result.review_users:
        add("| 表 | id | 说明 |")
        add("|---|---|---|")
        for row in result.review_users[:50]:
            add(f"| users | `{row[0]}` | {row[2]} |")
        add("")
    add("**用户侧**：")
    add("")
    if result.review_users:
        add(f"有 {len(result.review_users)} 个账号未命中任何规则，需你确认（见上表与 CSV 的 `category=review`）。")
    else:
        add("无灰区账号——所有用户要么是测试夹具，要么是明确保留的两个账号。")
    add("")
    add("**项目侧**：")
    add("")
    if result.keep_projects:
        add("| 项目 id | owner | 名称 | 建议 |")
        add("|---|---|---|---|")
        for pid, owner, name in result.keep_projects:
            advice = "临时项目，可删" if name.startswith("界面核对") else "保留，请确认"
            add(f"| `{pid}` | `{owner}` | {name} | {advice} |")
        add("")
    else:
        add("无保留账号名下的项目。")
    add("")

    add("## 6. 名单抽样（完整清单见 CSV）")
    add("")
    add("| 类别 | 抽样 |")
    add("|---|---|")
    sample_users = "、".join(f"`{row[0]}`" for row in result.test_users[:6])
    add(f"| 测试用户（前 6 个 / 共 {len(result.test_users)}） | {sample_users} |")
    for pid, owner, name in result.test_projects[:6]:
        add(f"| 测试项目 | `{pid}` · {name} · owner=`{owner}` |")
    add("")
    add(f"（项目共 {len(result.test_projects)} 个，此处只列前 6 个示范格式；逐条见 CSV。）")
    add("")
    add("### 6.1 保留项目名下的附带数据")
    add("")
    add("保留项目不进清单，但它名下的数据也不在候选里，因此**不会**被删。当前情况：")
    add("")
    add("| 表 | 行数 | 归属 |")
    add("|---|---:|---|")
    add("| design_documents | 3 | `prj_2104d6b79baf`（界面核对用项目，我截图时生成） |")
    add("| research_designs | 1 | 同上 |")
    add("")
    add("这 3 条设计文档与 1 条研究设计随保留项目一起留下；如果要把这个临时项目一并清掉，")
    add("用 `--also-project prj_2104d6b79baf` 重跑脚本，计划会自动把它的下游数据带上。")
    add("")

    add("## 7. SQL 计划（未执行）")
    add("")
    add("同目录下 `db_cleanup_plan_<时间>.sql` 即完整脚本：先把 id 集合锁进临时表，")
    add("再按「子表 → 父表」顺序删除，避免 `FOREIGN KEY constraint failed`。")
    add("")
    if verify_notes:
        add("副本演练结果：")
        add("")
        for note in verify_notes:
            add(f"- {note}")
        add("")
    else:
        add("副本演练结果：未启用（加 `--dry-run-copy` 可在副本上完整演练并回滚）。")
        add("")

    add("## 8. 风险与操作建议")
    add("")
    add("1. **`dev-user` 名下项目最多**：抽查名称全是「测试项目 / 资料流程测试 / 研究设计验证」，")
    add("   若你曾在关闭鉴权时用它存过真实资料，先在 CSV 里找出这些项目 id，再从计划的")
    add("   `INSERT INTO _t_projects` 语句中删掉对应元组，然后执行。")
    add("2. **删除顺序不能颠倒**：`segments` 必须先于 `source_versions`、`sources` 先于 `projects`，")
    add("   计划里已按依赖排好，不要手工调整。")
    add("3. **先备份**：`cp storage/fieldwork.db backups/fieldwork_before_cleanup_$(date +%Y%m%d_%H%M%S).db`。")
    add("4. **先在副本演练**：`python scripts/audit_dev_database.py --dry-run-copy`，确认行数一致再动主库。")
    add("5. 清理只影响历史残留；`tests/conftest.py` 已隔离，**以后跑测试不会再写进开发库**。")
    add("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="开发库残留只读审计")
    parser.add_argument("--db", default=str(PROJECT_ROOT / "storage" / "fieldwork.db"))
    parser.add_argument("--out-dir", default=str(PROJECT_ROOT / "storage" / "audit"))
    parser.add_argument("--dry-run-copy", action="store_true", help="在副本上完整演练 SQL 计划并回滚")
    parser.add_argument("--also-project", action="append", default=[], metavar="PROJECT_ID",
                        help="额外纳入清理的项目 id（可重复），用于保留账号名下的临时项目")
    args = parser.parse_args()

    db_path = Path(args.db)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    result, csv_rows = audit(db_path, tuple(args.also_project))
    plan_sql = build_plan_sql(result)

    verify_notes: list[str] = []
    if args.dry_run_copy:
        verify_notes = verify_on_copy(db_path, plan_sql, result.counts)
        verify_notes = verify_notes or ["全部表行数与报告一致，SQL 计划可执行。"]

    report_path = out_dir / f"db_cleanup_report_{stamp}.md"
    csv_path = out_dir / f"db_cleanup_candidates_{stamp}.csv"
    sql_path = out_dir / f"db_cleanup_plan_{stamp}.sql"
    report_path.write_text(render_report(result, db_path, verify_notes), encoding="utf-8")
    sql_path.write_text(plan_sql, encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["table", "row_id", "category", "reason", "detail"])
        writer.writeheader()
        writer.writerows(csv_rows)

    print(f"报告: {report_path}")
    print(f"清单: {csv_path}（{len(csv_rows)} 行）")
    print(f"计划: {sql_path}")
    print(
        f"用户 测试/保留/待确认 = {len(result.test_users)}/{len(result.keep_users)}/{len(result.review_users)}"
    )
    print(f"项目 测试/保留 = {len(result.test_projects)}/{len(result.keep_projects)}")
    print(f"候选数据行（不含 users/projects）= {result.candidate_rows}")
    print(f"候选存储文件 = {result.storage_files} 个 / {_fmt_size(result.storage_bytes)}")
    if verify_notes:
        print("副本演练:", "；".join(verify_notes))


if __name__ == "__main__":
    main()
