from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ActionItemUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    owner_name: str = Field(min_length=1, max_length=80)
    due_text: str = Field(min_length=1, max_length=80)
    status: Literal['open', 'in_progress', 'done']


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    display_name: str
    role: str


class AuthResponse(BaseModel):
    token: str
    user: UserOut


class MeetingCreate(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    starts_at: datetime
    participants: list[str] = Field(default_factory=list, max_length=50)
    agenda: str = Field(default="", max_length=4000)


class MeetingUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=120)
    status: str | None = None
    agenda: str | None = Field(default=None, max_length=4000)
    participants: list[str] | None = Field(default=None, max_length=50)


class SegmentUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=8000)
    speaker_name: str | None = Field(default=None, max_length=80)


class SpeakerRenameItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    speaker_label: str = Field(min_length=1, max_length=40)
    speaker_name: str = Field(min_length=1, max_length=80)


class SpeakerRenameBatch(BaseModel):
    """Batch rename: one new transcript version for the whole batch."""

    model_config = ConfigDict(extra="forbid")
    renames: list[SpeakerRenameItem] = Field(min_length=1, max_length=100)


class SpeakerMerge(BaseModel):
    """Merge several diarization labels into one speaker (new version)."""

    model_config = ConfigDict(extra="forbid")
    source_labels: list[str] = Field(min_length=2, max_length=50)
    target_label: str = Field(min_length=1, max_length=40)
    speaker_name: str | None = Field(default=None, min_length=1, max_length=80)


class RunDecision(BaseModel):
    reason: str = Field(default="", max_length=500)


class KnowledgeAsk(BaseModel):
    """Cross-meeting question over approved minutes only (stage 4)."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=2, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)
    # Which retrieval channel answers the question.  The default is the
    # one the installation is configured for; "bm25" is the lexical
    # baseline the hybrid is measured against.
    strategy: str = Field(default="", pattern="^(|auto|bm25|lexical|hybrid)$")


class TopicItem(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    summary: str = Field(default="", max_length=4000)
    evidence_segment_ids: list[int] = Field(default_factory=list)


class DecisionItem(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    evidence_segment_ids: list[int] = Field(default_factory=list)
    needs_confirmation: bool = False


class ActionItemContent(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    # An unassigned owner/due is an empty string plus the flag below --
    # never a magic word that later code has to match against.
    owner: str = Field(default="", max_length=80)
    due: str = Field(default="", max_length=80)
    evidence_segment_ids: list[int] = Field(default_factory=list)
    # True when the owner/due could not be evidenced from the cited segments
    # and was therefore left unassigned instead of being inferred.
    needs_confirmation: bool = False


class EvidenceItem(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    evidence_segment_ids: list[int] = Field(default_factory=list)


class AtomicFact(BaseModel):
    """FRAME fact layer: one atomic, evidence-bound statement.

    Minutes are composed from facts, never directly from raw transcript, so
    every persisted claim can be traced to the segment(s) that support it.
    ``segment_ids`` must be non-empty; membership in the meeting is enforced
    deterministically after extraction (see app.evidence.sanitize_facts).
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    kind: Literal["decision", "action", "risk", "question", "statement"]
    segment_ids: list[int] = Field(min_length=1, max_length=20)
    # Empty means "not assignable from the transcript"; the caller decides
    # whether that is acceptable for the item as a whole.
    owner: str = Field(default="", max_length=80)
    due: str = Field(default="", max_length=80)


class FactsExtraction(BaseModel):
    """Strict provider contract for per-chunk fact extraction."""

    model_config = ConfigDict(extra="forbid")

    facts: list[AtomicFact] = Field(max_length=200)


class MinutesContent(BaseModel):
    """The persisted minutes contract shared by providers, workers and exports.

    ``extra="forbid"``: a provider/revision payload with unexpected fields
    fails validation instead of silently persisting unreviewed structure.
    Internal metadata lives under ``_meta`` in storage and is stripped
    before validation.
    """

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=8000)
    summary_evidence_segment_ids: list[int] = Field(default_factory=list)
    topics: list[TopicItem]
    decisions: list[DecisionItem]
    action_items: list[ActionItemContent]
    open_questions: list[EvidenceItem]
    risks: list[EvidenceItem]
    facts: list[AtomicFact] = Field(default_factory=list)


class ReviewIssue(BaseModel):
    field: str = Field(min_length=1, max_length=80)
    index: int = Field(ge=0)
    severity: Literal['low', 'medium', 'high']
    message: str = Field(min_length=1, max_length=1000)


class ReviewIssues(BaseModel):
    """Strict provider contract; malformed review output must fail closed."""

    issues: list[ReviewIssue]


class SpeakerSuggestion(BaseModel):
    speaker_label: str = Field(min_length=1, max_length=40)
    suggested_name: str = Field(min_length=1, max_length=80)
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(default="", max_length=500)


class SpeakerSuggestions(BaseModel):
    suggestions: list[SpeakerSuggestion]


class AiModelConfigUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    provider: str = Field(default="dashscope", min_length=1, max_length=40)
    enabled: bool = True


class PromptTemplateCreate(BaseModel):
    purpose: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    template: str = Field(min_length=1, max_length=12000)
    variables: list[str] = Field(default_factory=list, max_length=30)


class DepartmentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(min_length=1, max_length=40)


class EmployeeCreate(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    display_name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="employee", pattern="^(employee|admin)$")
    department_id: int | None = None
    title: str = Field(default="", max_length=120)


class EmployeeUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    role: str | None = Field(default=None, pattern="^(employee|admin)$")
    enabled: bool | None = None
    department_id: int | None = None
    title: str | None = Field(default=None, max_length=120)
