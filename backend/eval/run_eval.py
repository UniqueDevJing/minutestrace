"""Retrieval quality evaluation.

The mixed-retrieval work in Phase 2 is only defensible if there is a
dataset to measure it against.  Without one, "the search got better" is an
opinion.  This evaluator defines the metrics the industry settled on:

* **Recall@K** -- of the items a human labelled as relevant, how many did
  the retriever surface in the top K?
* **MRR** -- how early was the first relevant hit?
* **nDCG@K** -- graded ranking quality.
* **Refusal accuracy** -- for questions with no supporting evidence, did
  the system refuse instead of guessing?
* **Leakage** -- a query run as a narrow user must never return items the
  user cannot see.

Dataset format (JSONL, one object per line)::

    {"id": "q001",
     "query": "季度目标怎么拆的",
     "expect": [{"meeting": "会议标题", "section": "decisions",
                 "contains": "拆成三周的迭代计划"}],
     "refuse": false}

``expect`` is optional; ``"refuse": true`` marks a question that has no
answer in the corpus and therefore *must* return nothing.

Usage::

    PYTHONPATH=backend python backend/eval/run_eval.py \
        --dataset backend/eval/datasets/retrieval_qa.jsonl \
        --json backend/eval/results/retrieval_baseline.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

#: The cut-offs the recall is reported at.  1 is in the list because
#: "was the right answer the very first one" is a question a reader
#: asks first, and a metric that cannot answer it is a metric that
#: hides its own failures.
DEFAULT_TOP_K = (1, 5, 10, 20)


@dataclass
class Case:
    id: str
    query: str
    expect: list[dict[str, Any]]
    refuse: bool


def load_dataset(path: Path) -> list[Case]:
    cases: list[Case] = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number} 不是合法 JSON：{exc}") from exc
        cases.append(
            Case(
                id=str(payload.get("id") or f"line-{line_number}"),
                query=str(payload.get("query") or ""),
                expect=list(payload.get("expect") or []),
                refuse=bool(payload.get("refuse", False)),
            )
        )
    return cases


def _matches(hit: dict[str, Any], expectation: dict[str, Any]) -> bool:
    meeting = str(expectation.get("meeting") or "")
    section = str(expectation.get("section") or "")
    contains = str(expectation.get("contains") or "")
    title = str(hit.get("meeting_title") or "")
    field = str(hit.get("field") or "")
    text = str(hit.get("text") or "")
    if meeting and meeting not in title:
        return False
    if section and section != field:
        return False
    if contains and contains not in text:
        return False
    return bool(meeting or section or contains)


def _dcg(relevance: list[int]) -> float:
    return sum((2**rel - 1) / math.log2(position + 2) for position, rel in enumerate(relevance))


def evaluate(cases: list[Case], hits_for: Any, top_k: int = 20) -> dict[str, Any]:
    """Compute the retrieval metrics.

    ``hits_for(query) -> list[dict]`` must return the ranked hits.
    """
    per_case: list[dict[str, Any]] = []
    recalls: dict[int, list[float]] = {k: [] for k in DEFAULT_TOP_K}
    reciprocal_ranks: list[float] = []
    ndcgs: list[float] = []
    refusal_total = 0
    refusal_correct = 0

    for case in cases:
        hits = hits_for(case.query)
        if case.refuse:
            refusal_total += 1
            correct = len(hits) == 0
            refusal_correct += int(correct)
            per_case.append(
                {"id": case.id, "query": case.query, "expected": "refusal", "ok": correct, "hits": len(hits)}
            )
            continue

        relevant_positions: list[int] = []
        for expectation in case.expect:
            position = next(
                (index + 1 for index, hit in enumerate(hits) if _matches(hit, expectation)),
                None,
            )
            if position is not None:
                relevant_positions.append(position)

        expected_count = len(case.expect) or 1
        for k in DEFAULT_TOP_K:
            found = sum(1 for position in relevant_positions if position <= k)
            recalls[k].append(found / expected_count)

        first = min(relevant_positions) if relevant_positions else None
        reciprocal_ranks.append(1 / first if first else 0.0)

        graded = []
        for hit in hits[:top_k]:
            graded.append(
                1
                if any(_matches(hit, expectation) for expectation in case.expect)
                else 0
            )
        ideal = sorted([1] * min(len(case.expect), top_k), reverse=True)
        dcg = _dcg(graded)
        idcg = _dcg(ideal) or 1.0
        ndcgs.append(dcg / idcg)

        per_case.append(
            {
                "id": case.id,
                "query": case.query,
                "expected": len(case.expect),
                "found": len(relevant_positions),
                "first_relevant_rank": first,
                "ok": bool(relevant_positions),
                "top_hits": [
                    {
                        "meeting": hit.get("meeting_title"),
                        "field": hit.get("field"),
                        "text": str(hit.get("text") or "")[:60],
                    }
                    for hit in hits[:3]
                ],
            }
        )

    def mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 4) if values else 0.0

    return {
        "cases": len(cases),
        "recall_at_k": {str(k): mean(recalls[k]) for k in DEFAULT_TOP_K},
        "mrr": mean(reciprocal_ranks),
        "ndcg_at_10": mean(ndcgs),
        "refusal_accuracy": round(refusal_correct / refusal_total, 4) if refusal_total else None,
        "refusal_cases": refusal_total,
        "per_case": per_case,
    }


def check_leakage(hits_for: Any, cases: list[Case], visible_titles: set[str]) -> dict[str, Any]:
    """Assert that no hit comes from outside the caller's visible set."""
    leaked: list[dict[str, Any]] = []
    for case in cases:
        for hit in hits_for(case.query):
            title = str(hit.get("meeting_title") or "")
            if title and title not in visible_titles:
                leaked.append({"query": case.query, "meeting_title": title})
    return {"leaked": len(leaked), "samples": leaked[:5]}


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace retrieval evaluation")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--json", default="")
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--database-url", default="", help="use an existing database instead of a fixture")
    args = parser.parse_args()

    dataset_path = Path(args.dataset)
    cases = load_dataset(dataset_path)

    if args.database_url:
        os.environ["MINUTESTRACE_DATABASE_URL"] = args.database_url
        temporary = None
    else:
        temporary = tempfile.TemporaryDirectory(prefix="mt-eval-")
        os.environ["MINUTESTRACE_DATABASE_URL"] = f"sqlite:///{(Path(temporary.name) / 'eval.db').as_posix()}"
    os.environ.setdefault("MINUTESTRACE_STORAGE_DIR", str(Path(temporary.name if temporary else ".") / "uploads"))
    # A fresh signing key per run: a fixed key in the repository is a key
# in every clone of it, and the secret scanner reads it as a leak.
    os.environ.setdefault("MINUTESTRACE_JWT_SECRET", secrets.token_hex(32))
    os.environ.setdefault("MINUTESTRACE_LLM_API_KEY", "")
    os.environ.setdefault("MINUTESTRACE_ENVIRONMENT", "development")

    from app.database import SessionLocal, engine, init_db
    from app.knowledge import search_approved
    from app.models import User

    init_db()
    from app.seed import seed

    with SessionLocal() as db:
        seed(db)
        user = db.scalar(select(User).where(User.username == "demo"))

        def hits_for(query: str) -> list[dict[str, Any]]:
            return search_approved(db, user, query, limit=args.top_k)

        report = evaluate(cases, hits_for, top_k=args.top_k)

        # The visible set is what the caller is allowed to see; a hit whose
        # meeting is outside it is a leak, not a ranking mistake.
        from app.models import Meeting

        visible_titles = {
            str(row)
            for row in db.scalars(
                select(Meeting.title).where(
                    Meeting.owner_id == user.id if user.role != "admin" else Meeting.id > 0
                )
            )
        }
        report["leakage"] = check_leakage(hits_for, cases, visible_titles)
        report["visible_meetings"] = sorted(visible_titles)

    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}, ensure_ascii=False, indent=2))
    failing = [case for case in report["per_case"] if not case["ok"]]
    if failing:
        print(f"\n{len(failing)} 个用例未达标：")
        for case in failing[:10]:
            print(f"  - {case['id']}: {case['query']} (期望 {case.get('expected')} / 得到 {case.get('found')})")

    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nwritten: {args.json}")
    if temporary is not None:
        try:
            engine.dispose()
        except Exception:
            pass
        temporary.cleanup()


if __name__ == "__main__":
    main()
