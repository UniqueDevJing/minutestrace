from copy import deepcopy
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from pydantic import ValidationError

from .ai import QwenClient
from .evidence import PENDING, _text_supported, due_is_evidenced, enforce_due_evidence, enforce_owner_evidence, owner_is_evidenced
from .schemas import MinutesContent


class ReviewState(TypedDict):
    minutes: dict[str, Any]
    transcript: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    score: float
    passed: bool
    current_round: int
    max_rounds: int


def rule_issues(
    minutes: dict[str, Any],
    valid_segment_ids: set[int],
    transcript: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    metadata = minutes.get("_meta") if isinstance(minutes.get("_meta"), dict) else {}
    for invalid in metadata.get("invalid_evidence_references", []) or []:
        issues.append(
            {
                "field": str(invalid.get("field") or "evidence"),
                "index": int(invalid.get("index") or 0),
                "severity": "high",
                "message": "生成阶段发现不存在或格式错误的转写证据引用",
            }
        )
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for index, item in enumerate(minutes.get(field) or []):
            raw_evidence = item.get("evidence_segment_ids", [])
            evidence = [value for value in raw_evidence if value in valid_segment_ids]
            if not evidence:
                issues.append({"field": field, "index": index, "severity": "high", "message": "缺少可追溯的转写证据"})
            elif len(evidence) != len(raw_evidence):
                issues.append({"field": field, "index": index, "severity": "high", "message": "包含不存在的转写证据引用"})
    segments_by_id = {int(item["id"]): item for item in transcript or [] if item.get("id") is not None}
    for index, item in enumerate(minutes.get("action_items") or []):
        if not item.get("owner"):
            issues.append({"field": "action_items", "index": index, "severity": "medium", "message": "行动项缺少负责人"})
        elif (
            segments_by_id
            and item["owner"] != PENDING
            and not owner_is_evidenced(
                str(item["owner"]), list(item.get("evidence_segment_ids") or []), segments_by_id
            )
        ):
            # An owner the cited segments never assigned is an inference,
            # however plausible; it blocks approval until a human confirms.
            issues.append({"field": "action_items", "index": index, "severity": "high", "message": "负责人无转写证据支持（疑似推断），应标待确认"})
        if item.get("owner") == PENDING or item.get("needs_confirmation"):
            issues.append({"field": "action_items", "index": index, "severity": "medium", "message": "行动项负责人待确认"})
        if not item.get("due"):
            issues.append({"field": "action_items", "index": index, "severity": "medium", "message": "行动项缺少截止时间"})
        elif segments_by_id and item["due"] != PENDING and not due_is_evidenced(str(item["due"]), list(item.get("evidence_segment_ids") or []), segments_by_id):
            issues.append({"field": "action_items", "index": index, "severity": "high", "message": "截止时间无转写证据支持（疑似伪造），应标待确认"})
    for index, fact in enumerate(minutes.get("facts") or []):
        ids = [value for value in fact.get("segment_ids") or [] if value in valid_segment_ids]
        if not ids:
            issues.append({"field": "facts", "index": index, "severity": "high", "message": "原子事实缺少可追溯的转写证据"})
    if segments_by_id:
        for field in ("decisions", "action_items", "open_questions", "risks"):
            for index, item in enumerate(minutes.get(field) or []):
                ids=[v for v in item.get("evidence_segment_ids") or [] if v in segments_by_id]
                if ids and not _text_supported(str(item.get("text") or ""), [str(segments_by_id[i].get("text") or "") for i in ids]):
                    issues.append({"field": field, "index": index, "severity": "high", "message": "结论与引用片段语义不匹配（证据不支持）"})
        summary_ids=[v for v in minutes.get("summary_evidence_segment_ids") or [] if v in valid_segment_ids] or [v for topic in minutes.get("topics") or [] for v in topic.get("evidence_segment_ids") or [] if v in valid_segment_ids]
        if minutes.get("summary") and (not summary_ids or not _text_supported(str(minutes["summary"]), [str(segments_by_id[i].get("text") or "") for i in summary_ids if i in segments_by_id])):
            issues.append({"field": "summary", "index": 0, "severity": "high", "message": "摘要缺少可追溯的转写证据"})
    if not minutes.get("summary"):
        issues.append({"field": "summary", "index": 0, "severity": "high", "message": "纪要摘要为空"})
    if not minutes.get("topics"):
        issues.append({"field": "topics", "index": 0, "severity": "high", "message": "纪要遗漏全部议题"})
    return issues


def safe_revision(
    minutes: dict[str, Any],
    valid_segment_ids: set[int],
    transcript: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    revised = deepcopy(minutes)
    for item in revised.get("action_items") or []:
        item["owner"] = item.get("owner") or "待确认"
        item["due"] = item.get("due") or "待确认"
    if transcript:
        segments_by_id = {int(item["id"]): item for item in transcript if item.get("id") is not None}
        enforce_owner_evidence(revised, segments_by_id)
        enforce_due_evidence(revised, segments_by_id)
    for field in ("topics", "decisions", "action_items", "open_questions", "risks"):
        for item in revised.get(field) or []:
            item["evidence_segment_ids"] = [value for value in item.get("evidence_segment_ids", []) if value in valid_segment_ids]
    return revised


def build_review_graph(ai: QwenClient):
    def audit(state: ReviewState) -> dict[str, Any]:
        valid_ids = {int(segment["id"]) for segment in state["transcript"]}
        issues = rule_issues(state["minutes"], valid_ids, state["transcript"])
        issues.extend(issue for issue in ai.review_minutes(state["minutes"], state["transcript"]) if isinstance(issue, dict))
        # An unavailable/failed provider is not an empty review.  Treating it as
        # an empty list previously allowed a broken model integration to obtain a
        # green review and made the human gate meaningless.
        if ai.last_call_status != "success":
            issues.append(
                {
                    "field": "_model_review",
                    "index": 0,
                    "severity": "high",
                    "message": "模型审查未完成，已暂停自动通过：请人工核对纪要与转写证据",
                    "provider_status": ai.last_call_status,
                }
            )
        deduped = list({(i.get("field"), i.get("index"), i.get("message")): i for i in issues}.values())
        score = max(0.0, 100.0 - sum(18 if i.get("severity") == "high" else 8 for i in deduped))
        return {
            "issues": deduped,
            "score": score,
            "passed": not deduped,
            "current_round": state["current_round"] + 1,
        }

    def route(state: ReviewState) -> str:
        if state["passed"] or state["current_round"] >= state["max_rounds"]:
            return "finish"
        return "revise"

    def revise(state: ReviewState) -> dict[str, Any]:
        valid_ids = {int(segment["id"]) for segment in state["transcript"]}
        candidate = ai.revise_minutes(state["minutes"], state["issues"], state["transcript"])
        revised = None
        if isinstance(candidate, dict):
            try:
                # Re-validate at the graph boundary too: the client schema
                # check must not be the only line of defence.
                stripped = {k: v for k, v in candidate.items() if not k.startswith("_")}
                revised = MinutesContent.model_validate(stripped).model_dump(mode="json")
                revised["summary_evidence_segment_ids"] = revised.get("summary_evidence_segment_ids") or state["minutes"].get("summary_evidence_segment_ids") or []
                revised["facts"] = state["minutes"].get("facts") or revised.get("facts") or []
                segments_by_id = {int(item["id"]): item for item in state["transcript"]}
                enforce_owner_evidence(revised, segments_by_id)
                enforce_due_evidence(revised, segments_by_id)
            except ValidationError:
                revised = None
        if revised is None:
            revised = safe_revision(state["minutes"], valid_ids, state["transcript"])
        before_count = sum(len(state["minutes"].get(field) or []) for field in ("topics", "decisions", "action_items", "risks"))
        after_count = sum(len(revised.get(field) or []) for field in ("topics", "decisions", "action_items", "risks"))
        if before_count and after_count < max(1, before_count // 2):
            revised = safe_revision(state["minutes"], valid_ids, state["transcript"])
        return {"minutes": revised}

    builder = StateGraph(ReviewState)
    builder.add_node("audit", audit)
    builder.add_node("revise", revise)
    builder.add_edge(START, "audit")
    builder.add_conditional_edges("audit", route, {"revise": "revise", "finish": END})
    builder.add_edge("revise", "audit")
    return builder.compile()
