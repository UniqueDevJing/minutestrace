"""Replace the ``待确认`` sentinel with the ``needs_confirmation`` flag.

Before Phase 2 an unassigned owner or due date was stored as the literal
string ``待确认``.  That turned a *fact about the data* into a *magic
string* that every reader had to match against -- and it broke silently
the moment somebody typed those characters into a transcript.

This script migrates the rows that still carry the old sentinel:

* ``mt_minutes_version.content_json`` -- the owner/due of every action item
  (and of every action fact) becomes an empty string, and the item is
  flagged with ``needs_confirmation``.
* ``mt_action_item`` -- ``owner_name`` / ``due_text`` become empty and
  ``needs_confirmation`` becomes true.
* ``mt_minutes_item`` -- the indexed projection is rebuilt for every
  meeting whose minutes changed, so the search index and the display
  agree with the stored minutes again.

Usage::

    python tools/normalize_pending_sentinel.py --dry-run
    python tools/normalize_pending_sentinel.py --apply
"""

from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.utils import PENDING_LABEL, json_dumps, json_loads  # noqa: E402


def _clean_action(item: dict) -> bool:
    """Fold the sentinel into the empty value; report whether it changed."""
    changed = False
    for field in ("owner", "due"):
        if item.get(field) == PENDING_LABEL:
            item[field] = ""
            changed = True
    if not item.get("owner") or not item.get("due"):
        if not item.get("needs_confirmation"):
            item["needs_confirmation"] = True
            changed = True
    return changed


def _clean_content(content: dict) -> bool:
    changed = False
    for item in content.get("action_items") or []:
        if isinstance(item, dict) and _clean_action(item):
            changed = True
    for fact in content.get("facts") or []:
        if not isinstance(fact, dict) or fact.get("kind") != "action":
            continue
        for field in ("owner", "due"):
            if fact.get(field) == PENDING_LABEL:
                fact[field] = ""
                changed = True
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description="Normalise the 待确认 sentinel")
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args()

    from app.database import SessionLocal, init_db

    init_db()
    from sqlalchemy import select

    from app.infrastructure.search.corpus import rebuild_meeting_corpus
    from app.models import ActionItem, MinutesVersion

    touched_meetings: set[int] = set()
    changed_versions = 0
    changed_actions = 0
    with SessionLocal() as db:
        for version in db.scalars(select(MinutesVersion)):
            content = json_loads(version.content_json, {})
            if not _clean_content(content):
                continue
            changed_versions += 1
            touched_meetings.add(version.meeting_id)
            if args.apply:
                version.content_json = json_dumps(content)

        for item in db.scalars(select(ActionItem)):
            owner = item.owner_name == PENDING_LABEL
            due = item.due_text == PENDING_LABEL
            if not (owner or due or item.needs_confirmation):
                continue
            changed_actions += 1
            touched_meetings.add(item.meeting_id)
            if args.apply:
                if owner:
                    item.owner_name = ""
                if due:
                    item.due_text = ""
                item.needs_confirmation = True

        if args.apply:
            db.commit()
            # The searchable projection has to follow the stored minutes.
            for meeting_id in sorted(touched_meetings):
                rebuild_meeting_corpus(db, meeting_id, trigger="migrate")
            # The derived columns (the calendar date of a spoken deadline,
            # the account behind an owner name) are filled in as well, so a
            # single run leaves the installation completely migrated.
            from app.backfill import backfill_derived_columns

            derived = backfill_derived_columns(db)

    print(f"minutes versions to rewrite : {changed_versions}")
    print(f"action items to rewrite     : {changed_actions}")
    print(f"meetings whose index changes: {len(touched_meetings)}")
    if args.apply:
        print(f"derived columns filled in    : {derived}")
    if not args.apply:
        print("\ndry run -- pass --apply to write the changes")
    else:
        print("\nwritten")


if __name__ == "__main__":
    main()
