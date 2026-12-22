"""How long past months are kept (the retention period of the data protection assessment).

``Settings.keep_past_months`` (14 by default; empty: keep everything) says for how
many months a month's rota is kept once it has ended. A month is deleted when it
ended more than that many months ago: with 14, October 2025 (ended on 31 October
2025) is kept until 31 December 2026 and deleted from 1 January 2027. In months
counted from January of year 0: a month is gone once ``month + keep < today's month``.

The month before the current one always stays (the rules look into the days of
the months next door, ``App._around``): the smallest period is 2.

Nothing is deleted while the newest month saved is long past (``up_to_date``): the
clock of the computer is wrong, or an old copy was just brought back.

Then the people removed from the list at least ``GRACE_DAYS`` ago (so that a mistake
can be put right) who appear in none of the months kept (no place, no availability
reply, not e-mailed) and have no place in the regular week are deleted for good
(``erasure.py``). Which ones depends on the data and the day only, so two computers
that apply the rule to the same data delete the same people.

Pure: no I/O. ``App.apply_retention`` does the deleting.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from typing import Any, Iterable, List, Optional, Set

from .model import Catalog, Month, Person

LEAST, MOST = 2, 120
"""The periods the coordinator may choose, in months."""

GRACE_DAYS = 30
"""Someone removed from the list is kept at least this long, whatever the months say."""

MONTH_ID = re.compile(r"^([0-9]{4})-(0[1-9]|1[0-2])\Z")


def period(value: Any) -> Optional[int]:
    """The period a stored setting gives, in months; ``None`` keeps everything.
    So does anything that is not a whole number from ``LEAST`` to ``MOST`` (a file
    edited by hand): nothing is deleted on a guess."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return int(value) if LEAST <= value <= MOST else None


def _index(month_id: str) -> Optional[int]:
    match = MONTH_ID.match(month_id)
    return int(match.group(1)) * 12 + int(match.group(2)) - 1 if match else None


def expired(month_ids: Iterable[str], today: date, keep: Any) -> List[str]:
    """The months, among these, that ended more than ``keep`` months before ``today``."""
    months = period(keep)
    if months is None:
        return []
    now = today.year * 12 + today.month - 1
    return sorted(m for m in set(month_ids) if _index(m) is not None and _index(m) + months < now)


def up_to_date(month_ids: Iterable[str], today: date) -> bool:
    """Is the newest of the months saved recent enough to trust today's date? When it is
    long past, the computer's clock may be wrong, or an old copy was brought back:
    nothing is deleted then. So the newest month is itself never deleted."""
    known = [i for i in map(_index, month_ids) if i is not None]
    return bool(known) and max(known) >= today.year * 12 + today.month - 1 - LEAST


def mark_removed(people: Iterable[Person], today: date) -> None:
    """Note the day someone was removed from the list; forget it when they are back."""
    for person in people:
        if not person.archived:
            person.removed_on = ""
        elif not person.removed_on:
            person.removed_on = today.isoformat()


def _long_removed(person: Person, today: date) -> bool:
    try:
        removed = date.fromisoformat(person.removed_on)
    except (TypeError, ValueError):  # not noted yet: they stay (``mark_removed`` notes it at the next change)
        return False
    return person.archived and removed + timedelta(days=GRACE_DAYS) <= today


def mentioned(month: Month) -> Set[str]:
    """The people a month names by their id: a place, an availability reply, a schedule e-mailed."""
    return ({a.person_id for a in month.assignments if a.person_id}
            | set(month.availability) | set(month.mailed))


def orphans(people: Iterable[Person], catalog: Catalog, kept: Iterable[Month], today: date) -> List[str]:
    """The ids of the people removed from the list some time ago who appear in none of the months
    kept and have no place in the regular week: nothing kept needs them any more."""
    needed = {r.person_id for r in catalog.regulars}
    for month in kept:
        needed |= mentioned(month)
    return sorted(p.id for p in people if _long_removed(p, today) and p.id not in needed)


def title(month_id: str) -> str:
    """"September 2025"."""
    year, number = month_id.split("-")
    return f"{calendar.month_name[int(number)]} {year}"


def listed(words: List[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1] if words else ""


def warning(months: List[str], people: int) -> str:
    """What a shorter period would delete at once, asked before it is saved."""
    what = []
    if months:
        what.append(f"the {'rota' if len(months) == 1 else 'rotas'} of {listed([title(m) for m in months])}")
    if people:
        who = "1 person" if people == 1 else f"{people} people"
        what.append(f"{who} removed from the list, on none of the rotas kept")
    return f"Saving deletes for good {listed(what)}. This cannot be undone."


def note(months: List[str], people: int, keep: Any) -> str:
    """What was deleted, in one line for the screen ("" when nothing was)."""
    parts = []
    if months:
        parts.append(f"Rotas older than {period(keep)} months deleted: {listed([title(m) for m in months])}.")
    if people:
        who = "1 person" if people == 1 else f"{people} people"
        parts.append(f"{who} removed from the list, on none of the rotas kept, deleted for good.")
    return " ".join(parts)
