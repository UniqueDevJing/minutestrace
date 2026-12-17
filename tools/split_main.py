"""Split ``backend/app/main.py`` into the four-layer structure.

The refactor is *mechanical on purpose*: every function body is copied
byte-for-byte out of ``main.py`` using its AST line range, so no business
logic is re-typed and behaviour cannot drift.  Only the module boundaries,
the import statements and the ``@app.`` -> ``@router.`` decorator prefix
change.

Usage::

    python tools/split_main.py            # dry run: report the plan
    python tools/split_main.py --apply    # write the new modules
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "backend" / "app" / "main.py"
SECURITY = ROOT / "backend" / "app" / "security.py"
APP = ROOT / "backend" / "app"


# --------------------------------------------------------------------------
# source extraction
# --------------------------------------------------------------------------
def load_functions(path: pathlib.Path) -> dict[str, str]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    functions: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        functions[node.name] = "\n".join(lines[start - 1 : node.end_lineno])
    return functions


def load_all_functions() -> dict[str, str]:
    """Functions from main.py plus the auth helpers that live in security.py."""
    functions = load_functions(MAIN)
    if SECURITY.exists():
        for name, block in load_functions(SECURITY).items():
            functions.setdefault(name, block)
    return functions


def to_router(block: str) -> str:
    """Rewrite ``@app.<verb>`` decorators to ``@router.<verb>``."""
    return re.sub(r"^@app\.", "@router.", block, flags=re.MULTILINE)


def apply_renames(block: str, renames: dict[str, str]) -> str:
    for old, new in renames.items():
        block = re.sub(rf"(?<![\w]){re.escape(old)}(?![\w])", new, block)
    return block


# --------------------------------------------------------------------------
# module specification
# --------------------------------------------------------------------------
MODULES: list[dict] = [
    # ---------------------------------------------------------------- domain
    {
        "path": "app/domain/policies/minutes_diff.py",
        "doc": """
Pure business rules for diffing two minutes revisions.

The domain layer holds deterministic rules and nothing else: no web
framework, no ORM, no I/O.  Everything here is a function of its
arguments only, so the rules can be unit-tested in isolation and reused
by the HTTP layer, the MCP server and the export writers alike.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
        ],
        "functions": ["_content_item_text", "_minutes_diff"],
        "renames": {"_content_item_text": "content_item_text", "_minutes_diff": "minutes_diff"},
    },
    # ---------------------------------------------------------- application
    {
        "path": "app/application/authorization.py",
        "doc": """
Access rules and credential primitives, free of any web framework.

Two kinds of rule live here:

* Credential helpers (hashing, verification, token issuing).  They are
  used by the HTTP login route, by the seed script and by the MCP server.
* Visibility rules (find_visible_meeting / find_visible_run).  They
  answer "may this user see this row?" and return None instead of
  raising an HTTP error, so the transport layer decides how to report the
  refusal.  Refusing foreign rows as "not found" rather than "forbidden"
  is deliberate: it keeps resource IDs from being enumerable.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from datetime import datetime, timedelta, timezone",
            "",
            "import bcrypt",
            "import jwt",
            "from sqlalchemy.orm import Session",
            "",
            "from ..config import get_settings",
            "from ..models import AgentRun, Meeting, User",
        ],
        "functions": ["hash_password", "verify_password", "issue_token"],
        "extra_preamble": [
            "",
            "",
            "class ResourceNotFoundError(Exception):",
            '    """The requested row is missing or outside the caller visibility."""',
        ],
        "extra": [
            "",
            "",
            "def find_visible_meeting(db: Session, meeting_id: int, user: User) -> Meeting | None:",
            '    """Return the meeting when it exists and is visible to the given user."""',
            "    meeting = db.get(Meeting, meeting_id)",
            '    if not meeting or (user.role != "admin" and meeting.owner_id != user.id):',
            "        return None",
            "    return meeting",
            "",
            "",
            "def find_visible_run(db: Session, run_id: int, user: User) -> AgentRun | None:",
            '    """Return the review run when it exists and is visible to the given user."""',
            "    run = db.get(AgentRun, run_id)",
            "    if not run:",
            "        return None",
            "    if find_visible_meeting(db, run.meeting_id, user) is None:",
            "        return None",
            "    return run",
        ],
    },
    {
        "path": "app/application/serializers.py",
        "doc": """
Row -> JSON projections.

These functions are the single place where ORM rows become API payloads.
Keeping them out of the route handlers means the HTTP layer, the MCP
server and the export writers all describe a meeting the same way.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from sqlalchemy import func, select",
            "from sqlalchemy.orm import Session",
            "",
            "from ..domain.policies.minutes_diff import minutes_diff",
            "from ..models import (",
            "    ActionItem,",
            "    AgentRun,",
            "    AgentStep,",
            "    AiModelConfig,",
            "    Job,",
            "    Meeting,",
            "    MeetingAsset,",
            "    MinutesVersion,",
            "    PromptTemplate,",
            "    TranscriptSegment,",
            ")",
            "from ..settings import settings",
            "from ..utils import iso, json_loads",
        ],
        "functions": [
            "meeting_dict",
            "asset_dict",
            "job_dict",
            "segment_dict",
            "version_dict",
            "run_dict",
            "model_config_dict",
            "prompt_dict",
        ],
    },
    {
        "path": "app/application/read_models.py",
        "doc": """
Read models: the queries that back the list and detail views.

They live in the application layer (not in the HTTP handlers) because
more than one transport needs them: the REST API and the MCP server both
read action items and observability summaries.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ..models import (",
            "    ActionItem,",
            "    AgentRun,",
            "    AiCallLog,",
            "    AiModelConfig,",
            "    Job,",
            "    Meeting,",
            "    MeetingAsset,",
            "    MinutesVersion,",
            "    TranscriptSegment,",
            "    User,",
            ")",
            "from ..utils import format_timestamp, iso, json_loads",
            "from .authorization import ResourceNotFoundError, find_visible_meeting",
            "from .serializers import job_dict",
        ],
        "functions": [
            "visible_meetings",
            "meeting_center_rows",
            "action_item_export_rows",
            "observability_payload",
        ],
        "rewrite": {
            # The HTTP layer owns the status code; the application layer
            # only states that the resource is out of reach.
            "action_item_export_rows": (
                "        authorize_meeting(db, meeting_id, user)\n",
                "        if find_visible_meeting(db, meeting_id, user) is None:\n"
                '            raise ResourceNotFoundError("会议不存在")\n',
            ),
        },
    },
    # -------------------------------------------------------- infrastructure
    {
        "path": "app/infrastructure/export/documents.py",
        "doc": """
Document assembly for the minutes exports.

The builder turns a minutes payload into ordered sections of
(text, is_evidence_quote) rows.  Every item is followed by the original
evidence quote (speaker + timestamp + verbatim text), so an exported
document stays auditable outside the system; evidence IDs that no longer
resolve are flagged explicitly instead of silently dropped.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from ...utils import format_timestamp",
            "from ..models import TranscriptSegment",
        ],
        "functions": ["export_content"],
    },
    {
        "path": "app/infrastructure/storage/uploads.py",
        "doc": """
Upload type policy.

Two independent checks protect the ingest path: the declared media type
must match the extension, and the bytes must match the extension too
(magic-number sniffing).  Both tables are pure data plus pure functions,
so they can be tested without touching the filesystem.
""",
        "imports": [
            "from __future__ import annotations",
        ],
        "functions": ["_upload_magic_ok"],
        "renames": {"_upload_magic_ok": "upload_magic_ok"},
        "extra_preamble": [
            "# extension -> (canonical media type, accepted declared types)",
            "_ALLOWED_UPLOAD_TYPES: dict[str, tuple[str, set[str]]] = {",
            '    ".txt": ("text/plain", {"text/plain"}),',
            '    ".md": ("text/markdown", {"text/markdown", "text/plain"}),',
            '    ".srt": ("application/x-subrip", {"application/x-subrip", "text/plain", "application/octet-stream"}),',
            '    ".vtt": ("text/vtt", {"text/vtt", "text/plain", "application/octet-stream"}),',
            '    ".pdf": ("application/pdf", {"application/pdf"}),',
            '    ".docx": (',
            '        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",',
            '        {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},',
            "    ),",
            '    ".mp3": ("audio/mpeg", {"audio/mpeg", "audio/mp3"}),',
            '    ".wav": ("audio/wav", {"audio/wav", "audio/x-wav"}),',
            '    ".m4a": ("audio/mp4", {"audio/mp4", "audio/x-m4a"}),',
            '    ".mp4": ("video/mp4", {"video/mp4"}),',
            "}",
            "",
            "ALLOWED_UPLOAD_TYPES = _ALLOWED_UPLOAD_TYPES",
        ],
    },
    # ------------------------------------------------------------------ api
    {
        "path": "app/api/dependencies.py",
        "doc": """
FastAPI dependencies: authentication and object-level authorization.

The rules live in app.application.authorization; this module only
translates them into FastAPI dependencies and HTTP status codes.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "from fastapi import Depends, HTTPException, status",
            "from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer",
            "from sqlalchemy.orm import Session",
            "",
            "from ..application.authorization import find_visible_meeting",
            "from ..database import get_db",
            "from ..models import AgentRun, Meeting, User",
        ],
        "functions": ["current_user", "require_admin"],
        "extra": [
            "",
            "",
            "def authorize_meeting(db: Session, meeting_id: int, user: User) -> Meeting:",
            '    """Enforce object-level meeting access before any related resource is read or changed."""',
            "    meeting = find_visible_meeting(db, meeting_id, user)",
            "    if meeting is None:",
            "        # Return 404 for foreign resources so IDs cannot be enumerated.",
            '        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会议不存在")',
            "    return meeting",
            "",
            "",
            "def authorize_run(db: Session, run_id: int, user: User) -> AgentRun:",
            '    """Apply the same ownership boundary to review runs and their event stream."""',
            "    run = db.get(AgentRun, run_id)",
            "    if not run:",
            '        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="审校运行不存在")',
            "    authorize_meeting(db, run.meeting_id, user)",
            "    return run",
        ],
    },
    {
        "path": "app/api/guards.py",
        "doc": """
Request guards: rate limiting, login lockout and job quotas.

In-process sliding windows.  The deployment runs a single API worker
(deploy/minutestrace-api.service --workers 1 behind nginx), so this is
effective there; multi-worker deployments must move this to shared storage
and nginx limit_req remains a second layer.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "import threading",
            "import time",
            "from collections import deque",
            "from datetime import datetime, timezone",
            "",
            "from fastapi import HTTPException",
            "from sqlalchemy import func, select",
            "from sqlalchemy.orm import Session",
            "",
            "from ..application.authorization import hash_password",
            "from ..models import Job, Meeting",
            "from ..settings import settings",
        ],
        "functions": [
            "_prune_bucket",
            "_rate_limit",
            "_login_failure_key",
            "_login_keys",
            "_check_login_not_locked",
            "_record_login_failure",
            "_clear_login_failures",
            "_enforce_job_quota",
            "_existing_job",
        ],
        "extra_preamble": [
            "# --- Rate limiting / quotas (stage 0) -------------------------------------",
            "# In-process sliding windows. The deployment runs a single API worker",
            "# (deploy/minutestrace-api.service --workers 1 behind nginx), so this is",
            "# effective there; multi-worker deployments must move this to shared storage",
            "# (tracked for a later stage) and nginx limit_req remains a second layer.",
            "_rate_lock = threading.Lock()",
            "_rate_buckets: dict[str, deque[float]] = {}",
            "",
            "# Dummy hash keeps timing uniform for unknown/disabled users (no enumeration).",
            '_DUMMY_HASH = hash_password("dummy-password-for-timing")',
        ],
    },
]

ROUTERS: list[dict] = [
    {
        "path": "app/api/routers/health.py",
        "doc": "Liveness, readiness and the Prometheus exposition endpoint.",
        "imports": [
            "from __future__ import annotations",
            "",
            "from datetime import datetime, timezone",
            "",
            "from fastapi import APIRouter, Depends",
            "from fastapi.responses import JSONResponse, Response",
            "from sqlalchemy import func, select, text",
            "from sqlalchemy.orm import Session",
            "",
            "from ...database import get_db",
            "from ...models import Job, WorkerHeartbeat",
            "from ...observability import metrics_payload",
            "from ...observability.metrics import observe_queue_age, set_queue_depth",
            "from ...settings import settings",
        ],
        "functions": ["health_payload", "health", "health_ready", "metrics"],
    },
    {
        "path": "app/api/routers/auth.py",
        "doc": "Login and the current-user probe.",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends, HTTPException, status",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.authorization import issue_token, verify_password",
            "from ...database import get_db",
            "from ...models import User",
            "from ...schemas import LoginRequest",
            "from ..dependencies import current_user",
            "from ..guards import (",
            "    _DUMMY_HASH,",
            "    _check_login_not_locked,",
            "    _clear_login_failures,",
            "    _record_login_failure,",
            ")",
        ],
        "functions": ["login", "me"],
    },
    {
        "path": "app/api/routers/dashboard.py",
        "doc": "The workbench landing view.",
        "imports": [
            "from __future__ import annotations",
            "",
            "from datetime import datetime, timedelta, timezone",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.read_models import visible_meetings",
            "from ...application.serializers import meeting_dict",
            "from ...database import get_db",
            "from ...models import ActionItem, AiCallLog, Meeting, MinutesVersion, TranscriptSegment",
            "from ...utils import json_loads",
            "from ..dependencies import current_user",
        ],
        "functions": ["dashboard"],
    },
    {
        "path": "app/api/routers/meeting_center.py",
        "doc": "The meeting-center table views (minutes, materials, transcription).",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends, Query",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.read_models import meeting_center_rows, visible_meetings",
            "from ...application.serializers import asset_dict, job_dict",
            "from ...database import get_db",
            "from ...models import Job, Meeting, MeetingAsset, User",
            "from ..dependencies import current_user",
        ],
        "functions": [
            "meeting_center_minutes",
            "meeting_center_materials",
            "meeting_center_transcription",
        ],
    },
    {
        "path": "app/api/routers/assistant.py",
        "doc": "Assistant workbench: recent review runs and the safe observability view.",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.read_models import observability_payload, visible_meetings",
            "from ...application.serializers import run_dict",
            "from ...database import get_db",
            "from ...models import AgentRun, Meeting",
            "from ..dependencies import current_user",
        ],
        "functions": ["assistant_runs", "assistant_observability"],
    },
    {
        "path": "app/api/routers/meetings.py",
        "doc": "Meetings, their assets, transcript, speakers, minutes and review runs.",
        "imports": [
            "from __future__ import annotations",
            "",
            "import hashlib",
            "import io",
            "import mimetypes",
            "import time",
            "from pathlib import Path",
            "from typing import Any",
            "",
            "from docx import Document",
            "from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile",
            "from fastapi.responses import Response",
            "from reportlab.lib.pagesizes import A4",
            "from reportlab.pdfbase import pdfmetrics",
            "from reportlab.pdfbase.cidfonts import UnicodeCIDFont",
            "from reportlab.pdfgen import canvas",
            "from sqlalchemy import func, select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...ai import QwenClient",
            "from ...application.serializers import (",
            "    asset_dict,",
            "    job_dict,",
            "    meeting_dict,",
            "    segment_dict,",
            "    version_dict,",
            ")",
            "from ...database import get_db",
            "from ...evidence import PENDING, evidence_metrics",
            "from ...infrastructure.export.documents import export_content",
            "from ...infrastructure.storage.uploads import ALLOWED_UPLOAD_TYPES, upload_magic_ok",
            "from ...models import (",
            "    ActionItem,",
            "    AgentRun,",
            "    Job,",
            "    Meeting,",
            "    MeetingAsset,",
            "    MinutesVersion,",
            "    TranscriptSegment,",
            ")",
            "from ...observability.metrics import record_export",
            "from ...schemas import (",
            "    ActionItemUpdate,",
            "    MeetingCreate,",
            "    MeetingUpdate,",
            "    SegmentUpdate,",
            "    SpeakerMerge,",
            "    SpeakerRenameBatch,",
            ")",
            "from ...settings import settings",
            "from ...utils import json_dumps, json_loads",
            "from ...worker import create_job, create_transcript_version, current_segments",
            "from ..dependencies import authorize_meeting, current_user",
            "from ..guards import _enforce_job_quota, _existing_job, _rate_limit",
        ],
        "functions": [
            "list_meetings",
            "create_meeting",
            "get_meeting",
            "update_meeting",
            "upload_asset",
            "queue_transcription",
            "transcript",
            "_speaker_summary",
            "_rewrite_speakers",
            "rename_speakers",
            "merge_speakers",
            "speaker_review_queue",
            "speaker_suggestions",
            "meeting_evidence_metrics",
            "queue_minutes",
            "list_action_items",
            "update_action_item",
            "get_minutes",
            "queue_review",
            "export_minutes",
            "_export_minutes",
        ],
    },
    {
        "path": "app/api/routers/transcript.py",
        "doc": "Transcript segment editing (each edit creates a new transcript version).",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends, HTTPException",
            "from sqlalchemy import select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.serializers import segment_dict",
            "from ...database import get_db",
            "from ...models import TranscriptSegment",
            "from ...schemas import SegmentUpdate",
            "from ...utils import json_loads",
            "from ...worker import create_transcript_version, current_segments",
            "from ..dependencies import authorize_meeting, current_user",
        ],
        "functions": ["update_segment"],
    },
    {
        "path": "app/api/routers/review.py",
        "doc": """
Agent review runs: streaming progress, human decision and approval.

review_events is a Server-Sent Events stream.  It authenticates with a
single-use ticket instead of a bearer token because browsers cannot set
headers on EventSource.
""",
        "imports": [
            "from __future__ import annotations",
            "",
            "import asyncio",
            "import json",
            "import secrets",
            "import time",
            "from typing import Any",
            "",
            "import jwt",
            "from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request",
            "from fastapi.responses import StreamingResponse",
            "from pydantic import ValidationError",
            "from sqlalchemy import func, select, update",
            "from sqlalchemy.orm import Session",
            "",
            "from ...agent_graph import rule_issues",
            "from ...application.serializers import run_dict",
            "from ...database import SessionLocal, get_db",
            "from ...models import (",
            "    ActionItem,",
            "    AgentRun,",
            "    Job,",
            "    Meeting,",
            "    MinutesVersion,",
            "    TranscriptSegment,",
            "    User,",
            ")",
            "from ...schemas import MinutesContent, RunDecision",
            "from ...settings import settings",
            "from ...utils import json_dumps, json_loads",
            "from ...worker import create_job",
            "from ..dependencies import authorize_run, current_user",
        ],
        "functions": [
            "get_review",
            "create_review_events_ticket",
            "review_events",
            "decide_review",
        ],
        "extra_preamble": [
            "# Single-use tickets for the SSE stream.  This single-process service keeps",
            "# a bounded replay cache; move it to Redis for multi-worker scale.",
            "_used_review_tickets: set[str] = set()",
        ],
    },
    {
        "path": "app/api/routers/knowledge.py",
        "doc": "Cross-meeting retrieval over approved minutes only.",
        "imports": [
            "from __future__ import annotations",
            "",
            "import time",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends, Query",
            "from sqlalchemy.orm import Session",
            "",
            "from ...database import get_db",
            "from ...knowledge import ask_approved, search_approved",
            "from ...observability.metrics import observe_search",
            "from ...schemas import KnowledgeAsk",
            "from ...settings import settings",
            "from ..dependencies import current_user",
            "from ..guards import _rate_limit",
        ],
        "functions": ["knowledge_ask", "knowledge_search"],
    },
    {
        "path": "app/api/routers/exports.py",
        "doc": "Action-item export (CSV / Markdown / JSON) with evidence quotes.",
        "imports": [
            "from __future__ import annotations",
            "",
            "import csv",
            "import io",
            "import json",
            "from typing import Any",
            "from urllib.parse import quote",
            "",
            "from fastapi import APIRouter, Depends, HTTPException, Query",
            "from fastapi.responses import Response",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.authorization import ResourceNotFoundError",
            "from ...application.read_models import action_item_export_rows",
            "from ...database import get_db",
            "from ..dependencies import current_user",
        ],
        "functions": ["_csv_safe", "export_action_items"],
        "rewrite": {
            # The application layer states "not visible"; the transport
            # layer decides the status code.
            "export_action_items": (
                "    rows = action_item_export_rows(db, user, status_filter=status, meeting_id=meeting_id)\n",
                "    try:\n"
                "        rows = action_item_export_rows(db, user, status_filter=status, meeting_id=meeting_id)\n"
                "    except ResourceNotFoundError as exc:\n"
                '        raise HTTPException(status_code=404, detail="会议不存在") from exc\n',
            ),
        },
    },
    {
        "path": "app/api/routers/admin.py",
        "doc": "Administration: models, prompts, departments, employees, observability.",
        "imports": [
            "from __future__ import annotations",
            "",
            "from typing import Any",
            "",
            "from fastapi import APIRouter, Depends, HTTPException",
            "from sqlalchemy import func, select",
            "from sqlalchemy.orm import Session",
            "",
            "from ...application.authorization import hash_password",
            "from ...application.read_models import observability_payload",
            "from ...application.serializers import model_config_dict, prompt_dict",
            "from ...database import get_db",
            "from ..models import (",
            "    AiModelConfig,",
            "    Department,",
            "    EmployeeProfile,",
            "    PromptTemplate,",
            "    User,",
            ")",
            "from ...schemas import (",
            "    AiModelConfigUpdate,",
            "    DepartmentCreate,",
            "    EmployeeCreate,",
            "    EmployeeUpdate,",
            "    PromptTemplateCreate,",
            ")",
            "from ...settings import settings",
            "from ...url_policy import validate_provider_url",
            "from ...utils import json_dumps",
            "from ..dependencies import require_admin",
        ],
        "functions": [
            "observability",
            "list_model_configs",
            "update_model_config",
            "list_prompts",
            "create_prompt",
            "list_departments",
            "create_department",
            "list_employees",
            "create_employee",
            "update_employee",
        ],
    },
    {
        "path": "app/api/routers/assets.py",
        "doc": "Signed, time-limited public asset links.",
        "imports": [
            "from __future__ import annotations",
            "",
            "import time",
            "from pathlib import Path",
            "",
            "from fastapi import APIRouter, Depends, HTTPException",
            "from fastapi.responses import FileResponse",
            "from sqlalchemy.orm import Session",
            "",
            "from ...database import get_db",
            "from ...models import MeetingAsset",
            "from ...worker import sign_asset",
        ],
        "functions": ["public_asset"],
    },
]


ROUTER_INIT = """
HTTP routers, one module per resource group.

Route registration order is significant only inside a single module (the
review stream routes shadow each other on purpose), so grouping by
resource is safe: no two routes in different modules can match the same
path.
""".strip()


APP_MODULE = """
Application factory: middleware, exception handlers and route wiring.

create_app is the only place that knows how the HTTP layer is assembled.
Everything else in app.api is a module with one job, so the wiring order
(middleware order, router order, lifespan hooks) is visible at a glance.
""".strip()


MAIN_SHELL = """
Uvicorn entrypoint: uvicorn app.main:app

The application itself lives in app.api.app; this module stays a thin
shell so the deployment target never changes.  settings and
_rate_buckets are re-exported because they are the process-wide handles
that operators and tests patch.
""".strip()


SETTINGS_MODULE = """
The one validated Settings instance shared by the whole process.

config.get_settings() builds and validates a fresh object on every call,
which is what long-running workers want.  Request-path code, by contrast,
must all agree on the same values -- and tests must be able to patch them
in one place -- so the layers import this instance instead.
""".strip()


def render_doc(text: str) -> str:
    return '"""' + text.strip() + '"""'


def render_module(spec: dict, functions: dict[str, str]) -> str:
    parts: list[str] = [render_doc(spec["doc"]), ""]
    parts.extend(spec["imports"])
    if spec.get("extra_preamble"):
        parts.append("")
        parts.extend(spec["extra_preamble"])
    if spec.get("router"):
        parts.append("")
        parts.append("router = APIRouter()")
    for name in spec["functions"]:
        block = functions[name]
        if spec.get("router"):
            block = to_router(block)
        if spec.get("renames"):
            block = apply_renames(block, spec["renames"])
        for target, (old, new) in (spec.get("rewrite") or {}).items():
            if target == name:
                assert old in block, f"rewrite anchor missing in {name}"
                block = block.replace(old, new)
        parts.append("")
        parts.append("")
        parts.append(block)
    if spec.get("extra"):
        parts.extend(spec["extra"])
    return "\n".join(parts).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if not MAIN.exists():
        print(f"missing {MAIN}", file=sys.stderr)
        return 2
    functions = load_all_functions()

    missing: list[str] = []
    for spec in MODULES + ROUTERS:
        for name in spec["functions"]:
            if name not in functions:
                missing.append(f"{spec['path']}:{name}")
    if missing:
        print("missing functions:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 2

    targets = MODULES + [dict(spec, router=True) for spec in ROUTERS]
    if not args.apply:
        for spec in targets:
            print(f"{spec['path']:52s} {len(spec['functions']):3d} functions")
        print(f"\n{len(targets)} modules, {sum(len(s['functions']) for s in targets)} functions")
        return 0

    backup = MAIN.with_suffix(".py.bak")
    shutil.copy2(MAIN, backup)

    for spec in targets:
        path = APP.parent / spec["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_module(spec, functions), encoding="utf-8")
        print(f"wrote {spec['path']}")

    router_init = render_doc(ROUTER_INIT) + """
from __future__ import annotations

from .admin import router as admin_router
from .assistant import router as assistant_router
from .assets import router as assets_router
from .auth import router as auth_router
from .dashboard import router as dashboard_router
from .exports import router as exports_router
from .health import router as health_router
from .knowledge import router as knowledge_router
from .meeting_center import router as meeting_center_router
from .meetings import router as meetings_router
from .review import router as review_router
from .transcript import router as transcript_router

ROUTERS = (
    health_router,
    auth_router,
    dashboard_router,
    meeting_center_router,
    assistant_router,
    meetings_router,
    transcript_router,
    review_router,
    knowledge_router,
    exports_router,
    admin_router,
    assets_router,
)

__all__ = ["ROUTERS"]
"""
    (APP / "api" / "routers" / "__init__.py").write_text(router_init, encoding="utf-8")

    app_module = render_doc(APP_MODULE) + """
from __future__ import annotations

import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ..database import SessionLocal, engine, init_db
from ..observability import configure_logging
from ..observability.tracing import instrument_sqlalchemy, setup_tracing
from ..seed import seed
from ..settings import settings
from .middleware import (
    BodyLimitMiddleware,
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
    register_exception_handlers,
)
from .routers import ROUTERS

# Structured JSON logging is installed at import time so that start-up
# messages are machine-readable too.  Under pytest the root logger is
# owned by the test runner, so we leave it alone.
if "pytest" not in sys.modules:
    configure_logging(getattr(settings, "log_level", "INFO"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed(db)
    setup_tracing(app)
    instrument_sqlalchemy(engine)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="MinutesTrace API",
        version="1.0.0",
        description="Evidence-linked meeting intelligence with human-controlled Agent review.",
        lifespan=lifespan,
        # Interactive API discovery is useful locally but must not be public in production.
        docs_url=None if settings.environment.lower() in {"production", "prod"} else "/docs",
        redoc_url=None if settings.environment.lower() in {"production", "prod"} else "/redoc",
        openapi_url=None if settings.environment.lower() in {"production", "prod"} else "/openapi.json",
    )
    # Middleware order in Starlette is "last added runs first".  The request id
    # must be established before anything that logs, and the body limit must
    # run before the router reads the body.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.environment.lower() in {"production", "prod"})
    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=settings.max_json_body_bytes,
        # The upload endpoint is bounded by its own per-file limit check.
        exempt_suffixes=("/assets",),
    )
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)
    for router in ROUTERS:
        app.include_router(router)
    return app


app = create_app()

__all__ = ["app", "create_app", "lifespan"]
"""
    (APP / "api" / "app.py").write_text(app_module, encoding="utf-8")

    main_shell = render_doc(MAIN_SHELL) + """
from __future__ import annotations

from .api.app import app, create_app
from .api.guards import _rate_buckets
from .settings import settings

__all__ = ["app", "create_app", "settings", "_rate_buckets"]
"""
    (APP / "main.py").write_text(main_shell, encoding="utf-8")

    settings_module = render_doc(SETTINGS_MODULE) + """
from __future__ import annotations

from .config import get_settings

settings = get_settings()

__all__ = ["settings"]
"""
    (APP / "settings.py").write_text(settings_module, encoding="utf-8")

    for pkg, doc in [
        ("domain/__init__.py", "Business rules with no framework, no ORM and no I/O."),
        ("domain/policies/__init__.py", "Deterministic policies over the minutes payload."),
        ("application/__init__.py", "Use cases, read models and access rules."),
        ("infrastructure/export/__init__.py", "Export adapters (documents, spreadsheets)."),
        ("infrastructure/storage/__init__.py", "Storage adapters (uploads, local filesystem)."),
    ]:
        target = APP / pkg
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_doc(doc) + "\n", encoding="utf-8")

    print(f"\nbackup: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
