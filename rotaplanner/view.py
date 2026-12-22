"""The month as the screen needs it.

The browser only displays; every number and status it shows is computed here,
so the rules stay in one place (Python) and are covered by the tests.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional

from . import checks, demand, month_setup, solver, tips, workload
from . import eligibility as rules
from .model import (
    Assignment,
    Catalog,
    Month,
    Person,
    Settings,
    Task,
    parse_date,
    slot_key,
)
from .months import regulars_on
from .schedule import Schedule
from .solver import Proposal

Json = Dict[str, Any]


def person_labels(people: Iterable[Person]) -> Dict[str, Json]:
    """Short name, full name and unique initials for every person."""
    people = list(people)
    labels: Dict[str, Json] = {}
    for person in people:
        full = f"{person.first_name} {person.last_name}".strip() or person.name
        labels[person.id] = {"short": person.name, "full": full, "initials": _initials(person, 1)}
    clashes = Counter(label["initials"] for label in labels.values())
    for person in people:
        if clashes[labels[person.id]["initials"]] > 1:
            labels[person.id]["initials"] = _initials(person, 2)
    seen: Counter = Counter()
    for person in people:
        label = labels[person.id]
        seen[label["initials"]] += 1
        if seen[label["initials"]] > 1:
            label["initials"] += str(seen[label["initials"]])
    return labels


def _initials(person: Person, first_letters: int) -> str:
    first = (person.first_name or person.name).strip()
    last = person.last_name.strip()
    if not last:
        words = person.name.replace(".", " ").split()
        last = words[-1] if len(words) > 1 else ""
    return (first[:first_letters].capitalize() + last[:1].upper()) or "?"


def _task_json(task: Task, skill_names: Dict[str, str], month: Month, catalog: Catalog) -> Json:
    event = next((e for e in month.events if e.id == task.event_id), None) if task.event_id else None
    return {
        "event": event.name if event else None,  # a task of this event only
        "event_id": event.id if event else None,
        "on_main_rota": month.on_main_rota(task),
        "id": task.id,
        "name": task.name,
        "time": task.time_text(),
        "hours": task.hours,
        "periods": task.periods,
        "anytime": task.any_time,
        "skill": skill_names.get(task.skill_id or "", "Anyone"),
        "priority": task.priority,
        # By its name: the number, or a range, and the words (with what the month's events ask of it).
        "need": demand.usual_need(task, month.events),
        "pieces": task.piece_of,  # one time of a task cut into several (shared by its times), else None
        # A usual task, one of its event's type, or of that event only; in words.
        "origin": month_setup.origin(month, task, catalog.event_types),
    }


def _findings_json(findings: Iterable[rules.Finding]) -> List[Json]:
    return [{"severity": f.severity, "message": f.message} for f in findings]


def _assignment_json(assignment: Assignment, status: checks.Status) -> Json:
    return {
        "person": assignment.person_id,
        "guest": assignment.guest_label if assignment.outsider else "",
        "guest_kind": assignment.guest_kind or ("guest" if assignment.outsider else ""),
        "unnamed": assignment.outsider and not assignment.guest,  # name to come
        "state": status.state,
        "findings": _findings_json(status.findings),
        "source": assignment.source,
        "locked": assignment.locked,
        "forced": assignment.forced_reason,
        "note": assignment.note,
    }


def month_view(
    month: Month,
    catalog: Catalog,
    people: List[Person],
    settings: Settings,
    history: Optional[Json] = None,
    proposals: Iterable[Proposal] = (),
    around: Iterable[Month] = (),
) -> Json:
    """``proposals`` are suggestions not yet accepted; they are shown on their slots.
    ``history``: what can be undone and redone (``App._history_json``).
    ``around``: the months next door, which the rules look into (see ``Schedule``)."""
    schedule = Schedule(month, people, settings, around)
    statuses = checks.all_statuses(schedule)
    proposals = still_valid(schedule, proposals)
    proposed = {p.key: p for p in proposals}
    labels = person_labels(people)
    skill_names = {skill.id: skill.name for skill in catalog.skills}
    regulars = {iso: regulars_on(catalog, iso) for iso in schedule.dates}

    wanted = set(month.wanted)
    wanted_open = 0
    cells: Dict[str, Json] = {}
    day_stats: Dict[str, Counter] = defaultdict(Counter)
    for task in month.tasks:
        adjusted_days = month.demand_overrides.get(task.id, {})
        for iso in schedule.dates:
            closed = demand.closure(month, task, iso)
            count = schedule.positions(task.id, iso)
            if count == 0 and closed is None and iso not in adjusted_days and f"{task.id}|{iso}" not in month.time_changes:
                continue
            required = schedule.required.get((task.id, iso), 0)
            slots = []
            for position in range(count):
                assignment = schedule.at((task.id, iso, position))
                proposal = proposed.get(slot_key(task.id, iso, position))
                if assignment is not None:
                    slot = _assignment_json(assignment, statuses[assignment.slot])
                    if position >= required:
                        slot["beyond"] = True   # a place past what the day needs
                    if slot["state"] == checks.CONFLICT:
                        day_stats[iso]["conflicts"] += 1
                else:
                    regular = regulars[iso].get((task.id, position))
                    cover_for = labels.get(regular.person_id, {}).get("short") if regular else None
                    is_wanted = slot_key(task.id, iso, position) in wanted
                    wanted_open += is_wanted
                    slot = {"open": True, "cover_for": cover_for, "wanted": is_wanted}
                if proposal is not None:
                    slot["proposal"] = {"person": proposal.person_id, "why": proposal.why, "replaces": proposal.replaces}
                slots.append(slot)
            day_stats[iso]["required"] += required
            day_stats[iso]["filled"] += sum(1 for p in schedule.cell(task.id, iso) if p < required)
            change = month.time_changes.get(f"{task.id}|{iso}")
            # A number of its own for this day; not when no place shows ("Not needed" says it).
            need = demand.day_need(month, task, iso, required) if count else None
            # The event that says how many this usual task needs that day: "usual" below is then its number.
            during = demand.event_need(task, iso, month.events)
            cells[f"{task.id}|{iso}"] = {
                "time": schedule.task_on(task.id, iso).time_text() if change else None,
                "required": required,
                "usual": demand.rule_headcount(task, iso, month.events),
                "adjusted": iso in adjusted_days,
                "closed": closed.label if closed else None,
                "need": need,   # None, or the day's own number and its words
                "usual_from": during[0].name if during else None,
                "slots": slots,
            }
    lines = _shared_lines(month, schedule.dates, cells)
    line_needs = _line_needs(month, lines)
    summary = checks.summarize(schedule, statuses).to_dict()
    summary["wanted"] = wanted_open
    # The weeks (Monday to Sunday) the month touches; each day says which is its own.
    calendar_weeks = workload.weeks(schedule)
    week_index = {week["start"]: i for i, week in enumerate(calendar_weeks)}

    return {
        "id": month.id,
        "title": month.title(),
        "year": month.year,
        "month": month.month,
        "days": [_day_json(month, iso, day_stats[iso], week_index[schedule.week_of(iso)]) for iso in schedule.dates],
        "calendar_weeks": calendar_weeks,
        "events": [e.to_dict() for e in month.events],
        "markers": [m.to_dict() for m in month.markers],
        "areas": [
            {
                "id": area.id,
                "name": area.name,
                "manager": area.manager,
                "color": area.color,
                "tasks": [
                    {**_task_json(task, skill_names, month, catalog), "line": lines[task.id],
                     **({"line_need": line_needs[task.id]} if task.id in line_needs else {})}
                    for task in month.tasks if task.area_id == area.id
                ],
            }
            for area in month.areas
        ],
        "cells": cells,
        "people": [_person_json(schedule, person, labels, skill_names) for person in people if not person.archived],
        "summary": summary,
        "tips": tips.month_tips(schedule, statuses, labels),
        "history": history or {"undo": None, "redo": None, "auto": None},
        "proposals": [p.to_dict() for p in proposals],
        "origin_legend": month_setup.ORIGIN_LEGEND,   # the words of the marks after an event's tasks (Event view)
    }


def _shared_lines(month: Month, dates: List[str], cells: Dict[str, Json]) -> Dict[str, str]:
    """The line each task is drawn on in the rota to fill (``month_setup.shared_lines``,
    area by area; a task kept off the printed main rota never joins one printed).
    A day a task brings to the line of a task at another time gets ``"line_time"``:
    its time, to write in the box (a time changed for that day says it already)."""
    lines: Dict[str, str] = {}
    for area in month.areas:
        tasks = [task for task in month.tasks if task.area_id == area.id]
        lines.update(month_setup.shared_lines(
            tasks, lambda task: (iso for iso in dates if cells.get(f"{task.id}|{iso}", {}).get("slots")),
            same=month.on_main_rota))
    by_id = {task.id: task for task in month.tasks}
    for task in month.tasks:
        head = by_id[lines.get(task.id, task.id)]
        if head is task or task.time_text() == head.time_text():
            continue
        for iso in dates:
            cell = cells.get(f"{task.id}|{iso}")
            if cell is not None and not cell["time"]:
                cell["line_time"] = task.time_text()
    return lines


def _line_needs(month: Month, lines: Dict[str, str]) -> Dict[str, Json]:
    """For the first task of each line several events share: how many people the
    line needs, as shown by its name (``{"text": "2–3", "title": "Weekend retreat:
    3 people. New Year retreat: 2 people."}``), since each event has its own number."""
    events = {event.id: event.name.rstrip(". ") for event in month.events}
    joined: Dict[str, List[Task]] = defaultdict(list)
    for task in month.tasks:
        joined[lines.get(task.id, task.id)].append(task)
    needs: Dict[str, Json] = {}
    for head, tasks in joined.items():
        if len(tasks) > 1:
            counts = [demand.most_people(task) for task in tasks]
            needs[head] = {"text": demand.range_text(counts), "title": " ".join(
                f"{events.get(task.event_id or '', 'An event')}: {demand.people_text(count)}."
                for task, count in zip(tasks, counts))}
    return needs


def _day_json(month: Month, iso: str, stats: Counter, week: int) -> Json:
    day = parse_date(iso)
    return {
        "date": iso,
        "week": week,   # its index in "calendar_weeks"
        "day": day.day,
        "weekday": day.strftime("%a"),
        "weekend": day.weekday() >= 5,
        "day_type": month.day_type(iso),   # "event" when an event covers it (shaded)
        "required": stats["required"],
        "filled": stats["filled"],
        "conflicts": stats["conflicts"],
    }


def _person_json(
    schedule: Schedule, person: Person, labels: Dict[str, Json], skill_names: Dict[str, str]
) -> Json:
    label = labels[person.id]
    by_week = workload.by_week(schedule, person.id)
    return {
        "id": person.id,
        "name": label["short"],
        "full": label["full"],
        "initials": label["initials"],
        "active": person.active,
        "resident": person.resident,
        **workload.summary(schedule, person.id),   # hours, target, the average a week and their words
        "by_week": by_week,   # aligned with "calendar_weeks"
        "far_note": workload.far_note(schedule, person.id, by_week),   # what a marked week means, when there is one
        "presence": round(schedule.presence(person.id), 2),
        "replied": schedule.has_replied(person.id),
        "skills": [skill_names[s] for s in person.skills if s in skill_names],
        "limits": rules.limits_text(person),
        "note": person.note,
    }


def candidates_view(
    month: Month,
    people: List[Person],
    settings: Settings,
    task_id: str,
    iso: str,
    position: int,
    catalog: Optional[Catalog] = None,
    around: Iterable[Month] = (),
) -> Json:
    """Everyone for one slot, ranked, with the reasons behind each rank; and
    ideas when nobody can simply take it."""
    around = list(around)
    schedule = Schedule(month, people, settings, around)
    task = schedule.tasks.get(task_id)
    if task is None or iso not in schedule.dates:
        raise ValueError("Unknown task or date.")
    current: Optional[Assignment] = schedule.at((task_id, iso, position))
    labels = person_labels(people)

    on_day = schedule.task_on(task.id, iso)
    window = workload.day_window(schedule)   # the hours of every strip of the list: the same for all
    ranked = []
    holder: Optional[Json] = None   # the person on this shift now: shown above the list, not in it
    for candidate in rules.candidates(schedule, task, iso, ignore=current):
        person = candidate.person
        holds = current is not None and current.person_id == person.id   # this place is already theirs
        entry = {
            "id": person.id,
            "name": labels[person.id]["short"],
            "full": labels[person.id]["full"],
            "group": candidate.group,
            **workload.summary(schedule, person.id),
            # Their hours in the shift's week and in the month, with what this shift would add
            # (for the person on it: with this shift, drawn lighter).
            "load": workload.choice(schedule, person.id, iso, on_day.hours, held=holds),
            "away": workload.away(schedule, person.id),   # their time away this month, from their reply
            "preference": person.preferences.get(task.area_id),
            # Their day: this shift, their other shifts (at the same time or not), the parts they are away.
            "day": workload.day(schedule, person.id, task.id, iso, window, ignore=current),
            # Going over the target is shown by the bars ("load"); it stays a rule everywhere else.
            "findings": _findings_json(f for f in candidate.findings if f.rule != "over_target"),
            "note": person.note,
        }
        if holds:
            holder = entry   # choosing them again would change nothing
        else:
            ranked.append(entry)
    if current is None:
        current_name = None
    elif current.outsider:
        current_name = current.guest_label
    else:
        current_name = labels[current.person_id]["short"] if current.person_id in labels else "Someone no longer on the list"
    return {
        "task": {"id": task.id, "name": task.name, "time": on_day.time_text(), "hours": on_day.hours,
                 "start": on_day.start, "end": on_day.end, "label": on_day.time_label,
                 "usual_time": task.time_text() if on_day is not task else None},
        "date": iso,
        "position": position,
        "current": (current.person_id or current.guest_label) if current else None,
        "current_guest": {"kind": current.guest_kind or "guest", "name": current.guest} if current and current.outsider else None,
        "current_name": current_name,   # how the person on the shift is named (never an id); None when open
        "current_person": holder,   # as a person of the list; None when open, a guest, or not on the list
        "candidates": ranked,
        "ideas": solver.ideas(month, people, settings, catalog.regulars if catalog else [], task_id, iso, position,
                              around=around)
                 if current is None and not any(c["group"] == rules.BEST for c in ranked) else [],
    }


def still_valid(schedule: Schedule, proposals: Iterable[Proposal]) -> List[Proposal]:
    """Proposals whose slot is still as it was when they were made."""
    valid = []
    for proposal in proposals:
        if proposal.task_id not in schedule.tasks or proposal.person_id not in schedule.people:
            continue
        current = schedule.at((proposal.task_id, proposal.date, proposal.position))
        unchanged = current is None if not proposal.replaces else current is not None and current.person_id == proposal.replaces
        if unchanged and proposal.position < schedule.required.get((proposal.task_id, proposal.date), 0):
            valid.append(proposal)
    return valid


def eligible_slots(
    month: Month, people: List[Person], settings: Settings, person_id: str, around: Iterable[Month] = ()
) -> Json:
    """Open slots this person could take, and how cleanly."""
    schedule = Schedule(month, people, settings, around)
    person = schedule.people.get(person_id)
    if person is None:
        raise ValueError("Unknown person.")
    result = {}
    for task_id, iso, position in schedule.open_slots():
        placement = rules.Placement(schedule, person, schedule.task_on(task_id, iso), iso)
        group = rules.group_of(rules.evaluate(placement))
        if group != rules.BLOCKED:
            result[f"{task_id}|{iso}|{position}"] = group
    return {"person": person_id, "slots": result}
