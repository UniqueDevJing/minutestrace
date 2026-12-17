from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


#: The workspace every installation starts in.  A workspace is the tenant
#: boundary: a user can only ever see the rows of the workspace they
#: belong to, and an administrator is an administrator *inside* that
#: workspace, not across all of them.
DEFAULT_WORKSPACE_ID = 1


class Workspace(Base, TimestampMixin):
    """租户。

    The workspace is the unit of isolation.  Every business row carries a
    ``workspace_id``; the authorization layer refuses a row whose
    workspace is not the caller's, which is what turns "one deployment,
    one company" into "one deployment, many companies".
    """

    __tablename__ = "mt_workspace"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class WorkspaceMixin:
    """The tenant a row belongs to.

    ``workspace_id`` is denormalised onto the child tables on purpose.
    The retrieval index and the export filters answer "which rows may
    this tenant see" with an index scan; a join per row would put the
    tenant boundary back into the hot path.

    The default is the default workspace: a row written before the
    column existed belongs to the workspace the installation started in.
    """

    workspace_id: Mapped[int] = mapped_column(Integer, default=DEFAULT_WORKSPACE_ID, nullable=False)


class User(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_user"
    __table_args__ = (
        Index("ix_mt_user_workspace_id", "workspace_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20), default="employee")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Meeting(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_meeting"
    __table_args__ = (
        Index("ix_mt_meeting_workspace_owner_starts_at", "workspace_id", "owner_id", "starts_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120), index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    # The composite index below starts with ``owner_id``.
    owner_id: Mapped[int] = mapped_column(ForeignKey("mt_user.id"))
    starts_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    agenda: Mapped[str] = mapped_column(Text, default="")
    participants_json: Mapped[str] = mapped_column(Text, default="[]")


class MeetingAsset(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_asset"
    __table_args__ = (UniqueConstraint("meeting_id", "sha256", name="uq_mt_asset_meeting_sha"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    file_name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_path: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(20), default="document")
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")


class Job(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_job"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_mt_job_idempotency"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    meeting_id: Mapped[int | None] = mapped_column(ForeignKey("mt_meeting.id"), nullable=True, index=True)
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("mt_asset.id"), nullable=True)
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160))
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str] = mapped_column(Text, default="")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    available_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Lease fencing: only the worker named here may renew/complete the job.
    lease_owner: Mapped[str] = mapped_column(String(64), default="")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class JobEffect(WorkspaceMixin, Base, TimestampMixin):
    """Idempotent side-effect ledger for retried or re-claimed jobs."""

    __tablename__ = "mt_job_effect"
    __table_args__ = (
        UniqueConstraint("job_id", "effect_key", name="uq_mt_job_effect_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("mt_job.id"), index=True)
    effect_key: Mapped[str] = mapped_column(String(120))
    result_json: Mapped[str] = mapped_column(Text, default="{}")


class TranscriptSegment(WorkspaceMixin, Base, TimestampMixin):
    """One segment of one transcript version.

    Re-transcription and manual edits create a new version instead of
    deleting/overwriting rows, so minutes evidence IDs from older versions
    keep resolving to the exact text that was cited.
    """

    __tablename__ = "mt_transcript_segment"
    __table_args__ = (
        UniqueConstraint("meeting_id", "version", "ordinal", name="uq_mt_segment_meeting_version_ordinal"),
        Index("ix_mt_transcript_segment_current", "meeting_id", "version", "is_current"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The composite index below starts with ``meeting_id``.
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"))
    version: Mapped[int] = mapped_column(Integer, default=1, index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    source_asset_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    speaker_label: Mapped[str] = mapped_column(String(40), default="speaker-0")
    speaker_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    evidence_hash: Mapped[str] = mapped_column(String(64), default="")
    # Word-level timestamps from the ASR provider: JSON list of
    # {"text", "start_ms", "end_ms", "confidence"?}.  Empty when the source
    # (text/subtitle import, provider without word output) has none — never
    # synthesised by splitting the segment span.
    words_json: Mapped[str] = mapped_column(Text, default="[]")
    # Provider-reported segment confidence in [0, 1]; NULL = unknown.
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)


class MinutesVersion(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_minutes_version"
    __table_args__ = (
        UniqueConstraint("meeting_id", "version", name="uq_mt_minutes_meeting_version"),
        Index("ix_mt_minutes_version_status", "status"),
        Index("ix_mt_minutes_version_meeting_status_version", "meeting_id", "status", "version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The composite index below starts with ``meeting_id``.
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="draft")
    source_digest: Mapped[str] = mapped_column(String(64), default="")
    content_json: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(ForeignKey("mt_user.id"))


class ActionItem(WorkspaceMixin, Base, TimestampMixin):
    """一个行动项。

    ``owner_name`` / ``due_text`` hold the *value*; an empty string means
    "not assignable from the transcript".  ``needs_confirmation`` says
    so explicitly, so no reader has to match a magic word to find out
    whether a human still has to fill the field in.

    ``due_date`` is the spoken deadline resolved into a calendar date
    (see :mod:`app.due_dates`), and ``owner_id`` points at the account
    the name belongs to.  Both are *derived* columns next to the original
    text: they make "逾期" / "我负责的" answerable in SQL without parsing
    free text in Python, and they stay NULL when the source carries no
    resolvable value rather than holding a guess.
    """

    __tablename__ = "mt_action_item"
    __table_args__ = (
        Index("ix_mt_action_item_status_created", "status", "created_at"),
        Index("ix_mt_action_item_status_due", "status", "due_date"),
        Index("ix_mt_action_item_minutes_version", "minutes_version_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    minutes_version_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_version.id"))
    title: Mapped[str] = mapped_column(String(240))
    owner_name: Mapped[str] = mapped_column(String(80), default="")
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("mt_user.id"), nullable=True, index=True)
    due_text: Mapped[str] = mapped_column(String(80), default="")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    status: Mapped[str] = mapped_column(String(24), default="open")
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")


class MinutesItem(WorkspaceMixin, Base):
    """One structured item of a minutes version.

    The minutes payload used to exist only as a JSON blob, which forced
    every aggregation (evidence coverage, dashboards, exports, retrieval)
    into a Python loop over parsed JSON.  One row per 议题 / 决策 / 行动项 /
    待确认 / 风险 / 事实 makes the minutes queryable by the database.

    ``text`` holds the item without the owner/due suffix, and
    ``needs_confirmation`` states explicitly that a field is still
    unassigned -- so "not filled in" is a fact about the data instead of a
    magic string that has to be matched.

    ``owner_id`` / ``due_date`` / ``evidence_count`` are the derived
    columns that let the database answer "我负责的" / "逾期" / "证据覆盖"
    with an index instead of with a Python loop.
    """

    __tablename__ = "mt_minutes_item"
    __table_args__ = (
        UniqueConstraint("minutes_version_id", "field", "ordinal", name="uq_mt_minutes_item_position"),
        Index("ix_mt_minutes_item_meeting_field", "meeting_id", "field"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The composite index below starts with ``meeting_id``; the unique
    # constraint starts with ``minutes_version_id``.
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"))
    minutes_version_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_version.id"))
    field: Mapped[str] = mapped_column(String(24), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    owner_text: Mapped[str] = mapped_column(String(80), default="")
    # The composite index below starts with ``owner_id``, so a separate
    # index on this column would only be a shorter copy of it.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("mt_user.id"), nullable=True)
    due_text: Mapped[str] = mapped_column(String(80), default="")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence_count: Mapped[int] = mapped_column(Integer, default=0)
    fact_kind: Mapped[str] = mapped_column(String(24), default="")


class EvidenceLink(WorkspaceMixin, Base):
    """Item -> transcript segment 关系。

    The link table is what makes "evidence coverage" a number the
    database can compute instead of a number Python has to guess.
    """

    __tablename__ = "mt_evidence_link"
    __table_args__ = (
        UniqueConstraint("minutes_item_id", "segment_id", name="uq_mt_evidence_link_pair"),
        Index("ix_mt_evidence_link_meeting_segment", "meeting_id", "segment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The composite index below starts with ``meeting_id``; the unique
    # constraint starts with ``minutes_item_id``.
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"))
    minutes_item_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_item.id"))
    segment_id: Mapped[int] = mapped_column(Integer, index=True)


class SearchChunk(WorkspaceMixin, Base):
    """可检索文本块：一条纪要条目的检索投影。

    One chunk per indexable item.  ``token_count`` is the length of the
    *whole* indexed document (title + item text + evidence quotes), which
    is what BM25 needs for length normalisation -- keeping it here means
    the query path never has to re-tokenize a document to score it.

    ``owner_id`` is denormalised from the meeting so that the corpus
    statistics can be aggregated with an index-only scan and the
    permission filter never needs a join.  ``workspace_id`` is
    denormalised next to it for the same reason: the tenant boundary
    has to be enforced *inside* the same index scan, otherwise a query
    of one tenant could reach the rows of another one.
    """

    __tablename__ = "mt_search_chunk"
    __table_args__ = (
        UniqueConstraint("minutes_version_id", "minutes_item_id", name="uq_mt_search_chunk_item"),
        Index("ix_mt_search_chunk_workspace_owner_len", "workspace_id", "owner_id", "token_count"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    # The covering index below starts with ``owner_id``, so a separate
    # index on this column would only be a shorter copy of it.
    owner_id: Mapped[int] = mapped_column(Integer, default=0)
    # The unique constraint starts with ``minutes_version_id``.
    minutes_version_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_version.id"))
    minutes_item_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_item.id"), index=True)
    token_count: Mapped[int] = mapped_column(Integer, default=0)


class SearchPosting(WorkspaceMixin, Base):
    """倒排表：term -> chunk。

    The postings are what turn retrieval from "tokenize every document on
    every query" into "look up the terms, score the chunks that contain
    them".  One row per (term, chunk) with the term frequency, so BM25
    can be computed without touching the documents again.

    A posting carries the three values a scoring pass needs and nothing
    else -- the term frequency, the length of the document it points at
    (``doc_len``, denormalised from the chunk) and the meeting it belongs
    to -- so that the covering index
    ``(term, workspace_id, owner_id, chunk_id, tf, doc_len, meeting_id)``
    answers the candidate query entirely from the index.  The owner and
    the workspace are denormalised too, which keeps both the permission
    boundary and the tenant boundary inside the same index scan instead
    of a join per candidate row.
    """

    __tablename__ = "mt_search_posting"
    __table_args__ = (
        UniqueConstraint("term", "chunk_id", name="uq_mt_search_posting_pair"),
        Index(
            "ix_mt_search_posting_term_workspace_owner",
            "term",
            "workspace_id",
            "owner_id",
            "chunk_id",
            "tf",
            "doc_len",
            "meeting_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The covering index below starts with ``term``, so a separate index
    # on this column would only be a shorter copy of it.
    term: Mapped[str] = mapped_column(String(64))
    chunk_id: Mapped[int] = mapped_column(ForeignKey("mt_search_chunk.id"), index=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    owner_id: Mapped[int] = mapped_column(Integer, index=True, default=0)
    tf: Mapped[int] = mapped_column(Integer, default=1)
    doc_len: Mapped[int] = mapped_column(Integer, default=0)


class SearchVector(WorkspaceMixin, Base):
    """向量投影：倒排索引之外的第二条召回通道。

    The inverted index finds the documents that *contain* the words of the
    question.  It cannot find the document that talks about the same thing
    in other words -- and a meeting corpus is full of exactly that: the
    same decision restated in a later meeting, the same topic named with
    a different word.

    This table holds one dense vector per searchable chunk.  The vector is
    produced by a pluggable embedding provider (see
    ``app.infrastructure.embedding``): the default one is deterministic
    and works offline, so the second channel is available on a machine
    that has no model endpoint at all.

    The vector is stored as packed float32 rather than as JSON text, so
    that the scan over the visible corpus decodes bytes instead of
    parsing a document per candidate.
    """

    __tablename__ = "mt_search_vector"
    __table_args__ = (
        UniqueConstraint("chunk_id", "model", name="uq_mt_search_vector_chunk_model"),
        Index("ix_mt_search_vector_workspace_owner", "workspace_id", "owner_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("mt_search_chunk.id"))
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    owner_id: Mapped[int] = mapped_column(Integer, default=0)
    minutes_item_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_item.id"))
    # Which provider produced the vector.  A different provider means a
    # different vector space, so the two cannot be compared; the name
    # keeps them apart instead of mixing them.
    model: Mapped[str] = mapped_column(String(60), default="")
    dimension: Mapped[int] = mapped_column(Integer, default=0)
    vector: Mapped[bytes] = mapped_column(LargeBinary)


class CorpusVersion(WorkspaceMixin, Base):
    """语料版本：某个会议的可检索语料状态。

    ``corpus_version`` increments on every rebuild, so an operator can
    see that the index was refreshed -- and a query can tell whether the
    index it is about to read is current for the minutes it claims to
    represent.
    """

    __tablename__ = "mt_corpus_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), unique=True)
    minutes_version_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_version.id"), index=True)
    corpus_version: Mapped[int] = mapped_column(Integer, default=1)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    token_total: Mapped[int] = mapped_column(Integer, default=0)
    built_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AgentRun(WorkspaceMixin, Base, TimestampMixin):
    __tablename__ = "mt_agent_run"
    __table_args__ = (
        Index("ix_mt_agent_run_minutes_version", "minutes_version_id"),
        Index("ix_mt_agent_run_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"), index=True)
    minutes_version_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_version.id"))
    # The composite index below starts with ``status``.
    status: Mapped[str] = mapped_column(String(24), default="queued")
    current_round: Mapped[int] = mapped_column(Integer, default=0)
    max_rounds: Mapped[int] = mapped_column(Integer, default=2)
    score: Mapped[float] = mapped_column(Float, default=0)
    issues_json: Mapped[str] = mapped_column(Text, default="[]")
    revised_json: Mapped[str] = mapped_column(Text, default="{}")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    decision_reason: Mapped[str] = mapped_column(String(500), default="")
    version: Mapped[int] = mapped_column(Integer, default=0)


class AgentStep(Base, TimestampMixin):
    __tablename__ = "mt_agent_step"
    __table_args__ = (UniqueConstraint("run_id", "sequence", name="uq_mt_agent_step_run_sequence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("mt_agent_run.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(24), default="succeeded")
    summary: Mapped[str] = mapped_column(String(500), default="")
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)


class AiCallLog(Base, TimestampMixin):
    __tablename__ = "mt_ai_call_log"
    __table_args__ = (
        Index("ix_mt_ai_call_log_purpose_created", "purpose", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int | None] = mapped_column(ForeignKey("mt_meeting.id"), nullable=True, index=True)
    # The composite index below starts with ``purpose``.
    purpose: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(80))
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(500), default="")
    # Cost accounting: micro-units of the reporting currency (1 CNY =
    # 1_000_000).  ``cost_known`` is False when the model is not in the
    # price table, so an unknown price is visible rather than silently
    # reported as zero spend.
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    cost_known: Mapped[bool] = mapped_column(Boolean, default=True)
    # Correlation: which HTTP request triggered this call.
    request_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    # How many provider retries this call needed.
    retries: Mapped[int] = mapped_column(Integer, default=0)


class AiModelConfig(Base, TimestampMixin):
    __tablename__ = "mt_ai_model_config"
    __table_args__ = (UniqueConstraint("purpose", name="uq_mt_ai_model_purpose"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(40), index=True)
    provider: Mapped[str] = mapped_column(String(40), default="dashscope")
    model: Mapped[str] = mapped_column(String(120))
    base_url: Mapped[str] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")


class PromptTemplate(Base, TimestampMixin):
    __tablename__ = "mt_prompt_template"
    __table_args__ = (UniqueConstraint("purpose", "version", name="uq_mt_prompt_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(40), index=True)
    version: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(120))
    template: Mapped[str] = mapped_column(Text)
    variables_json: Mapped[str] = mapped_column(Text, default="[]")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("mt_user.id"), nullable=True)


class Department(Base, TimestampMixin):
    __tablename__ = "mt_department"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class EmployeeProfile(Base, TimestampMixin):
    __tablename__ = "mt_employee_profile"
    __table_args__ = (UniqueConstraint("user_id", name="uq_mt_employee_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("mt_user.id"), index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("mt_department.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(120), default="")


class AuthSession(WorkspaceMixin, Base):
    """会话：一个登录会话的一条记录。

    The session is what makes a logout *immediate*.  The access token
    carries the id of the session it was issued for; the server refuses
    a token whose session has been revoked.  Before this table existed a
    logout was a suggestion: the token stayed valid for up to twelve
    hours.

    ``family_id`` groups the tokens of one login.  Every rotation
    replaces one member of the family with a new one, and the replaced
    member remembers its successor -- which is how a *replayed* refresh
    token is detected: presenting a token that was already rotated away
    means the token was stolen, and the whole family is revoked.
    """

    __tablename__ = "mt_auth_session"
    __table_args__ = (
        Index("ix_mt_auth_session_user", "user_id"),
        Index("ix_mt_auth_session_family", "family_id"),
        Index("ix_mt_auth_session_refresh_hash", "refresh_hash"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("mt_user.id"))
    family_id: Mapped[str] = mapped_column(String(64))
    # The hash of the refresh token, never the token itself: a dump of
    # this table must not hand out a usable credential.
    refresh_hash: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    access_expires_at: Mapped[datetime] = mapped_column(DateTime)
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime)
    # The session that replaced this one; set when the token is rotated.
    rotated_to_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_reason: Mapped[str] = mapped_column(String(120), default="")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(240), default="")


class DecisionLineage(WorkspaceMixin, Base):
    """决策谱系：一条结论后来被哪次会议改写了。

    A decision that a later meeting replaced must not be quoted as if it
    were still true.  This row says which decision was replaced, when,
    and by which wording -- so that an answer can carry the date of the
    update instead of presenting a stale conclusion as fact.
    """

    __tablename__ = "mt_decision_lineage"
    __table_args__ = (
        Index("ix_mt_decision_lineage_workspace_meeting", "workspace_id", "meeting_id"),
        Index("ix_mt_decision_lineage_workspace_status", "workspace_id", "status"),
        UniqueConstraint("minutes_item_id", name="uq_mt_decision_lineage_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    minutes_item_id: Mapped[int] = mapped_column(ForeignKey("mt_minutes_item.id"))
    meeting_id: Mapped[int] = mapped_column(ForeignKey("mt_meeting.id"))
    decision_text: Mapped[str] = mapped_column(Text)
    # The text without punctuation and spacing: the form two decisions
    # are compared in.
    normalized_text: Mapped[str] = mapped_column(String(400), default="")
    decided_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="active")
    # The decision this one replaces, and the decision that replaces
    # this one.
    supersedes_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DomainEvent(WorkspaceMixin, Base):
    """领域事件：业务上发生了什么。

    An event is a *fact about the domain*, not about a request: "the
    minutes of meeting 7 were approved", "the action item 12 was
    completed".  It is written in the same transaction as the change it
    describes, so an event without its change -- or a change without its
    event -- cannot happen.
    """

    __tablename__ = "mt_domain_event"
    __table_args__ = (
        Index("ix_mt_domain_event_workspace_type_time", "workspace_id", "event_type", "occurred_at"),
        Index("ix_mt_domain_event_workspace_aggregate", "workspace_id", "aggregate_type", "aggregate_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(60))
    aggregate_type: Mapped[str] = mapped_column(String(40))
    aggregate_id: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("mt_user.id"), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")


class AuditLog(WorkspaceMixin, Base):
    """审计流：谁在何时做了什么。

    The audit trail answers the question a domain event cannot: *who*.
    It also records the refusals -- a write that was denied is exactly
    the entry an operator looks for.
    """

    __tablename__ = "mt_audit_log"
    __table_args__ = (
        Index("ix_mt_audit_log_workspace_time", "workspace_id", "occurred_at"),
        Index("ix_mt_audit_log_workspace_actor", "workspace_id", "actor_id", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("mt_user.id"), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    outcome: Mapped[str] = mapped_column(String(20), default="success")
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(240), default="")
    detail_json: Mapped[str] = mapped_column(Text, default="{}")


class WorkerHeartbeat(Base):
    """Liveness record written periodically by each worker process.

    /health/ready reads the freshest row: a worker that died (or never
    started) is visible as stale/unknown instead of jobs silently queueing
    forever behind a green API health check.
    """

    __tablename__ = "mt_worker_heartbeat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    hostname: Mapped[str] = mapped_column(String(128), default="")
    pid: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False, index=True)
