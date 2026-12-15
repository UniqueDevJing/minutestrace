from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
if settings.database_url.startswith("sqlite"):
    db_path = settings.database_url.removeprefix("sqlite:///")
    if db_path and db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
else:
    engine = create_engine(settings.database_url, pool_pre_ping=True, pool_recycle=1800)

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    apply_migrations(engine)


# --- Schema migrations -----------------------------------------------------
# create_all() never alters existing tables, so production MySQL would miss
# new columns/constraints. These idempotent steps run on every startup and
# are recorded in mt_schema_version. They only add columns/indexes; if
# existing data violates a new unique constraint, startup fails closed with
# a clear message instead of silently keeping corrupt duplicates. (Alembic
# remains the long-term tool once migrations need downgrades/data rewrites;
# see README stage-1 notes.)
_MIGRATION_COLUMNS: dict[str, dict[str, str]] = {
    "mt_job": {
        "lease_owner": "VARCHAR(64) NOT NULL DEFAULT ''",
        "lease_expires_at": "DATETIME NULL",
    },
    "mt_transcript_segment": {
        "version": "INTEGER NOT NULL DEFAULT 1",
        "is_current": "BOOLEAN NOT NULL DEFAULT 1",
        "source_asset_id": "INTEGER NULL",
        # words_json is handled separately below: MySQL forbids DEFAULT on
        # TEXT columns (error 1101), so it is added nullable, backfilled,
        # then tightened to NOT NULL on MySQL.
        "confidence": "FLOAT NULL",
    },
}
_MIGRATION_UNIQUE_INDEXES = (
    ("uq_mt_segment_meeting_version_ordinal", "mt_transcript_segment", "meeting_id, version, ordinal"),
    ("uq_mt_minutes_meeting_version", "mt_minutes_version", "meeting_id, version"),
    ("uq_mt_agent_step_run_sequence", "mt_agent_step", "run_id, sequence"),
)
SCHEMA_VERSION = 2


def apply_migrations(bind) -> None:
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import IntegrityError, OperationalError

    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    with bind.begin() as connection:
        for table, columns in _MIGRATION_COLUMNS.items():
            if table not in tables:
                continue
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, definition in columns.items():
                if name not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
        if "mt_transcript_segment" in tables:
            existing = {c["name"] for c in inspector.get_columns("mt_transcript_segment")}
            if "words_json" not in existing:
                connection.execute(text(
                    "ALTER TABLE mt_transcript_segment ADD COLUMN words_json TEXT NULL"))
            connection.execute(text(
                "UPDATE mt_transcript_segment SET words_json = '[]' "
                "WHERE words_json IS NULL"))
            if bind.dialect.name == "mysql":
                connection.execute(text(
                    "ALTER TABLE mt_transcript_segment "
                    "MODIFY words_json TEXT NOT NULL"))
        # Refresh after DDL so index checks see the new columns.
        inspector = inspect(bind)
        for index_name, table, columns in _MIGRATION_UNIQUE_INDEXES:
            if table not in tables:
                continue
            known = {item["name"] for item in inspector.get_indexes(table)}
            known |= {item["name"] for item in inspector.get_unique_constraints(table)}
            if index_name in known:
                continue
            try:
                connection.execute(
                    text(f"CREATE UNIQUE INDEX {index_name} ON {table} ({columns})")
                )
            except (IntegrityError, OperationalError) as exc:
                raise RuntimeError(
                    f"无法创建唯一索引 {index_name}：{table}({columns}) 存在重复数据，"
                    "请先备份并清理重复行后重启"
                ) from exc
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS mt_schema_version "
                "(version INTEGER PRIMARY KEY, applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text("INSERT INTO mt_schema_version (version) VALUES (:version) "
                 "ON CONFLICT(version) DO NOTHING")
            if bind.dialect.name == "sqlite"
            else text("INSERT IGNORE INTO mt_schema_version (version) VALUES (:version)"),
            {"version": SCHEMA_VERSION},
        )
