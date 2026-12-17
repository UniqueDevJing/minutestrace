"""Document assembly for the minutes exports.

The builder turns a minutes payload into ordered sections of
(text, is_evidence_quote) rows.  Every item is followed by the original
evidence quote (speaker + timestamp + verbatim text), so an exported
document stays auditable outside the system; evidence IDs that no longer
resolve are flagged explicitly instead of silently dropped."""

from __future__ import annotations

from typing import Any

from ...utils import PENDING_LABEL, format_timestamp
from ...models import TranscriptSegment

#: The fields whose items cite transcript segments.  The appendix collects
#: the citations of exactly these fields.
CITED_FIELDS = ("topics", "decisions", "action_items", "open_questions", "risks")


def confidence_section(detail: dict[str, Any] | None) -> tuple[str, list[tuple[str, bool]]]:
    """The trust block that opens the export.

    An exported minutes is read by people who cannot see the screen, so
    the document has to say how much the review actually found: the three
    dimensions, the total and what still needs a human.  A score without
    its breakdown is not usable, so the breakdown comes first.
    """
    if not detail:
        return ("可信度说明", [("本次导出没有关联审校记录，无法给出可信度评分。", False)])
    rows: list[tuple[str, bool]] = []
    for key in detail.get("dimensions") or []:
        dimension = detail.get(key) or {}
        label = dimension.get("label") or key
        score = dimension.get("score")
        issues = dimension.get("issues")
        rows.append((f"{label}：{score} 分（{issues} 个问题）", False))
    rows.append((f"综合得分：{detail.get('total')} 分", False))
    high = sum(int((detail.get(key) or {}).get("high") or 0) for key in detail.get("dimensions") or [])
    if high:
        rows.append((f"仍有 {high} 个高风险问题未关闭，本纪要需要人工复核。", False))
    else:
        rows.append(("审校未发现高风险问题；所有结论均已附转写证据。", False))
    return ("可信度说明", rows)


def evidence_appendix(
    content: dict[str, Any],
    segments_by_id: dict[int, TranscriptSegment] | None = None,
) -> tuple[str, list[tuple[str, bool]]]:
    """A consolidated appendix of every cited transcript segment.

    The body of the document quotes the evidence inline; the appendix
    lists the same segments once, in transcript order, so a reader can
    check a claim against the surrounding conversation instead of hunting
    for it in six different sections.
    """
    segments_by_id = segments_by_id or {}
    cited: set[int] = set()
    for field in CITED_FIELDS:
        for item in content.get(field) or []:
            for value in item.get("evidence_segment_ids") or []:
                try:
                    cited.add(int(value))
                except (TypeError, ValueError):
                    continue
    for value in content.get("summary_evidence_segment_ids") or []:
        try:
            cited.add(int(value))
        except (TypeError, ValueError):
            continue

    if not cited:
        return ("证据附录", [("本纪要没有引用任何转写片段。", False)])

    rows: list[tuple[str, bool]] = []
    missing: list[int] = []
    for segment_id in sorted(cited):
        segment = segments_by_id.get(segment_id)
        if segment is None:
            missing.append(segment_id)
            continue
        speaker = segment.speaker_name or segment.speaker_label
        rows.append(
            (
                f"片段#{segment.id}｜{speaker} {format_timestamp(segment.start_ms)}：{segment.text}",
                True,
            )
        )
    for segment_id in missing:
        rows.append((f"片段#{segment_id} 已不存在，请人工复核", True))
    return ("证据附录", rows)


def export_content(
    content: dict[str, Any],
    segments_by_id: dict[int, TranscriptSegment] | None = None,
) -> list[tuple[str, list[tuple[str, bool]]]]:
    """Sections of (text, is_evidence_quote) rows.

    Stage 4: every item is followed by its evidence *original text*
    (speaker + timestamp + verbatim quote), not just segment IDs, so an
    exported document stays auditable outside the system. Evidence IDs that
    do not resolve are flagged explicitly instead of silently dropped.
    """
    segments_by_id = segments_by_id or {}
    sections: list[tuple[str, list[tuple[str, bool]]]] = [
        ("会议摘要", [(content.get("summary") or "暂无摘要", False)])
    ]
    mapping = (("议题", "topics"), ("会议决策", "decisions"), ("行动项", "action_items"), ("待确认", "open_questions"), ("风险", "risks"))
    for title, field in mapping:
        rows: list[tuple[str, bool]] = []
        for item in content.get(field) or []:
            text = item.get("text") or item.get("title") or item.get("summary") or ""
            if field == "topics" and item.get("title") and item.get("summary"):
                text = f"{item['title']}：{item['summary']}"
            if field == "action_items":
                text += f"（负责人：{item.get('owner') or PENDING_LABEL}；截止：{item.get('due') or PENDING_LABEL}）"
            evidence = item.get("evidence_segment_ids") or []
            if evidence:
                text += f" [证据片段：{', '.join(map(str, evidence))}]"
            rows.append((text, False))
            for value in evidence:
                try:
                    segment = segments_by_id.get(int(value))
                except (TypeError, ValueError):
                    segment = None
                if segment is None:
                    rows.append((f"证据原文｜片段#{value} 已不存在，请人工复核", True))
                else:
                    speaker = segment.speaker_name or segment.speaker_label
                    rows.append(
                        (
                            f"证据原文｜{speaker} {format_timestamp(segment.start_ms)} "
                            f"片段#{segment.id}：{segment.text}",
                            True,
                        )
                    )
        sections.append((title, rows or [("暂无", False)]))
    return sections
