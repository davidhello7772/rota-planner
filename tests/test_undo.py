"""Undo with names, through the program as the screens use it (on a temporary data folder)."""

import json
import tempfile
import time
import unittest
from datetime import date
from http import HTTPStatus
from pathlib import Path

from rotaplanner.app import ApiError, App
from rotaplanner.history import unpack
from rotaplanner.model import Assignment
from rotaplanner.months import create_month
from rotaplanner.solver import Proposal
from rotaplanner.store import Store

from . import helpers as h

M = "2026-12"
COMMENT = "Dentist on the 3rd, please"


class UndoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.store.save_catalog(h.catalog())
        self.store.save_people(h.people())
        self.store.save_month(h.month())
        self.app = App(self.store, today=date(2026, 12, 1))

    def top(self):
        return self.app.history.top(M)

    def label(self):
        return self.top().label

    def slot(self, task, day, position=0):
        return {"task_id": task, "date": f"2026-12-{day:02d}", "position": position}

    # -- names ------------------------------------------------------------------

    def test_every_change_has_its_name(self):
        app, seen = self.app, []

        def expect(text, kind="change"):
            self.assertEqual((self.label(), self.top().kind), (text, kind))
            seen.append(self.top().id)

        # The rota, one shift at a time.
        app.set_regular({"task_id": "lunch", "weekday": "mon", "person_id": "ana"})
        result = app.reapply_regulars(M, {})
        expect("Regular week applied: 4 shifts filled")  # the Mondays of December
        self.assertEqual(len(result["days"]), 31)
        app.assign(M, {**self.slot("lunch", 1), "person_id": "ana"})
        expect("Ana B. → Lunch cook, Tue 1 Dec")
        app.assign(M, {**self.slot("lunch", 1), "person_id": "ben"})
        expect("Ben C. → Lunch cook, Tue 1 Dec, instead of Ana B.")
        app.assign(M, {**self.slot("lunch", 2), "person_id": "cleo", "force": True, "reason": "agreed"})
        expect("Cleo D. → Lunch cook, Wed 2 Dec (assigned anyway)")
        app.assign(M, {**self.slot("helper", 2), "guest_kind": "volunteer"})
        expect("A volunteer → Kitchen helper, Wed 2 Dec")
        app.assign(M, {**self.slot("helper", 3), "guest_kind": "guest"})
        expect("A guest → Kitchen helper, Thu 3 Dec")
        app.assign(M, {**self.slot("helper", 4), "guest": "Zed Quill"})
        expect("Zed Quill → Kitchen helper, Fri 4 Dec")
        app.clear(M, self.slot("lunch", 1))
        expect("Lunch cook, Tue 1 Dec left open (was Ben C.)")
        app.set_note(M, {**self.slot("lunch", 2), "note": "Arrives at ten"})
        expect("Note saved: Lunch cook, Wed 2 Dec")
        self.assertNotIn("ten", self.label())
        app.set_note(M, {**self.slot("lunch", 2), "note": ""})
        expect("Note removed: Lunch cook, Wed 2 Dec")
        app.highlight(M, {**self.slot("supper", 3), "on": True})
        expect("Highlighted to fill: Supper cook, Thu 3 Dec")
        app.highlight(M, {**self.slot("supper", 3), "on": False})
        expect("Highlight removed: Supper cook, Thu 3 Dec")
        app.headcount(M, {"task_id": "supper", "date": "2026-12-03", "count": 2})
        expect("Supper cook, Thu 3 Dec: 2 needed")
        app.headcount(M, {"task_id": "supper", "date": "2026-12-03", "count": 0})
        expect("Supper cook, Thu 3 Dec: not needed that day")
        app.headcount(M, {"task_id": "supper", "date": "2026-12-03", "count": None})
        expect("Supper cook, Thu 3 Dec: back to the usual number")
        app.set_time(M, {"task_id": "supper", "date": "2026-12-03", "start": "17:00", "end": "20:00"})
        expect("Supper cook, Thu 3 Dec: time changed for that day")
        app.set_time(M, {"task_id": "supper", "date": "2026-12-03", "clear": True})
        expect("Supper cook, Thu 3 Dec: back to the usual time")
        app.assign(M, {**self.slot("lunch", 8), "person_id": "ana"})
        app.swap(M, {"key": "supper|2026-12-08|0", "person_id": "ana", "from": "lunch|2026-12-08|0", "replacement": "ben"})
        expect("Exchange: Ana B. → Supper cook, Tue 8 Dec")

        # Suggestions accepted, and moves.
        proposed = app.prefill(M, {"dates": ["2026-12-20"]})["prefill"]["proposed"]
        self.assertGreater(proposed, 1)
        app.accept_proposals(M, {})
        expect(f"{proposed} suggestions accepted", "auto")
        app.assign(M, {**self.slot("supper", 22), "person_id": "ana"})
        app._proposals[M] = [Proposal("supper", "2026-12-22", 0, "ben", replaces="ana")]
        app.accept_proposals(M, {})
        expect("1 move accepted", "auto")

        # Set up: events, closures, days.
        event = app.save_event(M, {"event": {"name": "Big week", "start": "2026-12-14", "end": "2026-12-16"}})["events"][0]
        expect("Event added: Big week")
        app.save_event(M, {"event": {"id": event["id"], "name": "Big week!", "start": "2026-12-14", "end": "2026-12-16"}})
        expect("Event changed: Big week!")
        app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": 4})
        expect("Lunch cook: 4 during Big week!")
        app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": 0})
        expect("Lunch cook: not needed during Big week! · 1 placement taken off")   # Ana's Monday
        app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": None})
        expect("Lunch cook: back to usual during Big week!")
        setup = app.save_event_task(M, {"task": {"event_id": event["id"], "name": "Desk", "area_id": "kitchen"}})
        expect("Event task added: Desk (Big week!)")
        desk = next(t for e in setup["events"] for t in e["tasks"] if t["name"] == "Desk")
        app.save_event_task(M, {"task": {"id": desk["id"], "event_id": event["id"], "name": "Front desk", "area_id": "kitchen"}})
        expect("Event task changed: Front desk (Big week!)")
        app.save_event_type({"type": {"name": "Retreat"}})
        type_id = app.catalog.event_types[0].id
        app.save_type_task({"task": {"type_id": type_id, "name": "Tea", "area_id": "kitchen"}})
        app.add_type_tasks(M, {"event_id": event["id"], "type_id": type_id})
        expect("1 task of “Retreat” added to Big week!")
        app.save_event_as_type(M, {"event_id": event["id"], "name": "Festival"})
        expect("Big week! set as a “Festival” event")
        app.delete_event_task(M, {"id": desk["id"]})
        expect("Event task removed: Front desk (Big week!)")
        app.delete_event(M, {"id": event["id"]})
        expect("Event removed: Big week!")
        marker = app.save_marker(M, {"marker": {"kind": "closed", "label": "Painting", "start": "2026-12-24",
                                                "end": "2026-12-24"}})["markers"][0]
        expect("Closure added: Painting")
        app.save_marker(M, {"marker": {"id": marker["id"], "kind": "closed", "label": "Painting the hall",
                                       "start": "2026-12-24", "end": "2026-12-25"}})
        expect("Closure changed: Painting the hall")
        app.delete_marker(M, {"id": marker["id"]})
        expect("Closure removed: Painting the hall")
        app.save_marker(M, {"marker": {"kind": "offrota", "label": "Concert", "start": "2026-12-26", "end": "2026-12-26"}})
        expect("Off-rota event added: Concert")
        app.save_marker(M, {"marker": {"kind": "note", "label": "Bring chairs", "start": "2026-12-27", "end": "2026-12-27"}})
        expect("Note added: Bring chairs")
        app.set_day_type(M, {"date": "2026-12-29", "day_type": "event"})
        expect("Tue 29 Dec set as an event day")
        app.set_day_type(M, {"date": "2026-12-29", "day_type": "normal"})
        expect("Tue 29 Dec set as a normal day")
        app.set_day_type(M, {"date": "2026-12-29", "day_type": None})
        expect("Tue 29 Dec: back to what the events say")

        # Availability: never the comment, and no name for a comment marked.
        result = app.availability_apply(M, {"replies": [
            {"person_id": "ana", "unavailable": ["2026-12-07/morning"], "comment": COMMENT},
            {"person_id": "ben", "unavailable": [], "comment": ""}]})
        expect("2 replies saved")
        self.assertEqual(result["id"], M)
        self.assertTrue(result["history"]["undo"])
        app.availability_set(M, {"person_id": "ben", "unavailable": ["2026-12-05/evening"]})
        expect("Availability changed: Ben C.")
        app.availability_comment(M, {"person_id": "ana", "done": True})
        expect("Comment marked as read")
        app.availability_comment(M, {"person_id": "ana", "done": False})
        expect("Comment marked as not read")
        app.free_regulars(M, {})
        expect("1 regular shift freed: people away")

        # The month's own tasks and areas (Tasks & Areas, that month).
        config = app.save_area({"scope": M, "area": {"name": "Garden"}})
        expect("Area added: Garden")
        self.assertTrue(config["history"]["undo"])
        garden = next(a for a in config["areas"] if a["name"] == "Garden")
        app.save_area({"scope": M, "area": {"id": garden["id"], "name": "Garden", "color": "green"}})
        expect("Area changed: Garden")
        app.order_areas({"scope": M, "ids": [garden["id"], "kitchen", "security"]})
        expect("Areas put in another order")
        config = app.save_task({"scope": M, "task": {"name": "Weeding", "area_id": garden["id"]}})
        expect("Task added: Weeding")
        weeding = next(t for t in config["tasks"] if t["name"] == "Weeding")
        app.save_task({"scope": M, "task": {**weeding, "hours": 2}})
        expect("Task changed: Weeding")
        config = app.duplicate_task({"scope": M, "id": weeding["id"]})
        copy = next(t for t in config["tasks"] if t["name"] != "Weeding" and t["area_id"] == garden["id"])
        expect(f"Task duplicated: {copy['name']}")
        app.order_tasks({"scope": M, "ids": [copy["id"], weeding["id"]]})
        expect("Tasks put in another order")
        result = app.use_config({"scope": M, "source": "typical"})
        expect("Tasks and areas taken from Typical month" + (
            f" · {result['removed']} placement{'s' if result['removed'] != 1 else ''} taken off" if result["removed"] else ""))
        self.assertIsNone(app.config("typical")["history"])

        # Versions.
        app.publish_version(M, {"audience": "manager"})
        expect("Version 1 given to the manager", "version")
        app.publish_version(M, {"audience": "residents"})
        expect("Version 2 published for the residents", "version")

        undo, _ = app.history.stacks(M)
        self.assertEqual(len(seen), len(set(seen)))
        for step in undo:
            self.assertNotEqual(step.label, "Change")
            self.assertNotIn("Dentist", step.label)

    def test_a_label_that_fails_never_undoes_the_change(self):
        def broken():
            raise RuntimeError("no")
        self.app._change(M, lambda m: m.wanted.append("lunch|2026-12-01|0") or True, label=broken)
        self.assertEqual(self.label(), "Change")
        self.assertIn("lunch|2026-12-01|0", self.app.month(M).wanted)

    def test_a_change_that_changes_nothing_records_and_saves_nothing(self):
        app = self.app
        app.assign(M, {**self.slot("lunch", 1), "person_id": "ana"})
        app.set_note(M, {**self.slot("lunch", 1), "note": "Arrives at ten"})
        saves = []
        original = self.store.save_month
        self.store.save_month = lambda month: saves.append(month.id) or original(month)
        before = app.history.stacks(M)
        app.clear(M, self.slot("lunch", 2))                                  # already open
        app.set_note(M, {**self.slot("lunch", 1), "note": "Arrives at ten"})  # the same note
        app.highlight(M, {**self.slot("supper", 3), "on": False})            # not highlighted
        app.set_day_type(M, {"date": "2026-12-29", "day_type": None})        # nothing set by hand
        app.availability_set(M, {"person_id": "cleo", "unavailable": []})
        app.availability_set(M, {"person_id": "cleo", "unavailable": []})   # the same again
        self.assertEqual(saves, [M])  # only the first availability_set changed something
        self.assertEqual(len(app.history.stacks(M)[0]), len(before[0]) + 1)
        # Saving an event's window unchanged records no step either.
        event = app.save_event(M, {"event": {"name": "Calm", "start": "2026-12-10", "end": "2026-12-11"}})["events"][0]
        steps = len(app.history.stacks(M)[0])
        app.save_event(M, {"event": {**event}})
        self.assertEqual(len(app.history.stacks(M)[0]), steps)

    def retreat_and_festival(self):
        """Two event types: a Retreat (Tea, Desk) and a Festival (Tea, Stage)."""
        types = {}
        for name, tasks in (("Retreat", ("Tea", "Desk")), ("Festival", ("Tea", "Stage"))):
            self.app.save_event_type({"type": {"name": name}})
            types[name] = next(t.id for t in self.app.catalog.event_types if t.name == name)
            for task in tasks:
                self.app.save_type_task({"task": {"type_id": types[name], "name": task, "area_id": "kitchen"}})
        return types

    def event_tasks(self, event_id):
        return sorted(t.name for t in self.app.month(M).tasks if t.event_id == event_id)

    def test_an_event_added_with_a_type_gets_its_tasks_in_the_same_step(self):
        types = self.retreat_and_festival()
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                                   "type_id": types["Retreat"]}})
        event = result["events"][0]
        self.assertEqual(sorted(t["name"] for t in event["tasks"]), ["Desk", "Tea"])
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps + 1)  # one step
        self.assertEqual(self.label(), "Event added: Weekend retreat, with 2 tasks of “Retreat”")
        self.app.undo(M, {})  # one Undo takes back the event and its tasks together
        self.assertEqual(self.app.month(M).events, [])
        self.assertEqual([t for t in self.app.month(M).tasks if t.event_id], [])
        self.app.redo(M, {})
        self.assertEqual(self.event_tasks(event["id"]), ["Desk", "Tea"])

    def test_another_type_keeps_the_event_tasks_and_adds_the_missing_ones(self):
        types = self.retreat_and_festival()
        event = self.app.save_event(M, {"event": {"name": "Summer festival", "start": "2026-12-11", "end": "2026-12-13",
                                                  "type_id": types["Retreat"]}})["events"][0]
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.save_event(M, {"event": {**event, "type_id": types["Festival"]}})
        self.assertEqual(self.event_tasks(event["id"]), ["Desk", "Stage", "Tea"])  # Tea once, Desk kept
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps + 1)
        self.assertEqual(self.label(), "Event changed: Summer festival; 1 task of “Festival” added")
        # Saved again with the same type: no task added, nothing recorded.
        self.app.save_event(M, {"event": {**event, "type_id": types["Festival"]}})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps + 1)
        # A type that no longer exists: kept as it is said, nothing added.
        self.app.save_event(M, {"event": {**event, "name": "Renamed", "type_id": "type-gone"}})
        self.assertEqual(self.label(), "Event changed: Renamed")
        self.assertEqual(self.event_tasks(event["id"]), ["Desk", "Stage", "Tea"])
        for step in self.app.history.stacks(M)[0]:
            self.assertNotEqual(step.label, "Change")

    def test_a_type_task_whose_area_is_missing(self):
        types = self.retreat_and_festival()
        retreat = next(t for t in self.app.catalog.event_types if t.id == types["Retreat"])
        retreat.tasks[0].area_id = "nowhere"  # its area exists in no month and not in the typical month
        self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                          "type_id": types["Retreat"]}})
        self.assertEqual(self.label(),
                         "Event added: Weekend retreat, with 1 task of “Retreat” (1 left out: its area no longer exists)")
        retreat.tasks[1].area_id = "nowhere"
        quiet = self.app.save_event(M, {"event": {"name": "Quiet retreat", "start": "2026-12-18", "end": "2026-12-19",
                                                  "type_id": types["Retreat"]}})
        self.assertEqual(self.label(),
                         "Event added: Quiet retreat; 2 tasks of “Retreat” left out: their area no longer exists")
        quiet_id = next(e["id"] for e in quiet["events"] if e["name"] == "Quiet retreat")
        self.assertEqual(self.event_tasks(quiet_id), [])
        # Asked again for those tasks: nothing can change, so it says why instead of doing nothing.
        steps = len(self.app.history.stacks(M)[0])
        with self.assertRaises(ApiError) as caught:
            self.app.add_type_tasks(M, {"event_id": quiet_id, "type_id": types["Retreat"]})
        self.assertIn("their area no longer exists", str(caught.exception))
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)

    def test_also_for_the_type_is_refused_without_a_type_and_undo_leaves_the_type(self):
        types = self.retreat_and_festival()
        plain = self.app.save_event(M, {"event": {"name": "Open day", "start": "2026-12-05", "end": "2026-12-05"}})["events"][0]
        steps = len(self.app.history.stacks(M)[0])
        with self.assertRaises(ApiError) as caught:  # no type: refused before anything changes
            self.app.save_event_task(M, {"task": {"event_id": plain["id"], "name": "Lemonade", "area_id": "kitchen"},
                                         "for_type": True})
        self.assertEqual(str(caught.exception), "This event has no type to keep the task for.")
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)
        result = self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                                   "type_id": types["Retreat"]}})
        event_id = next(e["id"] for e in result["events"] if e["name"] == "Weekend retreat")
        result = self.app.save_event_task(M, {"task": {"event_id": event_id, "name": "Hot chocolate", "area_id": "kitchen"},
                                              "for_type": True})
        self.assertEqual(result["for_type"], {"replaced": False, "changed": True, "text": "Every new “Retreat” will get it"})
        self.assertEqual(self.label(), "Event task added: Hot chocolate (Weekend retreat)")  # the usual name
        retreat = next(t for t in self.app.catalog.event_types if t.id == types["Retreat"])
        self.assertEqual([t.name for t in retreat.tasks], ["Tea", "Desk", "Hot chocolate"])
        on_disk = next(t for t in self.store.load_catalog().event_types if t.id == types["Retreat"])
        self.assertEqual([t.name for t in on_disk.tasks], ["Tea", "Desk", "Hot chocolate"])
        # The answer says where each task comes from against the type as it is now.
        event = next(e for e in result["events"] if e["id"] == event_id)
        self.assertEqual({t["name"]: t["origin"]["kind"] for t in event["tasks"]},
                         {"Tea": "type", "Desk": "type", "Hot chocolate": "type"})
        self.app.undo(M, {})  # the event loses it; the type keeps it
        self.assertEqual(self.event_tasks(event_id), ["Desk", "Tea"])
        self.assertEqual([t.name for t in retreat.tasks], ["Tea", "Desk", "Hot chocolate"])
        # Saved again as the type has it: the type is not touched (nor saved).
        self.app.redo(M, {})
        task_id = next(t.id for t in self.app.month(M).tasks if t.name == "Hot chocolate")
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.save_event_task(M, {"task": {"id": task_id, "event_id": event_id, "name": "Hot chocolate",
                                                       "area_id": "kitchen"}, "for_type": True})
        self.assertEqual(result["for_type"]["changed"], False)
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)  # nothing changed, nothing recorded
        # A type deleted since: refused too.
        self.app.delete_event_type({"id": types["Retreat"]})
        with self.assertRaises(ApiError):
            self.app.save_event_task(M, {"task": {"id": task_id, "event_id": event_id, "name": "Hot chocolate",
                                                  "area_id": "kitchen"}, "for_type": True})

    def test_a_type_that_could_not_be_saved_is_put_back(self):
        types = self.retreat_and_festival()
        result = self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                                   "type_id": types["Retreat"]}})
        event_id = result["events"][0]["id"]
        retreat = next(t for t in self.app.catalog.event_types if t.id == types["Retreat"])
        before = [t.to_dict() for t in retreat.tasks]

        def full(_catalog):
            raise OSError(28, "No space left on device")

        self.store.save_catalog = full
        with self.assertRaises(OSError):
            self.app.save_event_task(M, {"task": {"event_id": event_id, "name": "Hot chocolate", "area_id": "kitchen"},
                                         "for_type": True})
        self.assertEqual([t.to_dict() for t in retreat.tasks], before)
        self.assertIn("Hot chocolate", self.event_tasks(event_id))  # the event's own step stays (and can be undone)

    def test_adding_the_tasks_of_a_type_gives_the_event_that_type(self):
        types = self.retreat_and_festival()
        event = self.app.save_event(M, {"event": {"name": "Open day", "start": "2026-12-11", "end": "2026-12-11"}})["events"][0]
        result = self.app.add_type_tasks(M, {"event_id": event["id"], "type_id": types["Retreat"]})
        self.assertEqual((result["added"], result["left_out"]), (2, 0))
        self.assertEqual(self.app.month(M).events[0].type_id, types["Retreat"])
        self.assertEqual(self.label(), "2 tasks of “Retreat” added to Open day")
        self.app.undo(M, {})  # one step: the tasks and the type
        self.assertIsNone(self.app.month(M).events[0].type_id)
        self.assertEqual(self.event_tasks(event["id"]), [])
        self.app.redo(M, {})
        # Another type's tasks: added, and the event keeps the type it has.
        self.app.add_type_tasks(M, {"event_id": event["id"], "type_id": types["Festival"]})
        self.assertEqual(self.app.month(M).events[0].type_id, types["Retreat"])
        self.assertEqual(self.label(), "1 task of “Festival” added to Open day")
        # Nothing to add and a type already set: nothing recorded.
        steps = len(self.app.history.stacks(M)[0])
        self.app.add_type_tasks(M, {"event_id": event["id"], "type_id": types["Festival"]})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)
        # An event with no type, already with all the type's tasks: only its type is set.
        other = self.app.save_event(M, {"event": {"name": "Fair", "start": "2026-12-18", "end": "2026-12-18"}})["events"]
        other_id = next(e["id"] for e in other if e["name"] == "Fair")
        for name in ("Tea", "Desk"):
            self.app.save_event_task(M, {"task": {"event_id": other_id, "name": name, "area_id": "kitchen"}})
        result = self.app.add_type_tasks(M, {"event_id": other_id, "type_id": types["Retreat"]})
        self.assertEqual(result["added"], 0)
        self.assertEqual(self.label(), "Fair set as a “Retreat” event")

    # -- usual tasks during an event ------------------------------------------------

    def test_a_number_for_an_event_is_one_step_and_undo_puts_the_regulars_back(self):
        app = self.app
        app.set_regular({"task_id": "lunch", "weekday": "fri", "person_id": "ana"})
        app.reapply_regulars(M, {})
        event = app.save_event(M, {"event": {"name": "Winter festival", "start": "2026-12-04", "end": "2026-12-06"}})["events"][0]
        app.assign(M, {**self.slot("lunch", 5), "person_id": "ben"})
        steps = len(app.history.stacks(M)[0])
        result = app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": 0})
        self.assertEqual(len(app.history.stacks(M)[0]), steps + 1)
        self.assertEqual(self.label(), "Lunch cook: not needed during Winter festival · 1 placement taken off")
        self.assertEqual(result["need"], {"taken_off": 1, "beyond": 1, "text": "1 person placed by hand is now beyond "
                                                                             "the number: they stay, flagged on the rota."})
        lunches = lambda: sorted((a.date, a.person_id) for a in app.month(M).assignments  # noqa: E731
                                 if a.task_id == "lunch" and a.date <= "2026-12-06")
        self.assertEqual(lunches(), [("2026-12-05", "ben")])
        self.assertEqual(self.store.load_month(M).events[0].needs, {"lunch": 0})
        view = app.month_view(M)
        self.assertEqual(view["cells"]["lunch|2026-12-05"]["usual_from"], "Winter festival")
        self.assertTrue(view["cells"]["lunch|2026-12-05"]["slots"][0]["beyond"])
        app.undo(M, {})
        self.assertEqual(lunches(), [("2026-12-04", "ana"), ("2026-12-05", "ben")])
        self.assertEqual(app.month(M).events[0].needs, {})
        app.redo(M, {})
        self.assertEqual(lunches(), [("2026-12-05", "ben")])

    def test_an_event_added_with_a_type_gets_its_numbers_in_the_same_step(self):
        types = self.retreat_and_festival()
        self.app.save_type_need({"type_id": types["Retreat"], "task_id": "lunch", "people": 3})
        self.app.save_type_need({"type_id": types["Retreat"], "task_id": "supper", "people": 0})
        retreat = next(t for t in self.app.catalog.event_types if t.id == types["Retreat"])
        retreat.needs["gone"] = 1   # a task this month does not have
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                                   "type_id": types["Retreat"]}})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps + 1)
        self.assertEqual(self.label(), "Event added: Weekend retreat, with 2 tasks of “Retreat” and its numbers for "
                                       "2 usual tasks · 1 number left out: the task it is for is not in this month")
        event = result["events"][0]
        self.assertEqual(self.app.month(M).events[0].needs, {"lunch": 3, "supper": 0})
        self.assertEqual([(r["task_id"], r["text"], r["origin"]["kind"]) for r in event["usual"]],
                         [("lunch", "3 people (usually 1)", "same"), ("supper", "not needed (usually 1)", "same")])
        self.app.undo(M, {})   # one Undo takes back the event, its tasks and its numbers
        self.assertEqual(self.app.month(M).events, [])
        # An event without a type given one: its tasks and numbers, in one step.
        open_day = self.app.save_event(M, {"event": {"name": "Open day", "start": "2026-12-18",
                                                     "end": "2026-12-18"}})["events"][0]
        result = self.app.add_type_tasks(M, {"event_id": open_day["id"], "type_id": types["Retreat"]})
        self.assertEqual((result["added"], result["needs_added"], result["needs_left_out"]), (2, 2, 1))
        self.assertEqual(self.label(), "2 tasks of “Retreat” added to Open day, with its numbers for 2 usual tasks"
                                       " · 1 number left out: the task it is for is not in this month")
        # Only numbers still to give: said so.
        self.app.save_event_need(M, {"event_id": open_day["id"], "task_id": "lunch", "people": None})
        self.app.add_type_tasks(M, {"event_id": open_day["id"], "type_id": types["Retreat"]})
        self.assertEqual(self.label(), "The numbers of “Retreat” for 1 usual task added to Open day"
                                       " · 1 number left out: the task it is for is not in this month")
        # Nothing left to give but what cannot be given: refused with the reason, nothing recorded.
        steps = len(self.app.history.stacks(M)[0])
        with self.assertRaises(ApiError) as caught:
            self.app.add_type_tasks(M, {"event_id": open_day["id"], "type_id": types["Retreat"]})
        self.assertEqual(str(caught.exception), "The numbers of “Retreat” could not be added: "
                                                "the task it is for is not in this month.")
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)

    def test_the_same_number_again_records_nothing(self):
        event = self.app.save_event(M, {"event": {"name": "Winter festival", "start": "2026-12-04",
                                                  "end": "2026-12-06"}})["events"][0]
        self.app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": 4})
        saves = []
        original = self.store.save_month
        self.store.save_month = lambda month: saves.append(month.id) or original(month)
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": "4"})
        self.app.save_event_need(M, {"event_id": event["id"], "task_id": "supper", "people": None})   # already usual
        self.assertEqual((len(self.app.history.stacks(M)[0]), saves), (steps, []))
        self.assertEqual(result["need"], {"taken_off": 0, "beyond": 0, "text": ""})
        with self.assertRaises(ValueError):
            self.app.save_event_need(M, {"event_id": event["id"], "task_id": "lunch", "people": 99})
        with self.assertRaises(ApiError):
            self.app.save_event_need(M, {"event_id": "no-such-event", "task_id": "lunch", "people": 2})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)

    def test_also_for_the_type_keeps_the_number(self):
        types = self.retreat_and_festival()
        plain = self.app.save_event(M, {"event": {"name": "Open day", "start": "2026-12-05", "end": "2026-12-05"}})["events"][0]
        steps = len(self.app.history.stacks(M)[0])
        with self.assertRaises(ApiError) as caught:   # no type: refused before anything changes
            self.app.save_event_need(M, {"event_id": plain["id"], "task_id": "lunch", "people": 2, "for_type": True})
        self.assertEqual(str(caught.exception), "This event has no type to keep the number for.")
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)
        event = self.app.save_event(M, {"event": {"name": "Weekend retreat", "start": "2026-12-11", "end": "2026-12-13",
                                                  "type_id": types["Retreat"]}})["events"]
        event_id = next(e["id"] for e in event if e["name"] == "Weekend retreat")
        body = {"event_id": event_id, "task_id": "lunch", "people": 2, "for_type": True}
        result = self.app.save_event_need(M, body)
        self.assertEqual(result["for_type"], {"changed": True, "text": "Every new “Retreat” will get it"})
        self.assertEqual(self.label(), "Lunch cook: 2 during Weekend retreat")
        self.assertEqual(next(t for t in self.store.load_catalog().event_types if t.id == types["Retreat"]).needs,
                         {"lunch": 2})
        row = next(e for e in result["events"] if e["id"] == event_id)["usual"][0]
        self.assertEqual(row["origin"], {"kind": "same", "text": "As every “Retreat”"})   # against the type as it is now
        self.assertEqual(self.app.save_event_need(M, body)["for_type"],
                         {"changed": False, "text": "The “Retreat” type already says so"})
        self.app.undo(M, {})   # the event loses it; the type keeps it
        self.assertEqual(self.app.month(M).events[1].needs, {})
        retreat = next(t for t in self.app.catalog.event_types if t.id == types["Retreat"])
        self.assertEqual(retreat.needs, {"lunch": 2})
        result = self.app.save_event_need(M, {**body, "people": None})
        self.assertEqual(result["for_type"], {"changed": True, "text": "Every new “Retreat” will be as usual"})
        self.assertEqual(retreat.needs, {})

    # -- undo, redo, going back ---------------------------------------------------

    def five_changes(self):
        """Five changes; returns the month (as stored) before each and after the last, and the steps."""
        states, steps = [self.app.month(M).to_dict()], []
        for day in range(1, 6):
            self.app.assign(M, {**self.slot("lunch", day), "person_id": "ana" if day % 2 else "ben"})
            states.append(self.app.month(M).to_dict())
            steps.append(self.top())
        return states, steps

    def test_what_the_screen_is_told(self):
        states, steps = self.five_changes()
        result = self.app.undo(M, {})
        self.assertEqual(result["did"], {"text": "Undone: Ana B. → Lunch cook, Sat 5 Dec", "back": steps[4].id,
                                         "back_label": "Redo"})
        self.assertEqual(result["history"]["redo"], {"id": steps[4].id, "label": "Ana B. → Lunch cook, Sat 5 Dec"})
        self.assertEqual(result["history"]["undo"]["id"], steps[3].id)
        result = self.app.history_go(M, {"to": result["did"]["back"]})  # the message's Redo
        self.assertEqual(result["did"], {"text": "Redone: Ana B. → Lunch cook, Sat 5 Dec", "back": steps[4].id,
                                         "back_label": "Undo"})
        self.assertEqual(self.app.month(M).to_dict(), states[5])
        result = self.app.history_go(M, {"to": steps[2].id})
        self.assertEqual(result["did"], {"text": "Went back 3 changes, to before “Ana B. → Lunch cook, Thu 3 Dec”",
                                         "back": steps[4].id, "back_label": "Redo them"})
        self.assertEqual(self.app.month(M).to_dict(), states[2])
        result = self.app.history_go(M, {"to": result["did"]["back"]})
        self.assertEqual(result["did"], {"text": "3 changes redone", "back": steps[2].id, "back_label": "Undo them"})
        self.assertEqual(self.app.month(M).to_dict(), states[5])
        self.app.history_go(M, {"to": result["did"]["back"]})
        self.assertEqual(self.app.month(M).to_dict(), states[2])

    def test_going_back_several_steps_is_stepping(self):
        states, steps = self.five_changes()
        self.app.history_go(M, {"to": steps[1].id})
        self.assertEqual(self.app.month(M).to_dict(), states[1])
        self.assertEqual(self.app.store.load_month(M).to_dict(), states[1])  # saved
        for n in (2, 3, 4, 5):
            self.app.redo(M, {})
            self.assertEqual(self.app.month(M).to_dict(), states[n])
        for n in (4, 3):
            self.app.undo(M, {})
            self.assertEqual(self.app.month(M).to_dict(), states[n])
        self.app.history_go(M, {"to": steps[4].id})  # in the redo list: up to and including it
        self.assertEqual(self.app.month(M).to_dict(), states[5])
        self.assertIsNone(self.app.history.top(M, redo=True))

    def test_refusals(self):
        _, steps = self.five_changes()
        for call, body, text in ((self.app.undo, {"expect": steps[3].id},
                                  "Something else was changed since. Open Recent changes to choose where to go back to."),
                                 (self.app.redo, {}, "Nothing to redo."),
                                 (self.app.history_go, {"to": 12345}, "This list is out of date: open it again.")):
            before = self.app.month(M).to_dict()
            with self.assertRaises(ApiError) as caught:
                call(M, body)
            self.assertEqual((caught.exception.status, caught.exception.payload["error"]), (HTTPStatus.CONFLICT, text))
            self.assertEqual(self.app.month(M).to_dict(), before)  # nothing moved
            self.assertEqual(self.top().id, steps[4].id)
        self.app.undo(M, {"expect": steps[4].id})
        self.assertEqual(self.top().id, steps[3].id)
        self.app.history_go(M, {"to": steps[0].id})
        with self.assertRaises(ApiError) as caught:
            self.app.undo(M, {})
        self.assertEqual(caught.exception.payload["error"], "Nothing to undo.")

    def test_the_list(self):
        _, steps = self.five_changes()
        self.app.undo(M, {})
        self.app.undo(M, {})
        listed = self.app.history_list(M)
        self.assertEqual(listed["title"], "Recent changes · December 2026")
        self.assertEqual([(s["id"], s["count"]) for s in listed["steps"]],
                         [(steps[2].id, 1), (steps[1].id, 2), (steps[0].id, 3)])
        self.assertEqual([(s["id"], s["count"]) for s in listed["undone"]], [(steps[4].id, 2), (steps[3].id, 1)])
        self.assertEqual(listed["steps"][0]["label"], "Ana B. → Lunch cook, Thu 3 Dec")
        self.assertEqual({s["when"] for s in listed["steps"] + listed["undone"]}, {"just now"})
        self.assertEqual(listed["note"], "Kept until Rota Planner is closed.")
        self.app.history._undo[M][0].at = time.time() - 3600 * 3
        self.assertEqual(self.app.history_list(M)["steps"][-1]["when"], "3 h ago")
        self.app.history.drop(M)
        listed = self.app.history_list(M)
        self.assertEqual((listed["steps"], listed["undone"]), ([], []))
        self.assertEqual(listed["empty"], "Nothing to undo in December 2026 yet. "
                                          "What you change appears here until Rota Planner is closed.")

    # -- suggestions ----------------------------------------------------------------

    def test_undoing_accepted_suggestions_shows_them_again(self):
        app = self.app
        for person in app.people:
            if person.id != "ana":
                person.active = False  # too few people: some shifts stay open, and the Assistant says why
        week = [f"2026-12-{d:02d}" for d in range(7, 14)]
        suggested = app.prefill(M, {"dates": week})
        self.assertTrue(suggested["proposals"] and suggested["suggested"])
        keys = {p["key"] for p in suggested["proposals"]}
        app.accept_proposals(M, {})
        after = app.month_view(M)
        self.assertEqual((after["proposals"], after["suggested"]), ([], None))
        self.assertEqual(after["history"]["auto"]["text"], f"{len(keys)} suggestions accepted.")

        result = app.undo(M, {})
        self.assertEqual(result["did"]["text"], f"Undone: {len(keys)} suggestions accepted. They are shown dashed again.")
        self.assertEqual({p["key"] for p in result["proposals"]}, keys)
        self.assertEqual(result["suggested"], suggested["suggested"])  # with what stays open, and why
        app.prefill(M, {"beyond": True})  # "Suggest for these too" works again
        app.prefill(M, {"dates": week})

        app.accept_proposals(M, {})
        app.undo(M, {})
        result = app.redo(M, {})
        self.assertEqual((result["proposals"], result["suggested"]), ([], None))  # gone again
        with self.assertRaises(ApiError):
            app.prefill(M, {"beyond": True})

    def test_the_assistant_offers_to_undo_accepted_suggestions(self):
        app = self.app
        app.prefill(M, {"dates": ["2026-12-20"]})
        app.accept_proposals(M, {})
        accepted = self.top()
        auto = app.month_view(M)["history"]["auto"]
        self.assertEqual(auto, {"id": accepted.id, "text": f"{accepted.label}.", "button": "Undo"})
        app.highlight(M, {**self.slot("supper", 3), "on": True})
        self.assertEqual(app.month_view(M)["history"]["auto"],
                         {"id": accepted.id, "text": f"{accepted.label}, then 1 more change.", "button": "Undo all 2"})
        app.highlight(M, {**self.slot("supper", 3), "on": False})
        app.highlight(M, {**self.slot("supper", 3), "on": True})
        self.assertEqual(app.month_view(M)["history"]["auto"]["text"], f"{accepted.label}, then 3 more changes.")
        self.assertEqual(app.month_view(M)["history"]["auto"]["button"], "Undo all 4")
        for n in range(17):
            app.highlight(M, {**self.slot("supper", 3), "on": n % 2 == 1})  # each one a change
        self.assertEqual(app.month_view(M)["history"]["auto"]["button"], "Undo all 21")
        app.highlight(M, {**self.slot("supper", 3), "on": True})
        self.assertIsNone(app.month_view(M)["history"]["auto"])  # 21 changes after it: no longer offered
        app.history_go(M, {"to": accepted.id})
        self.assertTrue(app.month_view(M)["proposals"])

    # -- what must not move, or not be kept ----------------------------------------

    def test_who_was_emailed_stays_known_across_a_jump(self):
        _, steps = self.five_changes()
        self.app.month(M).mailed["ana"] = 1
        self.app.history_go(M, {"to": steps[1].id})
        self.assertEqual(self.app.month(M).mailed, {"ana": 1})
        self.app.history_go(M, {"to": steps[4].id})
        self.assertEqual(self.app.month(M).mailed, {"ana": 1})

    def test_deleted_comments_are_gone_from_every_step(self):
        app = self.app
        app.availability_apply(M, {"replies": [{"person_id": "ana", "unavailable": [], "comment": COMMENT}]})
        app.availability_comment(M, {"person_id": "ana", "done": True})
        app.assign(M, {**self.slot("lunch", 1), "person_id": "ben"})
        app.undo(M, {})
        app.forget_comments(M)
        undo, redo = app.history.stacks(M)
        self.assertTrue(undo and redo)
        for step in undo + redo:
            self.assertNotIn("Dentist", json.dumps(unpack(step.snapshot)))
            self.assertNotIn("Dentist", step.label)
        app.history_go(M, {"to": undo[0].id})  # still works after
        self.assertNotIn("Dentist", json.dumps(app.month(M).to_dict()))

    def test_no_new_file_in_the_data_folder(self):
        def files():
            root = Path(self.tmp.name)
            return {p.relative_to(root).as_posix() for p in root.rglob("*")
                    if p.is_file() and not p.relative_to(root).as_posix().startswith("backups/")}
        before = files()
        _, steps = self.five_changes()
        self.app.undo(M, {})
        self.app.history_go(M, {"to": steps[0].id})
        self.app.history_list(M)
        self.app.history_go(M, {"to": steps[4].id})
        self.assertEqual(files(), before)


class CopyOrMoveTasksTest(unittest.TestCase):
    """Copying or moving tasks of a month: one step, undone and redone whole, also for
    an event over two months (December and January)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.store.save_catalog(h.catalog())
        self.store.save_people(h.people())
        self.store.save_month(h.month())
        self.store.save_month(create_month(h.catalog(), 2027, 1))
        self.app = App(self.store, today=date(2026, 12, 1))

    def event(self, name, start, end):
        result = self.app.save_event(M, {"event": {"name": name, "start": start, "end": end}})
        return next(e["id"] for e in result["events"] if e["name"] == name)

    def add_task(self, event_id, name, month_id=M):
        self.app.save_event_task(month_id, {"task": {"event_id": event_id, "name": name, "area_id": "kitchen",
                                                     "times": [{"start": "15:00", "end": "16:00", "people": 1}]}})
        return next(t.id for t in self.app.month(month_id).tasks if t.event_id == event_id and t.name == name)

    def names(self, event_id, month_id=M):
        return sorted(t.name for t in self.app.month(month_id).tasks if t.event_id == event_id)

    def label(self):
        return self.app.history.top(M).label

    def test_one_step_with_a_plain_name_and_undo_puts_tasks_and_people_back(self):
        festival = self.event("Winter festival", "2026-12-04", "2026-12-06")
        tea = self.add_task(festival, "Tea")
        self.app.month(M).assignments.append(Assignment(tea, "2026-12-05", 0, person_id="ana"))
        self.app.month(M).assignments.append(Assignment("lunch", "2026-12-02", 0, person_id="ben"))
        steps = len(self.app.history.stacks(M)[0])
        result = self.app.copy_tasks(M, {"from": festival, "to": "usual", "ids": [tea], "move": True})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps + 1)
        self.assertEqual(self.label(), "Task moved to the usual tasks: Tea · 1 placement taken off")
        self.assertEqual(result["copy"]["text"], self.label())
        self.assertIn("events", result)  # what Set up shows, as after any change to an event
        self.assertEqual(self.names(festival), [])
        result = self.app.copy_tasks(M, {"from": "usual", "to": festival, "ids": ["lunch", "supper"], "move": True})
        self.assertEqual(self.label(), "2 tasks moved to Winter festival, from the usual tasks · 1 placement taken off")
        self.assertEqual(self.names(festival), ["Lunch cook", "Supper cook"])
        self.app.undo(M, {})
        month = self.app.month(M)
        self.assertFalse(next(t for t in month.tasks if t.id == "lunch").archived)
        self.assertIn(("lunch", "2026-12-02"), [(a.task_id, a.date) for a in month.assignments])
        self.assertEqual(self.names(festival), [])
        self.app.undo(M, {})
        self.assertEqual(self.names(festival), ["Tea"])
        self.assertIn(tea, [a.task_id for a in self.app.month(M).assignments])
        self.app.redo(M, {})
        self.app.redo(M, {})
        self.assertEqual(self.names(festival), ["Lunch cook", "Supper cook"])
        self.assertTrue(next(t for t in self.app.month(M).tasks if t.id == "lunch").archived)
        self.assertEqual(self.app.month(M).assignments, [])
        self.assertEqual(self.store.load_month(M).to_dict(), self.app.month(M).to_dict())  # saved

    def test_nothing_copied_records_nothing_and_says_why(self):
        festival = self.event("Winter festival", "2026-12-04", "2026-12-06")
        calm = self.event("Silent retreat", "2026-12-10", "2026-12-11")
        tea = self.add_task(festival, "Tea")
        self.add_task(calm, "tea")
        steps = len(self.app.history.stacks(M)[0])
        before = self.app.month(M).to_dict()
        with self.assertRaises(ApiError) as caught:
            self.app.copy_tasks(M, {"from": festival, "to": calm, "ids": [tea], "move": True})
        self.assertEqual(str(caught.exception), "Nothing moved: Tea: Silent retreat already has a task with this name.")
        self.assertEqual(caught.exception.payload["copy"]["left_out"][0]["name"], "Tea")
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)
        self.assertEqual(self.app.month(M).to_dict(), before)
        with self.assertRaises(ValueError):  # a task that is not there: nothing changes either
            self.app.copy_tasks(M, {"from": festival, "to": calm, "ids": ["lunch"]})
        self.assertEqual(len(self.app.history.stacks(M)[0]), steps)

    def test_an_event_over_two_months_as_the_source(self):
        new_year = self.event("New Year retreat", "2026-12-30", "2027-01-02")
        tea = self.add_task(new_year, "Tea")
        january = self.app.month("2027-01")
        self.assertEqual(self.names(new_year, "2027-01"), ["Tea"])
        january.assignments.append(Assignment(tea, "2027-01-02", 0, person_id="cleo"))
        self.store.save_month(january)
        result = self.app.copy_tasks(M, {"from": new_year, "to": "usual", "ids": [tea], "move": True})
        self.assertEqual(result["copy"]["notes"],
                         ["New Year retreat also runs in January 2027: whoever was placed on them there is taken "
                          "off too; the usual tasks there are not changed."])
        self.assertEqual(self.names(new_year, "2027-01"), [])  # the event's copy in January follows
        self.assertEqual(self.app.month("2027-01").assignments, [])
        self.assertFalse(any(t.name == "Tea" for t in self.app.month("2027-01").tasks))  # January's usual tasks: as they were
        self.app.undo(M, {})
        self.assertEqual(self.names(new_year, "2027-01"), ["Tea"])
        self.assertEqual([(a.task_id, a.person_id) for a in self.app.month("2027-01").assignments], [(tea, "cleo")])
        self.app.redo(M, {})
        self.assertEqual((self.names(new_year, "2027-01"), self.app.month("2027-01").assignments), ([], []))

    def test_an_event_over_two_months_as_the_destination(self):
        new_year = self.event("New Year retreat", "2026-12-30", "2027-01-02")
        result = self.app.copy_tasks(M, {"from": "usual", "to": new_year, "ids": ["breakfast"]})
        self.assertEqual(self.label(), "Task copied to New Year retreat: Breakfast")
        self.assertEqual(result["copy"]["notes"],
                         ["New Year retreat also runs in January 2027: the usual tasks there are not changed."])
        self.assertEqual(self.names(new_year, "2027-01"), ["Breakfast"])
        self.app.undo(M, {})
        self.assertEqual(self.names(new_year, "2027-01"), [])
        self.app.redo(M, {})
        self.assertEqual(self.names(new_year, "2027-01"), ["Breakfast"])

    def test_from_an_event_over_two_months_to_another(self):
        new_year = self.event("New Year retreat", "2026-12-30", "2027-01-02")
        winter = self.event("Winter camp", "2026-12-31", "2027-01-03")
        tea = self.add_task(new_year, "Tea")
        january = self.app.month("2027-01")
        january.assignments.append(Assignment(tea, "2027-01-01", 0, person_id="ana"))
        self.store.save_month(january)
        result = self.app.copy_tasks(M, {"from": new_year, "to": winter, "ids": [tea], "move": True})
        self.assertEqual(result["copy"]["notes"],  # no usual task involved; January's placement goes with the task
                         ["New Year retreat also runs in January 2027: whoever was placed on them there is taken off too."])
        self.assertEqual((self.names(new_year, "2027-01"), self.names(winter, "2027-01")), ([], ["Tea"]))
        self.assertEqual(self.app.month("2027-01").assignments, [])
        self.app.undo(M, {})
        self.assertEqual((self.names(new_year, "2027-01"), self.names(winter, "2027-01")), (["Tea"], []))
        self.assertEqual([a.task_id for a in self.app.month("2027-01").assignments], [tea])
        self.assertEqual(self.store.load_month("2027-01").to_dict(), self.app.month("2027-01").to_dict())
        self.assertEqual(len(self.app.history.stacks("2027-01")[0]), 0)  # never a step of January

    def test_the_typical_month_is_saved_at_once_or_put_back(self):
        self.app.save_event_type({"type": {"name": "Retreat"}})
        retreat = self.app.catalog.event_types[0]
        result = self.app.copy_setup_tasks({"from": "usual", "to": retreat.id, "ids": ["lunch"], "move": True})
        self.assertEqual(result["copy"]["text"], "Task moved to the “Retreat” type: Lunch cook")
        self.assertIn("catalog", result)  # what the set-up screens show
        saved = self.store.load_catalog()
        self.assertEqual([t.name for t in saved.event_types[0].tasks], ["Lunch cook"])
        self.assertTrue(next(t for t in saved.tasks if t.id == "lunch").archived)
        before = self.app.catalog.to_dict()

        def broken(_catalog):
            raise OSError("disk full")
        saving, self.store.save_catalog = self.store.save_catalog, broken
        with self.assertRaises(OSError):
            self.app.copy_setup_tasks({"from": "usual", "to": retreat.id, "ids": ["supper"], "move": True})
        self.assertEqual(self.app.catalog.to_dict(), before)
        # Its name is there already: nothing to save, and it says why.
        self.store.save_catalog = lambda _catalog: self.fail("nothing to save")
        with self.assertRaises(ApiError) as caught:
            self.app.catalog.event_types[0].tasks[0].name = "Breakfast"  # as it is now (put back above)
            self.app.copy_setup_tasks({"from": "usual", "to": retreat.id, "ids": ["breakfast"]})
        self.assertEqual(caught.exception.status, HTTPStatus.BAD_REQUEST)
        self.assertEqual(str(caught.exception), "Nothing copied: Breakfast: The “Retreat” type already has a task with this name.")
        self.store.save_catalog = saving


if __name__ == "__main__":
    unittest.main()
