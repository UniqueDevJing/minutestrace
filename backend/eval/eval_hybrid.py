"""Retrieval quality: the lexical baseline and the hybrid, side by side.

Why a second evaluation set
----------------------------

The first one (``datasets/retrieval_qa.jsonl``) is saturated: the
lexical channel answers every single case with a perfect recall and an
MRR of 0.95.  A measurement cannot improve on a measurement that is
already at the ceiling, so that set answers "did the rewrite break
anything?" and nothing else.  It stays in CI for exactly that reason.

This set asks the other question: **is the hybrid better than the
baseline?**  It is built from a generated corpus whose labels are known
by construction -- every item is written by the generator that also
writes the query that points at it, so there is no human labelling in
the loop and no chance of a label that flatters one of the two
channels.

The corpus has three properties a real meeting corpus has, and that
make the two channels disagree:

* **the same conclusion is restated over time.**  A project is
  discussed in three meetings, and each one repeats the decision of the
  previous one with a changed wording.  The current wording is the one
  in the last meeting.  A purely lexical ranking cannot tell them
  apart -- the texts are almost identical -- and falls back to an
  arbitrary order, which is the oldest one.  The reranker of the
  hybrid channel knows which one still holds.
* **a question names a topic, not an item.**  "现在用的是哪套方案？"
  is a question a human asks; every meeting of the project answers it.
* **a question carries more words than the answer needs.**  A real
  question names the meeting, the conclusion, the owner and the
  deadline at once.  The lexical channel demands a minimum coverage of
  the query terms and drops the item that answers it; the vector
  channel keeps it, because its candidate set is wider.

The queries are also the kind that must be **refused**: a question
about something the corpus does not contain has to come back empty.
A channel that answers everything is not a better channel.

Usage::

    PYTHONPATH=backend python backend/eval/eval_hybrid.py
    PYTHONPATH=backend python backend/eval/eval_hybrid.py \
        --json backend/eval/results/hybrid.json
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_eval import Case, check_leakage, evaluate  # noqa: E402

PROJECTS = [
    "蓝鲸", "紫荆", "麒麟", "白泽", "玄武", "青鸾",
    "朱雀", "白虎", "鲲鹏", "饕餮", "貔貅", "狻猊",
    "毕方", "陆吾", "烛龙", "帝江", "穷奇", "梼杌",
]

TOPICS = [
    "部署", "迁移", "灰度", "监控", "备份", "权限",
    "限流", "缓存", "索引", "日志", "压测", "容量",
]

ROUNDS = 3

#: The three options a project moves through.  They share their tail
#: on purpose: a decision that a later meeting restated is worded
#: almost the same way, and the lineage has to recognise it as the same
#: decision rather than as a new one.
OPTIONS = ["双机房方案", "单机房方案", "混合机房方案"]


@dataclass
class Item:
    """One written item and the meeting it belongs to."""

    meeting_title: str
    meeting_id: int
    field: str
    text: str
    date: datetime


def _seed_corpus(db) -> list[Item]:
    """A corpus of three meetings per project, with the items labelled."""
    from sqlalchemy import select

    from app.application.authorization import hash_password
    from app.models import (
        ActionItem,
        Meeting,
        MinutesVersion,
        TranscriptSegment,
        User,
    )
    from app.utils import json_dumps

    user = db.scalar(select(User).limit(1))
    if user is None:
        user = User(username="eval", display_name="评测账号", password_hash=hash_password("x" * 12))
        db.add(user)
        db.flush()

    items: list[Item] = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for project_index, project in enumerate(PROJECTS):
        # The topic of a project does not change between its rounds:
        # the three meetings discuss the same decision, and the later
        # one replaces the wording of the earlier one.
        topic = TOPICS[project_index % len(TOPICS)]
        for round_index in range(ROUNDS):
            option = OPTIONS[round_index % len(OPTIONS)]
            title = f"{project}{topic}评审 {round_index + 1}"
            starts_at = now - timedelta(days=60 - round_index * 20 + project_index)
            meeting = Meeting(
                title=title,
                status="ended",
                owner_id=user.id,
                starts_at=starts_at,
                agenda=f"{project}的{topic}方案第 {round_index + 1} 次评审。",
                participants_json=json_dumps(["周岚", "林澄"]),
            )
            db.add(meeting)
            db.flush()

            decision = f"{project}的{topic}方案改为{option}。"
            action = f"完成{project}{topic}的切换演练并回滚预案。"
            risk = f"{project}{topic}切换期间可能影响{project}的既有请求。"
            topic_line = f"{project}{topic}的现状与下一步。"
            # Every item cites its own segment.  When the topic item
            # cited the segment that states the conclusion, the topic
            # chunk would be a superset of the decision chunk, and the
            # label "the decision of the latest meeting" would no
            # longer say which chunk the answer is in -- two chunks
            # would carry the same sentence.  The agenda line is about
            # the agenda; only the decision states the conclusion.
            lines = [
                ("林澄", f"这次评审确认了{project}{topic}的方案，结论是{decision}"),
                ("周岚", action),
                ("陈舟", risk),
                ("许宁", f"本次评审同步了{project}{topic}的当前进展。"),
            ]
            segments = []
            for ordinal, (speaker, text) in enumerate(lines):
                segment = TranscriptSegment(
                    meeting_id=meeting.id,
                    version=1,
                    is_current=True,
                    ordinal=ordinal,
                    start_ms=ordinal * 60000,
                    end_ms=ordinal * 60000 + 30000,
                    speaker_label=f"speaker-{ordinal}",
                    speaker_name=speaker,
                    text=text,
                    evidence_hash=f"eval-{meeting.id}-{ordinal}",
                )
                db.add(segment)
                db.flush()
                segments.append(segment)

            content = {
                "summary": f"{project}{topic}第 {round_index + 1} 次评审结论。",
                "topics": [
                    {"title": "现状与下一步", "summary": topic_line,
                     "evidence_segment_ids": [segments[3].id]}
                ],
                "decisions": [
                    {"text": decision, "evidence_segment_ids": [segments[0].id]}
                ],
                "action_items": [
                    {"text": action, "owner": "周岚", "due": "周五前",
                     "evidence_segment_ids": [segments[1].id]}
                ],
                "open_questions": [],
                "risks": [
                    {"text": risk, "evidence_segment_ids": [segments[2].id]}
                ],
                "facts": [],
            }
            db.add(
                MinutesVersion(
                    meeting_id=meeting.id,
                    version=1,
                    status="approved",
                    source_digest=f"{meeting.id:064d}",
                    content_json=json_dumps(content),
                    created_by=user.id,
                )
            )
            db.flush()
            version_id = db.scalar(
                select(MinutesVersion.id).where(MinutesVersion.meeting_id == meeting.id)
            )
            db.add(
                ActionItem(
                    meeting_id=meeting.id,
                    minutes_version_id=version_id,
                    title=action,
                    owner_name="周岚",
                    owner_id=user.id,
                    due_text="周五前",
                    needs_confirmation=False,
                    status="open",
                    evidence_json=json_dumps([segments[1].id]),
                )
            )
            db.flush()
            items.append(Item(title, meeting.id, "decisions", decision, starts_at))
            items.append(Item(title, meeting.id, "action_items", action, starts_at))
            items.append(Item(title, meeting.id, "risks", risk, starts_at))
    db.commit()
    return items


def _cases(items: list[Item]) -> list[Case]:
    """The queries, with the items they point at.

    Three kinds, each of them a question a human would really ask:

    * ``current`` -- "which scheme is in use now?".  Every meeting of
      the project answers it; the current one is the last meeting's.
    * ``wide`` -- a question that names the meeting, the conclusion, the
      owner and the deadline at once.  It asks for two items.
    * ``refuse`` -- a question about something the corpus does not
      contain.  It must come back empty.
    """
    by_project: dict[str, list[Item]] = {}
    for item in items:
        project = item.meeting_title.split("评审")[0]
        by_project.setdefault(project, []).append(item)

    cases: list[Case] = []
    for project, project_items in sorted(by_project.items()):
        # The last meeting of a project is the one that holds the
        # current wording of its decision.
        decisions = [item for item in project_items if item.field == "decisions"]
        actions = [item for item in project_items if item.field == "action_items"]
        latest = decisions[-1]
        latest_action = actions[-1]
        cases.append(
            Case(
                id=f"current-{project}",
                query=f"{project}现在用的是哪套方案？",
                expect=[
                    {
                        "meeting": latest.meeting_title,
                        "section": "decisions",
                        "contains": latest.text,
                    }
                ],
                refuse=False,
            )
        )
        cases.append(
            Case(
                id=f"wide-{project}",
                query=(
                    f"{latest.meeting_title}这次评审的结论、待办、负责人和截止时间分别是什么？"
                ),
                expect=[
                    {
                        "meeting": latest.meeting_title,
                        "section": "decisions",
                        "contains": latest.text,
                    },
                    {
                        "meeting": latest_action.meeting_title,
                        "section": "action_items",
                        "contains": latest_action.text,
                    },
                ],
                refuse=False,
            )
        )
        cases.append(
            Case(
                id=f"refuse-{project}",
                query=f"{project}的财务预算和报销流程是怎么规定的？",
                expect=[],
                refuse=True,
            )
        )
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace hybrid retrieval evaluation")
    parser.add_argument("--json", default="")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--projects", type=int, default=len(PROJECTS))
    args = parser.parse_args()

    temporary = tempfile.TemporaryDirectory(prefix="mt-hybrid-", ignore_cleanup_errors=True)
    os.environ["MINUTESTRACE_DATABASE_URL"] = f"sqlite:///{(Path(temporary.name) / 'eval.db').as_posix()}"
    os.environ["MINUTESTRACE_STORAGE_DIR"] = str(Path(temporary.name) / "uploads")
    os.environ.setdefault("MINUTESTRACE_JWT_SECRET", secrets.token_hex(32))
    os.environ["MINUTESTRACE_LLM_API_KEY"] = ""
    os.environ["MINUTESTRACE_ENVIRONMENT"] = "development"

    from sqlalchemy import select

    from app.database import SessionLocal, engine, init_db
    from app.knowledge import search_approved_with_report
    from app.models import Meeting, User

    init_db()

    reports: dict[str, dict] = {}
    with SessionLocal() as db:
        items = _seed_corpus(db)
        user = db.scalar(select(User).where(User.username == "eval"))
        cases = _cases(items)
        if args.projects < len(PROJECTS):
            cases = [case for case in cases if case.id.split("-")[1] in PROJECTS[: args.projects]]

        from app.infrastructure.search.hybrid import hybrid_candidates
        from app.infrastructure.search.index import select_hits

        def bm25_hits(query: str):
            hits, _report = search_approved_with_report(
                db, user, query, limit=args.top_k, strategy="bm25"
            )
            return hits

        def rerank_hits(query: str):
            """The lexical channel plus the reranker, without the vector one."""
            from app.infrastructure.embedding import default_provider

            candidates, _report = hybrid_candidates(
                db, user, query, default_provider(), use_vector=False, use_rerank=True
            )
            return select_hits(db, user, candidates, args.top_k)

        def hybrid_hits(query: str):
            hits, _report = search_approved_with_report(
                db, user, query, limit=args.top_k, strategy="hybrid"
            )
            return hits

        def default_hits(query: str):
            """Whatever the installation's own default strategy answers."""
            hits, _report = search_approved_with_report(
                db, user, query, limit=args.top_k
            )
            return hits

        def vector_only_hits(query: str):
            """The vector channel alone, to see what it contributes."""
            from app.infrastructure.embedding import default_provider
            from app.infrastructure.search.hybrid import hybrid_candidates
            from app.infrastructure.search.index import select_hits

            candidates, _report = hybrid_candidates(
                db, user, query, default_provider(), use_vector=True, use_rerank=False
            )
            return select_hits(db, user, candidates, args.top_k)

        for name, hits_for in (
            ("bm25", bm25_hits),
            ("rerank", rerank_hits),
            ("hybrid", hybrid_hits),
            ("vector_only", vector_only_hits),
            ("default", default_hits),
        ):
            report = evaluate(cases, hits_for, top_k=args.top_k)
            visible = {
                str(row)
                for row in db.scalars(
                    select(Meeting.title).where(Meeting.owner_id == user.id)
                )
            }
            report["leakage"] = check_leakage(hits_for, cases, visible)
            reports[name] = report

    baseline = reports["bm25"]
    hybrid = reports["hybrid"]
    print(f"用例 {len(cases)} 条（当前结论 {sum(1 for c in cases if c.id.startswith('current'))}、"
          f"宽问题 {sum(1 for c in cases if c.id.startswith('wide'))}、"
          f"必须拒答 {sum(1 for c in cases if c.refuse)}）\n")
    print(f"{'指标':<16}{'BM25 基线':>12}{'+重排':>12}{'混合检索':>12}{'默认策略':>12}"
          f"{'默认 vs 基线':>14}")
    print("-" * 78)

    def show(label: str, getter) -> None:
        base = getter(baseline)
        mid = getter(reports["rerank"])
        new = getter(hybrid)
        shipped = getter(reports["default"])
        delta = "—" if not base else f"{(shipped - base) / base * 100:+.1f}%"
        print(f"{label:<16}{base:>12.4f}{mid:>12.4f}{new:>12.4f}{shipped:>12.4f}{delta:>14}")

    show("Recall@1", lambda report: report["recall_at_k"].get("1") or 0.0)
    show("Recall@5", lambda report: report["recall_at_k"].get("5") or 0.0)
    show("Recall@10", lambda report: report["recall_at_k"].get("10") or 0.0)
    show("MRR", lambda report: report["mrr"])
    show("nDCG@10", lambda report: report["ndcg_at_10"])
    show("拒答准确率", lambda report: report["refusal_accuracy"] or 0.0)
    print("-" * 78)
    print(
        f"越权命中：BM25 {baseline['leakage']['leaked']} 条 / "
        f"混合 {hybrid['leakage']['leaked']} 条 / "
        f"默认 {reports['default']['leakage']['leaked']} 条"
    )

    if args.json:
        payload = {
            "cases": len(cases),
            "baseline": baseline,
            "rerank": reports["rerank"],
            "hybrid": hybrid,
            "default": reports["default"],
            "vector_only": reports["vector_only"],
        }
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nwritten: {args.json}")

    engine.dispose()
    temporary.cleanup()


if __name__ == "__main__":
    main()
