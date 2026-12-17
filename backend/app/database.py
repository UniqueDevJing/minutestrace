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
    _backfill_derived_columns()
    _ensure_default_workspace()


def _ensure_default_workspace() -> None:
    """Make sure the tenant the installation starts in exists.

    The migration inserts the row for an existing database; this covers
    the fresh one, where ``create_all`` only creates the empty table.
    """
    from .workspaces import ensure_default_workspace

    session = SessionLocal()
    try:
        ensure_default_workspace(session)
        session.commit()
    finally:
        session.close()


def _backfill_derived_columns() -> None:
    """Fill the derived columns of rows written before the Phase 2 schema.

    The backfill is convergent -- it only touches rows whose derived value
    is still missing -- so it is cheap on every start and does its work
    exactly once on an installation that predates the change.
    """
    from .backfill import backfill_derived_columns

    session = SessionLocal()
    try:
        backfill_derived_columns(session)
    finally:
        session.close()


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
        "available_at": "DATETIME NULL",
        "max_attempts": "INTEGER NOT NULL DEFAULT 3",
        "dead_lettered_at": "DATETIME NULL",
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
    "mt_ai_call_log": {
        # Cost accounting + request correlation (Phase 0 observability).
        "cost_micros": "INTEGER NOT NULL DEFAULT 0",
        "cost_known": "BOOLEAN NOT NULL DEFAULT 1",
        "request_id": "VARCHAR(64) NOT NULL DEFAULT ''",
        "trace_id": "VARCHAR(64) NOT NULL DEFAULT ''",
        "retries": "INTEGER NOT NULL DEFAULT 0",
    },
    "mt_action_item": {
        # Phase 2: the "待确认" sentinel becomes a flag, and the spoken
        # deadline / owner name gain the derived columns that make
        # "逾期" and "我负责的" answerable in SQL.
        "needs_confirmation": "BOOLEAN NOT NULL DEFAULT 0",
        "owner_id": "INTEGER NULL",
        "due_date": "DATE NULL",
    },
    "mt_minutes_item": {
        "owner_id": "INTEGER NULL",
        "due_date": "DATE NULL",
        "evidence_count": "INTEGER NOT NULL DEFAULT 0",
    },
    "mt_search_chunk": {
        "owner_id": "INTEGER NOT NULL DEFAULT 0",
    },
    "mt_search_posting": {
        "owner_id": "INTEGER NOT NULL DEFAULT 0",
        "doc_len": "INTEGER NOT NULL DEFAULT 0",
    },
}

#: Phase 5: every business table gains the tenant it belongs to.
#:
#: The column is added as NOT NULL with the default workspace as its
#: default value, so a row written before the change belongs to the
#: workspace the installation started in.  Nothing is deleted and
#: nothing is rewritten -- the isolation boundary is a *filter*, and a
#: filter that is not enforced anywhere is worse than no column at all.
_WORKSPACE_TABLES = (
    "mt_user",
    "mt_meeting",
    "mt_asset",
    "mt_job",
    "mt_transcript_segment",
    "mt_minutes_version",
    "mt_action_item",
    "mt_minutes_item",
    "mt_evidence_link",
    "mt_search_chunk",
    "mt_search_posting",
    "mt_corpus_version",
    "mt_agent_run",
)

for _workspace_table in _WORKSPACE_TABLES:
    _MIGRATION_COLUMNS.setdefault(_workspace_table, {})["workspace_id"] = (
        "INTEGER NOT NULL DEFAULT 1"
    )
del _workspace_table

_MIGRATION_UNIQUE_INDEXES = (
    ("uq_mt_segment_meeting_version_ordinal", "mt_transcript_segment", "meeting_id, version, ordinal"),
    ("uq_mt_minutes_meeting_version", "mt_minutes_version", "meeting_id, version"),
    ("uq_mt_agent_step_run_sequence", "mt_agent_step", "run_id, sequence"),
)
_MIGRATION_INDEXES = (
    ("ix_mt_ai_call_log_request_id", "mt_ai_call_log", "request_id"),
    ("ix_mt_minutes_version_status", "mt_minutes_version", "status"),
    ("ix_mt_minutes_version_meeting_status_version", "mt_minutes_version", "meeting_id, status, version"),
    ("ix_mt_agent_run_minutes_version", "mt_agent_run", "minutes_version_id"),
    ("ix_mt_agent_run_status_created", "mt_agent_run", "status, created_at"),
    ("ix_mt_action_item_status_created", "mt_action_item", "status, created_at"),
    ("ix_mt_action_item_status_due", "mt_action_item", "status, due_date"),
    ("ix_mt_action_item_owner_id", "mt_action_item", "owner_id"),
    ("ix_mt_action_item_needs_confirmation", "mt_action_item", "needs_confirmation"),
    ("ix_mt_action_item_minutes_version", "mt_action_item", "minutes_version_id"),
    ("ix_mt_transcript_segment_current", "mt_transcript_segment", "meeting_id, version, is_current"),
    ("ix_mt_meeting_owner_starts_at", "mt_meeting", "owner_id, starts_at"),
    ("ix_mt_minutes_item_meeting_field", "mt_minutes_item", "meeting_id, field"),
    ("ix_mt_evidence_link_meeting_segment", "mt_evidence_link", "meeting_id, segment_id"),
    ("ix_mt_search_posting_term_owner", "mt_search_posting", "term, owner_id, chunk_id, tf, doc_len, meeting_id"),
    ("ix_mt_search_posting_owner_id", "mt_search_posting", "owner_id"),
    ("ix_mt_search_chunk_owner_len", "mt_search_chunk", "owner_id, token_count"),
    # Phase 5: the tenant key joins the covering indexes of the retrieval
    # tables, so the isolation filter is answered from the index instead
    # of a join per candidate row.
    ("ix_mt_search_posting_term_workspace_owner", "mt_search_posting", "term, workspace_id, owner_id, chunk_id, tf, doc_len, meeting_id"),
    ("ix_mt_search_chunk_workspace_owner_len", "mt_search_chunk", "workspace_id, owner_id, token_count"),
    ("ix_mt_meeting_workspace_owner_starts_at", "mt_meeting", "workspace_id, owner_id, starts_at"),
    ("ix_mt_user_workspace_id", "mt_user", "workspace_id"),
)

#: Indexes that a newer index already covers.  They are dropped instead of
#: being kept: a shorter prefix of another index only costs write
#: amplification and disk, and the postings table is the biggest one.
_MIGRATION_DROP_INDEXES = (
    ("ix_mt_search_posting_term", "mt_search_posting"),
    ("ix_mt_search_chunk_owner_id", "mt_search_chunk"),
    ("ix_mt_search_chunk_minutes_version_id", "mt_search_chunk"),
    ("ix_mt_action_item_status", "mt_action_item"),
    ("ix_mt_agent_run_status", "mt_agent_run"),
    ("ix_mt_ai_call_log_purpose", "mt_ai_call_log"),
    ("ix_mt_meeting_owner_id", "mt_meeting"),
    ("ix_mt_minutes_version_meeting_id", "mt_minutes_version"),
    ("ix_mt_transcript_segment_meeting_id", "mt_transcript_segment"),
    ("ix_mt_minutes_item_meeting_id", "mt_minutes_item"),
    ("ix_mt_minutes_item_minutes_version_id", "mt_minutes_item"),
    ("ix_mt_minutes_item_owner_due", "mt_minutes_item"),
    ("ix_mt_minutes_item_due", "mt_minutes_item"),
    ("ix_mt_evidence_link_meeting_id", "mt_evidence_link"),
    ("ix_mt_evidence_link_minutes_item_id", "mt_evidence_link"),
    ("ix_mt_corpus_version_meeting_id", "mt_corpus_version"),
    # Phase 5: these three are replaced by the versions that carry the
    # tenant key.  They are dropped rather than kept: a shorter prefix
    # of a longer index only costs write amplification and disk.
    ("ix_mt_search_posting_term_owner", "mt_search_posting"),
    ("ix_mt_search_chunk_owner_len", "mt_search_chunk"),
    ("ix_mt_meeting_owner_starts_at", "mt_meeting"),
)

SCHEMA_VERSION = 5


def _applied_versions(bind) -> set[int]:
    """The schema versions this database has already been migrated to."""
    from sqlalchemy import inspect, text

    inspector = inspect(bind)
    if "mt_schema_version" not in set(inspector.get_table_names()):
        return set()
    with bind.connect() as connection:
        rows = connection.execute(text("SELECT version FROM mt_schema_version")).scalars().all()
    return {int(row) for row in rows}


def _phase2_data_migration(connection, tables: set[str]) -> None:
    """The data fixes the Phase 2 columns need, applied exactly once.

    * The "待确认" sentinel leaves the database: the stored value becomes
      empty and the flag carries the meaning.
    * The inverted index carries the owner and the document length of
      every posting.  Rows written before those columns existed hold 0,
      which would make the permission filter match nothing at all, so
      both values are copied from the rows they were derived from.
    """
    from sqlalchemy import text

    from .utils import PENDING_LABEL

    if "mt_action_item" in tables:
        connection.execute(
            text("UPDATE mt_action_item SET owner_name = '' WHERE owner_name = :pending"),
            {"pending": PENDING_LABEL},
        )
        connection.execute(
            text("UPDATE mt_action_item SET due_text = '' WHERE due_text = :pending"),
            {"pending": PENDING_LABEL},
        )
        connection.execute(text(
            "UPDATE mt_action_item SET needs_confirmation = 1 "
            "WHERE TRIM(COALESCE(owner_name, '')) = '' OR TRIM(COALESCE(due_text, '')) = ''"
        ))
    if "mt_search_chunk" in tables:
        connection.execute(text(
            "UPDATE mt_search_chunk SET owner_id = COALESCE("
            "(SELECT m.owner_id FROM mt_meeting m WHERE m.id = mt_search_chunk.meeting_id), 0) "
            "WHERE owner_id = 0"
        ))
    if "mt_search_posting" in tables:
        connection.execute(text(
            "UPDATE mt_search_posting SET owner_id = COALESCE("
            "(SELECT m.owner_id FROM mt_meeting m WHERE m.id = mt_search_posting.meeting_id), 0) "
            "WHERE owner_id = 0"
        ))
        connection.execute(text(
            "UPDATE mt_search_posting SET doc_len = COALESCE("
            "(SELECT c.token_count FROM mt_search_chunk c WHERE c.id = mt_search_posting.chunk_id), 0) "
            "WHERE doc_len = 0"
        ))


def _phase5_data_migration(connection, tables: set[str]) -> None:
    """The data fixes the tenant column needs, applied exactly once.

    * The default workspace gets its row.  Every existing row points at
      it, so the installation keeps working exactly as before -- but the
      row has to exist, because a filter on a missing row finds nothing.
    * The retrieval tables carry the tenant of their meeting.  They are
      written by the corpus builder, which knows the meeting; the rows
      that predate the column are copied here so that the isolation
      filter is right for them too.
    """
    from sqlalchemy import text

    if "mt_workspace" in tables:
        insert = text(
            "INSERT INTO mt_workspace (id, name, slug, enabled, created_at, updated_at) "
            "VALUES (1, '默认工作区', 'default', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        try:
            connection.execute(insert)
        except Exception:  # a concurrent starter won the race
            pass
    if "mt_search_chunk" in tables and "mt_meeting" in tables:
        connection.execute(text(
            "UPDATE mt_search_chunk SET workspace_id = COALESCE("
            "(SELECT m.workspace_id FROM mt_meeting m WHERE m.id = mt_search_chunk.meeting_id), 1) "
            "WHERE workspace_id IS NULL OR workspace_id = 0"
        ))
    if "mt_search_posting" in tables and "mt_meeting" in tables:
        connection.execute(text(
            "UPDATE mt_search_posting SET workspace_id = COALESCE("
            "(SELECT m.workspace_id FROM mt_meeting m WHERE m.id = mt_search_posting.meeting_id), 1) "
            "WHERE workspace_id IS NULL OR workspace_id = 0"
        ))


def _drop_index_statement(dialect_name: str, index_name: str, table: str) -> str:
    """The statement that drops one index, in the dialect's own spelling.

    SQLite writes ``DROP INDEX name`` and rejects the ``ON`` clause;
    MySQL writes ``DROP INDEX name ON table`` and rejects the statement
    without it.  Sending the wrong one to a production database aborts
    the boot, so the dialect decides which spelling is used.
    """
    if dialect_name == "mysql":
        return f"DROP INDEX {index_name} ON {table}"
    return f"DROP INDEX {index_name}"


def apply_migrations(bind) -> None:
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

    applied = _applied_versions(bind)
    inspector = inspect(bind)
    # The tenant table itself.  An installation that predates it gets it
    # created here -- with the ORM definition, so that the table and the
    # model can never drift apart -- because every row of the migration
    # points at a row of it.
    from .models import Workspace

    Workspace.__table__.create(bind=bind, checkfirst=True)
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
        for index_name, table, columns in _MIGRATION_INDEXES:
            if table not in tables:
                continue
            inspector = inspect(bind)
            known = {item["name"] for item in inspector.get_indexes(table)}
            if index_name in known:
                continue
            try:
                connection.execute(text(f"CREATE INDEX {index_name} ON {table} ({columns})"))
            except (IntegrityError, OperationalError):
                # A non-unique index failing to create must not block boot:
                # it only affects performance, never correctness.
                pass
        # Indexes that a longer one already covers are dropped: they only
        # cost write amplification and disk.
        for index_name, table in _MIGRATION_DROP_INDEXES:
            if table not in tables:
                continue
            inspector = inspect(bind)
            known = {item["name"] for item in inspector.get_indexes(table)}
            if index_name not in known:
                continue
            try:
                connection.execute(text(
                    _drop_index_statement(bind.dialect.name, index_name, table)
                ))
            except (IntegrityError, OperationalError, ProgrammingError):
                pass
        if SCHEMA_VERSION not in applied:
            _phase2_data_migration(connection, tables)
        if 5 not in applied:
            _phase5_data_migration(connection, tables)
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
