"""What the program can do, independent of how it is asked (the HTTP layer).

``App`` holds the data in memory, applies changes through the domain modules,
saves them, and keeps an undo history for each month (``history.py``, in memory only).
"""

from __future__ import annotations

import base64
import binascii
import calendar
import copy
import re
import shutil
import threading
import time
import traceback
from collections import defaultdict
from datetime import date
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union

from . import (
    availability, demand, editing, emails, erasure, mail, month_setup, months, people_import, report, retention, solver,
    taskcopy, transfer, view,
)
from .exporters import documents, pdf, personal, sheet, versions, xlsx_rota
from .history import AUTO, VERSION, History, Step, unpack
from .model import (
    EVENT_TASK_DAYS, EVENT_TASKS_PRINTED, FREQUENCIES, PRINT_SIZES, WEEKDAY_KEYS, Assignment, Catalog, ConfigTemplate, Event,
    Month, PrintTemplate, Task, day_text, new_id,
)
from .schedule import Schedule
from .store import Store
from .sync import PenError, Sync, ago
from .updates import UpdateError, Updates

TYPICAL = "typical"
"""Scope name of the typical month: the configuration new months start from."""
UNDO_LIMIT = 200
AUTO_SHOWN_FOR = 20
"""The Assistant offers to undo accepted suggestions while at most this many changes were made after."""
SYNC_NOTE = "The rota was updated from another computer: changes made here before that can no longer be undone."
ERASED_NOTE = "Someone was deleted for good: changes made before that can no longer be undone."
MARKER_WORDS = {"closed": "Closure", "offrota": "Off-rota event", "note": "Note"}
MAX_UPLOAD_BYTES = 20_000_000

Json = Dict[str, Any]
Label = Union[str, Callable[[], str]]


class ApiError(Exception):
    def __init__(self, status: HTTPStatus, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, **extra}


class App:
    """Application state shared by all requests, guarded by one lock."""

    def __init__(self, store: Store, today: Optional[date] = None) -> None:
        self.store = store
        self.lock = threading.RLock()
        self.catalog = store.load_catalog()
        self.people = store.load_people()
        self.settings = store.load_settings()
        self.templates = store.load_templates()
        self._months: Dict[str, Month] = {}
        # Undo and redo of each month's rota: named steps, packed, in memory only.
        self.history = History(UNDO_LIMIT)
        self._proposals: Dict[str, List[solver.Proposal]] = {}  # suggestions not yet accepted, per month
        # What the last "Prefill" said beside its suggestions (what stays open, and
        # why), with the days and area it was asked for: "Suggest for these too"
        # goes further in the same ones. Forgotten with the suggestions.
        self._suggested: Dict[str, Json] = {}
        self.sync = Sync(store)
        self.sync.on_incoming = self.sync_auto
        self.updates = Updates(Path(__file__).resolve().parent.parent, store)  # is there a newer version?
        self.mail = mail.Mail(store.root)  # optional: off until an account is set up in Settings
        self._notice = ""  # what was deleted by the retention period, said once to the next page that opens
        self._day = today or date.today()  # the day the rules that depend on the date were last applied
        self.forget_old_comments(self._day)
        self._tell(self._retain(self._day))

    # -- reading -----------------------------------------------------------

    def bootstrap(self, notice: bool = False) -> Json:
        """What every screen needs first. ``notice``: a page opening, which is told
        (once) what the retention period deleted since the last one opened."""
        ids = self.store.list_months()
        result = {
            "centre": self.settings.centre_name,
            "months": [{"id": i, "title": self.month(i).title()} for i in ids],
            "current": month_in_preparation(ids, date.today()),
            # Nothing yet on this computer: the first screen offers where to begin.
            "empty": self.store.is_empty() and not ids and not self.people,
        }
        if notice and self._notice:
            result["notice"], self._notice = self._notice, ""
        return result

    def month(self, month_id: str) -> Month:
        if month_id not in self._months:
            self._months[month_id] = self.store.load_month(month_id)
        return self._months[month_id]

    def _around(self, month_id: str) -> List[Month]:
        """The months just before and after ``month_id``, those that exist: the rules
        look a few days into them (a night shift on the 31st, a week across two months).
        Only read: a change to one month never writes into the others."""
        year, number = (int(part) for part in month_id.split("-"))
        index = year * 12 + number - 1
        existing = set(self.store.list_months())
        ids = [Month.make_id((index + step) // 12, (index + step) % 12 + 1) for step in (-1, 1)]
        return [self.month(m) for m in ids if m in existing and m != month_id]

    def month_view(self, month_id: str) -> Json:
        result = self._month_view(month_id)
        # Where the rota stands (draft, with the manager, published…), shown on every screen.
        result["phase"] = versions.phase(self.month(month_id), self.people, self.settings)
        # What the last suggestions left open, and why; not once they were all used
        # (taken by hand meanwhile), unless there was nothing to suggest at all.
        kept = self._suggested.get(month_id)
        report = kept["report"] if kept else None
        result["suggested"] = report if report and (result["proposals"] or not report["proposed"]) else None
        return result

    def _month_view(self, month_id: str) -> Json:
        return view.month_view(
            self.month(month_id),
            self.catalog,
            self.people,
            self.settings,
            history=self._history_json(month_id),
            proposals=self._proposals.get(month_id, []),
            around=self._around(month_id),
        )

    def candidates(self, month_id: str, query: Dict[str, str]) -> Json:
        return view.candidates_view(
            self.month(month_id), self.people, self.settings,
            query.get("task", ""), query.get("date", ""), to_int(query.get("position")), catalog=self.catalog,
            around=self._around(month_id),
        )

    def eligible(self, month_id: str, person_id: str) -> Json:
        return view.eligible_slots(self.month(month_id), self.people, self.settings, person_id,
                                   around=self._around(month_id))

    # -- changing ----------------------------------------------------------

    def _change(
        self, month_id: str, change: Callable[[Month], Any], answer: Optional[Callable[[str], Json]] = None,
        record: bool = True, label: Label = "Change", kind: str = "change", proposals: Any = None,
    ) -> Json:
        """Apply ``change``; if it reports a change and the month really differs, make
        it undoable (unless ``record`` is off) and save.

        ``label`` names the step in plain words: a string, or a function without
        arguments called once the change is made (so it can count what was done).
        ``proposals``: the suggestions waiting before the change, when it uses them
        (undoing it puts them back). Answers with the month as the rota shows it, or
        with ``answer(month_id)``.
        """
        month = self.month(month_id)
        before = month.to_dict()
        linked_before = self._linked_state(month) if record else {}
        try:
            changed = change(month)
        except Exception:
            # A change that fails half-way must not leave half of it behind.
            self._months[month_id] = Month.from_dict(before)
            raise
        if changed and month.to_dict() != before:
            if record:
                # The events and closures this step changed: only those follow its undo elsewhere.
                linked = self._differing(linked_before, self._linked_state(month))
                self.history.record(month_id, self._label(label), kind, before, proposals, linked=linked)
            self.store.save_month(month)
        return (answer or self.month_view)(month_id)

    @staticmethod
    def _label(label: Label) -> str:
        """The name of a step. Working it out must never undo the change: "Change" if it fails."""
        if callable(label):
            try:
                label = label()
            except Exception:  # noqa: BLE001
                return "Change"
        return " ".join(str(label or "Change").split())[:200] or "Change"

    def _person_name(self, person_id: str) -> str:
        return next((p.name for p in self.people if p.id == person_id), "Someone")

    def _who(self, assignment: Optional[Assignment]) -> str:
        """The name on the rota, the guest's name, or "A guest" / "A volunteer"."""
        if assignment is None:
            return "nobody"
        if assignment.person_id:
            return self._person_name(assignment.person_id)
        if assignment.guest:
            return assignment.guest
        return "A volunteer" if assignment.guest_kind == "volunteer" else "A guest"

    def _shift(self, month_id: str, task_id: str, iso: str) -> str:
        """A shift in the names of changes: "Lunch cook, Tue 1 Dec"."""
        task = next((t for t in self.month(month_id).tasks if t.id == task_id), None)
        return f"{task.name if task else 'A task'}, {day_text(iso)}"

    def _waiting(self, month_id: str) -> Tuple[List[solver.Proposal], Optional[Json]]:
        """The suggestions waiting in a month, and what was said beside them: kept by a
        step that uses them, so that undoing it shows them again."""
        return list(self._proposals.get(month_id, [])), self._suggested.get(month_id)

    # -- help: suggestions, rebalancing, shortages ---------------------------------

    def prefill(self, month_id: str, body: Json) -> Json:
        """Suggest someone for the open shifts (of some days or one area), at most a
        quarter over each person's target.

        With ``"beyond": true`` ("Suggest for these too"): the same days and area
        as the suggestions waiting, without that ceiling (the limits on each
        person's card still hold). The shifts of those suggestions stay suggested,
        though one may go to someone else when that fills an open shift; the new
        ones are added to them."""
        month = self.month(month_id)
        around = self._around(month_id)
        if body.get("beyond"):
            kept = self._suggested.get(month_id)
            if not kept:
                raise ApiError(HTTPStatus.CONFLICT, "These suggestions are out of date: ask for suggestions again.")
            dates, areas = kept["dates"], kept["areas"]
            held = [p for p in view.still_valid(Schedule(month, self.people, self.settings, around),
                                                self._proposals.get(month_id, [])) if not p.replaces]
            ceiling: Optional[float] = None
        else:
            dates = set(body["dates"]) if body.get("dates") else None
            areas = {str(body["area_id"])} if body.get("area_id") else None
            held, ceiling = [], solver.SUGGEST_UP_TO
        proposals, left, report = solver.prefill(month, self.people, self.settings, dates=dates, area_ids=areas,
                                                 around=around, ceiling=ceiling, held=held)
        self._proposals[month_id] = proposals  # every suggestion waiting now, the held ones included
        if report["proposed"] or report["left"]:
            self._suggested[month_id] = {"report": report, "dates": dates, "areas": areas}
        else:
            self._suggested.pop(month_id, None)  # nothing was open there: nothing to say
        result = self.month_view(month_id)
        waiting = {p.key for p in held}
        result["prefill"] = {"proposed": sum(1 for p in proposals if p.key not in waiting), "left_open": len(left)}
        return result

    def rebalance(self, month_id: str, _body: Json) -> Json:
        proposals = solver.rebalance(self.month(month_id), self.people, self.settings, around=self._around(month_id))
        self._proposals[month_id] = proposals
        self._suggested.pop(month_id, None)
        result = self.month_view(month_id)
        result["rebalance"] = {"proposed": len(proposals)}
        return result

    def accept_proposals(self, month_id: str, body: Json) -> Json:
        """Accept the proposals (all, or those in ``keys``) as one undoable change.

        A proposal that no longer fits (someone else was placed meanwhile, or a
        rule now blocks it) is skipped and reported.
        """
        wanted = set(body.get("keys") or [])
        pending = self._proposals.get(month_id, [])
        chosen = [p for p in pending if not wanted or p.key in wanted]
        accepted, skipped = 0, 0
        around = self._around(month_id)

        def change(month: Month) -> bool:
            nonlocal accepted, skipped
            schedule_valid = {p.key for p in view.still_valid(Schedule(month, self.people, self.settings), chosen)}
            for proposal in chosen:
                if proposal.key not in schedule_valid:
                    skipped += 1
                    continue
                try:
                    made = months.assign(month, self.people, self.settings, proposal.task_id, proposal.date,
                                         proposal.position, person_id=proposal.person_id, around=around)
                    made.source = "auto"
                    accepted += 1
                except (months.RuleViolation, ValueError):
                    skipped += 1
            return accepted > 0

        word = "move" if any(p.replaces for p in chosen) else "suggestion"
        self._change(month_id, change, answer=lambda _: {}, label=lambda: f"{_count(accepted, word)} accepted",
                     kind=AUTO, proposals=self._waiting(month_id))
        done = {p.key for p in chosen}
        self._proposals[month_id] = [p for p in pending if p.key not in done]
        if not self._proposals[month_id]:
            self._suggested.pop(month_id, None)
        result = self.month_view(month_id)
        result["accepted"], result["skipped"] = accepted, skipped
        return result

    def discard_proposals(self, month_id: str, body: Json) -> Json:
        unwanted = set(body.get("keys") or [])
        self._proposals[month_id] = [p for p in self._proposals.get(month_id, [])
                                     if unwanted and p.key not in unwanted]
        if not self._proposals[month_id]:
            self._suggested.pop(month_id, None)  # also "OK" under "Nothing to suggest"
        return self.month_view(month_id)

    def swap(self, month_id: str, body: Json) -> Json:
        """Free someone for a shift by giving another of their shifts (that day, or that week) to someone else."""
        target, source = months.parse_slot_key(str(body.get("key"))), months.parse_slot_key(str(body.get("from")))
        around = self._around(month_id)

        def change(month: Month) -> bool:
            try:
                months.assign(month, self.people, self.settings, *source, person_id=str(body.get("replacement")),
                              around=around)
                months.assign(month, self.people, self.settings, *target, person_id=str(body.get("person_id")),
                              around=around)
            except months.RuleViolation as violation:
                raise ApiError(HTTPStatus.CONFLICT, f"This exchange no longer works: {violation}") from violation
            return True

        who = self._person_name(str(body.get("person_id")))
        return self._change(month_id, change, label=lambda: f"Exchange: {who} → {self._shift(month_id, target[0], target[1])}")

    def check(self, month_id: str) -> Json:
        """What still needs attention, and the balance of hours (with the two months before)."""
        ids = self.store.list_months()
        earlier = [m for m in ids if m < month_id][-2:]
        return report.check_report(self.month(month_id), self.people, self.settings,
                                   [self.month(m) for m in reversed(earlier)], around=self._around(month_id))

    def shortages(self, month_id: str) -> Json:
        names = {s.id: s.name for s in self.catalog.skills}
        return {"items": solver.shortages(self.month(month_id), self.people, self.settings, names,
                                          around=self._around(month_id))}

    # -- creating and preparing a month ----------------------------------------

    def new_month_info(self) -> Json:
        """Which month to create next, and what it can start from."""
        ids = self.store.list_months()
        latest = tuple(int(part) for part in ids[-1].split("-")) if ids else (date.today().year, date.today().month)
        choices = []
        year, number = latest
        for _ in range(3):
            year, number = month_setup.next_month_after(year, number)
            month_id = Month.make_id(year, number)
            choices.append({"id": month_id, "year": year, "month": number,
                            "title": f"{calendar.month_name[number]} {year}", "exists": month_id in ids})
        return {
            "choices": choices,
            "sources": self._sources(),
            "default_source": f"month:{ids[-1]}" if ids else TYPICAL,
            "regulars": len(self.catalog.regulars),
        }

    def _sources(self, exclude: str = "") -> List[Json]:
        """Configurations a month can take its areas and tasks from."""
        months_list = [m for m in reversed(self.store.list_months()) if m != exclude]
        return ([{"id": f"month:{m}", "label": self.month(m).title(), "tasks": len(self.month(m).tasks)} for m in months_list]
                + [{"id": f"template:{t.id}", "label": f"Template: {t.name}", "tasks": len(t.tasks)} for t in self.templates]
                + [{"id": TYPICAL, "label": "Typical month", "tasks": len(self.catalog.tasks)}])

    def _source(self, ref: str) -> editing.TaskConfig:
        kind, _, name = ref.partition(":")
        if ref == TYPICAL:
            return self.catalog
        if kind == "month":
            return self.month(name)
        template = next((t for t in self.templates if t.id == name), None) if kind == "template" else None
        if template is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose where the tasks come from.")
        return template

    def create_month(self, body: Json) -> Json:
        year, number = to_int(body.get("year")), to_int(body.get("month"))
        if not (2000 <= year <= 2100 and 1 <= number <= 12):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose a month.")
        month_id = Month.make_id(year, number)
        if month_id in self.store.list_months():
            raise ApiError(HTTPStatus.CONFLICT, f"{calendar.month_name[number]} {year} already exists.")
        source = self._source(str(body.get("source") or TYPICAL))
        month = month_setup.new_month(self.catalog, source, year, number, self.people, self.settings,
                                      around=self._around(month_id))
        # Events and closures already planned that run into this month come with it.
        month_setup.take_linked_items(month, [self.month(m) for m in self._neighbours(month_id)])
        self.store.save_month(month)
        self._months[month_id] = month
        return {"id": month_id, "placed": len(month.assignments), "bootstrap": self.bootstrap()}

    def _neighbours(self, month_id: str) -> List[str]:
        """Existing months an event or closure of ``month_id`` could reach: it lasts
        at most 62 days, so up to three months on each side."""
        year, number = (int(part) for part in month_id.split("-"))
        index = year * 12 + number - 1
        nearby = {Month.make_id((index + step) // 12, (index + step) % 12 + 1) for step in (-3, -2, -1, 1, 2, 3)}
        return sorted(nearby & set(self.store.list_months()))

    def _spread(self, month_id: str, kind: str, item_id: str,
                removed: Optional[Dict[str, List[Json]]] = None) -> List[Json]:
        """After a change to an event or closure, update the other months it touches.

        ``removed`` (when given) collects, per other month, the placements this
        took off there (the event's tasks gone, regular shifts on a closed day),
        so that crossing the step the other way can put them back.

        Returns the months it reaches that do not exist yet, so the screen can
        offer to create them.
        """
        source = self.month(month_id)
        item = next((x for x in getattr(source, kind) if x.id == item_id), None)
        tasks = month_setup.event_tasks(source, item_id) if kind == "events" else []

        def sync(other: Month) -> bool:
            had = list(other.assignments)
            changed = month_setup.sync_item(other, kind, item_id, item, tasks, source.areas)
            if removed is not None:
                kept = {id(a) for a in other.assignments}
                gone = [a.to_dict() for a in had if id(a) not in kept]
                if gone:
                    removed.setdefault(other.id, []).extend(gone)
            return changed

        for other_id in self._neighbours(month_id):
            # Not an undo step of the other month: undoing there would only undo this copy.
            self._change(other_id, sync, answer=lambda _: {}, record=False)
        existing = set(self.store.list_months())
        missing = [m for m in month_setup.months_spanned(item.start, item.end) if m not in existing] if item else []
        return [{"id": m, "year": int(m[:4]), "month": int(m[5:]), "title": f"{calendar.month_name[int(m[5:])]} {m[:4]}"}
                for m in missing]

    def month_setup(self, month_id: str) -> Json:
        month = self.month(month_id)
        days_overview = month_setup.overview(month, self.people, self.settings)
        return {
            "id": month.id,
            "title": month.title(),
            "days": [
                {
                    "date": iso, "day": int(iso[-2:]), "weekday": date.fromisoformat(iso).strftime("%a"),
                    "weekend": date.fromisoformat(iso).weekday() >= 5,
                    "day_type": month.day_type(iso),   # "event" when an event covers it (shaded)
                    **days_overview["days"][iso],
                }
                for iso in month.dates()
            ],
            "weeks": days_overview["weeks"],
            "totals": {k: days_overview[k] for k in ("hours_needed", "hours_available", "balance", "hours_short",
                                                     "people", "replied")},
            "events": [self._event_json(e, month) for e in month.events],
            "markers": [m.to_dict() for m in month.markers],
            "areas": [{"id": a.id, "name": a.name, "color": a.color} for a in month.areas if not a.archived],
            # A time of a task in several times is named with its time, so the list tells them apart.
            "tasks": [{"id": t.id, "name": f"{t.name} {t.time_text()}" if t.piece_of else t.name, "area_id": t.area_id}
                      for t in month.tasks if not t.archived],
            "skills": [{"id": s.id, "name": s.name} for s in self.catalog.skills],
            "event_types": self._event_types_json(),
            "event_days": EVENT_TASK_DAYS,
            "history": self._history_json(month_id),
        }

    def _event_json(self, event: Event, month: Month) -> Json:
        """An event of a month with its tasks, each saying whether it came from the event's type
        (``type_name`` is None when it has none, or its type no longer exists)."""
        event_type = next((t for t in self.catalog.event_types if t.id == event.type_id), None)
        tasks = []
        for pieces, entry in self._event_tasks_json(month_setup.event_tasks(month, event.id), month, month):
            # Where it comes from, in words (as the Event view has it): its type's, changed for this event, or this event's only.
            where = month_setup.origin(month, pieces[0], self.catalog.event_types)
            tasks.append({**entry, "from_type": month_setup.from_type(pieces[0], event_type),
                          # A task of its type, no longer as the type has it (the type changed since, or this copy did).
                          "changed": where["changed"], "origin": where})
        return {**event.to_dict(), "type_name": event_type.name if event_type else None, "tasks": tasks,
                **self._usual_rows(month, event_type, demand.event_needs(event),
                                   lambda task: month_setup.usually_text(month, task, event),
                                   lambda task_id: month_setup.need_origin(event, event_type, task_id))}

    @staticmethod
    def _usual_rows(config: editing.TaskConfig, event_type: Any, needs: Dict[str, int],
                    usually: Callable[[Task], str], origin: Optional[Callable[[str], Json]] = None) -> Json:
        """The usual tasks an event (or an event type) gives a number, and the others
        it could give one, as the screens show them (every word made here):

        ``"usual"``: one row per usual task in use that it names, in the order of the
        areas and tasks; ``"usual_choices"``: the usual tasks in use it does not name,
        by area (the "+ A usual task…" menu). ``usually`` says what the task needs
        without that number ("2", "1–2", "none")."""
        live = [t for a in config.areas if not a.archived for t in config.tasks
                if t.area_id == a.id and editing.live_usual_task(config, t.id) is not None]
        areas = {a.id: a for a in config.areas}
        rows, choices = [], []
        for task in live:
            area = areas[task.area_id]
            name = f"{task.name} {task.time_text()}" if task.piece_of else task.name
            said = usually(task)
            if task.id in needs:
                row = {"task_id": task.id, "name": name, "area_id": area.id, "area": area.name, "color": area.color,
                       "people": needs[task.id], "text": month_setup.need_text(needs[task.id], said), "usually": said}
                if origin is not None:
                    row["origin"] = origin(task.id)
                rows.append(row)
                continue
            if not choices or choices[-1]["area_id"] != area.id:
                choices.append({"area_id": area.id, "area": area.name, "color": area.color, "tasks": []})
            choices[-1]["tasks"].append({"task_id": task.id, "name": name, "usually": said})
        return {"usual": rows, "usual_choices": choices}

    @staticmethod
    def _area_event_tasks(month: Month) -> Dict[str, List[Json]]:
        """For each area: the events of the month with tasks there, and how many
        (a task cut into several times counts once), in the order of the events."""
        by_area: Dict[str, List[Json]] = defaultdict(list)
        for event in month.events:
            counts: Dict[str, int] = defaultdict(int)
            for pieces in editing.task_groups(month_setup.event_tasks(month, event.id)):
                counts[pieces[0].area_id] += 1
            for area_id, count in counts.items():
                by_area[area_id].append({"event_id": event.id, "label": event.name, "count": count})
        return dict(by_area)

    def _event_tasks_json(self, tasks: List[Task], config: editing.TaskConfig,
                          month: Optional[Month] = None) -> List[Tuple[List[Task], Json]]:
        """Tasks of an event or of an event type as the screens show them: a task in
        several times is one entry, its first piece's fields with every time in
        ``times`` (a task in one time has a list of one). ``placed``: how many are
        placed on that time in ``month`` (an event type has none)."""
        placed: Dict[str, int] = defaultdict(int)
        for assignment in month.assignments if month else ():
            placed[assignment.task_id] += 1
        return [(pieces, {**self._event_task_json(pieces[0], config), "times": [
            {"id": p.id, "start": p.start, "end": p.end, "hours": p.hours, "people": p.headcount.get("default", 1),
             "time": p.time_text(), "placed": placed[p.id]} for p in pieces]})
                for pieces in editing.task_groups(tasks)]

    def _event_task_json(self, task: Task, config: editing.TaskConfig) -> Json:
        """A task of an event (in a month) or of an event type (in the catalog), with what the screens show."""
        area = next((a for a in config.areas if a.id == task.area_id), None)
        skill = next((s.name for s in self.catalog.skills if s.id == task.skill_id), "Anyone")
        return {**task.to_dict(), "area": area.name if area else "?", "color": area.color if area else "slate",
                # Its form keeps an archived area in the list ("Kitchen (archived)"), so saving never moves it.
                "area_archived": bool(area and area.archived),
                "skill": skill, "time": task.time_text(), "people": task.headcount.get("default", 1),
                "days_text": EVENT_TASK_DAYS.get(task.event_days, "")}

    def _event_types_json(self) -> List[Json]:
        def usually(task: Task) -> str:
            return demand.usual_need(task)["text"] or "none"

        types = []
        for event_type in self.catalog.event_types:
            needs = demand.event_needs(event_type)
            entry = {"id": event_type.id, "name": event_type.name, "big": event_type.big,
                     "tasks_on_main_rota": event_type.tasks_on_main_rota,
                     "tasks": [entry for _, entry in self._event_tasks_json(event_type.tasks, self.catalog)],
                     **self._usual_rows(self.catalog, event_type, needs, usually)}
            # Numbers for tasks the typical month does not have (or no longer uses): kept, since a
            # month copied from another may have those tasks, and an event of the type gets them there.
            elsewhere = sum(1 for task_id in needs if editing.live_usual_task(self.catalog, task_id) is None)
            entry["usual_elsewhere"] = {"count": elsewhere, "text": (
                "Also 1 number for a task the typical month does not have." if elsewhere == 1 else
                f"Also {elsewhere} numbers for tasks the typical month does not have.")} if elsewhere else None
            types.append(entry)
        return types

    def _setup_change(self, month_id: str, change: Callable[[Month], Any], label: Label = "Change") -> Json:
        return self._change(month_id, lambda month: change(month) is not False, answer=self.month_setup, label=label)

    def _item(self, month_id: str, kind: str, item_id: Any) -> Any:
        """An event or a closure of a month, as it is now (None if there is none)."""
        return next((x for x in getattr(self.month(month_id), kind) if x.id == item_id), None)

    def save_event(self, month_id: str, body: Json) -> Json:
        """Add or change an event. A new event with a type, or one given another type,
        gets the type's tasks it does not have yet, in the same step (one undo)."""
        saved, given = [], []
        data = body.get("event") or {}
        before = self._item(month_id, "events", data.get("id"))
        verb = "changed" if before else "added"
        type_before = before.type_id if before else None

        def change(month: Month) -> None:
            event = month_setup.save_event(month, data)
            saved.append(event)
            event_type = next((t for t in self.catalog.event_types if t.id == event.type_id), None)
            if event_type is not None and event.type_id != type_before:
                added, left_out = month_setup.add_type_tasks(month, event.id, event_type, self.catalog.areas)
                given.append((event_type.name, added, left_out, *month_setup.add_type_needs(month, event.id, event_type)))

        def label() -> str:
            text = f"Event {verb}: {saved[0].name}"
            if not given:
                return text
            name, added, left_out, numbers, numbers_out, taken_off = given[0]
            if added and verb == "added":
                text += f", with {_count(added, 'task')} of “{name}”"
                text += f" and its numbers for {_count(numbers, 'usual task')}" if numbers else ""
                text += _left_out_text(left_out, name, added)
            elif added:
                text += f"; {_count(added, 'task')} of “{name}” added"
                text += f", and its numbers for {_count(numbers, 'usual task')}" if numbers else ""
                text += _left_out_text(left_out, name, added)
            else:
                if numbers and verb == "added":
                    text += f", with the numbers of “{name}” for {_count(numbers, 'usual task')}"
                elif numbers:
                    text += f"; the numbers of “{name}” for {_count(numbers, 'usual task')} added"
                text += _left_out_text(left_out, name, added)
            return text + _numbers_out_text(numbers_out) + _taken_off_text(taken_off)

        since = self.history.top(month_id)
        self._setup_change(month_id, change, label=label)
        return self._after_linked_change(month_id, "events", saved[0].id, since)

    def delete_event(self, month_id: str, body: Json) -> Json:
        event = self._item(month_id, "events", str(body.get("id")))
        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: month_setup.delete_event(m, str(body.get("id"))),
                           label=lambda: f"Event removed: {event.name}")
        return self._after_linked_change(month_id, "events", str(body.get("id")), since)

    def save_marker(self, month_id: str, body: Json) -> Json:
        saved = []
        data = body.get("marker") or {}
        verb = "changed" if self._item(month_id, "markers", data.get("id")) else "added"
        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: saved.append(month_setup.save_marker(m, data)),
                           label=lambda: f"{MARKER_WORDS.get(saved[0].kind, 'Day')} {verb}: {saved[0].label}")
        return self._after_linked_change(month_id, "markers", saved[0].id, since)

    def delete_marker(self, month_id: str, body: Json) -> Json:
        marker = self._item(month_id, "markers", str(body.get("id")))
        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: month_setup.delete_marker(m, str(body.get("id"))),
                           label=lambda: f"{MARKER_WORDS.get(marker.kind, 'Day')} removed: {marker.label}")
        return self._after_linked_change(month_id, "markers", str(body.get("id")), since)

    # -- tasks of one event, and event types that keep the usual ones ----------

    def save_event_task(self, month_id: str, body: Json) -> Json:
        """Add or change a task of an event. With ``for_type``, its event type gets it
        too, as saved ("Also for every new Retreat"): after the month's step, which
        Undo takes back; the type keeps it (``"for_type"`` in the answer says what it did)."""
        task = body.get("task") or {}
        saved = []
        before = next((t for t in self.month(month_id).tasks if t.id == task.get("id")), None)
        verb = "changed" if before else "added"
        event = self._item(month_id, "events", task.get("event_id"))
        event_type = None
        if body.get("for_type") and event is not None:
            event_type = next((t for t in self.catalog.event_types if t.id == event.type_id), None)
            if event_type is None:
                raise ApiError(HTTPStatus.BAD_REQUEST, "This event has no type to keep the task for.")
        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: saved.extend(month_setup.save_event_task(m, self.catalog, task)),
                           label=lambda: f"Event task {verb}: {saved[0].name} ({event.name})")
        result = self._after_linked_change(month_id, "events", str(task.get("event_id")), since)
        if event_type is None:
            return result
        kept_tasks, kept_areas = copy.deepcopy(event_type.tasks), list(self.catalog.areas)
        done = month_setup.keep_for_type(self.month(month_id), self.catalog, event_type, saved[0].id,
                                         before.name if before else None)
        if done["changed"]:
            try:
                self.store.save_catalog(self.catalog)
            except Exception:
                event_type.tasks, self.catalog.areas = kept_tasks, kept_areas
                raise
            # Where each task comes from (its type's, changed…) is said against the type as it is now.
            result = {**self.month_setup(month_id), "missing_months": result["missing_months"]}
        result["for_type"] = done
        return result

    def delete_event_task(self, month_id: str, body: Json) -> Json:
        task = next((t for t in self.month(month_id).tasks if t.id == body.get("id")), None)
        if task is None or not task.event_id:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown task.")
        event = self._item(month_id, "events", task.event_id)
        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: month_setup.delete_event_task(m, task.id),
                           label=lambda: f"Event task removed: {task.name} ({event.name})")
        return self._after_linked_change(month_id, "events", task.event_id, since)

    def add_type_tasks(self, month_id: str, body: Json) -> Json:
        """Give an event the tasks of a type it does not have yet; an event with no
        type yet becomes of that type, in the same step."""
        event_type = next((t for t in self.catalog.event_types if t.id == body.get("type_id")), None)
        if event_type is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown type of event.")
        event_id = str(body.get("event_id"))
        counts, typed = [], []

        def change(month: Month) -> bool:
            counts.append(month_setup.add_type_tasks(month, event_id, event_type, self.catalog.areas)
                          + month_setup.add_type_needs(month, event_id, event_type))
            event = next(e for e in month.events if e.id == event_id)
            if not event.type_id:
                event.type_id = event_type.id
                typed.append(True)
            return counts[0][0] > 0 or counts[0][2] > 0 or bool(typed)

        def label() -> str:
            added, left_out, numbers, numbers_out, taken_off = counts[0]
            name = self._item(month_id, "events", event_id).name
            if added:
                text = f"{_count(added, 'task')} of “{event_type.name}” added to {name}"
                text += f", with its numbers for {_count(numbers, 'usual task')}" if numbers else ""
                text += _left_out_text(left_out, event_type.name, added)
            elif numbers:
                text = f"The numbers of “{event_type.name}” for {_count(numbers, 'usual task')} added to {name}"
                text += _left_out_text(left_out, event_type.name, added)
            else:
                text = f"{name} set as a “{event_type.name}” event" + _left_out_text(left_out, event_type.name, added)
            return text + _numbers_out_text(numbers_out) + _taken_off_text(taken_off)

        since = self.history.top(month_id)
        self._setup_change(month_id, change, label=label)
        added, left_out, numbers, numbers_out, _ = counts[0]
        if (left_out or numbers_out) and not added and not numbers and not typed:
            # Nothing changed, so no step to say it: the coordinator is told why here.
            why = []
            if left_out:
                why.append(f"The tasks of “{event_type.name}” it does not have yet "
                           f"could not be added: {_left_out_why(left_out)}.")
            if numbers_out:
                why.append(f"The numbers of “{event_type.name}” could not be added: {_numbers_out_why(numbers_out)}.")
            raise ApiError(HTTPStatus.BAD_REQUEST, " ".join(why))
        result = self._after_linked_change(month_id, "events", event_id, since)
        result["added"], result["left_out"] = added, left_out
        result["needs_added"], result["needs_left_out"] = numbers, numbers_out
        return result

    def save_event_as_type(self, month_id: str, body: Json) -> Json:
        """Keep an event's tasks as those of its type (a type of the same name is updated);
        the event becomes of that type."""
        name, event_id = str(body.get("name") or ""), str(body.get("event_id"))
        same = next((t for t in self.catalog.event_types if t.name.lower() == " ".join(name.split()).lower()), None)
        event_type = month_setup.type_from_event(self.month(month_id), event_id, name, same.id if same else None)
        self.catalog.event_types = [t for t in self.catalog.event_types if t is not same] + [event_type]
        self.catalog.event_types.sort(key=lambda t: t.name.lower())
        self.store.save_catalog(self.catalog)

        def mark(month: Month) -> bool:
            event = next(e for e in month.events if e.id == event_id)
            changed, event.type_id = event.type_id != event_type.id, event_type.id
            return changed

        since = self.history.top(month_id)
        self._setup_change(month_id, mark, label=lambda: f"{self._item(month_id, 'events', event_id).name} "
                                                         f"set as a “{event_type.name}” event")
        return self._after_linked_change(month_id, "events", event_id, since)

    # -- usual tasks during an event: "during Winter festival, Lunch cook needs 4" --

    def save_event_need(self, month_id: str, body: Json) -> Json:
        """How many people a usual task needs during an event (``people``: a number,
        0 for not needed, None for back to usual), in one step of the month. With
        ``for_type``, the event's type keeps the number for every new event of the
        type, after the month's step (Undo takes back the event's number only)."""
        event_id, task_id = str(body.get("event_id")), str(body.get("task_id"))
        event = self._item(month_id, "events", event_id)
        if event is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown event.")
        event_type = None
        if body.get("for_type"):
            event_type = next((t for t in self.catalog.event_types if t.id == event.type_id), None)
            if event_type is None:
                raise ApiError(HTTPStatus.BAD_REQUEST, "This event has no type to keep the number for.")
        task = next((t for t in self.month(month_id).tasks if t.id == task_id), None)
        people = body.get("people")
        done: List[Json] = []

        def label() -> str:
            count = done[0]["people"]
            what = "back to usual" if count is None else "not needed" if count == 0 else str(count)
            return (f"{task.name if task else 'A task'}: {what} during {event.name}"
                    + _taken_off_text(done[0]["taken_off"]))

        since = self.history.top(month_id)
        self._setup_change(month_id, lambda m: done.append(month_setup.set_event_need(m, event_id, task_id, people))
                           or done[0]["changed"], label=label)
        result = self._after_linked_change(month_id, "events", event_id, since)
        beyond = done[0]["beyond"]
        result["need"] = {"taken_off": done[0]["taken_off"], "beyond": beyond, "text": (
            f"{_count(beyond, 'person', 'people')} placed by hand {'is' if beyond == 1 else 'are'} now beyond "
            f"the number: they stay, flagged on the rota." if beyond else "")}
        if event_type is None:
            return result
        quoted = f"“{event_type.name}”"
        count = done[0]["people"]
        if count is not None and editing.live_usual_task(self.catalog, task_id) is None:
            # A task of this month only: the type keeps numbers for the typical month's tasks.
            result["for_type"] = {"changed": False, "text": f"Not kept for every new {quoted}: the typical month "
                                                            f"has no {task.name if task else 'such'} task"}
            return result
        kept = dict(event_type.needs)
        changed = editing.set_type_need(self.catalog, event_type.id, task_id, count)
        if changed:
            try:
                self.store.save_catalog(self.catalog)
            except Exception:
                event_type.needs = kept
                raise
            # Where each number comes from (as its type's…) is said against the type as it is now.
            result = {**self.month_setup(month_id), "missing_months": result["missing_months"], "need": result["need"]}
        if not changed:
            text = f"The {quoted} type already says so"
        elif count is None:
            text = f"Every new {quoted} will be as usual"
        else:
            text = f"Every new {quoted} will get it"
        result["for_type"] = {"changed": changed, "text": text}
        return result

    def save_type_need(self, body: Json) -> Json:
        """How many people a usual task needs during every new event of a type (None: as usual)."""
        # Ids as words, like every key of the numbers (a body can hold anything).
        editing.set_type_need(self.catalog, str(body.get("type_id")), str(body.get("task_id")), body.get("people"))
        return self._save_setup(catalog=True)

    # Event types, edited on their own (Tasks & Areas): they live in the catalog.

    def save_event_type(self, body: Json) -> Json:
        editing.save_event_type(self.catalog, body.get("type") or {})
        return self._save_setup(catalog=True)

    def delete_event_type(self, body: Json) -> Json:
        """Forget a type of event; events of that type keep their tasks."""
        editing.delete_event_type(self.catalog, str(body.get("id")))
        return self._save_setup(catalog=True)

    def save_type_task(self, body: Json) -> Json:
        editing.save_type_task(self.catalog, body.get("task") or {})
        return self._save_setup(catalog=True)

    def delete_type_task(self, body: Json) -> Json:
        editing.delete_type_task(self.catalog, str(body.get("type_id")), str(body.get("id")))
        return self._save_setup(catalog=True)

    def order_type_tasks(self, body: Json) -> Json:
        editing.order_type_tasks(self.catalog, str(body.get("type_id")), [str(i) for i in body.get("ids") or []])
        return self._save_setup(catalog=True)

    # -- copy or move tasks between the usual tasks and events (or event types) --

    @staticmethod
    def _copy_request(body: Json) -> Tuple[str, str, Any, bool]:
        """The body of "Copy or move tasks": ``{"from", "to", "ids", "move"}`` (see ``copy_tasks``)."""
        return str(body.get("from") or ""), str(body.get("to") or ""), body.get("ids"), body.get("move") is True

    def copy_tasks(self, month_id: str, body: Json) -> Json:
        """Copy or move tasks of a month from one place to another, in one step.

        Body: ``{"from": "usual" | <event id>, "to": "usual" | <event id>,
        "ids": [<task id>, …], "move": true | false}`` (an id of any time of a task
        in several times means the whole task).

        Answers what ``month_setup`` answers (with ``missing_months``), and under
        ``"copy"`` the report of ``taskcopy.copy_tasks``: ``{copied, move, from, to,
        names, made, left_out: [{id, name, reason}], taken_off, text, notes}``;
        ``text`` is the name of the step (what the message says, with Undo),
        ``notes`` other sentences to show with it. An event over two months follows
        in the other month; the other month's usual tasks are not changed (a note
        says so). Nothing copied: 400, ``error`` saying why, the report under
        ``"copy"``, and nothing changed.
        """
        source, dest, ids, move = self._copy_request(body)
        done: List[Json] = []

        def change(month: Month) -> bool:
            done.append(taskcopy.copy_tasks(self.catalog, month, source, dest, ids, move))
            return done[0]["copied"] > 0

        since = self.history.top(month_id)
        self._setup_change(month_id, change, label=lambda: done[0]["text"])
        report = done[0]
        if not report["copied"]:
            raise ApiError(HTTPStatus.BAD_REQUEST, report["text"], copy=report)
        events = [place for place in (source, dest) if place != taskcopy.USUAL]
        result = self._after_linked_changes(month_id, [("events", e) for e in events], since)
        usual = taskcopy.USUAL in (source, dest)
        moved_out = move and source != taskcopy.USUAL
        if usual or moved_out:
            report["notes"] += self._other_months_note(month_id, source if moved_out else events[0], usual, moved_out)
        result["copy"] = report
        return result

    def _other_months_note(self, month_id: str, event_id: str, usual: bool, moved_out: bool) -> List[str]:
        """What to say of an event that also runs in another month. ``usual``: tasks went
        to or from this month's usual tasks, those of the other month did not change (a
        month owns its tasks). ``moved_out``: tasks were moved out of the event; they
        leave it in the other month too, with whoever was placed on them there (which
        this month's count of placements taken off does not include)."""
        event = self._item(month_id, "events", event_id)
        if event is None:
            return []
        existing = set(self.store.list_months())
        others = [m for m in month_setup.months_spanned(event.start, event.end) if m != month_id and m in existing]
        if not others:
            return []
        titles = [self.month(m).title() for m in others]
        where = titles[0] if len(titles) == 1 else f"{', '.join(titles[:-1])} and {titles[-1]}"
        said = [words for on, words in ((moved_out, "whoever was placed on them there is taken off too"),
                                        (usual, "the usual tasks there are not changed")) if on]
        return [f"{event.name} also runs in {where}: {'; '.join(said)}."]

    def copy_setup_tasks(self, body: Json) -> Json:
        """Copy or move tasks of the typical month between its usual tasks and the
        event types (body as for ``copy_tasks``, with event type ids). Saved at once,
        no undo, as every change there; if saving fails, the catalog is as before.

        Answers what ``setup`` answers, with the report under ``"copy"`` (as
        ``copy_tasks``). Nothing copied: 400, ``error`` saying why, the report under
        ``"copy"``, and nothing changed.
        """
        source, dest, ids, move = self._copy_request(body)
        before = self.catalog.to_dict()
        try:
            report = taskcopy.copy_tasks(self.catalog, None, source, dest, ids, move)
            if report["copied"]:
                self.store.save_catalog(self.catalog)
        except Exception:
            kept = Catalog.from_dict(before)
            self.catalog.areas, self.catalog.tasks, self.catalog.event_types = kept.areas, kept.tasks, kept.event_types
            raise
        if not report["copied"]:
            raise ApiError(HTTPStatus.BAD_REQUEST, report["text"], copy=report)
        result = self.setup()
        result["copy"] = report
        return result

    def _after_linked_change(self, month_id: str, kind: str, item_id: str, since: Any) -> Json:
        """Spread a change to an event or closure; ``since`` is the step on top before
        it: a new one on top is the change, and keeps what the spread took off elsewhere."""
        return self._after_linked_changes(month_id, [(kind, item_id)], since)

    def _after_linked_changes(self, month_id: str, items: List[Tuple[str, str]], since: Any) -> Json:
        """Spread a change to several events or closures (``(kind, id)``), made in one
        step: what the spreads took off elsewhere is kept on that step, all together."""
        removed: Dict[str, List[Json]] = {}
        missing: List[Json] = []
        for kind, item_id in items:
            missing += [m for m in self._spread(month_id, kind, item_id, removed) if m not in missing]
        step = self.history.top(month_id)
        if removed and step is not None and step is not since:
            self.history.keep_removed(month_id, step.id, removed)
        result = self.month_setup(month_id)
        result["missing_months"] = missing
        return result

    def reapply_regulars(self, month_id: str, _body: Json) -> Json:
        around = self._around(month_id)
        placed = []
        return self._setup_change(
            month_id,
            lambda m: placed.append(months.apply_regulars(m, self.catalog, self.people, self.settings, around)) or placed[0] > 0,
            label=lambda: f"Regular week applied: {_count(placed[0], 'shift')} filled")

    # -- availability -----------------------------------------------------------

    def availability(self, month_id: str) -> Json:
        month = self.month(month_id)
        result = availability.summary(month, self.people)
        result["away_regulars"] = len(availability.away_regulars(month, self.people, self.settings))
        result["title"] = month.title()
        result["comments_until"] = month.dates()[-1]  # deleted once the month is over
        result["id"] = month_id
        result["history"] = self._history_json(month_id)
        return result

    def availability_preview(self, month_id: str, body: Json) -> Json:
        return availability.preview(self.month(month_id), self.people, text=str(body.get("text") or ""),
                                    file_bytes=_decode_file(body), filename=str(body.get("filename") or ""),
                                    salt=self.store.email_salt())

    def availability_apply(self, month_id: str, body: Json) -> Json:
        """Save the ticked replies, and remember the addresses the coordinator chose to."""
        saved = 0
        replies = list(body.get("replies") or [])

        def change(month: Month) -> bool:
            nonlocal saved
            saved = availability.apply(month, self.people, replies)
            return saved > 0

        result = self._change(month_id, change, answer=self.availability,
                              label=lambda: f"{_count(saved, 'reply', 'replies')} saved")
        remembered = 0
        for reply in replies[:availability.MAX_ROWS]:
            if reply.get("remember_email"):
                remembered += emails.remember(self.people, str(reply.get("person_id") or ""), str(reply.get("email") or ""),
                                              self.store.email_salt())
        if remembered:
            self.store.save_people(self.people)
            result = self.availability(month_id)
        result["saved"], result["remembered"] = saved, remembered
        return result

    def availability_set(self, month_id: str, body: Json) -> Json:
        person_id = str(body.get("person_id"))
        return self._change(month_id, lambda m: availability.set_person(
            m, self.people, person_id, list(body.get("unavailable") or []),
            bool(body.get("responded", True))), answer=self.availability,
            label=lambda: f"Availability changed: {self._person_name(person_id)}")

    def forget_comments(self, month_id: str, _body: Json = None) -> Json:
        """Delete the availability comments of a month everywhere they are kept:
        the month, its backups and its undo history. It cannot be undone, on purpose."""
        month = self.month(month_id)
        count = availability.forget_comments(month)
        self.history.scrub(month_id, availability.scrub_comments)  # both lists, every packed snapshot
        self.store.save_month(month)  # this may back up the old file: scrub after
        self.store.scrub_backups(month_id, availability.scrub_comments)
        transfer.scrub_safety_copies(self.store)
        self._publish()  # the shared folder's copy loses them too, at once
        result = self.availability(month_id)
        result["forgotten"] = count
        return result

    def forget_old_comments(self, today: date) -> List[str]:
        """Once a month is over, its rota no longer needs the comments: delete them."""
        done = []
        existing = set(self.store.list_months())
        for month_id in sorted(existing | set(self.store.backed_up_months())):
            year, number = (int(part) for part in month_id.split("-"))
            if (year, number) >= (today.year, today.month):
                continue
            if month_id in existing and availability.has_comments(self.month(month_id)):
                self.forget_comments(month_id)
                done.append(month_id)
            else:  # the month itself is clean, or gone: its backups may not be
                self.store.scrub_backups(month_id, availability.scrub_comments)
        transfer.scrub_safety_copies(self.store)
        return done

    # -- how long past months are kept (retention.py) --------------------------

    def retention_plan(self, keep: Any, today: date) -> Tuple[List[str], List[str]]:
        """What the retention period ``keep`` deletes on ``today``, without changing
        anything: (the months saved that ended too long ago, the ids of the people
        removed from the list whom none of the other months needs)."""
        if retention.period(keep) is None:
            return [], []  # kept for ever
        existing = self.store.list_months()
        if not retention.up_to_date(existing, today):
            return [], []  # a wrong clock, or an old copy brought back: nothing goes
        months = retention.expired(existing, today, keep)
        kept = [self.month(m) for m in existing if m not in months]
        return months, retention.orphans(self.people, self.catalog, kept, today)

    def apply_retention(self, today: date) -> Json:
        """Delete what the retention period of Settings no longer keeps: each month that
        ended too long ago, everywhere this computer keeps it (its file, its backups,
        its folder of exported files, its place in the safety copies, its undo history),
        then the people removed from the list on none of the months kept (``erase``).
        It cannot be undone, on purpose. Returns {"months", "people", "note"}.

        The other computers apply the same rule themselves (Settings travel), and sync
        never offers a month older than this computer's rule (``Sync._local``,
        ``Sync._units``). The people are left to the computer that may edit: they are
        then taken from it, rather than deleted here too and both lists to choose from."""
        keep = self.settings.keep_past_months
        if retention.period(keep) is None or not retention.up_to_date(self.store.list_months(), today):
            return {"months": [], "people": 0, "note": ""}
        months, people = self.retention_plan(keep, today)
        exports = self.exports_folder()
        # Also what remains of a month already gone (removed by an import): its backups, its exports.
        leftovers = set(self.store.backed_up_months())
        if exports.is_dir():
            leftovers |= {p.name for p in exports.iterdir() if retention.MONTH_ID.match(p.name)}
        for month_id in sorted(set(months) | set(retention.expired(leftovers, today, keep))):
            self.store.delete_month(month_id)
            self.history.drop(month_id)
            for kept in (self._months, self._proposals, self._suggested):
                kept.pop(month_id, None)
            folder = self.exports_folder(month_id)
            try:
                if folder.is_symlink() or folder.is_file():
                    folder.unlink()
                elif folder.is_dir():
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass  # a file open in another program: what stays is a leftover, deleted the next day
        transfer.forget_months(self.store, lambda month_id: bool(retention.expired([month_id], today, keep)))
        if people and self.sync.pen()["read_only"]:
            people = []  # another computer edits: it deletes them, and this one takes its list
        if people:
            self.erase(people, today)  # sends the change itself
        elif months:
            self._publish()  # the meeting place's copy loses them too, at once
        return {"months": months, "people": len(people), "note": retention.note(months, len(people), keep)}

    def _retain(self, today: date) -> Json:
        """``apply_retention`` where a problem (a full disk, a locked file) must not stop the
        program from starting, nor hide that an import or a setting was saved."""
        try:
            return self.apply_retention(today)
        except Exception:  # noqa: BLE001 — tried again the next day or at the next start
            traceback.print_exc()
            return {"months": [], "people": 0, "note": "The rotas older than the time chosen could not all be deleted. "
                                                       "Rota Planner tries again tomorrow, or when it next starts."}

    def _tell(self, done: Json) -> None:
        """What the retention period deleted without being asked: said to the next page that opens."""
        if done["note"]:
            self._notice = f"{self._notice} {done['note']}".strip()

    def daily(self, today: Optional[date] = None) -> None:
        """Called before every request: on the first of a new day, apply the rules that
        depend on the date (comments of a month that is over, the retention period).
        Costs nothing the rest of the day."""
        today = today or date.today()
        if self._day == today:
            return
        with self.lock:
            if self._day == today:
                return
            self._day = today
            try:
                self.forget_old_comments(today)
            except Exception:  # noqa: BLE001 — never stops the request; tried again tomorrow or at the next start
                traceback.print_exc()
            self._tell(self._retain(today))

    def availability_comment(self, month_id: str, body: Json) -> Json:
        done = bool(body.get("done"))
        # No name: a step about a comment says nothing about whose it is.
        return self._change(month_id, lambda m: availability.mark_comment(m, str(body.get("person_id")), done),
                            answer=self.availability,
                            label="Comment marked as read" if done else "Comment marked as not read")

    def free_regulars(self, month_id: str, _body: Json) -> Json:
        freed = 0

        def change(month: Month) -> bool:
            nonlocal freed
            freed = availability.free_away_regulars(month, self.people, self.settings)
            return freed > 0

        result = self._change(month_id, change, answer=self.availability,
                              label=lambda: f"{_count(freed, 'regular shift')} freed: people away")
        result["freed"] = freed
        return result

    def assign(self, month_id: str, body: Json) -> Json:
        around = self._around(month_id)
        task_id, iso = str(body.get("task_id", "")), str(body.get("date", ""))
        placed: Dict[str, Optional[Assignment]] = {}

        def change(month: Month) -> bool:
            reason = body.get("reason")
            placed["before"] = month.find_assignment(task_id, iso, to_int(body.get("position")))
            try:
                placed["now"] = months.assign(
                    month, self.people, self.settings,
                    str(body.get("task_id", "")), str(body.get("date", "")), to_int(body.get("position")),
                    person_id=str(body.get("person_id") or ""), guest=str(body.get("guest") or ""),
                    guest_kind=str(body.get("guest_kind") or ""),
                    force=bool(body.get("force")), reason=str(reason) if reason is not None else None,
                    around=around,
                )
                return True
            except months.RuleViolation as violation:
                raise ApiError(
                    HTTPStatus.CONFLICT, str(violation),
                    findings=[{"severity": f.severity, "message": f.message} for f in violation.findings],
                ) from violation

        def label() -> str:
            made, before = placed["now"], placed.get("before")
            text = f"{self._who(made)} → {self._shift(month_id, task_id, iso)}"
            if before is not None and self._who(before) != self._who(made):
                text += f", instead of {self._who(before)}"
            return text + (" (assigned anyway)" if made.forced_reason is not None else "")

        return self._change(month_id, change, label=label)

    def clear(self, month_id: str, body: Json) -> Json:
        task_id, iso, position = str(body.get("task_id", "")), str(body.get("date", "")), to_int(body.get("position"))
        was = self.month(month_id).find_assignment(task_id, iso, position)
        return self._change(month_id, lambda month: months.clear(month, task_id, iso, position),
                            label=lambda: f"{self._shift(month_id, task_id, iso)} left open (was {self._who(was)})")

    def set_note(self, month_id: str, body: Json) -> Json:
        task_id, iso, note = str(body.get("task_id", "")), str(body.get("date", "")), str(body.get("note") or "")
        # The note's own words never go into the name of the step.
        return self._change(month_id, lambda month: months.set_note(
            month, task_id, iso, to_int(body.get("position")), note),
            label=lambda: f"{'Note saved' if note.strip() else 'Note removed'}: {self._shift(month_id, task_id, iso)}")

    def highlight(self, month_id: str, body: Json) -> Json:
        task_id, iso, on = str(body.get("task_id", "")), str(body.get("date", "")), bool(body.get("on"))
        return self._change(
            month_id,
            lambda month: months.set_wanted(month, self.people, self.settings, task_id, iso,
                                            to_int(body.get("position")), on),
            label=lambda: f"{'Highlighted to fill' if on else 'Highlight removed'}: {self._shift(month_id, task_id, iso)}",
        )

    def headcount(self, month_id: str, body: Json) -> Json:
        count = body.get("count")
        number = None if count is None else to_int(count)
        task_id, iso = str(body.get("task_id", "")), str(body.get("date", ""))
        said = ("back to the usual number" if number is None else "not needed that day" if number == 0
                else f"{number} needed")
        return self._change(month_id, lambda month: months.set_headcount(month, task_id, iso, number),
                            label=lambda: f"{self._shift(month_id, task_id, iso)}: {said}")

    def set_time(self, month_id: str, body: Json) -> Json:
        data = None if body.get("clear") else body
        task_id, iso = str(body.get("task_id", "")), str(body.get("date", ""))
        said = "back to the usual time" if data is None else "time changed for that day"
        return self._change(month_id, lambda month: months.set_time(month, task_id, iso, data),
                            label=lambda: f"{self._shift(month_id, task_id, iso)}: {said}")

    # -- undo, redo, and going back several steps ---------------------------------

    def undo(self, month_id: str, body: Json) -> Json:
        return self._one_step(month_id, "undo", body or {})

    def redo(self, month_id: str, body: Json) -> Json:
        return self._one_step(month_id, "redo", body or {})

    def _one_step(self, month_id: str, direction: str, body: Json) -> Json:
        """Undo or redo the last step. With ``expect`` (the step a message offered to
        undo), refuse if another step is on top now: never undo the wrong change."""
        top = self.history.top(month_id, redo=direction == "redo")
        if top is None:
            raise ApiError(HTTPStatus.CONFLICT, "Nothing to undo." if direction == "undo" else "Nothing to redo.")
        expect = body.get("expect")
        if expect is not None and str(expect) != str(top.id):
            raise ApiError(HTTPStatus.CONFLICT,
                           "Something else was changed since. Open Recent changes to choose where to go back to.")
        return self._restore(month_id, direction, 1)

    def history_go(self, month_id: str, body: Json) -> Json:
        """From the list of recent changes: in the undo list, go back to before that step;
        in the redo list, redo up to and including it."""
        try:
            direction, count = self.history.find(month_id, body.get("to"))
        except KeyError:
            raise ApiError(HTTPStatus.CONFLICT, "This list is out of date: open it again.") from None
        return self._restore(month_id, direction, count)

    def _restore(self, month_id: str, direction: str, count: int) -> Json:
        """Cross ``count`` steps of a month's history at once, save once, and say what was done."""
        current = self.month(month_id)
        undo, redo = self.history.stacks(month_id)
        crossed = list(reversed((undo if direction == "undo" else redo)[-count:]))  # in the order they are crossed
        first = crossed[0] if crossed else None
        step = self.history.move(month_id, direction, count, current.to_dict(), self._waiting(month_id))
        restored = Month.from_dict(unpack(step.snapshot))
        restored.mailed = dict(current.mailed)  # an e-mail sent cannot be undone: who got one stays known
        self._months[month_id] = restored
        suggestions_back = False
        if step.proposals is not None:  # a step crossed had accepted suggestions: as they were then
            proposals, suggested = step.proposals
            self._proposals[month_id] = list(proposals)
            if suggested:
                self._suggested[month_id] = suggested
            else:
                self._suggested.pop(month_id, None)
            suggestions_back = direction == "undo" and bool(proposals)
        spread = self._settle_linked(current, restored, crossed)
        self.store.save_month(restored)
        self._spread_crossed(month_id, crossed, spread)
        result = self.month_view(month_id)
        if direction == "undo" and count == 1:
            text = f"Undone: {step.label}" + (". They are shown dashed again." if suggestions_back else "")
            back_label = "Redo"
        elif direction == "undo":
            text = f"Went back {count} changes, to before “{step.label}”" + (
                ". The suggestions are shown dashed again." if suggestions_back else "")
            back_label = "Redo them"
        elif count == 1:
            text, back_label = f"Redone: {step.label}", "Undo"
        else:
            text, back_label = f"{count} changes redone", "Undo them"
        # The way back: the first step crossed is now the far end of what was crossed.
        result["did"] = {"text": text, "back": first.id if first else step.id, "back_label": back_label}
        return result

    def _history_json(self, month_id: str) -> Json:
        """What the arrows and the Assistant say about a month's history."""
        undo, redo = self.history.stacks(month_id)
        auto = None
        for later, step in enumerate(reversed(undo[-(AUTO_SHOWN_FOR + 1):])):
            if step.kind == AUTO:
                auto = {"id": step.id,
                        "text": f"{step.label}." if not later else f"{step.label}, then {_count(later, 'more change')}.",
                        "button": "Undo" if not later else f"Undo all {later + 1}"}
                break
        return {
            "undo": {"id": undo[-1].id, "label": undo[-1].label} if undo else None,
            "redo": {"id": redo[-1].id, "label": redo[-1].label} if redo else None,
            "auto": auto,
        }

    def history_list(self, month_id: str) -> Json:
        """Recent changes of a month, newest first, and those undone (which can be redone)."""
        undo, redo = self.history.stacks(month_id)
        now = time.time()

        def row(step: Any, count: int) -> Json:
            return {"id": step.id, "label": step.label, "kind": step.kind, "when": ago(step.at, now), "count": count}

        title = self.month(month_id).title()
        return {
            "id": month_id,
            "title": f"Recent changes · {title}",
            "steps": [row(step, depth) for depth, step in enumerate(reversed(undo), start=1)],
            # Newest change first, as the steps: the last of these is the next to redo.
            "undone": [row(step, len(redo) - index) for index, step in enumerate(redo)],
            "empty": f"Nothing to undo in {title} yet. What you change appears here until Rota Planner is closed.",
            "note": self.history.note(month_id),
        }

    @staticmethod
    def _linked_state(month: Month) -> Dict[Tuple[str, str], Any]:
        """The events (with their tasks) and closures of a month, by ``(kind, id)``, to compare."""
        found: Dict[Tuple[str, str], Any] = {}
        for kind in month_setup.LINKED_KINDS:
            for item in getattr(month, kind):
                tasks = [t.to_dict() for t in month_setup.event_tasks(month, item.id)] if kind == "events" else []
                found[(kind, item.id)] = (item.to_dict(), tasks)
        return found

    @staticmethod
    def _differing(old: Dict[Tuple[str, str], Any], new: Dict[Tuple[str, str], Any]) -> FrozenSet[Tuple[str, str]]:
        return frozenset(key for key in set(old) | set(new) if old.get(key) != new.get(key))

    def _settle_linked(self, current: Month, restored: Month, crossed: List[Step]) -> Dict[Tuple[str, str], Step]:
        """After crossing steps, give each event and closure of the restored month its right form.

        One that a crossed step changed takes the form the last of those steps (in
        the order crossed) leaves it in. Any other keeps its current form: it was
        changed from another month since, and undoing a step here must not undo
        that silently (in the other month too). Placements of the restored month on
        tasks the event no longer has go, as with any change of the event
        (``sync_item``). Returns those to spread to the other months: the ones a
        crossed step changed and that are no longer as they are now, each with the
        last step that changed it.
        """
        changed_by: Dict[Tuple[str, str], Step] = {}
        for step in crossed:
            for key in step.linked:
                changed_by[key] = step
        now, then = self._linked_state(current), self._linked_state(restored)
        states: Dict[int, Tuple[Month, Dict[Tuple[str, str], Any]]] = {}

        def left_by(step: Step) -> Tuple[Month, Dict[Tuple[str, str], Any]]:
            """The month as crossing ``step`` leaves it, and its linked items."""
            if step is crossed[-1]:
                return restored, then  # as restored, before anything is adjusted here
            if step.id not in states:
                month = Month.from_dict(unpack(step.snapshot))
                states[step.id] = month, self._linked_state(month)
            return states[step.id]

        spread: Dict[Tuple[str, str], Step] = {}
        for key in sorted(set(now) | set(then) | set(changed_by)):
            source, forms = left_by(changed_by[key]) if key in changed_by else (current, now)
            wanted = forms.get(key)
            if then.get(key) != wanted:
                kind, item_id = key
                item = next((x for x in getattr(source, kind) if x.id == item_id), None)
                tasks = month_setup.event_tasks(source, item_id) if kind == "events" else []
                month_setup.sync_item(restored, kind, item_id, item, tasks, source.areas)
            if key in changed_by and now.get(key) != wanted:
                spread[key] = changed_by[key]
        return spread

    def _spread_crossed(self, month_id: str, crossed: List[Step], spread: Dict[Tuple[str, str], Step]) -> None:
        """Take the events and closures the crossed steps changed to the other months,
        and put back there the placements these steps took off the last time they
        were crossed (or made). What this spread takes off is kept on the step that
        changed the item, for the next crossing the other way. Nothing is recorded
        in the other months' own histories."""
        removed: Dict[int, Dict[str, List[Json]]] = {}
        for (kind, item_id), step in spread.items():
            self._spread(month_id, kind, item_id, removed.setdefault(step.id, {}))
        existing = set(self.store.list_months())
        for step in reversed(crossed):  # the step nearest to the state reached goes first
            for other_id, placements in (step.removed or {}).items():
                if other_id in existing and other_id != month_id:
                    self._change(other_id, lambda m, back=placements: month_setup.put_back(m, back) > 0,
                                 answer=lambda _: {}, record=False)
        for step in crossed:
            if step.removed or removed.get(step.id):
                self.history.keep_removed(month_id, step.id, removed.get(step.id))

    # -- permanent set-up: people, skills, areas, tasks, regular week ---------

    def setup(self) -> Json:
        """Everything the set-up screens show."""
        return {
            "catalog": self.catalog.to_dict(),
            # Each skill with who holds it and the tasks that need it (the Skills window).
            "skills": editing.skills_overview(self.catalog, self.people, self._task_configs()),
            "event_types": self._event_types_json(),
            "event_days": EVENT_TASK_DAYS,
            "people": [emails.public(p) for p in self.people],
            "settings": self.settings.to_dict(),
            "frequencies": FREQUENCIES,
            "regular_load": editing.regular_load(self.catalog),
            "colours": list(editing.AREA_COLOURS),
            "weekdays": list(WEEKDAY_KEYS),
            "months": self.store.list_months(),
        }

    def _save_setup(self, people: bool = False, catalog: bool = False, settings: bool = False) -> Json:
        if people:
            retention.mark_removed(self.people, date.today())
            self.store.save_people(self.people)
        if catalog:
            self.store.save_catalog(self.catalog)
        if settings:
            self.store.save_settings(self.settings)
        return self.setup()

    def save_person(self, body: Json) -> Json:
        editing.save_person(self.people, self.catalog, body.get("person") or {}, salt=self.store.email_salt())
        return self._save_setup(people=True)

    def erase_person(self, body: Json) -> Json:
        """Delete someone for good (the right to erasure), only once removed from the list:
        see ``erase``. It cannot be undone, on purpose."""
        person = next((p for p in self.people if p.id == str(body.get("person_id") or "")), None)
        if person is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "This person is not in the list any more.")
        if not person.archived:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"Only someone removed from the list can be deleted for good. "
                                                   f"Remove {person.name} from the list first.")
        self.erase({person.id}, date.today())
        return self.setup()

    def erase(self, ids: Iterable[str], today: date) -> List[str]:
        """Delete these people for good, everywhere this computer keeps them: their cards,
        regulars, replies and places in every month (``erasure.py``: past places stay,
        shown "Former resident"; those still to come open), the backups of every file, the safety copies and the
        undo history; then the other computers get it. Returns the months changed."""
        ids = {i for i in ids if any(p.id == i for p in self.people)}
        if not ids:
            return []
        names = erasure.names_of(self.people, ids)
        regulars = len(self.catalog.regulars)
        months = [self._months.get(m) or self.store.load_month(m) for m in self.store.list_months()]
        changed = erasure.erase(self.people, self.catalog, months, ids, today)
        # The list keeps their ids (never their names): the other computers delete them from
        # their own copies, and an older copy put back never brings them back.
        self.store.save_people(self.people, erased=ids)  # each save may back up the old file: scrub after
        if len(self.catalog.regulars) != regulars:
            self.store.save_catalog(self.catalog)
        for month in months:
            if month.id in changed:
                self.store.save_month(month)
        transfer.scrub_people(self.store, ids, names, {p.name for p in self.people}, today)
        # Undo would bring them back, and the steps' names may name them: every month starts afresh.
        for month_id in set(changed) | set(self.history.months()):
            self.history.drop(month_id, note=ERASED_NOTE)
        self._proposals, self._suggested = {}, {}
        self._publish()  # the meeting place's copy loses them too, at once
        return changed

    def person_skill(self, body: Json) -> Json:
        editing.set_person_skill(self.people, self.catalog, str(body.get("person_id")),
                                 str(body.get("skill_id")), bool(body.get("on")))
        return self._save_setup(people=True)

    def import_people_preview(self, body: Json) -> Json:
        return people_import.preview(self.people, self.catalog, text=str(body.get("text") or ""),
                                     file_bytes=_decode_file(body), filename=str(body.get("filename") or ""),
                                     salt=self.store.email_salt())

    def import_people_apply(self, body: Json) -> Json:
        rows = list(body.get("rows") or [])
        salt = self.store.email_salt()
        added = people_import.apply(self.people, self.catalog, rows, salt)
        remembered = people_import.remember_emails(self.people, rows, salt)
        result = self._save_setup(people=True)
        result["added"], result["remembered"] = len(added), remembered
        return result

    def save_skill(self, body: Json) -> Json:
        skill = editing.save_skill(self.catalog, body.get("skill") or {})
        for person_id in body.get("people") or []:  # "who can do this?" when creating it
            editing.set_person_skill(self.people, self.catalog, str(person_id), skill.id, True)
        return self._save_setup(people=True, catalog=True)

    def _task_configs(self) -> List[Any]:
        """The configurations besides the typical month whose tasks may need a skill:
        every month, and the task templates."""
        return [self.month(m) for m in self.store.list_months()] + list(self.templates)

    def delete_skill(self, body: Json) -> Json:
        editing.delete_skill(self.catalog, self.people, str(body.get("id")), self._task_configs())
        return self._save_setup(people=True, catalog=True)

    def set_regular(self, body: Json) -> Json:
        editing.set_regular(self.catalog, self.people, body)
        return self._save_setup(catalog=True)

    def save_settings(self, body: Json) -> Json:
        data = body.get("settings") or {}
        if "keep_past_months" not in data:
            editing.save_settings(self.settings, data)
            return self._save_setup(settings=True)
        # How long past months are kept: what a shorter period deletes at once is asked first.
        trial = copy.deepcopy(self.settings)
        editing.save_settings(trial, data)  # checks the values before anything changes
        months, people = self.retention_plan(trial.keep_past_months, date.today())
        warning = retention.warning(months, len(people)) if months or people else ""
        if warning and body.get("confirmed") != warning:  # yes to exactly this, not to more
            raise ApiError(HTTPStatus.CONFLICT, warning, confirm=True,
                           months=[retention.title(m) for m in months], people=len(people))
        editing.save_settings(self.settings, data)
        self.store.save_settings(self.settings)
        done = self._retain(date.today())
        return {**self.setup(), "retention": done["note"]}

    def message_preview(self, body: Json) -> Json:
        """What a schedule message looks like with these words (nothing is saved)."""
        greeting = editing.message_words(body.get("message_greeting"), editing.GREETING_LENGTH)
        closing = editing.message_words(body.get("message_closing"), editing.CLOSING_LENGTH)
        subject = editing.message_subject(body.get("message_subject", self.settings.message_subject))
        today = date.today()
        return {"text": personal.sample_message(today, self.settings.centre_name, greeting, closing),
                "subject": personal.subject_text(subject, today.strftime("%B %Y"))}

    # -- task configurations: each month has its own; "typical" starts new ones

    def _target(self, scope: str) -> editing.TaskConfig:
        return self.catalog if scope == TYPICAL else self.month(scope)

    def config(self, scope: str) -> Json:
        """Areas and tasks of a month (or of the typical month), and where else to copy from."""
        scope = scope or TYPICAL
        target = self._target(scope)
        months = self.store.list_months()
        month = None if scope == TYPICAL else target
        return {
            "scope": scope,
            "title": "Typical month" if scope == TYPICAL else target.title(),
            "areas": [a.to_dict() for a in target.areas],
            # Each with what the month's events (or the event types) say for it: its form and its card show it.
            "tasks": [{**t.to_dict(), "during": month_setup.during_events(
                t, month.events if month else self.catalog.event_types, typical=month is None)}
                for t in target.tasks if not t.event_id],
            # A month's events with their own tasks, as Set up has them (the board shows each one).
            "events": [self._event_json(e, month) for e in month.events] if month else [],
            "area_event_tasks": self._area_event_tasks(month) if month else {},
            "event_days": EVENT_TASK_DAYS,
            "origin_legend": month_setup.ORIGIN_LEGEND,
            "scopes": [{"id": m, "title": self.month(m).title()} for m in reversed(months)]
                      + [{"id": TYPICAL, "title": "Typical month"}],
            "sources": self._sources(exclude=scope),
            "templates": [{"id": t.id, "name": t.name, "tasks": len(t.tasks), "created": t.created}
                          for t in self.templates],
            # A month's tasks can be undone like its rota; the typical month's cannot.
            "history": None if scope == TYPICAL else self._history_json(scope),
        }

    def _edit_config(self, body: Json, edit: Callable[[editing.TaskConfig], Any], label: Label = "Change") -> Json:
        """Apply ``edit`` to the configuration named by ``body["scope"]`` and save it.

        A month's configuration is part of the month, so the change can be undone
        from the rota like any other (``label`` names it); the typical month's cannot.
        """
        scope = str(body.get("scope") or TYPICAL)
        if scope == TYPICAL:
            edit(self.catalog)
            self.store.save_catalog(self.catalog)
        else:
            self._change(scope, lambda month: edit(month) is not False, answer=lambda _: {}, label=label)
        return self.config(scope)

    def _config_verb(self, body: Json, kind: str, key: str) -> str:
        """"added" or "changed": is the item sent already in the configuration?"""
        target = self._target(str(body.get("scope") or TYPICAL))
        item_id = (body.get(key) or {}).get("id")
        return "changed" if any(x.id == item_id for x in getattr(target, kind)) else "added"

    def save_area(self, body: Json) -> Json:
        saved = []
        verb = self._config_verb(body, "areas", "area")
        return self._edit_config(body, lambda c: saved.append(editing.save_area(c, body.get("area") or {})),
                                 label=lambda: f"Area {verb}: {saved[0].name}")

    def order_areas(self, body: Json) -> Json:
        return self._edit_config(body, lambda c: editing.reorder(c.areas, [str(i) for i in body.get("ids") or []]),
                                 label="Areas put in another order")

    def save_task(self, body: Json) -> Json:
        saved = []
        verb = self._config_verb(body, "tasks", "task")
        return self._edit_config(body, lambda c: saved.append(editing.save_task(c, self.catalog, body.get("task") or {})),
                                 label=lambda: f"Task {verb}: {saved[0].name}")

    def task_times(self, body: Json) -> Json:
        """For the task form, as the times are typed: how long that is, and which
        parts of the day it covers (nothing is saved). Without both times: nothing to say."""
        start, end = str(body.get("start") or ""), str(body.get("end") or "")
        hours = editing.duration_hours(start, end)
        return {"hours": hours, "periods": editing.periods_for_times(start, end) if hours is not None else None}

    def starting_points(self, query: Dict[str, str]) -> Json:
        """"Start from" in the form of a new task of an event or of an event type: the
        tasks it can start from, as ready-made form fields (``editing.starting_point``).

        ``scope``: the month of the event (its areas, its usual tasks and its other
        events), or the typical month for an event type (its usual tasks; no event).
        ``event`` / ``type``: the one being edited, left out of the list. Nothing is saved.
        """
        scope = str(query.get("scope") or TYPICAL)
        target = self._target(scope)
        areas = [a for a in target.areas if not a.archived]
        area_ids, skill_ids = {a.id for a in areas}, {s.id for s in self.catalog.skills}
        subject = (next((t for t in self.catalog.event_types if t.id == query.get("type")), None) if scope == TYPICAL
                   else next((e for e in target.events if e.id == query.get("event")), None))
        needs = demand.event_needs(subject)  # what it says for the usual tasks

        def times_label(pieces: List[Task]) -> str:
            if len(pieces) == 1:
                return pieces[0].name
            return f"{pieces[0].name}: {' · '.join(p.time_text() or 'any time' for p in pieces)}"

        def entries(tasks: List[Task]) -> List[Json]:
            return [{"label": times_label(pieces), "fields": editing.starting_point(pieces, area_ids, skill_ids)}
                    for pieces in editing.task_groups(tasks)]

        usual = [{"label": f"{area.name} › {task.name}",
                  "fields": editing.starting_point([task], area_ids, skill_ids, needs)}
                 for area in areas for task in target.tasks
                 if task.area_id == area.id and not task.event_id and not task.archived]
        groups = [{"kind": "usual", "label": "Usual tasks", "tasks": usual}]
        groups += [{"kind": "type", "label": f"{t.name} (event type)", "tasks": entries(t.tasks)}
                   for t in self.catalog.event_types if t.id != query.get("type")]
        if scope != TYPICAL:
            groups += [{"kind": "event", "label": e.name, "tasks": entries(month_setup.event_tasks(target, e.id))}
                       for e in target.events if e.id != query.get("event")]
        return {"scope": scope, "groups": [g for g in groups if g["tasks"]]}

    def copy_choices(self, query: Dict[str, str]) -> Json:
        """What the window "Copy or move tasks" shows (``taskcopy.choices``), with
        ``scope`` (a month's id, or ``typical``) and ``from`` (``usual``, or the id of
        an event of that month / of an event type). Nothing is saved."""
        scope = str(query.get("scope") or TYPICAL)
        month = None if scope == TYPICAL else self.month(scope)
        return {"scope": scope, **taskcopy.choices(self.catalog, month, query.get("from") or taskcopy.USUAL)}

    def duplicate_task(self, body: Json) -> Json:
        made = []
        return self._edit_config(body, lambda c: made.append(editing.duplicate_task(c, str(body.get("id")))),
                                 label=lambda: f"Task duplicated: {made[0].name}")

    def order_tasks(self, body: Json) -> Json:
        return self._edit_config(body, lambda c: editing.reorder(c.tasks, [str(i) for i in body.get("ids") or []]),
                                 label="Tasks put in another order")

    def use_config(self, body: Json) -> Json:
        """Give a month the configuration of another month, a template or the typical month."""
        scope, source = str(body.get("scope") or ""), str(body.get("source") or "")
        if scope == TYPICAL:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose a month to change.")
        if source == f"month:{scope}":
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose another month.")
        origin = self._source(source)
        removed = 0

        def change(month: Month) -> None:
            nonlocal removed
            removed = editing.use_configuration(month, origin)

        name = next((s["label"] for s in self._sources() if s["id"] == source), "another configuration")
        result = self._edit_config(body, change, label=lambda: f"Tasks and areas taken from {name}" + (
            f" · {_count(removed, 'placement')} taken off" if removed else ""))
        result["removed"] = removed
        return result

    def save_template(self, body: Json) -> Json:
        scope = str(body.get("scope") or TYPICAL)
        name = " ".join(str(body.get("name") or "").split())[:80]
        if not name:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Give the template a name.")
        source = self._target(scope)
        self.templates.append(ConfigTemplate(
            id=new_id("template"), name=name, areas=copy.deepcopy(source.areas),
            tasks=[copy.deepcopy(t) for t in source.tasks if not t.event_id], created=date.today().isoformat(),
        ))
        self.store.save_templates(self.templates)
        return self.config(scope)

    def delete_template(self, body: Json) -> Json:
        self.templates = [t for t in self.templates if t.id != body.get("id")]
        self.store.save_templates(self.templates)
        return self.config(str(body.get("scope") or TYPICAL))

    # -- printing and exporting ---------------------------------------------

    def _document(self, month_id: str, kind: str, query: Dict[str, str]) -> documents.Document:
        """One of the printed documents of a month, with the options chosen, its
        header saying which version it follows (or that it is a draft)."""
        document = self._document_body(month_id, kind, query)
        month = self.month(month_id)
        has_changes = bool(month.versions) and bool(versions.changes(month, self.people, self.settings))
        document.stamp = versions.stamp(month, date.today(), has_changes)
        return document

    def _document_body(self, month_id: str, kind: str, query: Dict[str, str]) -> documents.Document:
        month = self.month(month_id)
        times = query.get("times", "1") != "0"
        if kind == "event":
            event = next((e for e in month.events if e.id == query.get("event")), None)
            if event is None:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Choose an event.")
            existing = set(self.store.list_months())
            parts, missing = [], []
            for other_id in month_setup.months_spanned(event.start, event.end):
                if other_id not in existing:
                    missing.append(f"{calendar.month_name[int(other_id[5:])]} {other_id[:4]}")
                    continue
                other = self.month(other_id)
                parts.append((sheet.build_sheet(other, self.people, self.settings),
                              [d for d in event.dates() if d.startswith(other_id)]))
            return documents.event_rota(event.name, event.start, event.end, parts, missing,
                                        one_day_per_page=query.get("per_page", "1") != "0", show_times=times)
        if kind == "people":
            chosen = [query["person"]] if query.get("person") else None
            return personal.personal_rotas(month, self.people, personal.shifts_of(month, self.people, self.settings),
                                           chosen, page_each=query.get("per_page") == "1")
        printed = sheet.build_sheet(month, self.people, self.settings)
        if kind == "month":
            return documents.monthly(printed, self._print_template(query))
        if kind == "weekly":
            areas = [a for a in query.get("areas", "").split(",") if a]
            return documents.weekly(printed, area_ids=areas or None, show_times=times)
        if kind == "open":
            return documents.open_shifts(printed, only_wanted=query.get("wanted") == "1")
        raise ApiError(HTTPStatus.NOT_FOUND, "Unknown document.")

    def _print_template(self, query: Dict[str, str]) -> PrintTemplate:
        """The template named in the address, else one made of the options given."""
        chosen = next((t for t in self.settings.print_templates if t.id == query.get("template")), None)
        if chosen is not None:
            return chosen
        size = {"a4": "a4x2"}.get(query.get("paper", "a3"), query.get("paper", "a3"))
        return PrintTemplate(id="", name="Rota", size=size if size in PRINT_SIZES else "a3",
                             show_times=query.get("times", "1") != "0")

    def print_page(self, month_id: str, kind: str, query: Dict[str, str]) -> str:
        """A document as an HTML page for the browser (preview and Print)."""
        return documents.page(self._document(month_id, kind, query), standalone=False)

    def exports_folder(self, month_id: str = "") -> Path:
        folder = self.store.root / "exports"
        return folder / month_id if month_id else folder

    def export_pdf(self, month_id: str, body: Json) -> Json:
        """Save a document in the exports folder: the Excel file, everyone's
        calendar files, or a printed document as PDF. Runs without the lock held
        while a browser makes a PDF, so the program stays responsive."""
        query = {str(k): str(v) for k, v in (body.get("options") or {}).items()}
        if body.get("doc") in ("xlsx", "calendars"):
            with self.lock:
                return self._export_file(month_id, str(body["doc"]))
        with self.lock:
            document = self._document(month_id, str(body.get("doc") or ""), query)
            html = documents.page(document, standalone=True)
            target = self.exports_folder(month_id) / f"{_safe_filename(document.filename)}.pdf"
        browser = pdf.find_browser()
        if browser is None:
            return {"saved": False, "reason": "no_browser"}
        try:
            pdf.html_to_pdf(html, target, browser)
        except pdf.PdfError as error:
            raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, str(error)) from error
        return {"saved": True, "name": target.name, "folder": str(target.parent)}

    def _export_file(self, month_id: str, kind: str) -> Json:
        month = self.month(month_id)
        folder = self.exports_folder(month_id)
        folder.mkdir(parents=True, exist_ok=True)
        if kind == "xlsx":
            printed = sheet.build_sheet(month, self.people, self.settings)
            has_changes = bool(month.versions) and bool(versions.changes(month, self.people, self.settings))
            stamp = versions.stamp(month, date.today(), has_changes)
            target = folder / f"Rota {month.title()}.xlsx"
            target.write_bytes(xlsx_rota.workbook(printed, stamp))
            return {"saved": True, "name": target.name, "folder": str(folder)}
        calendars = folder / "calendars"
        calendars.mkdir(exist_ok=True)
        shifts = personal.shifts_of(month, self.people, self.settings)
        count = 0
        for person in self.people:
            if shifts.get(person.id):
                text = personal.calendar(month, person, shifts[person.id], self.settings.centre_name)
                (calendars / f"{_safe_filename(person.name)}.ics").write_text(text, encoding="utf-8", newline="")
                count += 1
        return {"saved": True, "name": f"{count} calendar files", "folder": str(calendars)}

    def personal(self, month_id: str, query: Dict[str, str]) -> Json:
        """One person's message, calendar file and address, for Publish and the e-mail window."""
        month = self.month(month_id)
        person = next((p for p in self.people if p.id == query.get("person")), None)
        if person is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose a person.")
        mine = personal.shifts_of(month, self.people, self.settings).get(person.id, [])
        return {
            "name": person.name, "full": f"{person.first_name} {person.last_name}".strip() or person.name,
            "shifts": len(mine), "email": person.email, "mailed": month.mailed.get(person.id, -1) == self._mail_version(month),
            "message": self._message(month, person, mine),
            "calendar_name": f"{_safe_filename(person.name)} - rota {month.title()}.ics",
            "calendar": personal.calendar(month, person, mine, self.settings.centre_name),
        }

    def _message(self, month: Month, person: Any, shifts: List[Any]) -> str:
        s = self.settings
        return personal.message(month, person, shifts, s.centre_name, s.message_greeting, s.message_closing)

    def messages(self, month_id: str) -> Json:
        """Everyone's schedule message at once, so picking a person is instant."""
        month = self.month(month_id)
        shifts = personal.shifts_of(month, self.people, self.settings)
        people = [p for p in self.people if not p.archived and (p.active or shifts.get(p.id))]
        version = self._mail_version(month)
        return {"people": [{
            "id": p.id, "name": p.name, "full": f"{p.first_name} {p.last_name}".strip() or p.name,
            "shifts": len(shifts.get(p.id, [])), "hours": round(sum(s.hours for s in shifts.get(p.id, [])), 2),
            "message": self._message(month, p, shifts.get(p.id, [])),
            # Whether an address is kept, and whether this version was e-mailed to them (never the address).
            "has_email": bool(p.email), "mailed": month.mailed.get(p.id, -1) == version,
        } for p in sorted(people, key=lambda p: p.name.lower())]}

    # -- e-mailing the schedules (optional, mail.py) -------------------------------

    def mail_info(self) -> Json:
        return self.mail.describe()

    def mail_save(self, body: Json) -> Json:
        try:
            self.mail.save(body.get("account") or {}, link=self.sync.mail_link())
        except mail.MailError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from None
        return self.mail.describe()

    def mail_script(self, _body: Json) -> Json:
        """The Google script to paste for sending without an app password, and its settings."""
        return {"ok": True, **self.mail.script(self.sync.mail_link())}

    def mail_remove(self, _body: Json) -> Json:
        try:
            self.mail.remove()
        except mail.MailError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from None
        return self.mail.describe()

    def mail_test(self, _body: Json) -> Json:
        """Connects to the mail server: runs without the app lock."""
        try:
            sent_to = self.mail.test()
        except mail.MailError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from None
        return {**self.mail.describe(), "sent_to": sent_to}

    def mail_status(self) -> Json:
        return self.mail.status()

    def mail_stop(self, _body: Json) -> Json:
        self.mail.stop()
        return self.mail.status()

    def _mail_list(self, body: Json) -> List[mail.Entry]:
        try:
            entries = mail.read_list(str(body.get("text") or ""), _decode_file(body), str(body.get("filename") or ""))
        except ValueError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from None
        if not entries:
            raise ApiError(HTTPStatus.BAD_REQUEST, "No e-mail address found in this list.")
        return entries

    def _mail_version(self, month: Month) -> int:
        reference = versions.reference(month)
        return reference.number if reference else 0

    def _mail_ready(self) -> None:
        if not self.mail.configured:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Sending by e-mail is not set up (Settings › Schedules by e-mail).")

    def mail_plan(self, month_id: str, body: Json) -> Json:
        """Who would get a message (everyone concerned with an address kept), who has
        no address, and where the rota stands. No address goes to the screen."""
        month = self.month(month_id)
        who = body.get("who") if body.get("who") in mail.WHO else "all"
        shifts = personal.shifts_of(month, self.people, self.settings)
        result = mail.plan(self.people, shifts, month.mailed, self._mail_version(month), who)
        result["phase"] = versions.phase(month, self.people, self.settings)
        return result

    def _outgoing(self, month: Month, person: Any, address: str, shifts: List[Any], calendar: bool) -> mail.Outgoing:
        """One person's message: their shifts, and their calendar file when asked for (and they have shifts)."""
        return mail.Outgoing(
            person_id=person.id, name=f"{person.first_name} {person.last_name}".strip() or person.name,
            address=address, subject=personal.subject_text(self.settings.message_subject, month.title()),
            text=self._message(month, person, shifts),
            calendar_name=f"{_safe_filename(person.name)} - rota {month.title()}.ics",
            calendar=personal.calendar(month, person, shifts, self.settings.centre_name) if calendar and shifts else "")

    def _record_mailed(self, month_id: str, version: int) -> Callable[[str], None]:
        def record(person_id: str) -> None:
            """This person was reached, for this version (no address). Saved at once; not an undo step."""
            with self.lock:
                current = self.month(month_id)
                current.mailed[person_id] = version
                self.store.save_month(current)
        return record

    def _start_sending(self, outgoing: List[mail.Outgoing], record: Callable[[str], None]) -> Json:
        try:
            self.mail.send(outgoing, record)
        except mail.MailError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from None
        return self.mail.status()

    def mail_send(self, month_id: str, body: Json) -> Json:
        """Start sending to everyone the plan names, at the addresses kept with them.
        ``calendar``: their calendar file with each message (yes unless said otherwise)."""
        self._mail_ready()
        who = body.get("who") if body.get("who") in mail.WHO else "all"
        calendar = body.get("calendar") is not False
        month = self.month(month_id)
        version = self._mail_version(month)
        shifts = personal.shifts_of(month, self.people, self.settings)
        by_id = {p.id: p for p in self.people}
        send_to = mail.plan(self.people, shifts, month.mailed, version, who)["send_to"]
        outgoing = [self._outgoing(month, by_id[pid], by_id[pid].email, shifts.get(pid, []), calendar) for pid in send_to]
        return self._start_sending(outgoing, self._record_mailed(month_id, version))

    def mail_one(self, month_id: str, body: Json) -> Json:
        """Start sending one person their schedule: at the address given (``keep``: kept
        with them from now on), else at the one kept. Someone without a shift may be
        written to: the message says so, with no calendar file."""
        self._mail_ready()
        month = self.month(month_id)
        person = next((p for p in self.people if p.id == body.get("person_id") and not p.archived), None)
        if person is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose a person.")
        given = str(body.get("address") or "").strip()
        if "address" in body and not given:  # the field emptied: never the address kept behind its back
            raise ApiError(HTTPStatus.BAD_REQUEST, f"Type the address of {person.name}.")
        address = emails.normalise(given) if given else person.email
        if given and not address:
            raise ApiError(HTTPStatus.BAD_REQUEST, "This e-mail address does not look right.")
        if not address:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"No e-mail address is known for {person.name}: type it.")
        version = self._mail_version(month)
        mine = personal.shifts_of(month, self.people, self.settings).get(person.id, [])
        outgoing = [self._outgoing(month, person, address, mine, body.get("calendar") is not False)]
        mailed = self._record_mailed(month_id, version)
        keep = bool(body.get("keep")) and address != person.email

        def record(person_id: str) -> None:
            """Reached: recorded, and the address typed kept if asked (only once it was sent)."""
            mailed(person_id)
            if keep:
                with self.lock:
                    if emails.remember(self.people, person_id, address, self.store.email_salt()):
                        self.store.save_people(self.people)

        status = self._start_sending(outgoing, record)
        return {**status, "to": address, "keep": keep}

    def check_email(self, body: Json) -> Json:
        """What an address typed for someone is: theirs, new, different from theirs, or
        someone else's; and whether to keep it by default. Nothing changes."""
        person = next((p for p in self.people if p.id == body.get("person_id")), None)
        address = emails.normalise(str(body.get("address") or ""))
        if person is None or not address:
            return {"state": "invalid", "keep": False, "owner": None}
        value = emails.fingerprint(address, self.store.existing_email_salt() or bytes(16))
        owner = emails.owners(self.people).get(value)
        state = emails.status(person, value, owner)
        names = {p.id: f"{p.first_name} {p.last_name}".strip() or p.name for p in self.people}
        return {"state": state, "keep": emails.remember_by_default(state, person),
                "owner": names.get(owner) if state == "other" else None}

    def emails_preview(self, body: Json) -> Json:
        """Who each address of a list is, to keep it with them. Nothing changes."""
        return mail.preview(self._mail_list(body), self.people, self.store.existing_email_salt() or bytes(16))

    def emails_save(self, body: Json) -> Json:
        """Keep the addresses of the rows confirmed on the screen ({row, person_id}),
        read again from the list given."""
        entries = {entry.row: entry for entry in self._mail_list(body)}
        known = {p.id for p in self.people if not p.archived}
        salt = self.store.email_salt()
        kept, seen = 0, set()
        for row in list(body.get("rows") or [])[:mail.MAX_ROWS]:
            if not isinstance(row, dict) or row.get("row") not in entries or row.get("person_id") not in known:
                continue
            if row["person_id"] in seen:  # one address per person: the first one confirmed
                continue
            seen.add(row["person_id"])
            kept += emails.remember(self.people, row["person_id"], entries[row["row"]].address, salt)
        result = self._save_setup(people=True) if kept else self.setup()
        result["kept"] = kept
        return result

    # -- versions --------------------------------------------------------------

    def versions_info(self, month_id: str) -> Json:
        month = self.month(month_id)
        found = versions.changes(month, self.people, self.settings)
        return {
            "versions": [{"number": v.number, "published": v.published, "audience": v.audience} for v in month.versions],
            "changes": found,
            "comments": sum(1 for r in month.availability.values() if r.comment),
            "phase": versions.phase(month, self.people, self.settings, found),
        }

    def publish_version(self, month_id: str, body: Json) -> Json:
        """A new version: for the manager to check, or published for the residents. Once
        published the rota is done, so the comments can go at the same time."""
        audience = str(body.get("audience") or versions.RESIDENTS)
        if audience not in versions.AUDIENCES:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown choice.")
        made = []
        words = "given to the manager" if audience == versions.MANAGER else "published for the residents"
        self._change(month_id, lambda m: made.append(versions.publish(m, self.people, self.settings, audience=audience)) or True,
                     answer=lambda _: {}, label=lambda: f"Version {made[0].number} {words}", kind=VERSION)
        if body.get("forget_comments"):
            self.forget_comments(month_id)
        return self.versions_info(month_id)

    def exports_info(self, _body: Json = None) -> Json:
        """The print templates, and whether PDFs can be saved directly (else: the browser's Print dialog)."""
        return {
            "pdf": pdf.find_browser() is not None,
            "templates": [t.to_dict() for t in self.settings.print_templates],
            "sizes": PRINT_SIZES,
            "event_tasks": EVENT_TASKS_PRINTED,
            "layouts": {size: {output: documents.poster_layout(size, output) for output in ("a3_sheets", "one_page")}
                        for size in PRINT_SIZES},
        }

    def save_print_template(self, body: Json) -> Json:
        editing.save_print_template(self.settings, self.catalog, body.get("template") or {})
        self.store.save_settings(self.settings)
        return self.exports_info()

    def delete_print_template(self, body: Json) -> Json:
        editing.delete_print_template(self.settings, str(body.get("id")))
        self.store.save_settings(self.settings)
        return self.exports_info()

    def duplicate_print_template(self, body: Json) -> Json:
        editing.duplicate_print_template(self.settings, str(body.get("id")))
        self.store.save_settings(self.settings)
        return self.exports_info()

    def open_exports(self, month_id: str, _body: Json) -> Json:
        pdf.open_folder(self.exports_folder(month_id))
        return {"opened": True}

    # -- moving to another computer -----------------------------------------

    def export_data(self, body: Json) -> Json:
        """Everything in one file, handed to the browser to save (on a USB stick…)."""
        data = transfer.export_bytes(self.store, include_comments=bool(body.get("include_comments")))
        return {"name": transfer.export_name(), "file": base64.b64encode(data).decode("ascii")}

    def import_preview(self, body: Json) -> Json:
        try:
            return transfer.summary(self.store, _decode_file(body))
        except transfer.TransferError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from error

    def import_apply(self, body: Json) -> Json:
        """Replace all the data with the file's; the current data is kept in a backup first."""
        erased = self.store.erased()
        try:
            safety = transfer.replace_data(self.store, _decode_file(body))
        except transfer.TransferError as error:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(error)) from error
        self.catalog, self.people = self.store.load_catalog(), self.store.load_people()
        self.settings, self.templates = self.store.load_settings(), self.store.load_templates()
        self._months, self._proposals, self._suggested = {}, {}, {}
        self.history.drop()
        self._erase_again(erased)  # a copy made before someone was deleted for good never brings them back
        self.forget_old_comments(date.today())  # same rules as when the program starts
        self._tell(self._retain(date.today()))  # said by the page, which opens again
        return {"safety": safety, "bootstrap": self.bootstrap()}

    # -- the other computers (sync.py) ------------------------------------------
    #
    # Lock order, always: this app's lock, then the synchronisation's. Nothing
    # here holds the app's lock while the meeting place is talked to (a server
    # may be slow): only what touches the app's own state takes it.

    def _publish(self) -> None:
        """Something changed here: have it sent (at once to a folder, soon to a server)."""
        try:
            if self.sync.local:
                self.sync.publish()
            else:
                self.sync.touch()
        except Exception:  # noqa: BLE001 — the meeting place must never stop the program
            pass

    def _erase_again(self, erased: Iterable[str]) -> None:
        """After the people's list was replaced (an import, a version chosen elsewhere):
        those deleted for good before stay deleted, and the list names them again."""
        erased = set(erased) | self.store.erased()
        self.erase({p.id for p in self.people if p.id in erased}, date.today())
        if not erased <= self.store.erased():
            self.store.save_people(self.people, erased=erased)

    def _after_taking(self, result: Json) -> None:
        """Other computers' versions were written to the data folder: load them."""
        if not result["replaced"]:
            return
        self.catalog, self.people = self.store.load_catalog(), self.store.load_people()
        self.settings, self.templates = self.store.load_settings(), self.store.load_templates()
        for month_id in result["replaced_months"]:
            # Undo would bring back what the other computer's version replaced: start afresh.
            for kept in (self._months, self._proposals, self._suggested):
                kept.pop(month_id, None)
            self.history.drop(month_id, note=SYNC_NOTE)
        if any(not unit.startswith("months/") for unit in result["replaced"]):
            self._proposals, self._suggested = {}, {}  # suggestions were made for other people or tasks
        if result.get("erased_again"):  # a version chosen elsewhere still had someone deleted for good
            self._erase_again(result["erased_again"])
        if "settings.json" in result["replaced"]:  # the retention period may have changed elsewhere
            self._tell(self._retain(self.sync.today()))

    def sync_auto(self) -> None:
        """Take what needs no choice (called by the courier when the others' files changed)."""
        with self.lock:
            self._after_taking(self.sync.apply_automatic())

    def sync_status(self) -> Json:
        self.sync.watched()  # a page is open and asking: keep what it shows fresh
        status = self.sync.status()
        if self.sync.deliver():
            status = self.sync.status()
        return status

    def sync_preview(self, _body: Json) -> Json:
        return self.sync.preview()

    def sync_apply(self, body: Json) -> Json:
        """Take what the others have newer (and what was chosen), then reload."""
        choices = {str(k): str(v) for k, v in (body.get("choices") or {}).items()}
        result = self.sync.apply(str(body.get("plan") or ""), choices)
        self._after_taking(result)
        result["bootstrap"] = self.bootstrap()
        return result

    def sync_choose(self, body: Json) -> Json:
        """Synchronise from the screen. Choosing between versions changes the shared
        data, so it needs the pen like any other change; taking what is simply newer does not."""
        if body.get("choices"):
            try:
                self.sync.ensure_pen()
            except PenError as error:
                raise ApiError(HTTPStatus.LOCKED, str(error), kind=error.kind, pen=error.info) from None
        with self.lock:
            return self.sync_apply(body)

    def sync_test(self, body: Json) -> Json:
        """"Test the connection": can this computer use that meeting place?"""
        return {"ok": True, "place": self.sync.test_place(body.get("place"), str(body.get("code") or ""),
                                                          joining=bool(body.get("joining")))}

    def sync_drive_script(self, body: Json) -> Json:
        """The Google script to paste for Google Drive, and its settings (``appsscript.json``).
        Its key comes from the pairing code: the one typed (another computer), else
        this computer's, else one made now for the first computer."""
        return {"ok": True, **self.sync.drive_script(str(body.get("code") or ""))}

    def sync_setup(self, body: Json) -> Json:
        """Start (make a pairing code), join (type it), rename this computer, or meet elsewhere."""
        action = body.get("action")
        place = body.get("place")
        code = ""
        if action == "start":
            code = self.sync.start(str(body.get("name") or ""), place)
        elif action == "join":
            if not self.store.is_empty() and not body.get("confirmed"):
                raise ApiError(HTTPStatus.CONFLICT, "This computer already has data. Joining keeps it: what differs "
                               "from the others' will be asked, one by one. Confirm to go on.", confirm=True)
            self.sync.join(str(body.get("name") or ""), place, str(body.get("code") or ""))
        elif action == "rename":
            self.sync.rename(str(body.get("name") or ""))
        elif action == "place":
            self.sync.change_place(place)
        else:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown choice.")
        self.sync.deliver()  # a computer that joins takes everything at once
        return {**self.sync.status(), "code": code, "bootstrap": self.bootstrap_locked()}

    def bootstrap_locked(self) -> Json:
        with self.lock:
            return self.bootstrap()

    def sync_check(self, _body: Json) -> Json:
        """"Check now"."""
        return self.sync.check_now()

    def sync_options(self, body: Json) -> Json:
        if "auto" in body:
            self.sync.set_auto(bool(body["auto"]))
        if body.get("resume"):
            pen = self.sync.pen()
            if body["resume"] == "mine" and pen["read_only"]:
                # This computer's data would become the newest everywhere: not while another computer edits.
                # (Not ensure_pen: taking the pen first takes what is newer, the very data not chosen.)
                raise ApiError(HTTPStatus.LOCKED, pen["text"], kind="held", pen=pen)
            self.sync.resume(str(body["resume"]))
        self.sync.deliver()
        return self.sync.status()

    def sync_forget(self, body: Json) -> Json:
        self.sync.forget(str(body.get("computer") or ""))
        return self.sync.status()

    def sync_pen(self, body: Json) -> Json:
        """Take the pen (also from a computer that went away), ask the one editing to hand
        it over, give it back (or stop asking), or work offline by choice."""
        action = body.get("action")
        try:
            if action == "take":
                self.sync.take_pen(force=bool(body.get("force")), pressed=True)
            elif action == "ask":
                self.sync.ask_pen()
            elif action in ("release", "cancel"):
                self.sync.release_pen()
            elif action == "offline":
                self.sync.work_offline(bool(body.get("on", True)))
            else:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Unknown choice.")
        except PenError as error:  # the screen offers what can be done instead (take over, work offline)
            raise ApiError(HTTPStatus.LOCKED, str(error), kind=error.kind, pen=error.info) from None
        return self.sync.status()

    def sync_code(self, _body: Json) -> Json:
        return {"code": self.sync.code()}

    def sync_stop(self, _body: Json) -> Json:
        removed = self.sync.stop()
        return {**self.sync.status(), "removed": removed}

    # -- a newer version of the program (updates.py) ----------------------------

    def update_info(self) -> Json:
        return self.updates.info()

    def update_check(self, _body: Json) -> Json:
        """"Check now" (asks the program's repository; never under the app lock)."""
        return self.updates.check()

    def update_options(self, body: Json) -> Json:
        return self.updates.set_auto(bool(body.get("auto")))

    def update_install(self, body: Json) -> Json:
        """Put the new version in place (the one the screen listed), then the program
        starts again. The app lock is held only while the data is copied, never while
        the repository is asked or the new version is tried."""
        try:
            return self.updates.install(expected=str(body.get("target") or ""), data_lock=self.lock)
        except UpdateError as error:
            raise ApiError(HTTPStatus.CONFLICT, str(error)) from None


def _decode_file(body: Json) -> bytes:
    """A file sent by the browser as base64 text."""
    encoded = body.get("file") or ""
    if not encoded:
        return b""
    if len(encoded) > MAX_UPLOAD_BYTES * 4 // 3 + 4:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "This file is too large.")
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(HTTPStatus.BAD_REQUEST, "The file could not be read.") from None


def _count(n: int, one: str, many: str = "") -> str:
    """"1 shift", "3 shifts", "2 replies"."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _left_out_text(left_out: int, type_name: str, added: int) -> str:
    """The tasks of an event type an event could not get, their area existing nowhere:
    " (1 left out: its area no longer exists)", said in full when none came."""
    if not left_out:
        return ""
    if added:
        return f" ({left_out} left out: {_left_out_why(left_out)})"
    return f"; {_count(left_out, 'task')} of “{type_name}” left out: {_left_out_why(left_out)}"


def _left_out_why(left_out: int) -> str:
    return f"{'its' if left_out == 1 else 'their'} area no longer exists"


def _numbers_out_text(numbers_out: int) -> str:
    """The numbers of an event type for usual tasks this month does not have:
    " · 1 number left out: the task it is for is not in this month"."""
    return f" · {_count(numbers_out, 'number')} left out: {_numbers_out_why(numbers_out)}" if numbers_out else ""


def _numbers_out_why(numbers_out: int) -> str:
    return ("the task it is for is not in this month" if numbers_out == 1
            else "the tasks they are for are not in this month")


def _taken_off_text(taken_off: int) -> str:
    """Regular-week placements a lower number took off: " · 2 placements taken off"."""
    return f" · {_count(taken_off, 'placement')} taken off" if taken_off else ""


def month_in_preparation(ids: List[str], today: date) -> Optional[str]:
    """The month to open first: the rota is prepared around the 10th for the
    next month, so next month if it exists, else this month, else the latest."""
    following = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    for candidate in (Month.make_id(following.year, following.month), Month.make_id(today.year, today.month)):
        if candidate in ids:
            return candidate
    return ids[-1] if ids else None


def _safe_filename(name: str) -> str:
    """A file name that works on every system ("Rota December 2026")."""
    return re.sub(r'[\\/:*?"<>|]+', "-", name).strip(" .") or "rota"


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ApiError(HTTPStatus.BAD_REQUEST, "A whole number was expected.") from None
