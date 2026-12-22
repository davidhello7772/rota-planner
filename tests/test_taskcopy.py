"""Copying or moving tasks between the usual tasks, events and event types (invented data)."""

import unittest

from rotaplanner import demand, editing, month_setup, taskcopy
from rotaplanner.model import Area, Assignment, Event, EventType, Task, TimeChange
from rotaplanner.taskcopy import USUAL

from . import helpers as h


def registration(month, catalog, event_id="fest", name="Registration"):
    """A task of an event in two times: 14:00–17:00 (2 people), 17:00–19:00 (1)."""
    return month_setup.save_event_task(month, catalog, {
        "event_id": event_id, "name": name, "area_id": "kitchen",
        "times": [{"start": "14:00", "end": "17:00", "people": 2}, {"start": "17:00", "end": "19:00", "people": 1}]})


class MonthTest(unittest.TestCase):
    """In a month: its usual tasks and its events."""

    def setUp(self):
        self.catalog = h.catalog()
        self.month = h.month(self.catalog)
        self.month.events += [Event("fest", "Winter festival", "2026-12-04", "2026-12-06"),
                              Event("calm", "Silent retreat", "2026-12-10", "2026-12-11")]
        self.pieces = registration(self.month, self.catalog)

    def copy(self, source, dest, ids, move=False):
        return taskcopy.copy_tasks(self.catalog, self.month, source, dest, ids, move)

    def tasks_of(self, event_id):
        return month_setup.event_tasks(self.month, event_id)

    def test_a_task_of_an_event_becomes_usual_tasks_one_for_each_time(self):
        report = self.copy("fest", USUAL, [self.pieces[1].id])  # any time's id means the whole task
        made = [t for t in self.month.tasks if t.id in report["made"]]
        self.assertEqual([(t.name, t.start, t.end, t.headcount) for t in made],
                         [("Registration", "14:00", "17:00", {"default": 2}),
                          ("Registration", "17:00", "19:00", {"default": 1})])
        for task in made:
            self.assertEqual((task.event_id, task.piece_of, task.event_days, task.on_month_rota, task.archived),
                             (None, None, "all", None, False))
            self.assertNotIn(task.id, {p.id for p in self.pieces})
        self.assertEqual(len(self.tasks_of("fest")), 2)  # a copy: the event keeps it
        # Needed every day of the month, with that time's number.
        needed = demand.required(self.month)
        self.assertEqual({needed.get((made[0].id, iso)) for iso in self.month.dates()}, {2})
        self.assertEqual((report["copied"], report["text"]), (1, "Task copied to the usual tasks: Registration"))
        self.assertEqual(report["notes"], [])

    def test_a_usual_task_becomes_what_start_from_makes(self):
        report = self.copy(USUAL, "calm", ["helper"])  # Kitchen helper: 2 at weekends
        [task] = self.tasks_of("calm")
        self.assertEqual(report["made"], [task.id])
        fields = editing.starting_point([self.month.tasks[1]], ["kitchen", "security"], ["cook", "guard"])
        self.assertEqual((task.name, task.area_id, task.start, task.end, task.headcount, task.event_days),
                         (fields["name"], "kitchen", "10:00", "13:00", {"default": 2}, "all"))
        self.assertEqual((task.periods, task.on_month_rota, task.priority), (["morning"], None, "normal"))
        self.assertEqual(report["text"], "Task copied to Silent retreat: Kitchen helper")

    def test_a_usual_task_takes_the_number_the_event_says_for_it(self):
        tea = Task("tea", "kitchen", "Afternoon tea", start="15:00", end="16:00", hours=1, headcount={})
        self.month.tasks.append(tea)
        self.month.events[-2].needs = {"tea": 4, "helper": 0}   # Winter festival
        line = {t["id"]: t["line"] for area in taskcopy.choices(self.catalog, self.month, USUAL)["areas"]
                for t in area["tasks"]}
        self.assertEqual(line["tea"], "15:00–16:00 · Only during events: 4 people")
        self.copy(USUAL, "fest", ["tea", "helper"])
        self.copy(USUAL, "calm", ["tea"])   # says nothing for it
        self.assertEqual({t.name: t.headcount for t in self.tasks_of("fest") if not t.piece_of},
                         {"Afternoon tea": {"default": 4}, "Kitchen helper": {"default": 2}})
        self.assertEqual([t.headcount for t in self.tasks_of("calm")], [{"default": 1}])

    def test_a_usual_task_without_clock_times_keeps_its_parts_of_the_day(self):
        self.month.tasks.append(Task("garden", "kitchen", "Herb garden", periods=["afternoon"], hours=1.5,
                                     headcount={"default": 1}))
        self.copy(USUAL, "calm", ["garden"])
        [task] = self.tasks_of("calm")
        self.assertEqual((task.periods, task.start, task.hours), (["afternoon"], "", 1.5))

    def test_from_an_event_to_another_with_all_its_times(self):
        report = self.copy("fest", "calm", [self.pieces[0].id, self.pieces[1].id])  # both times: one task
        copies = self.tasks_of("calm")
        self.assertEqual(report["copied"], 1)
        self.assertEqual([(t.start, t.headcount) for t in copies],
                         [("14:00", {"default": 2}), ("17:00", {"default": 1})])
        self.assertEqual(len({t.piece_of for t in copies}), 1)
        self.assertNotEqual(copies[0].piece_of, self.pieces[0].piece_of)  # a task of its own
        self.assertTrue(all(t.event_id == "calm" for t in copies))

    def test_a_name_the_event_has_is_left_out_whatever_the_case(self):
        registration(self.month, self.catalog, "calm", name="REGISTRATION")
        before = self.month.to_dict()
        report = self.copy("fest", "calm", [self.pieces[0].id], move=True)
        self.assertEqual(report["copied"], 0)
        self.assertEqual(report["left_out"], [{"id": self.pieces[0].id, "name": "Registration",
                                               "reason": "Silent retreat already has a task with this name"}])
        self.assertEqual(report["text"], "Nothing moved: Registration: Silent retreat already has a task with this name.")
        self.assertEqual(self.month.to_dict(), before)  # nothing copied, nothing moved
        # With another task, it says what was left out.
        report = self.copy("fest", "calm", [self.pieces[0].id] + self.copy(USUAL, "fest", ["lunch"])["made"])
        self.assertEqual(report["text"], "Task copied to Silent retreat: Lunch cook · 1 left out")
        self.assertEqual(report["notes"], ["Left out: Registration (Silent retreat already has a task with this name)."])

    def test_no_name_check_for_the_usual_tasks(self):
        self.copy(USUAL, "fest", ["lunch"])
        report = self.copy("fest", USUAL, [t.id for t in self.tasks_of("fest") if t.name == "Lunch cook"])
        self.assertEqual(report["copied"], 1)
        self.assertEqual(sum(1 for t in self.month.tasks if t.name == "Lunch cook" and t.event_id is None), 2)

    def test_an_archived_area_that_holds_tasks_leaves_the_task_out(self):
        next(a for a in self.month.areas if a.id == "kitchen").archived = True
        report = self.copy("fest", "calm", [self.pieces[0].id])
        self.assertEqual(report["left_out"][0]["reason"], "its area, Kitchen, is archived")
        self.assertTrue(next(a for a in self.month.areas if a.id == "kitchen").archived)

    def test_moving_from_an_event_removes_it_and_whoever_was_on_it(self):
        self.month.assignments += [Assignment(self.pieces[0].id, "2026-12-04", 0, person_id="ana"),
                                   Assignment(self.pieces[1].id, "2026-12-05", 0, person_id="ben"),
                                   Assignment("lunch", "2026-12-04", 0, person_id="ben")]
        report = self.copy("fest", USUAL, [self.pieces[0].id], move=True)
        self.assertEqual(self.tasks_of("fest"), [])
        self.assertEqual([a.task_id for a in self.month.assignments], ["lunch"])
        self.assertEqual(report["taken_off"], 2)
        self.assertEqual(report["text"], "Task moved to the usual tasks: Registration · 2 placements taken off")

    def test_moving_a_usual_task_archives_it_and_forgets_what_refers_to_it(self):
        self.month.assignments.append(Assignment("lunch", "2026-12-03", 0, person_id="ana"))
        self.month.wanted.append("lunch|2026-12-07|0")
        self.month.demand_overrides["lunch"] = {"2026-12-08": 2}
        self.month.time_changes["lunch|2026-12-09"] = TimeChange("10:00", "14:00", 4)
        report = self.copy(USUAL, "fest", ["lunch", "night"], move=True)
        lunch = next(t for t in self.month.tasks if t.id == "lunch")
        self.assertTrue(lunch.archived)  # never deleted: the regular week refers to it
        self.assertEqual((self.month.assignments, self.month.wanted, self.month.demand_overrides, self.month.time_changes),
                         ([], [], {}, {}))
        self.assertEqual(report["text"], "2 tasks moved to Winter festival, from the usual tasks · 1 placement taken off")
        self.assertEqual(report["notes"], ["They are archived in the usual tasks: “Show archived” on the board shows "
                                           "them, and Restore in a task's form brings it back."])
        # An archived task is not offered any more, nor can it be asked for.
        offered = [t["id"] for area in taskcopy.choices(self.catalog, self.month, USUAL)["areas"] for t in area["tasks"]]
        self.assertNotIn("lunch", offered)
        with self.assertRaises(ValueError):
            self.copy(USUAL, "calm", ["lunch"])

    def test_refusals(self):
        for source, dest, ids in ((USUAL, "gone", ["lunch"]), ("gone", USUAL, ["lunch"]), (USUAL, USUAL, ["lunch"]),
                                  ("fest", "fest", [self.pieces[0].id]), (USUAL, "fest", []), (USUAL, "fest", "lunch"),
                                  (USUAL, "fest", ["lunch", "nothing"]), ("fest", USUAL, ["lunch"])):
            before = self.month.to_dict()
            with self.assertRaises(ValueError, msg=(source, dest, ids)):
                self.copy(source, dest, ids)
            self.assertEqual(self.month.to_dict(), before)

    def test_what_the_window_shows(self):
        self.month.assignments += [Assignment(self.pieces[0].id, "2026-12-04", 0, person_id="ana"),
                                   Assignment(self.pieces[0].id, "2026-12-04", 1, person_id="ben"),
                                   Assignment(self.pieces[1].id, "2026-12-04", 0, person_id="cleo")]
        shown = taskcopy.choices(self.catalog, self.month, "fest")
        self.assertEqual(shown["from"], {"value": "fest", "label": "Winter festival"})
        self.assertEqual(shown["areas"], [{"area_id": "kitchen", "area": "Kitchen", "color": "orange", "tasks": [
            {"id": self.pieces[0].id, "name": "Registration", "line": "14:00–17:00 (2) · 17:00–19:00 (1)",
             "placed": 3, "placed_text": "3 placements"}]}])
        self.assertEqual([(p["value"], p["label"], p["group"]) for p in shown["places"]],
                         [(USUAL, "Usual tasks of December 2026", "Usual tasks"),
                          ("calm", "Silent retreat", "Events of December 2026")])
        self.assertTrue(shown["places"][0]["becomes"].startswith("A copy here is needed every day"))
        self.assertIn("Undo puts everything back", shown["move_text"])
        usual = taskcopy.choices(self.catalog, self.month, USUAL)
        self.assertEqual([a["area"] for a in usual["areas"]], ["Kitchen", "Security"])
        self.assertEqual(usual["areas"][0]["tasks"][0]["line"], "09:00–13:00 · 1 person")
        self.assertEqual([p["value"] for p in usual["places"]], ["fest", "calm"])
        self.assertIn("archives them", usual["move_text"])
        with self.assertRaises(ValueError):
            taskcopy.choices(self.catalog, self.month, "gone")


class TypicalMonthTest(unittest.TestCase):
    """In the typical month: its usual tasks and the event types."""

    def setUp(self):
        self.catalog = h.catalog()
        self.catalog.event_types += [EventType("retreat", "Retreat"), EventType("festival", "Festival")]
        self.pieces = editing.save_type_task(self.catalog, {
            "type_id": "festival", "name": "Registration", "area_id": "kitchen",
            "times": [{"start": "14:00", "end": "17:00", "people": 2}, {"start": "17:00", "end": "19:00", "people": 1}]})

    def copy(self, source, dest, ids, move=False):
        return taskcopy.copy_tasks(self.catalog, None, source, dest, ids, move)

    def types(self, type_id):
        return next(t for t in self.catalog.event_types if t.id == type_id)

    def test_a_usual_task_takes_the_number_the_type_says_for_it(self):
        self.catalog.event_types[0].needs = {"lunch": 3}
        taskcopy.copy_tasks(self.catalog, None, USUAL, "retreat", ["lunch"], False)
        self.assertEqual([t.headcount for t in self.catalog.event_types[0].tasks], [{"default": 3}])
        fields = editing.starting_point([self.catalog.tasks[0]], ["kitchen"], ["cook"], {self.catalog.tasks[0].id: 3})
        self.assertEqual(fields["times"][0]["people"], 3)   # "Start from", in the form of a new task

    def test_a_usual_task_into_a_type_and_moved_back(self):
        report = self.copy(USUAL, "retreat", ["supper"])
        [task] = self.types("retreat").tasks
        self.assertEqual((task.name, task.event_id, task.headcount, report["text"]),
                         ("Supper cook", None, {"default": 1}, "Task copied to the “Retreat” type: Supper cook"))
        report = self.copy("retreat", USUAL, [task.id], move=True)
        self.assertEqual(self.types("retreat").tasks, [])
        self.assertEqual(sum(1 for t in self.catalog.tasks if t.name == "Supper cook"), 2)
        self.assertEqual(report["taken_off"], 0)

    def test_a_type_to_another_with_its_times_and_a_usual_task_moved_is_archived(self):
        self.copy("festival", "retreat", [self.pieces[0].id])
        self.assertEqual([t.start for t in self.types("retreat").tasks], ["14:00", "17:00"])
        self.assertEqual(len(self.types("festival").tasks), 2)
        report = self.copy(USUAL, "festival", ["night"], move=True)
        self.assertTrue(next(t for t in self.catalog.tasks if t.id == "night").archived)
        self.assertEqual(report["text"], "Task moved to the “Festival” type: Night guard")
        report = self.copy(USUAL, "festival", ["supper"])
        self.assertEqual(report["copied"], 1)
        report = self.copy("retreat", "festival", [self.types("retreat").tasks[0].id])
        self.assertEqual(report["left_out"][0]["reason"], "The “Festival” type already has a task with this name")

    def test_a_type_task_in_an_area_the_typical_month_no_longer_uses(self):
        # A type's task may live in an archived area of the typical month: copied to its usual
        # tasks, the area comes back (nothing else uses it).
        self.catalog.areas.append(Area("garden", "Garden", archived=True))
        [task] = editing.save_type_task(self.catalog, {"type_id": "retreat", "name": "Weeding", "area_id": "garden",
                                                         "times": [{"start": "09:00", "end": "11:00", "people": 2}]})
        self.copy("retreat", "festival", [task.id])  # a type takes it as it is
        self.assertTrue(self.catalog.areas[-1].archived)
        report = self.copy("retreat", USUAL, [task.id])
        self.assertEqual(report["copied"], 1)
        self.assertFalse(self.catalog.areas[-1].archived)

    def test_what_the_window_shows(self):
        shown = taskcopy.choices(self.catalog, None, "festival")
        self.assertEqual(shown["from"], {"value": "festival", "label": "Festival"})
        self.assertEqual([(p["value"], p["label"], p["group"]) for p in shown["places"]],
                         [(USUAL, "Usual tasks of the typical month", "Usual tasks"),
                          ("retreat", "Retreat", "Event types")])
        self.assertEqual(shown["areas"][0]["tasks"][0]["placed_text"], "")
        self.assertIn("no Undo", shown["move_text"])
        usual = taskcopy.choices(self.catalog, None, USUAL)
        self.assertIn("each new “Retreat”", usual["places"][0]["becomes"])


if __name__ == "__main__":
    unittest.main()
