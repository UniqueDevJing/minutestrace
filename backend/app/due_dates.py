"""Turn a spoken due date into a calendar date.

The minutes keep the deadline exactly as it was said -- "周五前", "两周内",
"1月5日".  That text is the human truth and stays in ``due_text``.  It is
also useless to a database: "逾期" and "本周到期" cannot be answered by
matching free text in SQL.

This module resolves the phrase into a real ``DATE``, anchored on the date
of the meeting the phrase was spoken in.  The rules are deterministic: the
same meeting date and the same phrase always produce the same deadline,
so the answer is reproducible and auditable.

Two principles hold everywhere:

* **Never guess.**  A phrase that cannot be resolved returns ``None`` and
  the column stays NULL.  A wrong deadline is worse than a missing one,
  because a missing one is visibly missing.
* **Keep the text.**  The resolution never replaces ``due_text``; it is a
  derived column next to the original phrase.

The relative-day grammar follows business usage rather than the calendar:
"本周内" ends on Friday, a weekday always means its *next* occurrence
(strictly after the meeting, because "周五前" spoken on a Friday means the
Friday that is still to come).
"""

from __future__ import annotations

import re
from datetime import date, timedelta

__all__ = ["resolve_due_date"]

#: Chinese weekday names, mapped onto ``date.weekday()`` (Monday == 0).
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

#: Chinese numerals that appear in a deadline ("两周内").
_NUMERALS = {
    "一": 1, "两": 2, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_ABSOLUTE_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_ABSOLUTE_CN = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
_ABSOLUTE_MD = re.compile(r"(\d{1,2})\s*[月/]\s*(\d{1,2})\s*日?")
_N_WEEKS = re.compile(r"(\d+|[一两二三四五六七八九十])\s*周\s*(?:以)?内")
_N_DAYS = re.compile(r"(\d+|[一两二三四五六七八九十])\s*天\s*(?:以)?内")
_WEEKDAY = re.compile(r"周\s*([一二三四五六日天])")

#: Trailing qualifiers that do not change the target day.
_QUALIFIERS = ("以前", "以内", "之前", "前", "内")


def _number(raw: str) -> int | None:
    """Read a digit string or a Chinese numeral."""
    text = str(raw).strip()
    if text.isdigit():
        return int(text)
    return _NUMERALS.get(text)


def _safe_date(year: int, month: int, day: int) -> date | None:
    """A calendar date, or ``None`` when the day does not exist."""
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _last_day_of_month(moment: date) -> date:
    """The last day of the month ``moment`` falls in."""
    if moment.month == 12:
        return date(moment.year, 12, 31)
    return date(moment.year, moment.month + 1, 1) - timedelta(days=1)


def _first_day_of_next_month(moment: date) -> date:
    if moment.month == 12:
        return date(moment.year + 1, 1, 1)
    return date(moment.year, moment.month + 1, 1)


def _last_day_of_next_month(moment: date) -> date:
    """The last day of the month after the one ``moment`` falls in."""
    return _last_day_of_month(_first_day_of_next_month(moment))


def _business_week_end(moment: date) -> date:
    """The Friday of ``moment``'s week, rolled forward if it already passed.

    "本周内" means "by the end of this working week"; the working week ends
    on Friday, and a meeting held at the weekend still means the Friday
    that is still ahead.
    """
    monday = moment - timedelta(days=moment.weekday())
    friday = monday + timedelta(days=4)
    if friday < moment:
        friday += timedelta(days=7)
    return friday


def resolve_due_date(due_text: str | None, anchor: date) -> date | None:
    """Resolve a spoken deadline into a calendar date.

    ``anchor`` is the date of the meeting the deadline was spoken in --
    a relative phrase only means something relative to something.  Returns
    ``None`` when the phrase carries no resolvable date.
    """
    if not due_text:
        return None
    text = str(due_text).strip()
    if not text:
        return None

    # --- absolute dates -------------------------------------------------
    match = _ABSOLUTE_ISO.search(text)
    if match:
        return _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = _ABSOLUTE_CN.search(text)
    if match:
        return _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = _ABSOLUTE_MD.search(text)
    if match:
        month, day = int(match.group(1)), int(match.group(2))
        candidate = _safe_date(anchor.year, month, day)
        if candidate is None:
            return None
        # A day that already passed this year belongs to next year.
        if candidate < anchor:
            candidate = _safe_date(anchor.year + 1, month, day)
        return candidate

    # --- counted horizons ------------------------------------------------
    match = _N_WEEKS.search(text)
    if match:
        weeks = _number(match.group(1))
        if weeks is not None:
            return anchor + timedelta(days=7 * weeks)
    match = _N_DAYS.search(text)
    if match:
        days = _number(match.group(1))
        if days is not None:
            return anchor + timedelta(days=days)

    # --- calendar words --------------------------------------------------
    normalized = text
    for qualifier in _QUALIFIERS:
        if normalized.endswith(qualifier):
            normalized = normalized[: -len(qualifier)].strip()
            break

    if "下月" in normalized:
        if normalized.endswith("初"):
            return _first_day_of_next_month(anchor)
        return _last_day_of_next_month(anchor)
    if "本月" in normalized:
        return _last_day_of_month(anchor)
    if normalized.endswith("月初"):
        # "月初" said in a meeting points at the month that is still ahead.
        return _first_day_of_next_month(anchor)
    if normalized.endswith("月底"):
        return _last_day_of_month(anchor)
    if "下周" in normalized:
        return _business_week_end(anchor + timedelta(days=7))
    if "本周" in normalized or "这周" in normalized:
        return _business_week_end(anchor)

    if "今天" in normalized or "今日" in normalized:
        return anchor
    if "大后天" in normalized:
        return anchor + timedelta(days=3)
    if "后天" in normalized:
        return anchor + timedelta(days=2)
    if "明天" in normalized or "明日" in normalized:
        return anchor + timedelta(days=1)

    match = _WEEKDAY.search(normalized)
    if match:
        target = _WEEKDAYS[match.group(1)]
        ahead = (target - anchor.weekday()) % 7
        if ahead == 0:
            # "周五前" said on a Friday means the Friday still to come.
            ahead = 7
        return anchor + timedelta(days=ahead)

    return None
