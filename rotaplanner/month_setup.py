"""Preparing a month: creating it, its events, closures and notes, and how it
compares with the hours people can give.

The common case must be quick: next month is like this month. ``new_month``
copies the previous month's areas and tasks and applies the regular week, so
one click gives a month ready for availability and fine-tuning.
"""

from __future__ import annotations

import copy
import math
from collections import defaultdict
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import demand, editing
from .editing import TaskConfig
from .model import (
    DEFAULT_HEADCOUNT,
    WEEKDAY_KEYS,
    Assignment,
    Catalog,
    Event,
    EventType,
    Marker,
    Month,
    Person,
    Settings,
    Task,
    new_id,
    parse_date,
    week_start,
)
from .months import apply_regulars, compact_days
from .schedule import Schedule

Json = Dict[str, Any]
MARKER_KINDS = {"closed": "Closed", "offrota": "Off-rota event", "note": "Note"}
NEARLY_ALL = 0.9  # needing more than this share of what people can give is worth a warning


def next_month_after(year: int, month: int) -> tuple:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def new_month(
    catalog: Catalog,
    source: TaskConfig,
    year: int,
    month_number: int,
    people: Iterable[Person],
    settings: Settings,
    around: Iterable[Month] = (),
) -> Month:
    """A new month with the areas and tasks of ``source``, regular week applied.

    Tasks that only existed on particular days of the source month, or for
    one of its events, are left behind: they belonged to that month.
    ``around``: the existing months next door, which the rules look into.
    """
    month = Month(
        id=Month.make_id(year, month_number),
        year=year,
        month=month_number,
        areas=copy.deepcopy(source.areas),
        tasks=[copy.deepcopy(t) for t in source.tasks if not t.only_dates and t.event_id is None],
    )
    apply_regulars(month, catalog, people, settings, around)
    return month


# --------------------------------------------------------------------------
# Events, closures and notes
# --------------------------------------------------------------------------


MAX_SPAN_DAYS = 62
"""Events and closures may run into the next month, but not on and on."""


def _dates(month: Month, data: Json) -> tuple:
    try:
        start = parse_date(str(data.get("start"))).isoformat()
        end = parse_date(str(data.get("end") or data.get("start"))).isoformat()
    except ValueError:
        raise ValueError("Choose the first and last day.") from None
    if end < start:
        raise ValueError("The last day is before the first day.")
    if (parse_date(end) - parse_date(start)).days > MAX_SPAN_DAYS:
        raise ValueError("An event or a closure can last two months at most.")
    dates = month.dates()
    if end < dates[0] or start > dates[-1]:
        raise ValueError(f"These days are not in {month.title()}.")
    return start, end


def _label(data: Json, key: str, what: str) -> str:
    text = " ".join(str(data.get(key) or "").split())[:120]
    if not text:
        raise ValueError(f"Give the {what} a name.")
    return text


def save_event(month: Month, data: Json) -> Event:
    """Add or change an event."""
    name = _label(data, "name", "event")
    start, end = _dates(month, data)
    event = next((e for e in month.events if e.id == data.get("id")), None)
    created = event is None
    days_before = [] if created else event.dates()
    if event is None:
        event = Event(id=new_id("event"), name=name, start=start, end=end)
        month.events.append(event)
    event.name, event.start, event.end = name, start, end
    event.big = bool(data.get("big", False))
    if "type_id" in data:
        event.type_id = str(data["type_id"]) if data["type_id"] else None
    if "tasks_on_main_rota" in data:
        event.tasks_on_main_rota = bool(data["tasks_on_main_rota"])
    elif created:
        event.tasks_on_main_rota = not event.big
    month.events.sort(key=lambda e: (e.start, e.end))
    if demand.event_needs(event) and days_before != event.dates():
        # The days it leaves or takes need another number of its usual tasks.
        settle_places(month, demand.event_needs(event), set(days_before) | set(event.dates()))
    return event


def delete_event(month: Month, event_id: str) -> bool:
    """Remove an event, with its own tasks and whoever was placed on them. Its
    days go back to the usual numbers of the usual tasks it named."""
    gone = [e for e in month.events if e.id == event_id]
    month.events = [e for e in month.events if e.id != event_id]
    drop_tasks(month, {t.id for t in event_tasks(month, event_id)})
    for event in gone:
        if demand.event_needs(event):
            settle_places(month, demand.event_needs(event), event.dates())
    return bool(gone)


# --------------------------------------------------------------------------
# Tasks of one event (hot chocolate on the first day of a retreat, a
# festival's registration desk…). They are needed only on the event's days,
# and can stay off the printed monthly rota. An event type (Retreat,
# Festival…) keeps the usual ones, so an event of that type gets them at once.
# --------------------------------------------------------------------------


def event_tasks(month: Month, event_id: str) -> List[Task]:
    return [t for t in month.tasks if t.event_id == event_id]


def drop_tasks(month: Month, task_ids: Set[str]) -> None:
    """Remove tasks from a month, with everything that refers to them."""
    if not task_ids:
        return
    month.tasks = [t for t in month.tasks if t.id not in task_ids]
    forget_tasks(month, task_ids)


def forget_tasks(month: Month, task_ids: Set[str]) -> None:
    """Forget what refers to these tasks in a month (they stay, archived, or are
    removed by ``drop_tasks``): whoever was placed on them, their highlights,
    their numbers and times typed for one day."""
    month.assignments = [a for a in month.assignments if a.task_id not in task_ids]
    month.wanted = [key for key in month.wanted if key.split("|")[0] not in task_ids]
    month.demand_overrides = {t: days for t, days in month.demand_overrides.items() if t not in task_ids}
    month.time_changes = {key: c for key, c in month.time_changes.items() if key.split("|")[0] not in task_ids}


def _event(month: Month, event_id: Any) -> Event:
    event = next((e for e in month.events if e.id == event_id), None)
    if event is None:
        raise ValueError("Unknown event.")
    return event


def save_event_task(month: Month, catalog: Catalog, data: Json) -> List[Task]:
    """Add or change a task of one event, in one time or several (see
    ``editing.save_event_task``). A time taken away goes with whoever was
    placed on it, its highlights and its one-day changes. Returns the pieces."""
    event = _event(month, data.get("event_id"))
    existing = next((t for t in month.tasks if t.id == data.get("id")), None)
    if existing is not None and existing.event_id != event.id:
        raise ValueError("Unknown task.")
    before = {t.id for t in editing.task_group(month.tasks, existing.id)} if existing else set()
    pieces = editing.save_event_task(month, catalog, data)
    for task in pieces:
        task.event_id = event.id
    drop_tasks(month, before - {t.id for t in pieces})
    return pieces


def delete_event_task(month: Month, task_id: str) -> bool:
    """Remove a task of an event, all its times."""
    task = next((t for t in month.tasks if t.id == task_id and t.event_id), None)
    if task is None:
        return False
    drop_tasks(month, {t.id for t in editing.task_group(month.tasks, task.id)})
    return True


def _fresh_groups() -> Callable[[Optional[str]], Optional[str]]:
    """Copies of tasks in several times get a new shared id per task copied, so
    that two copies (two events of one type) are never one task."""
    ids: Dict[str, str] = {}
    return lambda piece_of: None if piece_of is None else ids.setdefault(piece_of, new_id("pieces"))


def add_type_tasks(month: Month, event_id: str, event_type: EventType, areas: Sequence[Any] = ()) -> Tuple[int, int]:
    """Give an event the tasks of an event type (those it does not have yet, by name).

    A task whose area this month does not have brings that area from ``areas``
    (the typical month's), as for an event over two months; one whose area
    exists nowhere is left out. A task in several times comes with all of them,
    as a task of its own (``piece_of`` is new), and counts once.
    Returns ``(added, left_out)``.
    """
    event = _event(month, event_id)
    have = [t.name for t in event_tasks(month, event.id)]
    known = {a.id for a in month.areas}
    added = left_out = 0
    fresh, counted = _fresh_groups(), set()

    def first_of_its_task(model: Task) -> bool:
        if model.piece_of is None:
            return True
        if model.piece_of in counted:
            return False
        counted.add(model.piece_of)
        return True

    for model in event_type.tasks:
        if any(_same_name(model.name, name) for name in have):
            continue
        if model.area_id not in known:
            area = next((a for a in areas if a.id == model.area_id), None)
            if area is None:
                left_out += first_of_its_task(model)
                continue
            area = copy.deepcopy(area)
            area.archived = False  # the event needs it, even if the typical month no longer uses it
            month.areas.append(area)
            known.add(area.id)
        else:
            _bring_back(month, model.area_id)
        task = copy.deepcopy(model)
        task.id, task.event_id, task.piece_of = new_id("task"), event.id, fresh(model.piece_of)
        month.tasks.append(task)
        added += first_of_its_task(model)
    month.tasks[:] = editing.keep_pieces_together(month.tasks)
    return added, left_out


def _bring_back(month: Month, area_id: str) -> None:
    """An area archived in the month that no task uses any more (as a month made from
    the typical month gets its archived areas) comes back for an event's task that
    needs it: otherwise that task would need nobody. One that still holds tasks stays
    archived (bringing it back would bring them back too)."""
    area = next((a for a in month.areas if a.id == area_id), None)
    if area is not None and area.archived and not any(t.area_id == area_id and not t.archived for t in month.tasks):
        area.archived = False


# --------------------------------------------------------------------------
# Usual tasks during an event: "during Winter festival, Lunch cook needs 4
# people a day" (``Event.needs``; 0: not needed). The event's type remembers
# such numbers for the next events of the type (``EventType.needs``).
# --------------------------------------------------------------------------


def settle_places(month: Month, task_ids: Iterable[str], dates: Iterable[str]) -> Tuple[int, int]:
    """After the need of these tasks changed on these days (of this month only):
    people move down into the places left, then regular-week placements beyond
    the need are taken off; people placed by hand stay, beyond the number
    (flagged on the rota), as when a task's number is lowered.
    Returns ``(taken_off, still_beyond)``."""
    wanted = set(dates)
    days = [iso for iso in month.dates() if iso in wanted]
    known = {t.id for t in month.tasks}
    tasks = [t for t in dict.fromkeys(task_ids) if t in known]
    if not days or not tasks:
        return 0, 0
    for task_id in tasks:
        compact_days(month, task_id, days)
    taken_off = drop_unneeded_regulars(month, tasks, days)
    needed = demand.required(month)
    beyond = sum(1 for a in month.assignments
                 if a.task_id in tasks and a.date in wanted and a.position >= needed.get((a.task_id, a.date), 0))
    return taken_off, beyond


def set_event_need(month: Month, event_id: Any, task_id: Any, people: Any) -> Json:
    """During an event, a usual task needs ``people`` a day (0: not needed), on
    every day of the event; None or "" goes back to the task's usual number
    (any id can be removed, a task gone since too). The event's days in this
    month are settled (``settle_places``).

    Returns ``{"changed", "people", "taken_off", "beyond"}``; nothing changes
    when the event already says so.
    """
    event = _event(month, event_id)
    count = editing.event_need_number(people)
    unchanged = {"changed": False, "people": count, "taken_off": 0, "beyond": 0}
    if count is None:
        if str(task_id) not in event.needs:
            return unchanged
        del event.needs[str(task_id)]
    else:
        if editing.live_usual_task(month, task_id) is None:
            raise ValueError("Unknown task.")
        if event.needs.get(task_id) == count:
            return unchanged
        event.needs[task_id] = count
    taken_off, beyond = settle_places(month, [str(task_id)], event.dates())
    return {"changed": True, "people": count, "taken_off": taken_off, "beyond": beyond}


def add_type_needs(month: Month, event_id: str, event_type: EventType) -> Tuple[int, int, int]:
    """Give an event the numbers its type has for usual tasks, those it does not
    say yet. A number for a task this month does not have (or no longer uses)
    is left out. Returns ``(added, left_out, taken_off)``."""
    event = _event(month, event_id)
    added: List[str] = []
    left_out = 0
    for task_id, count in demand.event_needs(event_type).items():
        if task_id in event.needs:
            continue
        if editing.live_usual_task(month, task_id) is None:
            left_out += 1
            continue
        event.needs[task_id] = count
        added.append(task_id)
    taken_off = settle_places(month, added, event.dates())[0] if added else 0
    return len(added), left_out, taken_off


def _need_words(count: int) -> str:
    """ "4 people", "not needed"."""
    return "not needed" if count == 0 else demand.people_text(count)


def need_origin(event: Event, event_type: Optional[EventType], task_id: str) -> Json:
    """Where an event's number for a usual task comes from, in words for the screens:
    ``{"kind": "same" | "differs" | "event" | "type_only", "text": ...}``.

    "same": its type says the same number; "differs": its type says another (new
    events of the type get that one); "event": only this event says it (no type,
    or the type says nothing); "type_only": the type has a number the event does not.
    """
    mine = demand.event_needs(event).get(task_id)
    theirs = demand.event_needs(event_type).get(task_id) if event_type is not None else None
    if theirs is None:
        return {"kind": "event", "text": f"Only for {event.name}"}
    quoted = f"“{event_type.name}”"
    if mine == theirs:
        return {"kind": "same", "text": f"As every {quoted}"}
    text = f"Not needed in every new {quoted}" if theirs == 0 else f"Every new {quoted} gets {theirs}"
    return {"kind": "differs" if mine is not None else "type_only", "text": text}


def usually_text(month: Month, task: Task, event: Event) -> str:
    """What a usual task needs on the days of ``event`` in this month when the event
    says no number for it ("Back to usual"): its weekday number, or another
    event's number; "2", "2–3" or "none". Closures and numbers typed for one
    day aside."""
    silent = copy.copy(event)
    silent.needs = {}
    events = [silent if e.id == event.id else e for e in month.events]
    in_month = set(month.dates())
    counts = [demand.rule_headcount(task, iso, events) for iso in event.dates() if iso in in_month]
    return demand.range_text(counts) if any(counts) else "none"


def need_text(count: int, usually: str) -> str:
    """ "4 people (usually 2)", "not needed (usually 2)"."""
    return f"{_need_words(count)} (usually {usually})"


def during_events(task: Task, items: Sequence[Any], typical: bool = False) -> Json:
    """What the events of a month (``items``), or the event types (``typical``),
    say for a usual task, as its form and its card show it (every word made here):

    ``{"title": "During events:", "items": [{"kind": "event", "id": …, "text":
    "Weekend retreat: 2 people"}…], "hint": …, "card": "Only during events" or None}``.
    ``items`` is empty, and ``hint`` says where an event can give a number, when
    none names the task. ``card``: a task with no number on any weekday that one
    of them needs."""
    rows = []
    for item in items:
        count = demand.event_needs(item).get(task.id)
        if count is not None:
            rows.append((item, count))
    weekdays = [task.headcount.get(key, task.headcount.get(DEFAULT_HEADCOUNT, 0)) for key in WEEKDAY_KEYS]
    if typical:
        title = "During new events:"
        hint = ("Events already planned keep their own numbers." if rows else
                "An event type can say its own number for this task, given to every new event of the type: "
                "Tasks & Areas › Typical month › the type › “+ A usual task…”.")
    else:
        title = "During events:"
        hint = None if rows else ("During an event, the event can say its own number for this task: "
                                  "Tasks & Areas › the event › “+ A usual task…”.")
    return {
        "title": title,
        "items": [{"kind": "type" if typical else "event", "id": item.id, "text": f"{item.name}: {_need_words(count)}"}
                  for item, count in rows],
        "hint": hint,
        "card": "Only during events" if not any(weekdays) and any(count > 0 for _, count in rows) else None,
    }


def from_type(task: Task, event_type: Optional[EventType]) -> bool:
    """Whether a task of an event is one of its type's (by name), not only that event's."""
    return event_type is not None and any(_same_name(task.name, model.name) for model in event_type.tasks)


def times_text(pieces: Sequence[Task]) -> str:
    """The times of a task with their people: "14:00–17:00 (2) · 17:00–19:00 (1)"."""
    return " · ".join(f"{t.time_text() or 'any time'} ({t.headcount.get('default', 1)})" for t in pieces)


def _shape(pieces: Sequence[Task]) -> List[Tuple[Any, ...]]:
    """What an event's task and its type's must share to be the same: everything
    set in the task form, piece by piece (not the ids)."""
    return [(t.area_id, t.skill_id, t.priority, t.event_days, t.on_month_rota, t.start, t.end, t.hours,
             t.headcount.get("default", 1)) for t in pieces]


# What the marks after the name of an event's task mean (see ``origin``), in the
# words of the legends: the Event view (Build) and an event's board (Tasks & Areas).
ORIGIN_LEGEND = {
    "type": "from its event type",
    "changed": "from its type, changed for this event",
    "event": "only for this event",
    "usual": "no mark: usual task",
}


def origin(month: Month, task: Task, event_types: Sequence[EventType]) -> Json:
    """Where a task of the month comes from, in words for the screens:
    ``{"kind": "usual" | "type" | "event", "changed": bool, "text": ...}``.

    "usual": one of the month's usual tasks (Tasks & Areas); "type": a task of an
    event that its event type has too (by name), ``changed`` when this event's copy
    is no longer the type's (another time, another number of people…: the event
    keeps its own copy when the type changes); "event": a task of that event only.
    """
    event = next((e for e in month.events if e.id == task.event_id), None) if task.event_id else None
    if event is None:
        return {"kind": "usual", "changed": False, "text": "Usual task of the month (Tasks & Areas)"}
    event_type = next((t for t in event_types if t.id == event.type_id), None)
    if not from_type(task, event_type):
        return {"kind": "event", "changed": False, "text": f"Only for {event.name}"}
    model = [t for t in event_type.tasks if _same_name(t.name, task.name)]
    own = editing.task_group(month.tasks, task.id)
    changed = _shape(own) != _shape(model)
    text = f"From the “{event_type.name}” type"
    if changed:
        text += f", changed for {event.name}. The type has: {times_text(model)}"
    return {"kind": "type", "changed": changed, "text": text}


def _same_name(a: str, b: str) -> bool:
    """Two tasks are the same for an event and its type when their names match, whatever the case."""
    return a.lower() == b.lower()


def shared_lines(tasks: Sequence[Task], needed: Callable[[Task], Iterable[str]],
                 same: Optional[Callable[[Task], Any]] = None) -> Dict[str, str]:
    """The same task of several events on one line: ``{task id: id of the task
    whose line it is drawn on}`` (its own id when it has a line of its own), for
    the tasks of one area in their order. Hot chocolate on the first day of each
    of two retreats is one line on the printed main rota and on the rota to fill,
    though each event owns its own copy.

    ``needed(task)``: the days (ISO) the task has places. Only tasks of events
    join (not an archived one), and only tasks of different events, with the same
    name (``_same_name``); a task with times never joins one without.
    A task cut into several times joins time by time, another cut task only (the
    same name and the same time); a task in one time joins another in one time,
    whatever its time (the screens write the other time in the day's box). A task
    joins the first line of its name where none of its days is taken yet, else
    the next one, else starts a line. ``same(task)``: anything else two tasks
    must share to join (on the printed main rota or not, for the screen).
    """
    def alike(a: Task, b: Task) -> bool:
        cut = a.piece_of is not None
        return (_same_name(a.name, b.name) and cut == (b.piece_of is not None)
                and (not cut or a.time_text() == b.time_text())
                and bool(a.time_text()) == bool(b.time_text())
                and (same is None or same(a) == same(b)))

    lines: List[Tuple[Task, Set[str], Set[str]]] = []  # the line's first task, its events, the days taken
    out: Dict[str, str] = {}
    for task in tasks:
        out[task.id] = task.id
        if task.event_id is None or task.archived:
            continue
        days = set(needed(task))
        line = next((line for line in lines
                     if alike(line[0], task) and task.event_id not in line[1] and not days & line[2]), None)
        if line is None:
            lines.append((task, {task.event_id}, days))
            continue
        line[1].add(task.event_id)
        line[2].update(days)
        out[task.id] = line[0].id
    return out


def type_from_event(month: Month, event_id: str, name: str, type_id: Optional[str] = None) -> EventType:
    """An event type whose tasks are those of this event."""
    name = " ".join(str(name or "").split())[:80]
    if not name:
        raise ValueError("Give the type of event a name.")
    event = _event(month, event_id)
    tasks, fresh = [], _fresh_groups()
    for original in event_tasks(month, event.id):
        task = copy.deepcopy(original)
        task.id, task.event_id, task.piece_of = new_id("task"), None, fresh(original.piece_of)
        tasks.append(task)
    # Its numbers for usual tasks, those of tasks in use this month (ids are the same everywhere).
    needs = {task_id: count for task_id, count in demand.event_needs(event).items()
             if editing.live_usual_task(month, task_id) is not None}
    if not tasks and not needs:
        raise ValueError("This event has no task of its own yet.")
    return EventType(id=type_id or new_id("type"), name=name, big=event.big,
                     tasks_on_main_rota=event.tasks_on_main_rota, tasks=tasks, needs=needs)


def keep_for_type(month: Month, catalog: Catalog, event_type: EventType, task_id: str,
                  name_before: Optional[str] = None) -> Json:
    """Give an event type one task of an event, as it is now in ``month`` (all its times):
    "Also for every new Retreat" in the task's form.

    The type's task of that name (or of ``name_before``, the name before a rename;
    any case) is replaced in its place by copies of the event's task (new ids, no
    event, a fresh ``piece_of`` when in several times); otherwise the copies go at
    the end. A type's tasks use the typical month's areas: an area the typical
    month does not have is copied there, archived (events of the type bring it back
    where they need it, see ``add_type_tasks``). Events already planned keep theirs.

    Returns ``{"replaced", "changed", "text"}``: nothing changes (and ``changed`` is
    False) when the type already has the task exactly so.
    """
    group = editing.task_group(month.tasks, task_id)
    if not group or group[0].event_id is None:
        raise ValueError("Unknown task.")
    names = [n for n in (group[0].name, name_before) if n]
    matching = [t for t in event_type.tasks if any(_same_name(t.name, n) for n in names)]
    replaced = bool(matching)
    area_id = group[0].area_id
    area = None
    if area_id not in {a.id for a in catalog.areas}:
        area = next((a for a in month.areas if a.id == area_id), None)
    quoted = f"“{event_type.name}”"
    if area is None and [t.name for t in matching] == [t.name for t in group] and _shape(matching) == _shape(group):
        return {"replaced": True, "changed": False, "text": f"The {quoted} type already has it this way"}
    if area is not None:
        area = copy.deepcopy(area)
        area.archived = True  # the typical month's usual tasks do not use it
        catalog.areas.append(area)
    fresh, copies = _fresh_groups(), []
    for original in group:
        task = copy.deepcopy(original)
        task.id, task.event_id, task.piece_of = new_id("task"), None, fresh(original.piece_of)
        copies.append(task)
    gone = {id(t) for t in matching}
    first = next((i for i, t in enumerate(event_type.tasks) if id(t) in gone), None)
    rest = [t for t in event_type.tasks if id(t) not in gone]
    at = len(rest) if first is None else sum(1 for t in event_type.tasks[:first] if id(t) not in gone)
    event_type.tasks[:] = editing.keep_pieces_together(rest[:at] + copies + rest[at:])
    text = f"The {quoted} type has it this way too" if replaced else f"Every new {quoted} will get it"
    return {"replaced": replaced, "changed": True, "text": text}


def save_marker(month: Month, data: Json) -> Marker:
    """Add or change a closure, an off-rota event or a note."""
    kind = data.get("kind")
    if kind not in MARKER_KINDS:
        raise ValueError("Choose what kind of day this is.")
    label = _label(data, "label", MARKER_KINDS[kind].lower())
    start, end = _dates(month, data)
    area_ids = {a.id for a in month.areas}
    task_ids = {t.id for t in month.tasks}
    marker = next((m for m in month.markers if m.id == data.get("id")), None)
    if marker is None:
        marker = Marker(id=new_id("marker"), kind=kind, label=label, start=start, end=end)
        month.markers.append(marker)
    marker.kind, marker.label, marker.start, marker.end = kind, label, start, end
    # Ids this month does not know may belong to the other month of a linked
    # closure: keep those the marker already had, so they are not lost.
    area_ids |= set(marker.area_ids)
    task_ids |= set(marker.keep_task_ids)
    marker.area_ids = [a for a in data.get("area_ids") or [] if a in area_ids]
    marker.keep_task_ids = [t for t in data.get("keep_task_ids") or [] if t in task_ids] if kind == "closed" else []
    month.markers.sort(key=lambda m: (m.start, m.end))
    if kind == "closed":
        drop_unneeded_regulars(month)
    return marker


def drop_unneeded_regulars(month: Month, task_ids: Optional[Iterable[str]] = None,
                           dates: Optional[Iterable[str]] = None) -> int:
    """Take off regular-week placements on shifts no longer needed (a closed day…),
    only on ``task_ids`` and ``dates`` when given.

    Placements made by hand stay, shown as "not required", so nothing the
    coordinator decided disappears silently.
    """
    needed = demand.required(month)
    tasks = None if task_ids is None else set(task_ids)
    days = None if dates is None else set(dates)
    unneeded = [a for a in month.assignments
                if a.source == "regular" and not a.locked and a.position >= needed.get((a.task_id, a.date), 0)
                and (tasks is None or a.task_id in tasks) and (days is None or a.date in days)]
    for assignment in unneeded:
        month.assignments.remove(assignment)
    return len(unneeded)


def delete_marker(month: Month, marker_id: str) -> bool:
    before = len(month.markers)
    month.markers = [m for m in month.markers if m.id != marker_id]
    return len(month.markers) != before


# --------------------------------------------------------------------------
# Events and closures running over two months
#
# Such an event is one event: each month it touches keeps a copy under the
# same id, so that it counts there too (its tasks, its numbers). ``sync_item``
# keeps the copies in line after a change in one of the months.
# --------------------------------------------------------------------------

LINKED_KINDS = ("events", "markers")


def months_spanned(start: str, end: str) -> List[str]:
    """Ids of the months from ``start``'s to ``end``'s, in order."""
    year, month_number = parse_date(start).year, parse_date(start).month
    last = (parse_date(end).year, parse_date(end).month)
    found = []
    while (year, month_number) <= last:
        found.append(Month.make_id(year, month_number))
        year, month_number = next_month_after(year, month_number)
    return found


def overlaps(item: Any, month: Month) -> bool:
    dates = month.dates()
    return item.start <= dates[-1] and item.end >= dates[0]


def sync_item(month: Month, kind: str, item_id: str, item: Optional[Any], tasks: Sequence[Task] = (),
              areas: Sequence[Any] = ()) -> bool:
    """Make ``month``'s copy of an event or closure match ``item`` (None: deleted).

    The month keeps a copy only if the item reaches into it; for an event,
    with copies of its own ``tasks`` (and of the ``areas`` they need that this
    month does not have). Returns whether anything changed.
    """
    items = getattr(month, kind)
    index = next((i for i, x in enumerate(items) if x.id == item_id), None)
    old = items[index] if index is not None else None
    if item is None or not overlaps(item, month):
        own = {t.id for t in event_tasks(month, item_id)} if kind == "events" else set()
        drop_tasks(month, own)
        if index is not None:
            del items[index]
        if kind == "events":
            _settle_numbers(month, old, None)
        return index is not None or bool(own)
    fresh = copy.deepcopy(item)
    changed = True
    if index is None:
        items.append(fresh)
    elif items[index].to_dict() == fresh.to_dict():
        changed = False
    else:
        items[index] = fresh
    items.sort(key=lambda x: (x.start, x.end))
    if kind == "events":
        changed |= _sync_tasks(month, item_id, tasks, areas)
        if old is None or (old.needs, old.dates()) != (fresh.needs, fresh.dates()):
            _settle_numbers(month, old, fresh)
    if changed and kind == "markers" and fresh.kind == "closed":
        drop_unneeded_regulars(month)
    return changed


def _settle_numbers(month: Month, old: Optional[Event], new: Optional[Event]) -> None:
    """An event's copy changed here (another month changed it): the usual tasks it
    names, before or after, are settled on its days, before or after (``settle_places``)."""
    task_ids = [*demand.event_needs(old), *demand.event_needs(new)]
    if task_ids:
        settle_places(month, task_ids, [*(old.dates() if old else []), *(new.dates() if new else [])])


def _sync_tasks(month: Month, event_id: str, tasks: Sequence[Task], areas: Sequence[Any] = ()) -> bool:
    have = {a.id for a in month.areas}
    for area in areas:  # an area only the other month has: the event's tasks need it here too
        if area.id not in have and any(t.area_id == area.id for t in tasks):
            month.areas.append(copy.deepcopy(area))
            have.add(area.id)
    wanted = [copy.deepcopy(t) for t in tasks if t.area_id in have]
    current = event_tasks(month, event_id)
    if [t.to_dict() for t in current] == [t.to_dict() for t in wanted]:
        return False
    drop_tasks(month, {t.id for t in current} - {t.id for t in wanted})
    index = {t.id: i for i, t in enumerate(month.tasks)}
    for task in wanted:
        if task.id in index:
            month.tasks[index[task.id]] = task
        else:
            month.tasks.append(task)
    # The event's tasks in the order they have in the other month, in the places
    # they hold here; the times of a task in several times next to each other.
    rank = {t.id: i for i, t in enumerate(wanted)}
    places = [i for i, t in enumerate(month.tasks) if t.id in rank]
    for place, task in zip(places, sorted((month.tasks[i] for i in places), key=lambda t: rank[t.id])):
        month.tasks[place] = task
    month.tasks[:] = editing.keep_pieces_together(month.tasks)
    return True


def put_back(month: Month, placements: Iterable[Json]) -> int:
    """Put back placements a change to an event or closure took off (plain dicts),
    each where its task exists again and its place is still free; the first of
    two for the same place wins. Returns how many came back.

    No rule is checked: they were there before, and anything that changed since
    shows in the checks."""
    tasks = {t.id for t in month.tasks}
    back = 0
    for data in placements:
        assignment = Assignment.from_dict(data)
        if assignment.task_id in tasks and month.find_assignment(*assignment.slot) is None:
            month.assignments.append(assignment)
            back += 1
    return back


def take_linked_items(month: Month, neighbours: Iterable[Month]) -> bool:
    """Give a new month the events (with their tasks) and closures of nearby months that reach into it."""
    changed = False
    for other in neighbours:
        for kind in LINKED_KINDS:
            for item in getattr(other, kind):
                if overlaps(item, month):
                    tasks = event_tasks(other, item.id) if kind == "events" else ()
                    changed |= sync_item(month, kind, item.id, item, tasks, other.areas)
    return changed


# --------------------------------------------------------------------------
# How the month looks: work to do against hours people can give
# --------------------------------------------------------------------------


def overview(month: Month, people: List[Person], settings: Settings) -> Json:
    """Per day and per week: shifts and hours needed; and the hours people can give."""
    schedule = Schedule(month, people, settings)
    per_day: Dict[str, Json] = {iso: {"shifts": 0, "hours": 0.0, "filled": 0} for iso in schedule.dates}
    for (task_id, iso), count in schedule.required.items():
        hours = schedule.task_on(task_id, iso).hours
        filled = sum(1 for position in schedule.cell(task_id, iso) if position < count)
        per_day[iso]["shifts"] += count
        per_day[iso]["hours"] += hours * count
        per_day[iso]["filled"] += filled

    weeks: Dict[str, Json] = defaultdict(lambda: {"shifts": 0, "hours": 0.0, "days": []})
    for iso in schedule.dates:
        week = weeks[week_start(iso)]
        week["shifts"] += per_day[iso]["shifts"]
        week["hours"] += per_day[iso]["hours"]
        week["days"].append(iso)

    active = [p for p in people if p.active and not p.archived]
    available = sum(schedule.target(p.id) for p in active)
    needed = sum(d["hours"] for d in per_day.values())
    short = needed - available
    return {
        # Can the people give the hours the month needs? "bad": not enough; "warn": only just.
        "balance": "bad" if short > 0 else "warn" if needed > NEARLY_ALL * available else "ok",
        "hours_short": math.ceil(short) if short > 0 else 0,
        "days": {iso: {**d, "hours": round(d["hours"], 2)} for iso, d in per_day.items()},
        "weeks": [{"start": start, **{**w, "hours": round(w["hours"], 1)}} for start, w in sorted(weeks.items())],
        "hours_needed": round(needed, 1),
        "hours_available": round(available, 1),
        "people": len(active),
        "replied": sum(1 for p in active if schedule.has_replied(p.id)),
    }
