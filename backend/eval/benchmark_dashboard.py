"""Dashboard scale benchmark: does the workbench stay fast at 10 000 meetings?

The dashboard used to load every meeting, every minutes version, every
action item and every AI call log into Python and count them there, so
the page got slower with every meeting that was ever held.  The Phase 2
work moved all of it into SQL aggregates over an indexed, windowed set of
rows.

This script measures the *dashboard* on its own, at a scale the demo
dataset can never show, and reports the numbers that matter: how long
the page takes, and how much of that time is the fixed cost (the six
recent meetings and the eight open actions) rather than the size of the
data set.

Usage::

    PYTHONPATH=backend python backend/eval/benchmark_dashboard.py --meetings 10000
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SNIPPETS = [
    "决定把上线时间推迟到下周五，由周岚负责迁移校验。",
    "灰度发布保留旧版本回滚开关，异常时五分钟内回滚。",
    "招聘两名后端工程师，优先熟悉分布式事务的候选人。",
]
_STATUSES = ("ended", "draft", "scheduled", "live", "archived")


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(pct / 100 * (len(ordered) - 1)))))
    return ordered[index]


def seed(db, *, meetings: int, items_per_meeting: int) -> None:
    from sqlalchemy import select

    from app.application.authorization import hash_password
    from app.models import ActionItem, Meeting, MinutesVersion, TranscriptSegment, User
    from app.utils import json_dumps

    user = db.scalar(select(User).limit(1))
    if user is None:
        user = User(username="bench", display_name="bench", password_hash=hash_password("x" * 12))
        db.add(user)
        db.flush()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for index in range(meetings):
        meeting = Meeting(
            title=f"规模会议 {index:06d}",
            # Ten meetings per day, spread over ten years: the number of
            # meetings inside a 30-day window stays *constant* while the
            # archive grows -- which is how a real workspace behaves, and
            # what makes "the response time does not depend on the size of
            # the data set" a measurable claim rather than a slogan.
            starts_at=now - timedelta(days=(index // 10) % 3650, hours=index % 24),
            owner_id=user.id,
            participants_json=json_dumps(["张伟", "李娜"]),
            status=_STATUSES[index % len(_STATUSES)],
        )
        db.add(meeting)
        db.flush()
        segment = TranscriptSegment(
            meeting_id=meeting.id,
            version=1,
            is_current=True,
            ordinal=0,
            start_ms=0,
            end_ms=4800,
            speaker_label="speaker-0",
            speaker_name="张伟",
            text=_SNIPPETS[index % len(_SNIPPETS)],
            evidence_hash=f"{index:08x}" + "0" * 24,
        )
        db.add(segment)
        db.flush()
        content = {
            "summary": _SNIPPETS[0],
            "topics": [{"title": "上线时间", "summary": "推迟", "evidence_segment_ids": [segment.id]}],
            "decisions": [{"text": "上线时间推迟", "evidence_segment_ids": [segment.id]}],
            "action_items": [
                {
                    "text": "完成迁移校验",
                    "owner": "",
                    "due": "",
                    "evidence_segment_ids": [segment.id],
                    "needs_confirmation": True,
                }
                for _ in range(items_per_meeting)
            ],
            "open_questions": [],
            "risks": [],
            "facts": [],
        }
        db.add(
            MinutesVersion(
                meeting_id=meeting.id,
                version=1,
                status="approved" if index % 3 else "waiting_human",
                source_digest=f"{index:08x}" + "0" * 56,
                content_json=json_dumps(content),
                created_by=user.id,
            )
        )
        for n in range(items_per_meeting):
            db.add(
                ActionItem(
                    meeting_id=meeting.id,
                    minutes_version_id=1,
                    title=f"行动项 {n}",
                    owner_name="",
                    due_text="",
                    needs_confirmation=True,
                    status="open" if index % 2 else "done",
                    evidence_json=json_dumps([segment.id]),
                )
            )
        if index % 500 == 0:
            db.commit()
    db.commit()


def run(meetings: int, items_per_meeting: int, rounds: int) -> dict:
    from app.api.routers.dashboard import dashboard
    from app.database import SessionLocal
    from app.models import User
    from sqlalchemy import select

    with SessionLocal() as db:
        user = db.scalar(select(User).limit(1))
        samples: list[float] = []
        for _ in range(rounds):
            started = time.perf_counter()
            payload = dashboard(db=db, user=user, range="30d", status="")
            samples.append((time.perf_counter() - started) * 1000)
        payload = dashboard(db=db, user=user, range="30d", status="")
        window_total = payload["stats"]["meetings"]

        # The worst case: every meeting of the archive inside the window.
        # The windowed number above is the everyday case; this one is the
        # bound the acceptance criterion is written against.
        full_samples: list[float] = []
        for _ in range(rounds):
            started = time.perf_counter()
            everything = dashboard(db=db, user=user, range="all", status="")
            full_samples.append((time.perf_counter() - started) * 1000)
    return {
        "corpus": {
            "meetings": meetings,
            "items_per_meeting": items_per_meeting,
            "action_items": meetings * items_per_meeting,
        },
        "dashboard_30d": {
            "count": len(samples),
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(_percentile(samples, 95), 2),
            "max_ms": round(max(samples), 2),
            "mean_ms": round(statistics.fmean(samples), 2),
        },
        "dashboard_all": {
            "count": len(full_samples),
            "p50_ms": round(statistics.median(full_samples), 2),
            "p95_ms": round(_percentile(full_samples, 95), 2),
            "max_ms": round(max(full_samples), 2),
            "mean_ms": round(statistics.fmean(full_samples), 2),
        },
        "window": {
            "meetings_in_window": window_total,
            "meetings_total": everything["stats"]["meetings"],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace dashboard scale benchmark")
    parser.add_argument("--meetings", type=int, default=10000)
    parser.add_argument("--items", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--json", default="")
    args = parser.parse_args()

    temporary = tempfile.TemporaryDirectory(prefix="mt-dash-")
    os.environ["MINUTESTRACE_DATABASE_URL"] = f"sqlite:///{(Path(temporary.name) / 'dash.db').as_posix()}"
    os.environ["MINUTESTRACE_STORAGE_DIR"] = str(Path(temporary.name) / "uploads")
    # A fresh signing key per run: a fixed key in the repository is a key
# in every clone of it, and the secret scanner reads it as a leak.
    os.environ.setdefault("MINUTESTRACE_JWT_SECRET", secrets.token_hex(32))
    os.environ.setdefault("MINUTESTRACE_LLM_API_KEY", "")
    os.environ.setdefault("MINUTESTRACE_ENVIRONMENT", "development")

    from app.database import engine, init_db

    init_db()
    with SessionLocalContext() as db:
        seed(db, meetings=args.meetings, items_per_meeting=args.items)

    report = run(args.meetings, args.items, args.rounds)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nwritten: {args.json}")
    try:
        engine.dispose()
    except Exception:
        pass
    temporary.cleanup()


def SessionLocalContext():
    from app.database import SessionLocal

    return SessionLocal()


if __name__ == "__main__":
    main()
