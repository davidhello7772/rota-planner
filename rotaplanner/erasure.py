"""Deleting someone for good: their card, and every trace of them in the data.

The right to erasure. Only someone already removed from the list is deleted
(``App.erase_person`` checks it). What goes:

- their card (``Person``, with the fingerprint of their e-mail address);
- their regular-week places (``Catalog.regulars``);
- in every month: their availability reply (with its comment), who was
  e-mailed which version, and their places on the rota. A place of a day
  already past stays filled, by a guest called "Former resident" (the rota of
  a past month must still add up; a guest counts for nobody's hours, and
  nothing is checked again); a place from today on becomes open, since nobody
  will come. The note on such a place goes too: it was about them;
- in the versions handed out, every place that shows their name (with or
  without its note, as ``exporters.versions.place_label`` writes it), and
  every place they held that shows a name nobody on the list has (a name
  they had before being renamed), shows "Former resident" instead.

The same is done on the records (``erase``) and on the stored documents
(``scrub_document``), for the backups and the safety copies, which are kept as
they were written. Several people can be deleted at once. Pure: no I/O.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Set

from .model import Catalog, Month, Person, slot_key

Json = Dict[str, Any]

FORMER = "Former resident"
"""How a deleted person's past places are shown, on the screen and on paper."""


def names_of(people: Iterable[Person], ids: Iterable[str]) -> Set[str]:
    """The names on the rota of these people (the words their places show)."""
    wanted = set(ids)
    return {p.name for p in people if p.id in wanted and p.name}


def shows(label: str, names: Iterable[str]) -> bool:
    """Does a place as handed out (``place_label``: "Ana B." or "Ana B. (arrives at 10)")
    show one of these names?"""
    for name in names:
        if name and (label == name or (label.startswith(f"{name} (") and label.endswith(")"))):
            return True
    return False


# --------------------------------------------------------------------------
# The records
# --------------------------------------------------------------------------


def erase(people: List[Person], catalog: Catalog, months: Iterable[Month], ids: Iterable[str],
          today: date) -> List[str]:
    """Delete these people everywhere in the records given, in place: ``people``
    loses them, the catalog their regulars, each month what is said above.
    Returns the ids of the months that changed."""
    ids = set(ids)
    names = names_of(people, ids)
    people[:] = [p for p in people if p.id not in ids]
    kept = {p.name for p in people}
    catalog.regulars = [r for r in catalog.regulars if r.person_id not in ids]
    return [month.id for month in months if erase_from_month(month, ids, names, kept, today)]


def erase_from_month(month: Month, ids: Set[str], names: Set[str], kept: Set[str], today: date) -> bool:
    """Delete these people from one month. ``kept``: the names of those still on
    the list. Says whether anything changed."""
    held = {slot_key(a.task_id, a.date, a.position) for a in month.assignments if a.person_id in ids}
    changed = False
    for assignment in list(month.assignments):
        if assignment.person_id and assignment.person_id in ids:
            if assignment.date >= today.isoformat():
                month.assignments.remove(assignment)  # nobody will come: the place is open
            else:
                assignment.person_id, assignment.guest, assignment.guest_kind = "", FORMER, ""
                assignment.note, assignment.forced_reason = "", None
            changed = True
    for table in (month.availability, month.mailed):
        for person_id in ids & set(table):
            del table[person_id]
            changed = True
    for version in month.versions:
        for key, label in version.places.items():
            if _theirs(key, label, names, held, kept):
                version.places[key] = FORMER
                changed = True
    return changed


def _theirs(key: str, label: Any, names: Set[str], held: Set[str], kept: Optional[Set[str]]) -> bool:
    """Does a place of a version show one of the people deleted? By their name, or,
    at a place they held, by a name nobody on the list has (an earlier name of theirs)."""
    if not isinstance(label, str) or not label or label == FORMER:
        return False
    if shows(label, names):
        return True
    return kept is not None and key in held and not shows(label, kept)


# --------------------------------------------------------------------------
# The stored documents (backups, safety copies, files taken from another computer)
# --------------------------------------------------------------------------


def scrub_document(name: str, document: Any, ids: Iterable[str], names: Iterable[str], today: date,
                   kept: Optional[Iterable[str]] = None) -> bool:
    """Delete these people from a stored document, in place, as ``erase`` does on
    the records. ``name`` is the document's place in the data folder:
    ``people.json``, ``catalog.json`` or ``months/<id>.json``; any other is left
    alone. ``kept``: the names of those still on the list, when known (an earlier
    name of theirs is then recognised too). Says whether anything changed."""
    if not isinstance(document, dict):
        return False
    ids, names = set(ids), set(names)
    kept = set(kept) if kept is not None else None
    if name == "people.json":
        return _drop_items(document, "people", lambda item: item.get("id") in ids)
    if name == "catalog.json":
        return _drop_items(document, "regulars", lambda item: item.get("person_id") in ids)
    if name.startswith("months/"):
        return scrub_month(document, ids, names, today, kept)
    return False


def scrub_month(document: Json, ids: Set[str], names: Set[str], today: date, kept: Optional[Set[str]] = None) -> bool:
    """``erase_from_month`` on a stored month."""
    changed = False
    held = set()
    assignments = document.get("assignments")
    for item in _items(document, "assignments"):
        if item.get("person_id") and item.get("person_id") in ids:
            held.add(f"{item.get('task_id')}|{item.get('date')}|{item.get('position')}")
            if str(item.get("date") or "") >= today.isoformat():
                assignments.remove(item)  # nobody will come: the place is open
            else:
                item.update(person_id="", guest=FORMER, guest_kind="", note="", forced_reason=None)
            changed = True
    for key in ("availability", "mailed"):
        table = document.get(key)
        if isinstance(table, dict):
            for person_id in ids & set(table):
                del table[person_id]
                changed = True
    for version in _items(document, "versions"):
        places = version.get("places")
        if not isinstance(places, dict):
            continue
        for key, label in places.items():
            if _theirs(key, label, names, held, kept):
                places[key] = FORMER
                changed = True
    return changed


def _items(document: Json, key: str) -> List[Json]:
    found = document.get(key)
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def _drop_items(document: Json, key: str, gone: Any) -> bool:
    found = document.get(key)
    if not isinstance(found, list):
        return False
    kept = [item for item in found if not (isinstance(item, dict) and gone(item))]
    if len(kept) == len(found):
        return False
    document[key] = kept
    return True
