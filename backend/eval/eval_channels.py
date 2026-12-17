"""How much does the vector channel contribute, and at what weight?

The measurement compares four channels of the same corpus:

* **bm25** -- the lexical channel alone;
* **rerank** -- the lexical channel plus the reranker;
* **hybrid** -- both channels fused, plus the reranker;
* **vector_only** -- the vector channel alone (no fusion).

and it sweeps the weight of the vector channel in the fusion, so the
default is a measured number rather than a guess.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_eval import check_leakage, evaluate  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="MinutesTrace channel comparison")
    parser.add_argument("--json", default="")
    parser.add_argument("--top-k", type=int, default=10)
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
        from eval_hybrid import _cases, _seed_corpus

        items = _seed_corpus(db)
        user = db.scalar(select(User).where(User.username == "eval"))
        cases = _cases(items)

        from app.infrastructure.embedding import default_provider
        from app.infrastructure.search.hybrid import hybrid_candidates
        from app.infrastructure.search.index import select_hits

        def bm25_hits(query: str):
            hits, _ = search_approved_with_report(
                db, user, query, limit=args.top_k, strategy="bm25"
            )
            return hits

        def rerank_hits(query: str):
            candidates, _ = hybrid_candidates(
                db, user, query, default_provider(), use_vector=False, use_rerank=True
            )
            return select_hits(db, user, candidates, args.top_k)

        def hybrid_hits(query: str):
            hits, _ = search_approved_with_report(
                db, user, query, limit=args.top_k, strategy="hybrid"
            )
            return hits

        def vector_only_hits(query: str):
            candidates, _ = hybrid_candidates(
                db, user, query, default_provider(), use_vector=True, use_rerank=False
            )
            return select_hits(db, user, candidates, args.top_k)

        for name, hits_for in (
            ("bm25", bm25_hits),
            ("rerank", rerank_hits),
            ("hybrid", hybrid_hits),
            ("vector_only", vector_only_hits),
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

        # The sweep: how much weight does the vector channel deserve?
        sweep: list[dict] = []
        from app.settings import settings

        original = settings.rrf_vector_weight
        try:
            for weight in (0.0, 0.15, 0.30, 0.45, 0.60, 0.90):
                settings.rrf_vector_weight = weight

                def weighted(query: str, weight: float = weight):
                    candidates, _ = hybrid_candidates(
                        db, user, query, default_provider(), use_vector=weight > 0, use_rerank=True
                    )
                    return select_hits(db, user, candidates, args.top_k)

                report = evaluate(cases, weighted, top_k=args.top_k)
                sweep.append(
                    {
                        "vector_weight": weight,
                        "recall_at_1": report["recall_at_k"].get("1"),
                        "recall_at_5": report["recall_at_k"].get("5"),
                        "mrr": report["mrr"],
                        "ndcg_at_10": report["ndcg_at_10"],
                        "refusal_accuracy": report["refusal_accuracy"],
                    }
                )
        finally:
            settings.rrf_vector_weight = original

    print(f"用例 {reports['bm25']['cases']} 条\n")
    print(f"{'通道':<14}{'R@1':>8}{'R@5':>8}{'R@10':>8}{'MRR':>9}{'nDCG@10':>10}{'拒答':>8}{'泄漏':>6}")
    print("-" * 71)
    labels = {
        "bm25": "词法 BM25",
        "rerank": "词法+重排",
        "hybrid": "混合+重排",
        "vector_only": "仅向量",
    }
    for key in ("bm25", "rerank", "hybrid", "vector_only"):
        r = reports[key]
        print(
            f"{labels[key]:<14}"
            f"{r['recall_at_k'].get('1') or 0:>8.4f}"
            f"{r['recall_at_k'].get('5') or 0:>8.4f}"
            f"{r['recall_at_k'].get('10') or 0:>8.4f}"
            f"{r['mrr']:>9.4f}"
            f"{r['ndcg_at_10']:>10.4f}"
            f"{(r['refusal_accuracy'] or 0):>8.4f}"
            f"{r['leakage']['leaked']:>6}"
        )

    print("\n向量通道权重扫描（词法权重固定 1.0）：")
    print(f"{'权重':>8}{'R@1':>9}{'R@5':>9}{'MRR':>9}{'nDCG@10':>10}{'拒答':>8}")
    print("-" * 53)
    for row in sweep:
        print(
            f"{row['vector_weight']:>8.2f}"
            f"{row['recall_at_1'] or 0:>9.4f}"
            f"{row['recall_at_5'] or 0:>9.4f}"
            f"{row['mrr']:>9.4f}"
            f"{row['ndcg_at_10']:>10.4f}"
            f"{(row['refusal_accuracy'] or 0):>8.4f}"
        )

    if args.json:
        payload = {
            "cases": reports["bm25"]["cases"],
            "channels": reports,
            "vector_weight_sweep": sweep,
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nwritten: {args.json}")

    engine.dispose()
    temporary.cleanup()


if __name__ == "__main__":
    main()
