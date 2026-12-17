"""Performance baseline for the paths that must not degrade.

Why this exists: the audit found that the dashboard aggregates every row in
Python and the cross-meeting search rebuilds its whole corpus on each
query.  Both are invisible on the four-meeting demo dataset and catastrophic
at a thousand meetings.  This script measures those two paths against a
synthetic corpus of a configurable size, so the Phase 2 work can prove it
made them *faster* rather than merely *different*.

Usage::

    PYTHONPATH=backend python backend/eval/benchmark.py --meetings 500 --queries 20
    PYTHONPATH=backend python backend/eval/benchmark.py --json baseline.json

The script creates its own throw-away database; it never touches the
configured one.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import statistics
import tempfile
import time
from pathlib import Path

SECTIONS = ("topics", "decisions", "action_items", "open_questions", "risks")

_SNIPPETS = [
    "把季度目标拆成三周的迭代计划，先做数据管道再做前端。",
    "接口联调推迟到下周二，因为测试环境还没扩容。",
    "客户要求把交付时间提前一周，需要评估人力缺口。",
    "数据库迁移方案采用双写加灰度，先在预发环境验证。",
    "预算超支的部分需要产品负责人和财务一起确认。",
    "灰度发布期间保留旧版本回滚开关，异常时五分钟内回滚。",
    "第三方支付接口的签名校验方案还没定，需要安全同学评估。",
    "招聘两名后端工程师，优先熟悉分布式事务的候选人。",
]

_SPEAKERS = ["张伟", "李娜", "王强", "刘洋", "陈静"]


def _seed_corpus(db, *, meetings: int, items_per_meeting: int, segments_per_meeting: int) -> None:
    from sqlalchemy import select

    from app.application.authorization import hash_password
    from app.models import Meeting, MinutesVersion, TranscriptSegment, User
    from app.utils import json_dumps

    user = db.scalar(select(User).limit(1))
    if user is None:
        user = User(username="bench", display_name="bench", password_hash=hash_password("x" * 12))
        db.add(user)
        db.flush()

    for index in range(meetings):
        meeting = Meeting(
            title=f"基准会议 {index:04d}",
            starts_at=utcnow(),
            owner_id=user.id,
            participants_json=json_dumps(_SPEAKERS),
        )
        db.add(meeting)
        db.flush()

        segments = []
        for ordinal in range(segments_per_meeting):
            segment = TranscriptSegment(
                meeting_id=meeting.id,
                version=1,
                is_current=True,
                ordinal=ordinal,
                start_ms=ordinal * 5000,
                end_ms=ordinal * 5000 + 4800,
                speaker_label=f"speaker-{ordinal % len(_SPEAKERS)}",
                speaker_name=_SPEAKERS[ordinal % len(_SPEAKERS)],
                text=_SNIPPETS[ordinal % len(_SNIPPETS)],
                evidence_hash=f"{index:08x}{ordinal:08x}" + "0" * 16,
            )
            db.add(segment)
            db.flush()
            segments.append(segment)

        content = {"summary": _SNIPPETS[0]}
        for section in SECTIONS:
            content[section] = [
                {
                    "title": f"{section} {n}",
                    "summary": _SNIPPETS[(index + n) % len(_SNIPPETS)],
                    "text": _SNIPPETS[(index + n) % len(_SNIPPETS)],
                    "owner": "待确认",
                    "due": "待确认",
                    "evidence_segment_ids": [segments[(index + n) % len(segments)].id],
                }
                for n in range(items_per_meeting)
            ]
        db.add(
            MinutesVersion(
                meeting_id=meeting.id,
                version=1,
                status="approved",
                source_digest=f"{index:08x}" + "0" * 56,
                content_json=json_dumps(content),
                created_by=user.id,
            )
        )
        if index % 50 == 0:
            db.commit()
    db.commit()


def utcnow():
    from app.models import utcnow as _utcnow

    return _utcnow()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(pct / 100 * (len(ordered) - 1)))))
    return ordered[index]


def run(meetings: int, items_per_meeting: int, segments_per_meeting: int, queries: int) -> dict:
    from app.database import SessionLocal
    from app.knowledge import corpus_stats, search_approved
    from app.api.routers.dashboard import dashboard
    from app.models import User

    with SessionLocal() as db:
        from sqlalchemy import select
        user = db.scalar(select(User).limit(1))

        # Warm-up: build the retrieval index first.  The index is built
        # when minutes are approved, so measuring a cold first query
        # would report the build cost as if it were query latency.
        warmup_started = time.perf_counter()
        search_approved(db, user, _SNIPPETS[0][:12], limit=5)
        warmup_ms = (time.perf_counter() - warmup_started) * 1000
        index_stats = corpus_stats(db, user)

        search_times: list[float] = []
        hits: list[int] = []
        for query_index in range(queries):
            query = _SNIPPETS[query_index % len(_SNIPPETS)][:12]
            started = time.perf_counter()
            result = search_approved(db, user, query, limit=5)
            search_times.append((time.perf_counter() - started) * 1000)
            hits.append(len(result))

        dashboard_times: list[float] = []
        for _ in range(min(10, queries)):
            started = time.perf_counter()
            dashboard(db=db, user=user)
            dashboard_times.append((time.perf_counter() - started) * 1000)

    def stats(samples: list[float]) -> dict:
        return {
            "count": len(samples),
            "p50_ms": round(statistics.median(samples), 2) if samples else 0.0,
            "p95_ms": round(_percentile(samples, 95), 2),
            "max_ms": round(max(samples), 2) if samples else 0.0,
            "mean_ms": round(statistics.fmean(samples), 2) if samples else 0.0,
        }

    return {
        "corpus": {
            "meetings": meetings,
            "items_per_meeting": items_per_meeting,
            "segments_per_meeting": segments_per_meeting,
            "total_items": meetings * items_per_meeting * len(SECTIONS),
            "total_segments": meetings * segments_per_meeting,
        },
        "index": {
            "warmup_ms": round(warmup_ms, 2),
            "chunks": index_stats["chunks"],
            "postings": index_stats["postings"],
            "tokens": index_stats["tokens"],
            "meetings_indexed": index_stats["meetings_indexed"],
            "fresh": index_stats["fresh"],
        },
        "cross_meeting_search": {**stats(search_times), "mean_hits": round(statistics.fmean(hits), 2) if hits else 0},
        "dashboard": stats(dashboard_times),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace performance baseline")
    parser.add_argument("--meetings", type=int, default=200)
    parser.add_argument("--items", type=int, default=12, help="items per section per meeting")
    parser.add_argument("--segments", type=int, default=80)
    parser.add_argument("--queries", type=int, default=20)
    parser.add_argument("--json", default="", help="write the report to this path")
    parser.add_argument("--keep-db", default="", help="keep the temporary database at this path")
    args = parser.parse_args()

    if args.keep_db:
        db_path = Path(args.keep_db)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        os.environ["MINUTESTRACE_DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
        os.environ["MINUTESTRACE_STORAGE_DIR"] = str(db_path.parent / "uploads")
        temporary = None
    else:
        temporary = tempfile.TemporaryDirectory(prefix="mt-bench-")
        os.environ["MINUTESTRACE_DATABASE_URL"] = f"sqlite:///{(Path(temporary.name) / 'bench.db').as_posix()}"
        os.environ["MINUTESTRACE_STORAGE_DIR"] = str(Path(temporary.name) / "uploads")
    # A fresh signing key per run: a fixed key in the repository is a key
# in every clone of it, and the secret scanner reads it as a leak.
    os.environ.setdefault("MINUTESTRACE_JWT_SECRET", secrets.token_hex(32))
    os.environ.setdefault("MINUTESTRACE_LLM_API_KEY", "")
    os.environ.setdefault("MINUTESTRACE_ENVIRONMENT", "development")

    from app.database import engine, init_db

    init_db()
    with SessionLocalContext() as db:
        _seed_corpus(
            db,
            meetings=args.meetings,
            items_per_meeting=args.items,
            segments_per_meeting=args.segments,
        )

    report = run(args.meetings, args.items, args.segments, args.queries)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nwritten: {args.json}")
    if temporary is not None:
        # Release the SQLite file before deleting the directory: on Windows
        # an open handle makes the unlink fail.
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
