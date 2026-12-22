"""Copying or moving tasks from one place of the board to another (Tasks & Areas).

A *place* holds tasks of one side of the board:

- in a month: its usual tasks (``USUAL``), or one of its events (the event's id);
- in the typical month (the catalog): its usual tasks (``USUAL``), or one of
  the event types (the type's id).

Tasks go from a place to another of the same side, never across sides. What a
copy becomes:

- a task of an event or of a type, into the usual tasks: each of its times
  becomes a usual task of its own (a new id), needed every day with that
  time's number of people; nothing of the event stays (its days, the choice
  to print it on the main rota);
- a usual task, into an event or a type: exactly what "Start from" makes of it
  (``editing.starting_point``): needed on every day of the event, with the
  number the event says for the task, else the most people it ever asks for on a
  weekday; its parts of the day are kept when it has no clock times;
- from an event to another event, or from a type to another type: the same
  task with all its times, as an event gets the tasks of its type
  (``month_setup.add_type_tasks``): new ids, a fresh ``piece_of``.

A task of an event or a type whose name the destination already has (any
case) is left out: the name is what links an event's task to its type's. A
task whose area is archived is left out too, unless nothing else uses the area
(the area then comes back, as for an event's task, ``month_setup._bring_back``);
a type's tasks may live in an archived area of the typical month, so a type
takes them as they are.

Moving copies, then takes the original away: a task of an event or of a type
is removed (as its form's "Remove" does); a usual task is archived, never
deleted (the regular week and events' numbers refer to it), and in a month
whoever was placed on it, its highlights and its numbers and times for one day
are forgotten in the same change (``month_setup.forget_tasks``). A task left
out is not moved.

Everything here is pure: it changes the month or the catalog it is given, and
every sentence the window shows is made here, in plain words.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Sequence

from . import demand, editing, month_setup
from .editing import TaskConfig
from .model import Catalog, Month, Task, new_id

Json = Dict[str, Any]

USUAL = "usual"
"""The place of the usual tasks, in a month or in the typical month."""

TITLE = "Copy or move tasks"
NO_AREA = "Other"
"""The heading of the tasks whose area no longer exists (a file edited by hand…)."""


class Place:
    """One place tasks can be copied from or to (see the module's docstring)."""

    def __init__(self, catalog: Catalog, month: Optional[Month], value: Any) -> None:
        self.catalog, self.month = catalog, month
        self.value = str(value or "")
        self.event = self.event_type = None
        self.config: Any = month if month is not None else catalog  # its areas and (usual) tasks
        if self.value == USUAL:
            self.kind = "usual"
        elif month is not None:
            self.kind = "event"
            self.event = next((e for e in month.events if e.id == self.value), None)
            if self.event is None:
                raise ValueError("Unknown event: it may have been removed. Close this window and open it again.")
        else:
            self.kind = "type"
            self.event_type = next((t for t in catalog.event_types if t.id == self.value), None)
            if self.event_type is None:
                raise ValueError("Unknown type of event: it may have been removed. Close this window and open it again.")
            self.config = editing._TypeTasks(catalog, self.event_type)  # noqa: SLF001 — a type seen as a configuration

    @property
    def needs(self) -> Dict[str, int]:
        """What this event (or type) says for the usual tasks ({} for the usual tasks)."""
        return demand.event_needs(self.event if self.event is not None else self.event_type)

    # -- words -------------------------------------------------------------

    @property
    def label(self) -> str:
        """Its name in the list of places."""
        if self.kind == "usual":
            return f"Usual tasks of {self.month.title()}" if self.month is not None else "Usual tasks of the typical month"
        return self.event.name if self.event is not None else self.event_type.name

    @property
    def group(self) -> str:
        """The heading it is listed under."""
        if self.kind == "usual":
            return "Usual tasks"
        return f"Events of {self.month.title()}" if self.event is not None else "Event types"

    @property
    def words(self) -> str:
        """The place inside a sentence: "the usual tasks", "Winter festival", "the “Retreat” type"."""
        if self.kind == "usual":
            return "the usual tasks"
        return self.event.name if self.event is not None else f"the “{self.event_type.name}” type"

    # -- tasks -------------------------------------------------------------

    def tasks(self) -> List[Task]:
        """Every task of the place, archived or not."""
        if self.kind == "usual":
            return [t for t in self.config.tasks if t.event_id is None]
        if self.event is not None:
            return month_setup.event_tasks(self.month, self.event.id)
        return list(self.event_type.tasks)

    def groups(self) -> List[List[Task]]:
        """The tasks that can be copied from here, each with its times (pieces), in the
        order of the areas, then of the tasks. Usual tasks archived, or in an archived
        area, are not offered (they need nobody)."""
        tasks = self.tasks()
        if self.kind == "usual":
            archived = {a.id for a in self.config.areas if a.archived}
            tasks = [t for t in tasks if not t.archived and t.area_id not in archived]
        groups = editing.task_groups(tasks)
        rank = {a.id: index for index, a in enumerate(self.config.areas)}
        # Sorting keeps the order of the tasks within an area; those of an unknown area go last.
        return sorted(groups, key=lambda pieces: rank.get(pieces[0].area_id, len(rank)))


# --------------------------------------------------------------------------
# What a copy becomes
# --------------------------------------------------------------------------


def as_usual(pieces: Sequence[Task]) -> List[Task]:
    """A task of an event or of an event type as usual tasks: one for each of its
    times (new ids), needed every day with that time's number of people; nothing
    of the event stays."""
    made = []
    for piece in pieces:
        task = copy.deepcopy(piece)
        task.id = new_id("task")
        task.headcount = {"default": demand.most_people(piece)}
        task.event_id, task.event_days, task.on_month_rota, task.piece_of = None, "all", None, None
        task.only_dates, task.archived = [], False
        made.append(task)
    return made


def start_fields(pieces: Sequence[Task], catalog: Catalog, config: TaskConfig,
                 needs: Optional[Dict[str, int]] = None) -> Json:
    """The fields of a new task of an event or of a type made from a usual task, as
    "Start from" fills its form (``editing.starting_point``); a task without clock
    times keeps its parts of the day (the form would make it "any time")."""
    fields = editing.starting_point(list(pieces), [a.id for a in config.areas], [s.id for s in catalog.skills], needs)
    fields["area_id"] = pieces[0].area_id  # checked by the copy itself (an archived area may come back)
    if len(pieces) == 1 and not (pieces[0].start and pieces[0].end):
        fields["periods"] = list(pieces[0].periods)
    return fields


def as_event_tasks(pieces: Sequence[Task], event_id: Optional[str], fresh: Any) -> List[Task]:
    """A task of an event (or of a type) for another event (or type), with all its
    times: new ids, a fresh ``piece_of`` (``fresh``: ``month_setup._fresh_groups()``)."""
    made = []
    for piece in pieces:
        task = copy.deepcopy(piece)
        task.id, task.event_id, task.piece_of = new_id("task"), event_id, fresh(piece.piece_of)
        made.append(task)
    return made


# --------------------------------------------------------------------------
# Copying, moving
# --------------------------------------------------------------------------


def _area_problem(place: Place, area_id: str) -> Optional[str]:
    """Why a task of this area cannot go to ``place`` (None: it can). An archived area
    that no task in use needs comes back (as for an event's task); one that still
    holds tasks stays archived, and the task is left out. A type takes any area of
    the typical month as it is."""
    if place.kind == "type":
        return None
    area = next((a for a in place.config.areas if a.id == area_id), None)
    if area is None:
        return "its area no longer exists"
    if not area.archived:
        return None
    if any(t.area_id == area_id and not t.archived for t in place.config.tasks):
        return f"its area, {area.name}, is archived"  # bringing it back would bring back its tasks too
    area.archived = False
    return None


def _put(place: Place, source: Place, pieces: Sequence[Task], fresh: Any) -> List[Task]:
    """Put a copy of a task (its pieces) in ``place``; returns the tasks made."""
    if place.kind == "usual":
        made = as_usual(pieces)
        place.config.tasks.extend(made)
        return made
    if source.kind == "usual":  # as "Start from" makes it
        fields = start_fields(pieces, place.catalog, place.config, place.needs)
        if place.event is not None:
            return month_setup.save_event_task(place.month, place.catalog, {**fields, "event_id": place.event.id})
        return editing.save_event_task(place.config, place.catalog, fields)
    made = as_event_tasks(pieces, place.event.id if place.event is not None else None, fresh)
    place.config.tasks.extend(made)
    place.config.tasks[:] = editing.keep_pieces_together(place.config.tasks)
    return made


def _take_away(place: Place, pieces: Sequence[Task]) -> None:
    """The original of a task moved: removed from an event or a type, archived in the usual tasks."""
    ids = {t.id for t in pieces}
    if place.kind == "usual":
        for task in pieces:
            task.archived = True
        if place.month is not None:
            month_setup.forget_tasks(place.month, ids)
    elif place.event is not None:
        month_setup.drop_tasks(place.month, ids)
    else:
        place.event_type.tasks[:] = [t for t in place.event_type.tasks if t.id not in ids]


def _count(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def copy_tasks(catalog: Catalog, month: Optional[Month], source: Any, dest: Any, ids: Any, move: bool) -> Json:
    """Copy (or move, with ``move``) the tasks ``ids`` from the place ``source`` to the
    place ``dest``: in ``month``, or in the typical month (``catalog``) when ``month``
    is None. An id of any time of a task in several times means the whole task.
    Changes ``month`` (or ``catalog``) in place.

    Raises ``ValueError`` (a sentence for the screen) for an unknown place, the same
    place twice, no task, or a task that is not in ``source``.

    Returns the report::

        {"copied": 2,              # tasks copied (a task in several times counts once)
         "move": true,             # whether the originals were taken away
         "from": "usual", "to": "event-1a2b3c4d",
         "names": ["Car park", "Tea"],   # the tasks copied, in order
         "made": ["task-…", …],    # ids of the tasks made at the destination
         "left_out": [{"id", "name", "reason"}],   # not copied (nor moved), and why
         "taken_off": 3,           # placements taken off with the originals (a month only)
         "text": "2 tasks moved to Spring retreat, from the usual tasks · 3 placements taken off",
         "notes": ["Left out: …", …]}   # other sentences to show with it (what was left
                                        # out when others were copied, where moved usual tasks are)

    ``text`` names the change (the step of the month's history); with nothing
    copied it says why ("Nothing copied: …") and nothing was changed.
    """
    if not isinstance(ids, list) or not ids:
        raise ValueError("Choose at least one task.")
    src, to = Place(catalog, month, source), Place(catalog, month, dest)
    verb = "moved" if move else "copied"
    if src.value == to.value:
        raise ValueError(f"Choose another place: the tasks are already in {src.words}.")
    chosen = {str(i) for i in ids}
    groups = [pieces for pieces in src.groups() if chosen & {t.id for t in pieces}]
    if chosen - {t.id for pieces in groups for t in pieces}:
        raise ValueError(f"A task chosen is no longer in {src.words}: close this window and open it again.")

    have = [t.name for t in to.tasks()] if to.kind != "usual" else []
    placed_before = len(month.assignments) if month is not None else 0
    fresh = month_setup._fresh_groups()  # noqa: SLF001 — copies in several times as add_type_tasks makes them
    names: List[str] = []
    made: List[Task] = []
    left_out: List[Json] = []
    for pieces in groups:
        name = pieces[0].name
        if to.kind != "usual" and any(month_setup._same_name(name, other) for other in have):  # noqa: SLF001
            left_out.append({"id": pieces[0].id, "name": name,
                             "reason": f"{to.words[0].upper()}{to.words[1:]} already has a task with this name"})
            continue
        problem = _area_problem(to, pieces[0].area_id)
        if problem:
            left_out.append({"id": pieces[0].id, "name": name, "reason": problem})
            continue
        made.extend(_put(to, src, pieces, fresh))
        names.append(name)
        have.append(name)
        if move:
            _take_away(src, pieces)
    taken_off = placed_before - len(month.assignments) if month is not None else 0

    notes = []
    if names and left_out:
        notes.append("Left out: " + "; ".join(f"{item['name']} ({item['reason']})" for item in left_out) + ".")
    if names and move and src.kind == "usual":
        notes.append("It is archived in the usual tasks: “Show archived” on the board shows it, and Restore in "
                     "its form brings it back." if len(names) == 1 else
                     "They are archived in the usual tasks: “Show archived” on the board shows them, and Restore in "
                     "a task's form brings it back.")
    if not names:
        text = f"Nothing {verb}: " + "; ".join(f"{item['name']}: {item['reason']}" for item in left_out) + "."
    elif len(names) == 1:
        text = f"Task {verb} to {to.words}: {names[0]}"
    else:
        text = f"{len(names)} tasks {verb} to {to.words}, from {src.words}"
    if names and left_out:
        text += f" · {len(left_out)} left out"
    if taken_off:
        text += f" · {_count(taken_off, 'placement')} taken off"
    return {"copied": len(names), "move": bool(move), "from": src.value, "to": to.value, "names": names,
            "made": [t.id for t in made], "left_out": left_out, "taken_off": taken_off, "text": text, "notes": notes}


# --------------------------------------------------------------------------
# What the window shows
# --------------------------------------------------------------------------


def _people(text: str) -> str:
    """ "1" → "1 person", "1–2" → "1–2 people", "" → "not needed"."""
    if not text:
        return "not needed"
    return f"{text} person" if text == "1" else f"{text} people"


def _line(place: Place, pieces: Sequence[Task]) -> str:
    """The line under a task's name: its times and people."""
    if place.kind == "usual":
        first = pieces[0]
        items = place.month.events if place.month is not None else place.catalog.event_types
        only = month_setup.during_events(first, items)["card"]  # "Only during events", or None
        need = _people(demand.usual_need(first, items)["text"])
        return f"{first.time_text() or 'Any time'} · {f'{only}: {need}' if only else need}"
    if len(pieces) > 1:
        return month_setup.times_text(pieces)
    return f"{pieces[0].time_text() or 'Any time'} · {demand.people_text(demand.most_people(pieces[0]))}"


def _becomes(source: Place, dest: Place) -> str:
    """What a copy becomes in ``dest``, said before copying."""
    if dest.kind == "usual":
        return ("A copy here is needed every day: change the days in its form. "
                "A task in several times becomes one usual task for each time.")
    same = " A task with the same name as one it already has is left out."
    if source.kind != "usual":
        return "A copy here is the same task, with all its times." + same
    days = "every day of the event" if dest.event is not None else f"every day of each new “{dest.event_type.name}”"
    return (f"A copy here is needed on {days}, with the number {dest.words} says for the task, or else the most "
            "people it asks for on a weekday: change it in its form." + same)


def _move_text(source: Place) -> str:
    """What "Move" does to the tasks left here."""
    if source.kind == "usual":
        text = "Move also archives them here (“Show archived”, then Restore in a task's form, brings one back)"
    else:
        text = f"Move also removes them from {source.words}"
    if source.month is not None:
        return text + ", and takes off whoever is placed on them. Undo puts everything back."
    return text + ". The typical month has no Undo."


def choices(catalog: Catalog, month: Optional[Month], source: Any) -> Json:
    """What the window "Copy or move tasks" shows for the tasks of ``source`` (a
    place: ``USUAL`` or an event's id in ``month``; ``USUAL`` or an event type's id
    in the typical month when ``month`` is None). Nothing changes. Raises
    ``ValueError`` for an unknown place.

    Returns::

        {"title": "Copy or move tasks",
         "from": {"value": "usual", "label": "Usual tasks of December 2026"},
         "areas": [{"area_id", "area", "color",      # the source's tasks, by area
                    "tasks": [{"id",                  # its first time's id (any time's id means the whole task)
                               "name",
                               "line",                # "09:00–13:00 · 1 person", "14:00–17:00 (2) · 17:00–19:00 (1)"
                               "placed",              # placements on it this month (0 in the typical month)
                               "placed_text"}]}],     # "3 placements" (the same person may be there several times), or ""
         "places": [{"value", "label", "group",       # where they can go (never the source), in order;
                     "becomes"}],                     # "group": the heading; "becomes": what a copy is there
         "copy_text": "…",                            # what Copy does
         "move_text": "…"}                            # what Move does, on this side
    """
    place = Place(catalog, month, source)
    placed: Dict[str, int] = {}
    for assignment in month.assignments if month is not None else ():
        placed[assignment.task_id] = placed.get(assignment.task_id, 0) + 1
    areas = {a.id: a for a in place.config.areas}
    by_area: List[Json] = []
    for pieces in place.groups():
        area = areas.get(pieces[0].area_id)
        area_id = area.id if area else ""
        if not by_area or by_area[-1]["area_id"] != area_id:
            by_area.append({"area_id": area_id, "area": area.name if area else NO_AREA,
                            "color": area.color if area else "slate", "tasks": []})
        count = sum(placed.get(t.id, 0) for t in pieces)
        by_area[-1]["tasks"].append({
            "id": pieces[0].id, "name": pieces[0].name, "line": _line(place, pieces), "placed": count,
            "placed_text": _count(count, "placement") if count else ""})
    others = [USUAL] + ([e.id for e in month.events] if month is not None else [t.id for t in catalog.event_types])
    places = []
    for value in others:
        if value == place.value:
            continue
        dest = Place(catalog, month, value)
        places.append({"value": dest.value, "label": dest.label, "group": dest.group, "becomes": _becomes(place, dest)})
    return {
        "title": TITLE,
        "from": {"value": place.value, "label": place.label},
        "areas": by_area,
        "places": places,
        "copy_text": "Copy keeps them here and puts a copy there.",
        "move_text": _move_text(place),
    }
