"""The "Event day" numbers of older files, carried over.

Until format 8 a usual task could have, besides its number for each weekday,
an "Event day" number (``headcount["event"]``): on the days of any event, at
least that many. A day's kind could also be chosen by hand ("Usual day",
"Event day": ``Month.day_types``), and an event said which kind its days were
(``Event.day_type``). Now a usual task says Monday to Sunday, and an event
says its own number for a usual task (``Event.needs``; its type remembers it
for new events, ``EventType.needs``). The numbers already typed are carried
over here, so that a rota already made keeps exactly the same needs:

- in a month: each event that does not name the task yet gets the task's
  "Event day" number when it is above the task's weekday number on at least
  one of the event's days (all of them, also those in the month before or
  after, so that the two copies of an event over two months say the same);
  a task of an event has its numbers raised to it; then every day whose need
  would still differ from the old one (a weekday number above the "Event
  day" one, a day set by hand, two events on one day…) gets its old number
  as a number typed for that day (``Month.demand_overrides``);
- in the typical month: each event type that does not name the task gets the
  number when it is above at least one of the task's weekday numbers; the
  tasks of event types have their numbers raised to it;
- in a saved task template: the numbers are dropped (events take theirs from
  their type).

It runs where the records are built (``Month.from_dict``, ``Catalog.from_dict``,
``ConfigTemplate.from_dict``), only when a document still has the old keys,
on a copy. Documents travel between computers and are compared by their
content (``sync.content_hash``): a document is never rewritten because it was
read, only when someone really saves a change. Two computers reading the same
document build the same record; no id is made.

The old rule is copied here, privately, as the program of formats 7 and 8 had it, so
that later changes to ``demand.py`` never change what an old file meant.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import demand
from .model import DEFAULT_HEADCOUNT, WEEKDAY_KEYS, Catalog, ConfigTemplate, Event, Marker, Month, Task, weekday_key

_NORMAL = "normal"   # the old kind of an ordinary day
_EVENT = "event"     # the old kind of an event's days, and the key of the "Event day" number
_KEPT = frozenset((*WEEKDAY_KEYS, DEFAULT_HEADCOUNT))


# ---- Is a document still in the older form? --------------------------------

def _old_keys(headcount: Any) -> bool:
    return isinstance(headcount, dict) and any(key not in _KEPT for key in headcount)


def tasks_are_old(tasks: Any) -> bool:
    """Has any of these tasks (as stored) a number for a kind of day ("event")?"""
    return isinstance(tasks, list) and any(isinstance(t, dict) and _old_keys(t.get("headcount")) for t in tasks)


def month_is_old(document: Any) -> bool:
    """Does this stored month need carrying over: a task with an "Event day"
    number, a kind of day chosen by hand, or an event whose days were not
    "event" days? (Every event of those formats says ``"day_type": "event"``,
    which alone changes nothing.)"""
    if not isinstance(document, dict):
        return False
    events = document.get("events")
    return (tasks_are_old(document.get("tasks")) or bool(document.get("day_types"))
            or (isinstance(events, list) and any(isinstance(e, dict) and e.get("day_type", _EVENT) != _EVENT
                                                 for e in events)))


def catalog_is_old(document: Any) -> bool:
    """Does the stored typical month have a task (its own or an event type's) with an "Event day" number?"""
    if not isinstance(document, dict):
        return False
    types = document.get("event_types")
    return tasks_are_old(document.get("tasks")) or (
        isinstance(types, list) and any(isinstance(t, dict) and tasks_are_old(t.get("tasks")) for t in types))


# ---- The old rule (formats 7 and 8), as it was ----------------------------------

def _numbers(counts: Dict[str, int]) -> List[int]:
    """A task's number for each weekday (from its ``headcount``), Monday first."""
    return [counts.get(key, counts.get(DEFAULT_HEADCOUNT, 0)) for key in WEEKDAY_KEYS]


def _weekday_number(task: Task, iso: str) -> int:
    counts = task.headcount
    return counts.get(weekday_key(iso), counts.get(DEFAULT_HEADCOUNT, 0))


def _old_kind(month: Month, by_hand: Dict[str, str], kinds: Sequence[str], iso: str) -> str:
    """The old ``Month.day_type``: set by hand, else the kind of the first event covering the day."""
    chosen = by_hand.get(iso)
    if chosen is not None:
        return chosen
    for event, kind in zip(month.events, kinds):
        if event.covers(iso):
            return kind
    return _NORMAL


def _old_event_need(task: Task, iso: str, events: Iterable[Event]) -> Optional[int]:
    found: Optional[int] = None
    for event in events:
        if event.covers(iso):
            count = demand.event_needs(event).get(task.id)
            if count is not None and (found is None or count > found):
                found = count
    return found


def _old_rule(task: Task, iso: str, kind: str, events: Sequence[Event]) -> int:
    if task.archived or (task.only_dates and iso not in task.only_dates):
        return 0
    if task.event_id is not None:
        event = next((e for e in events if e.id == task.event_id), None)
        if event is None or iso not in event.task_dates(task.event_days):
            return 0
    else:
        found = _old_event_need(task, iso, events)
        if found is not None:
            return found
    usual = _weekday_number(task, iso)
    if kind != _NORMAL:
        return max(usual, task.headcount.get(kind, 0))
    return usual


def _old_closure(month: Month, task: Task, iso: str) -> Optional[Marker]:
    for marker in month.markers:
        if marker.kind != "closed" or not marker.covers(iso) or task.id in marker.keep_task_ids:
            continue
        if not marker.area_ids or task.area_id in marker.area_ids:
            return marker
    return None


def _old_required(month: Month, by_hand: Dict[str, str], kinds: Sequence[str]) -> Dict[Tuple[str, str], int]:
    """What ``demand.required`` gave for this month until format 8."""
    needs: Dict[Tuple[str, str], int] = {}
    archived_areas = {a.id for a in month.areas if a.archived}
    for task in month.tasks:
        if task.area_id in archived_areas:
            continue
        overrides = month.demand_overrides.get(task.id, {})
        for iso in month.dates():
            if iso in overrides:
                count = overrides[iso]
            elif _old_closure(month, task, iso) is not None:
                count = 0
            else:
                count = _old_rule(task, iso, _old_kind(month, by_hand, kinds, iso), month.events)
            if count > 0:
                needs[(task.id, iso)] = count
    return needs


# ---- Carrying over ----------------------------------------------------------

def _raised(headcount: Dict[str, int], number: int) -> Dict[str, int]:
    """A task's numbers, each at least ``number``: one number for every day when they are all the same."""
    counts = [max(count, number) for count in _numbers(headcount)]
    if len(set(counts)) == 1:
        return {DEFAULT_HEADCOUNT: counts[0]}
    return dict(zip(WEEKDAY_KEYS, counts))


def _drop_old_keys(tasks: Iterable[Task]) -> None:
    for task in tasks:
        if _old_keys(task.headcount):
            task.headcount = {key: value for key, value in task.headcount.items() if key in _KEPT}


def _names(item: Any, task_id: str) -> bool:
    """Does the event (or event type) already say a number for this task? A
    ``needs`` that is not a mapping cannot be given one (refused elsewhere)."""
    return not isinstance(item.needs, dict) or task_id in item.needs


def carry_over_month(month: Month, document: Dict[str, Any]) -> Month:
    """Carry over the "Event day" numbers of a month read from an older file.

    ``month`` was built from a copy of ``document`` (the stored month, which
    holds the old keys and is only read here); it is changed in place and
    returned. Afterwards ``demand.required(month)`` gives, task by task and
    day by day, what the old program needed.
    """
    by_hand = document.get("day_types")
    # A kind is a word ("normal", "event"); anything else in a damaged file is not a kind.
    by_hand = {iso: kind for iso, kind in by_hand.items() if isinstance(kind, str)} if isinstance(by_hand, dict) else {}
    events = document.get("events") if isinstance(document.get("events"), list) else []
    # The kind of each event's days, in the order of month.events (built from the same list).
    kinds = [e.get("day_type", _EVENT) if isinstance(e, dict) and isinstance(e.get("day_type", _EVENT), str) else _EVENT
             for e in events]
    before = _old_required(month, by_hand, kinds)

    for task in month.tasks:
        if task.event_id is None:
            for event, kind in zip(month.events, kinds):
                number = task.headcount.get(kind, 0) if kind != _NORMAL else 0
                if number > 0 and not _names(event, task.id) and any(
                        number > _weekday_number(task, iso) for iso in event.dates()):
                    event.needs[task.id] = number
        else:
            # Needed only on its event's days: its numbers are raised to what those days asked.
            kind = next((k for e, k in zip(month.events, kinds) if e.id == task.event_id), _NORMAL)
            number = task.headcount.get(kind, 0) if kind != _NORMAL else 0
            if number > 0:
                task.headcount = _raised(task.headcount, number)
    _drop_old_keys(month.tasks)

    # Whatever still differs keeps its old number, as if typed for that day.
    after = demand.required(month)
    for task in month.tasks:
        for iso in month.dates():
            old, new = before.get((task.id, iso), 0), after.get((task.id, iso), 0)
            if old != new:
                month.demand_overrides.setdefault(task.id, {})[iso] = old
    return month


def carry_over_catalog(catalog: Catalog) -> Catalog:
    """Carry over the "Event day" numbers of a typical month read from an older
    file (``catalog`` was built from a copy of it; changed in place and returned)."""
    for task in catalog.tasks:
        number = task.headcount.get(_EVENT, 0)
        if task.event_id is None and number > 0 and number > min(_numbers(task.headcount)):
            for event_type in catalog.event_types:
                if not _names(event_type, task.id):
                    event_type.needs[task.id] = number
    _drop_old_keys(catalog.tasks)
    for event_type in catalog.event_types:
        for task in event_type.tasks:
            number = task.headcount.get(_EVENT, 0)
            if number > 0:
                task.headcount = _raised(task.headcount, number)
        _drop_old_keys(event_type.tasks)
    return catalog


def carry_over_template(template: ConfigTemplate) -> ConfigTemplate:
    """A task template read from an older file: its "Event day" numbers are
    dropped (events take theirs from their type). Changed in place and returned."""
    _drop_old_keys(template.tasks)
    return template

