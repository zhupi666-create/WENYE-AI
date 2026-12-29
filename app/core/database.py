from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def _sqlite_engine() -> Engine:
    db_dir = settings.storage_path
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "fieldwork.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
        hide_parameters=True,
        future=True,
    )
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def _enable_sqlite_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
    """Keep SQLite fallback and regression tests strict like PostgreSQL.

    除了外键约束，这里还设了两条并发相关的 pragma：

    * ``journal_mode=WAL``：读不阻塞写。异步任务的状态由后台线程（进度上报）与
      API 线程（轮询 ``/tasks/{id}``）同时访问，回滚日志模式下写事务会卡住读，
      前端轮询就会收到 500 而不是任务状态。
    * ``busy_timeout``：真撞上写锁时等一会儿再报错，而不是立刻抛
      ``database is locked``。PostgreSQL 上没有这个问题，SQLite 开发/演示环境
      必须显式放宽。
    """

    cursor = dbapi_connection.cursor()  # type: ignore[union-attr]
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=15000")
    finally:
        cursor.close()


def _build_engine() -> tuple[Engine, str]:
    configured = settings.database_url.strip()
    if not configured or configured.startswith("sqlite"):
        return _sqlite_engine(), "sqlite"

    try:
        connect_args = {"connect_timeout": 3} if configured.startswith("postgres") else {}
        candidate = create_engine(configured, pool_pre_ping=True, connect_args=connect_args, hide_parameters=True, future=True)
        with candidate.connect() as connection:
            connection.execute(text("SELECT 1"))
        return candidate, "postgresql"
    except Exception:
        if not settings.db_fallback_to_sqlite:
            raise
        return _sqlite_engine(), "sqlite-fallback"


engine, db_backend = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db() -> None:
    from app.core import db_models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    ensure_schema_compatibility()


def ensure_schema_compatibility() -> None:
    """Apply additive migrations not handled by SQLAlchemy ``create_all``."""

    inspector = inspect(engine)
    if "sources" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("sources")}
    if "deleted_at" not in columns:
        column_type = "TIMESTAMP" if engine.dialect.name == "postgresql" else "DATETIME"
        with engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE sources ADD COLUMN deleted_at {column_type}"))
    with engine.begin() as connection:
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_sources_deleted_at ON sources (deleted_at)"))

    # Authentication and quota additions are deliberately additive. Existing
    # development projects and sources remain untouched during this migration.
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    user_types = {
        "email": "VARCHAR(320)",
        "password_hash": "VARCHAR(512)",
        "role": "VARCHAR(30) DEFAULT 'user'",
        "status": "VARCHAR(30) DEFAULT 'active'",
        "email_verified": "BOOLEAN DEFAULT FALSE",
        "terms_accepted_at": "TIMESTAMP",
        "privacy_policy_version": "VARCHAR(80)",
        "deletion_requested_at": "TIMESTAMP",
    }
    for name, column_type in user_types.items():
        if name not in user_columns:
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE users ADD COLUMN {name} {column_type}"))
    with engine.begin() as connection:
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_users_email ON users (email)"))
        if engine.dialect.name in {"sqlite", "postgresql"}:
            connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_nonnull ON users (email) WHERE email IS NOT NULL"))

    # Task payload/phase fields are additive so existing source-processing
    # tasks remain readable and can finish after an application upgrade.
    if "tasks" in inspector.get_table_names():
        task_columns = {column["name"] for column in inspector.get_columns("tasks")}
        task_types = {
            "request_payload": "JSON",
            "phase": "VARCHAR(80) DEFAULT 'queued'",
            "attempt_count": "INTEGER DEFAULT 0",
        }
        for name, column_type in task_types.items():
            if name not in task_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE tasks ADD COLUMN {name} {column_type}"))

    # 标准体系：analysis_runs 记录本次运行适用的规范快照（改造方案 C10，additive）。
    if "analysis_runs" in inspector.get_table_names():
        run_columns = {column["name"] for column in inspector.get_columns("analysis_runs")}
        if "standard_snapshot" not in run_columns:
            column_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE analysis_runs ADD COLUMN standard_snapshot {column_type}"))
        # 阶段一：AnalysisRun 关联 SkillRun（可为空，旧数据不受影响）。
        if "skill_run_id" not in run_columns:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE analysis_runs ADD COLUMN skill_run_id VARCHAR(120)"))
            with engine.begin() as connection:
                connection.execute(text("CREATE INDEX IF NOT EXISTS ix_analysis_runs_skill_run_id ON analysis_runs (skill_run_id)"))

    # 阶段四 r-stage4.3：AI 生成结果落库与逐窗进度的增量列（additive）。
    # 旧库已有数据不删除、不改写；新列给默认值，代码按空值兼容历史记录。
    if "coding_entries" in inspector.get_table_names():
        entry_columns = {column["name"] for column in inspector.get_columns("coding_entries")}
        for name, column_type in (
            ("generation_key", "VARCHAR(120) DEFAULT ''"),
            ("dedupe_key", "VARCHAR(128) DEFAULT ''"),
            ("window_index", "INTEGER DEFAULT 0"),
        ):
            if name not in entry_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE coding_entries ADD COLUMN {name} {column_type}"))
        with engine.begin() as connection:
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_coding_entries_generation_key ON coding_entries (generation_key)"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_coding_entries_dedupe_key ON coding_entries (dedupe_key)"))
    if "coding_sessions" in inspector.get_table_names():
        session_columns = {column["name"] for column in inspector.get_columns("coding_sessions")}
        if "generation_progress" not in session_columns:
            column_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE coding_sessions ADD COLUMN generation_progress {column_type}"))

    # 阶段五：统计执行器与数据版本化（additive，旧记录保持可读）。
    # 原始数据永不被覆盖：清洗结果写入新的 dataset_versions 行，并记录父版本与规则。
    json_type = "JSONB" if engine.dialect.name == "postgresql" else "JSON"
    if "dataset_versions" in inspector.get_table_names():
        dataset_columns = {column["name"] for column in inspector.get_columns("dataset_versions")}
        for name, column_type in (
            ("parent_dataset_version_id", "VARCHAR(120)"),
            ("data_hash", "VARCHAR(128) DEFAULT ''"),
            ("cleaning_rules", json_type),
            ("variable_schema", json_type),
        ):
            if name not in dataset_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE dataset_versions ADD COLUMN {name} {column_type}"))
        with engine.begin() as connection:
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_dataset_versions_parent ON dataset_versions (parent_dataset_version_id)"))
    if "stat_results" in inspector.get_table_names():
        stat_columns = {column["name"] for column in inspector.get_columns("stat_results")}
        for name, column_type in (
            ("method", "VARCHAR(80) DEFAULT ''"),
            ("analysis_plan", json_type),
            ("diagnostics", json_type),
            ("software_versions", json_type),
            ("dataset_hash", "VARCHAR(128) DEFAULT ''"),
            ("analysis_run_id", "VARCHAR(120)"),
        ):
            if name not in stat_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE stat_results ADD COLUMN {name} {column_type}"))
        with engine.begin() as connection:
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_stat_results_analysis_run_id ON stat_results (analysis_run_id)"))

    # 阶段六A：成果版本记录来源引用、内容指纹、统一核验结果与审核人（additive）。
    if "artifact_versions" in inspector.get_table_names():
        version_columns = {column["name"] for column in inspector.get_columns("artifact_versions")}
        for name, column_type in (
            ("source_kind", "VARCHAR(40) DEFAULT 'manual'"),
            ("source_ref_id", "VARCHAR(120)"),
            ("content_hash", "VARCHAR(128) DEFAULT ''"),
            ("verification_json", json_type),
            ("reviewed_by", "VARCHAR(80)"),
            ("reviewed_at", "TIMESTAMP" if engine.dialect.name == "postgresql" else "DATETIME"),
            ("review_note", "TEXT DEFAULT ''"),
        ):
            if name not in version_columns:
                with engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE artifact_versions ADD COLUMN {name} {column_type}"))
        with engine.begin() as connection:
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_artifact_versions_source_ref ON artifact_versions (source_ref_id)"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
