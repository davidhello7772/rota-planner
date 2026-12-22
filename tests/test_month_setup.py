import unittest

from rotaplanner import availability, demand, editing, month_setup, months
from rotaplanner.model import Area, Assignment, Event, EventType, Regular, Settings, Task

from . import helpers as h

REPLIES = (
    "Timestamp\tYour name\tMorning\tAfternoon\tEvening\tComment\n"
    "01/12/2026 10:00\tAna B.\tTue 1, Wed 2\t\tSun 6\tAway early December\n"
    "01/12/2026 11:00\tBen Cole\t\t15, 16\t\t\n"
    "01/12/2026 12:00\tAnna B\tMon 7\t\t\t\n"          # close to Ana B.: to check
    "01/12/2026 13:00\tNobody Here\tFri 4\t\t\t\n"
    "02/12/2026 09:00\tAna B.\tTue 1\t\t\tChanged my plans\n"  # sent again: replaces the first
)


class NewMonthTest(unittest.TestCase):
    def test_like_the_previous_month_in_one_step(self):
        catalog = h.catalog()
        catalog.regulars = [Regular("r", "ana", "lunch", "mon")]
        previous = h.month(catalog)
        previous.tasks[0].hours = 5  # December's own change
        previous.tasks.append(previous.tasks[1].__class__(id="xmas", area_id="kitchen", name="Xmas", only_dates=["2026-12-25"]))
        january = month_setup.new_month(catalog, previous, 2027, 1, h.people(), Settings())
        self.assertEqual(january.id, "2027-01")
        self.assertEqual(next(t for t in january.tasks if t.id == "lunch").hours, 5)
        self.assertNotIn("xmas", [t.id for t in january.tasks])  # belonged to December
        self.assertEqual(sorted(a.date for a in january.assignments),
                         ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"])
        january.tasks[0].hours = 9
        self.assertEqual(previous.tasks[0].hours, 5)  # a copy, not shared

    def test_next_month_after(self):
        self.assertEqual(month_setup.next_month_after(2026, 12), (2027, 1))
        self.assertEqual(month_setup.next_month_after(2026, 3), (2026, 4))


class DaysTest(unittest.TestCase):
    def setUp(self):
        self.month = h.month()

    def test_events_make_event_days(self):
        event = month_setup.save_event(self.month, {"name": "Retreat", "start": "2026-12-08", "end": "2026-12-09", "big": True})
        self.assertTrue(event.big)
        self.assertEqual((self.month.day_type("2026-12-08"), self.month.day_type("2026-12-10")), ("event", "normal"))
        self.assertNotIn(("helper", "2026-12-08"), demand.required(self.month))   # an event alone asks for nobody more
        month_setup.set_event_need(self.month, event.id, "helper", 3)   # the event says how many
        self.assertEqual(demand.required(self.month)[("helper", "2026-12-08")], 3)
        month_setup.save_event(self.month, {"id": event.id, "name": "Retreat", "start": "2026-12-10", "end": "2026-12-10"})
        self.assertNotIn(("helper", "2026-12-08"), demand.required(self.month))
        self.assertEqual((self.month.day_type("2026-12-08"), self.month.day_type("2026-12-10")), ("normal", "event"))
        for bad in ({"name": "", "start": "2026-12-01"}, {"name": "X", "start": "2026-12-05", "end": "2026-12-01"},
                    {"name": "X", "start": "2027-02-01"}, {"name": "X", "start": "nope"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                month_setup.save_event(self.month, bad)
        self.assertTrue(month_setup.delete_event(self.month, event.id))

    def test_closing_a_day_frees_the_regulars_but_not_choices_made_by_hand(self):
        self.month.assignments = [Assignment("lunch", "2026-12-25", 0, person_id="ana", source="regular"),
                                  Assignment("supper", "2026-12-25", 0, person_id="ben", source="manual"),
                                  Assignment("night", "2026-12-25", 0, person_id="cleo", source="regular")]
        month_setup.save_marker(self.month, {"kind": "closed", "label": "Christmas", "start": "2026-12-25",
                                             "keep_task_ids": ["night"]})
        self.assertEqual([a.person_id for a in self.month.assignments], ["ben", "cleo"])

    def test_closures_and_notes(self):
        marker = month_setup.save_marker(self.month, {"kind": "closed", "label": "Closed for Christmas",
                                                      "start": "2026-12-24", "end": "2026-12-26",
                                                      "keep_task_ids": ["night", "ghost"], "area_ids": ["ghost"]})
        self.assertEqual((marker.keep_task_ids, marker.area_ids), (["night"], []))
        needs = demand.required(self.month)
        self.assertNotIn(("lunch", "2026-12-25"), needs)
        self.assertIn(("night", "2026-12-25"), needs)
        note = month_setup.save_marker(self.month, {"kind": "note", "label": "Carols", "start": "2026-12-22",
                                                    "keep_task_ids": ["night"]})
        self.assertEqual(note.keep_task_ids, [])
        with self.assertRaises(ValueError):
            month_setup.save_marker(self.month, {"kind": "party", "label": "X", "start": "2026-12-22"})

    def test_overview(self):
        result = month_setup.overview(self.month, h.people(), Settings(default_target_hours_per_week=h.a_week(10)))
        # Every day: lunch 4 h + supper 3 h + night 0 h + breakfast 2 h; weekends: 2 helpers × 3 h.
        self.assertEqual(result["hours_needed"], 31 * 9 + 8 * 6)
        self.assertEqual(result["hours_available"], 30)  # three active people × 10 h
        self.assertEqual(len(result["weeks"]), 5)
        self.assertEqual(result["days"]["2026-12-05"]["shifts"], 6)
        self.assertEqual((result["balance"], result["hours_short"]), ("bad", 327 - 30))

    def test_can_the_people_give_what_the_month_needs(self):
        # 327 h of work, three active people: just enough, only just, plenty, and nobody at all.
        def balance(target):
            result = month_setup.overview(self.month, h.people(), Settings(default_target_hours_per_week=h.a_week(target)))
            return result["balance"], result["hours_short"]
        self.assertEqual(balance(108.9), ("bad", 1))    # 0.3 h short still says "1 h short", never "0 h"
        self.assertEqual(balance(109), ("warn", 0))     # exactly enough: nothing to spare
        self.assertEqual(balance(120), ("warn", 0))     # more than nine tenths of what people can give
        self.assertEqual(balance(125), ("ok", 0))
        self.assertEqual(month_setup.overview(self.month, [], Settings())["balance"], "bad")


class NeedTest(unittest.TestCase):
    """How many people a task needs, as the rota says it: by the task's name, and on a day of its own."""

    def setUp(self):
        self.catalog = h.catalog()
        self.month = h.month(self.catalog)
        self.tasks = {task.id: task for task in self.month.tasks}

    def day(self, task_id, iso):
        return demand.day_need(self.month, self.tasks[task_id], iso,
                               demand.required(self.month).get((task_id, iso), 0))

    def test_the_usual_need_by_the_name_of_the_task(self):
        usual = demand.usual_need
        self.assertEqual(usual(self.tasks["lunch"]), {"text": "1", "title": "Needs 1 person a day."})
        self.assertEqual(usual(Task("t", "kitchen", "T", headcount={"default": 1, "wed": 2})),
                         {"text": "1–2", "title": "Needs 1 person a day, 2 on Wednesdays."})
        self.assertEqual(usual(self.tasks["helper"]),
                         {"text": "2", "title": "Needs 2 people on Saturdays and Sundays."})
        self.assertEqual(usual(Task("t", "kitchen", "T", headcount={"default": 1, "sat": 2, "sun": 0})),
                         {"text": "1–2", "title": "Needs 1 person on Mondays to Fridays and 2 on Saturdays."})
        self.assertEqual(usual(Task("t", "kitchen", "T", headcount={}))["text"], "")   # never needed: no number
        self.assertEqual(usual(Task("t", "kitchen", "T", headcount={"sun": 0}))["text"], "")
        retreat = month_setup.save_event(self.month, {"name": "Retreat", "start": "2026-12-11", "end": "2026-12-13"})
        chocolate = month_setup.save_event_task(self.month, self.catalog, {
            "event_id": retreat.id, "name": "Hot chocolate", "area_id": "kitchen", "start": "20:30", "end": "21:00", "people": 3})[0]
        self.assertEqual(usual(chocolate), {"text": "3", "title": "Needed only on the days of its event: 3 people."})

    def test_a_day_that_needs_another_number(self):
        self.assertIsNone(self.day("lunch", "2026-12-01"))   # an ordinary day
        months.set_headcount(self.month, "lunch", "2026-12-01", 2)
        self.assertEqual(self.day("lunch", "2026-12-01"),
                         {"count": 2, "title": "2 people needed this day (usually 1): set by hand."})
        months.set_headcount(self.month, "helper", "2026-12-05", 1)   # a Saturday: usually 2
        self.assertEqual(self.day("helper", "2026-12-05"),
                         {"count": 1, "title": "1 person needed this day (usually 2): set by hand."})
        months.set_headcount(self.month, "helper", "2026-12-06", 2)   # by hand, but as usual
        self.assertIsNone(self.day("helper", "2026-12-06"))

    def test_an_event_that_asks_for_more(self):
        retreat = month_setup.save_event(self.month, {"name": "Weekend retreat", "start": "2026-12-08", "end": "2026-12-09"})
        retreat.needs = {"supper": 3, "helper": 3}
        self.assertEqual(self.day("supper", "2026-12-08"),
                         {"count": 3, "title": "3 people needed this day (usually 1): Weekend retreat."})
        self.assertEqual(self.day("helper", "2026-12-09"),   # a Wednesday: usually nobody
                         {"count": 3, "title": "3 people needed this day (usually none): Weekend retreat."})
        self.assertIsNone(self.day("lunch", "2026-12-08"))   # no event number: as usual
        self.assertIsNone(self.day("supper", "2026-12-15"))   # no event that day

    def test_a_task_of_an_event_differs_only_by_hand(self):
        retreat = month_setup.save_event(self.month, {"name": "Retreat", "start": "2026-12-11", "end": "2026-12-13"})
        chocolate = month_setup.save_event_task(self.month, self.catalog, {
            "event_id": retreat.id, "name": "Hot chocolate", "area_id": "kitchen", "start": "20:30", "end": "21:00", "people": 3})[0]
        self.tasks[chocolate.id] = chocolate
        self.assertIsNone(self.day(chocolate.id, "2026-12-11"))   # its need comes from its event
        months.set_headcount(self.month, chocolate.id, "2026-12-12", 1)
        self.assertEqual(self.day(chocolate.id, "2026-12-12"),
                         {"count": 1, "title": "1 person needed this day (usually 3): set by hand."})

    def test_a_closed_day_shows_by_itself(self):
        month_setup.save_marker(self.month, {"kind": "closed", "label": "Christmas", "start": "2026-12-25"})
        self.assertIsNone(self.day("lunch", "2026-12-25"))
        self.assertIsNone(demand.day_need(self.month, self.tasks["lunch"], "2026-12-25", 0))


    def test_a_day_lowered_or_raised_by_its_event_says_which(self):
        festival = month_setup.save_event(self.month, {"name": "Winter festival", "start": "2026-12-04", "end": "2026-12-06"})
        festival.needs = {"lunch": 4, "supper": 0, "helper": 2}
        self.assertEqual(self.day("lunch", "2026-12-04"),
                         {"count": 4, "title": "4 people needed this day (usually 1): Winter festival."})
        self.assertEqual(demand.day_need(self.month, self.tasks["supper"], "2026-12-04", 0),
                         {"count": 0, "title": "Nobody needed this day (usually 1): Winter festival."})
        self.assertEqual(self.day("helper", "2026-12-04"),   # a Friday: usually nobody
                         {"count": 2, "title": "2 people needed this day (usually none): Winter festival."})
        self.assertIsNone(self.day("helper", "2026-12-05"))   # a Saturday: 2, as usual
        months.set_headcount(self.month, "lunch", "2026-12-06", 3)   # a number by hand still reads as before
        self.assertEqual(self.day("lunch", "2026-12-06"),
                         {"count": 3, "title": "3 people needed this day (usually 1): set by hand."})
        month_setup.save_marker(self.month, {"kind": "closed", "label": "Closed", "start": "2026-12-05"})
        self.assertIsNone(demand.day_need(self.month, self.tasks["supper"], "2026-12-05", 0))   # the closure says it

    def test_the_name_of_the_task_says_its_number_during_an_event(self):
        events = [Event("a", "Winter festival", "2026-12-04", "2026-12-06", needs={"lunch": 4, "night": 1}),
                  Event("b", "Silent retreat.", "2026-12-18", "2026-12-20", needs={"lunch": 0})]
        self.assertEqual(demand.usual_need(self.tasks["lunch"], events), {
            "text": "1", "title": "Needs 1 person a day. 4 people during Winter festival. Not needed during Silent retreat."})
        self.assertEqual(demand.usual_need(self.tasks["night"], events)["title"],
                         "Needs 1 person a day. 1 person during Winter festival.")
        self.assertEqual(demand.usual_need(self.tasks["supper"], events), demand.usual_need(self.tasks["supper"]))
        never = Task("lunch", "kitchen", "Lunch cook", headcount={})   # never needed, but during the festival
        self.assertEqual(demand.usual_need(never, events), {"text": "4", "title": "Only during events. 4 people during "
                                                                                "Winter festival. Not needed during Silent retreat."})
        self.assertEqual(demand.usual_need(never, events[1:]), {"text": "", "title": "Not needed during Silent retreat."})
        self.assertEqual(demand.usual_need(never), {"text": "", "title": ""})   # no event names it: never needed
        of_event = Task("lunch", "kitchen", "Lunch cook", headcount={"default": 2}, event_id="a")
        self.assertEqual(demand.usual_need(of_event, events), demand.usual_need(of_event))   # not a usual task


class EventNeedsTest(unittest.TestCase):
    """During an event, a usual task needs another number of people (``Event.needs``)."""

    def test_what_the_events_say_for_a_usual_task(self):
        events = [Event("a", "Weekend retreat", "2026-12-11", "2026-12-13", needs={"tea": 2}),
                  Event("b", "Winter festival", "2026-12-24", "2026-12-27", needs={"tea": 0})]
        tea = Task("tea", "kitchen", "Tea", headcount={})
        said = month_setup.during_events(tea, events)
        self.assertEqual([item["text"] for item in said["items"]], ["Weekend retreat: 2 people", "Winter festival: not needed"])
        self.assertEqual((said["title"], said["hint"], said["card"]), ("During events:", None, "Only during events"))
        self.assertIsNone(month_setup.during_events(tea, events[1:])["card"])   # never needed: not "only during events"
        self.assertIsNone(month_setup.during_events(Task("t", "kitchen", "T", headcount={"sun": 1}), events)["card"])
        nothing = month_setup.during_events(Task("t", "kitchen", "T", headcount={"default": 1}), events)
        self.assertEqual(nothing["items"], [])
        self.assertIn("“+ A usual task…”", nothing["hint"])
        types = [EventType("r", "Retreat", needs={"tea": 2})]
        self.assertEqual(month_setup.during_events(tea, types, typical=True)["items"],
                         [{"kind": "type", "id": "r", "text": "Retreat: 2 people"}])

    def setUp(self):
        self.catalog = h.catalog()
        self.month = h.month(self.catalog)
        self.festival = month_setup.save_event(self.month, {"name": "Winter festival", "start": "2026-12-04",
                                                            "end": "2026-12-06"})

    def set(self, task_id, people):
        return month_setup.set_event_need(self.month, self.festival.id, task_id, people)

    def test_set_change_and_remove(self):
        self.assertEqual(self.set("lunch", 4), {"changed": True, "people": 4, "taken_off": 0, "beyond": 0})
        self.assertEqual(demand.required(self.month)[("lunch", "2026-12-05")], 4)
        self.assertFalse(self.set("lunch", 4)["changed"])   # already so
        self.assertTrue(self.set("lunch", "2")["changed"])
        self.assertEqual(self.festival.needs, {"lunch": 2})
        self.set("lunch", 0)
        self.assertNotIn(("lunch", "2026-12-05"), demand.required(self.month))
        self.assertEqual(self.set("lunch", None), {"changed": True, "people": None, "taken_off": 0, "beyond": 0})
        self.assertEqual((self.festival.needs, demand.required(self.month)[("lunch", "2026-12-05")]), ({}, 1))
        self.assertFalse(self.set("lunch", "")["changed"])   # already as usual
        self.festival.needs["gone"] = 3   # a task this month no longer has: it can always be removed
        self.assertTrue(self.set("gone", None)["changed"])
        self.assertEqual(self.festival.needs, {})

    def test_refuses_event_tasks_archived_tasks_and_bad_numbers(self):
        desk = month_setup.save_event_task(self.month, self.catalog, {"event_id": self.festival.id, "name": "Desk",
                                                                      "area_id": "kitchen"})[0]
        next(t for t in self.month.tasks if t.id == "breakfast").archived = True
        for task_id in (desk.id, "breakfast", "gone"):
            with self.assertRaises(ValueError, msg=task_id) as caught:
                self.set(task_id, 2)
            self.assertEqual(str(caught.exception), "Unknown task.")
        for bad, words in ((31, "between 0 and 30"), (-1, "between 0 and 30"), (2.5, "whole number"),
                           ("many", "must be a number")):
            with self.assertRaises(ValueError, msg=str(bad)) as caught:
                self.set("lunch", bad)
            self.assertIn(words, str(caught.exception))
        with self.assertRaises(ValueError):
            month_setup.set_event_need(self.month, "no-such-event", "lunch", 2)
        self.assertEqual(self.festival.needs, {})

    def test_a_lower_number_moves_people_down_and_frees_regulars_only(self):
        # The helper's places on the festival's days, filled up to the third.
        self.month.assignments = [
            Assignment("helper", "2026-12-04", 1, person_id="ana", source="regular"),   # moves down to 0
            Assignment("helper", "2026-12-05", 0, person_id="ben", source="regular"),
            Assignment("helper", "2026-12-05", 2, person_id="cleo"),                     # by hand: stays, beyond
            Assignment("helper", "2026-12-06", 0, person_id="ana"),
            Assignment("helper", "2026-12-06", 1, person_id="ben", source="regular"),   # taken off
            Assignment("helper", "2026-12-06", 2, person_id="cleo", source="regular", locked=True),   # locked: stays
            Assignment("helper", "2026-12-07", 0, person_id="ben", source="regular"),   # not a festival day: untouched
        ]
        self.assertEqual(self.set("helper", 1), {"changed": True, "people": 1, "taken_off": 1, "beyond": 2})
        self.assertEqual(sorted((a.date[-2:], a.position, a.person_id) for a in self.month.assignments),
                         [("04", 0, "ana"), ("05", 0, "ben"), ("05", 2, "cleo"), ("06", 0, "ana"), ("06", 2, "cleo"),
                          ("07", 0, "ben")])

    def test_a_type_gives_its_numbers_and_says_what_it_left_out(self):
        festival_type = EventType("t", "Festival", needs={"lunch": 3, "supper": 0, "gone": 2, "breakfast": 2})
        next(t for t in self.month.tasks if t.id == "breakfast").archived = True
        self.festival.needs = {"lunch": 5}   # what the event already says stays
        self.month.assignments = [Assignment("supper", "2026-12-05", 0, person_id="ben", source="regular")]
        self.assertEqual(month_setup.add_type_needs(self.month, self.festival.id, festival_type), (1, 2, 1))
        self.assertEqual(self.festival.needs, {"lunch": 5, "supper": 0})
        self.assertEqual(self.month.assignments, [])
        self.assertEqual(month_setup.add_type_needs(self.month, self.festival.id, festival_type), (0, 2, 0))

    def test_an_event_kept_as_a_type_keeps_its_numbers(self):
        self.set("lunch", 4)
        self.set("supper", 0)
        self.festival.needs["gone"] = 2   # a task this month does not have: not for the type
        festival_type = month_setup.type_from_event(self.month, self.festival.id, "Festival")
        self.assertEqual((festival_type.tasks, festival_type.needs), ([], {"lunch": 4, "supper": 0}))
        festival_type.needs["lunch"] = 9
        self.assertEqual(self.festival.needs["lunch"], 4)   # a copy
        quiet = month_setup.save_event(self.month, {"name": "Quiet day", "start": "2026-12-10"})
        with self.assertRaises(ValueError):   # nothing of its own to keep
            month_setup.type_from_event(self.month, quiet.id, "Quiet")

    def test_where_a_number_comes_from(self):
        retreat = EventType("t", "Retreat", needs={"lunch": 3, "supper": 0, "night": 2})
        self.festival.needs = {"lunch": 3, "supper": 2, "breakfast": 1}
        origin = month_setup.need_origin
        self.assertEqual(origin(self.festival, retreat, "lunch"), {"kind": "same", "text": "As every “Retreat”"})
        self.assertEqual(origin(self.festival, retreat, "supper"),
                         {"kind": "differs", "text": "Not needed in every new “Retreat”"})
        self.assertEqual(origin(self.festival, retreat, "breakfast"), {"kind": "event", "text": "Only for Winter festival"})
        self.assertEqual(origin(self.festival, retreat, "night"), {"kind": "type_only", "text": "Every new “Retreat” gets 2"})
        self.assertEqual(origin(self.festival, None, "lunch"), {"kind": "event", "text": "Only for Winter festival"})

    def test_moving_or_removing_the_event_settles_its_days(self):
        self.set("lunch", 0)
        self.month.assignments = [Assignment("lunch", "2026-12-11", 0, person_id="ana", source="regular")]
        month_setup.save_event(self.month, {"id": self.festival.id, "name": "Winter festival", "start": "2026-12-11",
                                            "end": "2026-12-12"})
        self.assertEqual(self.month.assignments, [])   # the days it takes need nobody: the regular is taken off
        self.assertTrue(month_setup.delete_event(self.month, self.festival.id))
        self.assertEqual(demand.required(self.month)[("lunch", "2026-12-11")], 1)


class OverTwoMonthsTest(unittest.TestCase):
    def test_months_spanned(self):
        self.assertEqual(month_setup.months_spanned("2026-12-28", "2027-01-03"), ["2026-12", "2027-01"])
        self.assertEqual(month_setup.months_spanned("2026-12-01", "2026-12-03"), ["2026-12"])

    def test_copies_follow_the_event(self):
        december = h.month()
        january = month_setup.new_month(h.catalog(), december, 2027, 1, h.people(), Settings())
        event = month_setup.save_event(december, {"name": "Winter retreat", "start": "2026-12-28", "end": "2027-01-03"})
        self.assertTrue(month_setup.sync_item(january, "events", event.id, event))
        self.assertEqual(january.day_type("2027-01-02"), "event")
        self.assertFalse(month_setup.sync_item(january, "events", event.id, event))  # already the same
        event.end = "2026-12-31"  # moved back into December only
        self.assertTrue(month_setup.sync_item(january, "events", event.id, event))
        self.assertEqual(january.events, [])

    def test_a_new_month_takes_what_already_reaches_into_it(self):
        december = h.month()
        month_setup.save_marker(december, {"kind": "closed", "label": "Closed", "start": "2026-12-30", "end": "2027-01-02"})
        january = month_setup.new_month(h.catalog(), december, 2027, 1, h.people(), Settings())
        self.assertTrue(month_setup.take_linked_items(january, [december]))
        self.assertEqual([m.label for m in january.markers], ["Closed"])
        self.assertNotIn(("lunch", "2027-01-02"), demand.required(january))
        with self.assertRaises(ValueError):
            month_setup.save_event(december, {"name": "Too long", "start": "2026-12-01", "end": "2027-03-01"})


    def winter(self):
        """A December, a January with Ana on Friday lunches (1 January 2027 is a Friday), and a
        festival from 30 December to 2 January during which nobody cooks lunch."""
        catalog = h.catalog()
        catalog.regulars = [Regular("r", "ana", "lunch", "fri")]
        december = h.month(catalog)
        festival = month_setup.save_event(december, {"name": "Winter festival", "start": "2026-12-30", "end": "2027-01-02"})
        month_setup.set_event_need(december, festival.id, "lunch", 0)
        january = month_setup.new_month(catalog, december, 2027, 1, h.people(), Settings())
        self.assertEqual([a.date for a in january.assignments if a.task_id == "lunch"][:2], ["2027-01-01", "2027-01-08"])
        return december, festival, january

    def test_numbers_follow_the_event_into_the_other_month(self):
        december, festival, january = self.winter()
        january.assignments.append(Assignment("lunch", "2027-01-02", 0, person_id="ben"))   # placed by hand
        self.assertTrue(month_setup.sync_item(january, "events", festival.id, festival))
        self.assertEqual(january.events[0].needs, {"lunch": 0})
        self.assertIsNot(january.events[0].needs, festival.needs)   # a copy
        self.assertNotIn(("lunch", "2027-01-01"), demand.required(january))
        lunches = [(a.date, a.person_id) for a in january.assignments if a.task_id == "lunch"]
        self.assertNotIn(("2027-01-01", "ana"), lunches)   # the regular is taken off
        self.assertIn(("2027-01-02", "ben"), lunches)       # the choice made by hand stays
        self.assertIn(("2027-01-08", "ana"), lunches)       # after the festival: as usual
        festival.needs = {}   # back to usual, in December
        self.assertTrue(month_setup.sync_item(january, "events", festival.id, festival))
        self.assertEqual(demand.required(january)[("lunch", "2027-01-01")], 1)

    def test_a_new_month_takes_them_and_frees_its_regulars(self):
        december, festival, january = self.winter()
        self.assertTrue(month_setup.take_linked_items(january, [december]))
        self.assertEqual(january.events[0].needs, {"lunch": 0})
        self.assertEqual([a.date for a in january.assignments if a.task_id == "lunch"][:1], ["2027-01-08"])


class EventTasksTest(unittest.TestCase):
    def setUp(self):
        self.catalog = h.catalog()
        self.month = h.month(self.catalog)
        self.retreat = month_setup.save_event(self.month, {"name": "Retreat", "start": "2026-12-11", "end": "2026-12-13"})

    def add(self, **fields):
        data = {"event_id": self.retreat.id, "name": "Hot chocolate", "area_id": "kitchen",
                "start": "20:30", "end": "21:00", "event_days": "first", **fields}
        return month_setup.save_event_task(self.month, self.catalog, data)[0]

    def test_needed_only_on_the_chosen_days_of_its_event(self):
        task = self.add(people=2)
        needs = demand.required(self.month)
        self.assertEqual([d for (t, d) in needs if t == task.id], ["2026-12-11"])
        self.assertEqual(needs[(task.id, "2026-12-11")], 2)
        self.assertEqual(task.periods, ["evening"])
        self.assertIsNone(task.on_month_rota)  # no answer of its own: it follows its event
        self.retreat.start, self.retreat.end = "2026-12-18", "2026-12-20"  # the event moves: its tasks follow
        self.assertEqual([d for (t, d) in demand.required(self.month) if t == task.id], ["2026-12-18"])

    def test_the_event_says_whether_its_tasks_are_on_the_main_rota(self):
        chocolate = self.add()
        desk = self.add(name="Registration", on_month_rota=False)  # an exception: event rota only
        self.assertTrue(self.retreat.tasks_on_main_rota)  # not a big event: on the main rota
        self.assertEqual([self.month.on_main_rota(t) for t in (chocolate, desk)], [True, False])
        month_setup.save_event(self.month, {"id": self.retreat.id, "name": "Retreat", "start": self.retreat.start,
                                            "end": self.retreat.end, "tasks_on_main_rota": False})
        self.assertFalse(self.month.on_main_rota(chocolate))
        self.assertTrue(self.month.on_main_rota(self.month.tasks[0]))  # usual tasks always are
        big = month_setup.save_event(self.month, {"name": "Festival", "start": "2026-12-20", "end": "2026-12-21", "big": True})
        self.assertFalse(big.tasks_on_main_rota)  # big events keep their tasks on their own rota, unless told otherwise

    def test_removing_the_event_removes_its_tasks_and_placements(self):
        task = self.add()
        self.month.assignments.append(Assignment(task.id, "2026-12-11", 0, person_id="ana"))
        month_setup.delete_event(self.month, self.retreat.id)
        self.assertNotIn(task.id, [t.id for t in self.month.tasks])
        self.assertEqual([a for a in self.month.assignments if a.task_id == task.id], [])

    def test_an_event_type_gives_its_tasks_to_the_next_event(self):
        self.add()
        self.add(name="Registration", event_days="all", start="", end="", on_month_rota=False)
        retreat = month_setup.type_from_event(self.month, self.retreat.id, "Retreat")
        self.assertEqual([t.name for t in retreat.tasks], ["Hot chocolate", "Registration"])
        other = month_setup.save_event(self.month, {"name": "Weekend course", "start": "2026-12-18", "end": "2026-12-19",
                                                    "type_id": retreat.id})
        self.assertEqual(other.type_id, retreat.id)
        self.assertEqual(month_setup.add_type_tasks(self.month, other.id, retreat), (2, 0))
        self.assertEqual(month_setup.add_type_tasks(self.month, other.id, retreat), (0, 0))  # already there
        copies = month_setup.event_tasks(self.month, other.id)
        self.assertEqual([(t.event_days, t.on_month_rota) for t in copies], [("first", None), ("all", False)])

    def test_a_type_brings_the_area_its_tasks_need(self):
        garden = Area("garden", "Garden", color="green", archived=True)  # in the typical month (no longer used there), not in this one
        retreat = EventType("type-retreat", "Retreat", tasks=[
            Task("t1", "garden", "Weeding"), Task("t2", "garden", "Watering"), Task("t3", "kitchen", "Tea"),
            Task("t4", "nowhere", "Lost"), Task("t5", "nowhere", "Also lost")])
        self.assertEqual(month_setup.add_type_tasks(self.month, self.retreat.id, retreat, [garden]), (3, 2))
        self.assertEqual([a.id for a in self.month.areas].count("garden"), 1)  # copied once, for both tasks
        self.assertFalse(next(a for a in self.month.areas if a.id == "garden").archived)  # the event needs it
        self.assertEqual(sorted(t.name for t in month_setup.event_tasks(self.month, self.retreat.id)),
                         ["Tea", "Watering", "Weeding"])
        garden.name = "Changed"
        self.assertEqual(next(a for a in self.month.areas if a.id == "garden").name, "Garden")  # a copy
        # Again: nothing more to add, and those without an area are still left out.
        self.assertEqual(month_setup.add_type_tasks(self.month, self.retreat.id, retreat, [garden]), (0, 2))

    def test_whether_a_task_of_an_event_comes_from_its_type(self):
        retreat = EventType("type-retreat", "Retreat", tasks=[Task("t1", "kitchen", "Hot chocolate")])
        self.assertTrue(month_setup.from_type(self.add(name="hot Chocolate"), retreat))  # whatever the case
        self.assertFalse(month_setup.from_type(self.add(name="Registration"), retreat))  # only this event's
        self.assertFalse(month_setup.from_type(self.add(name="Hot chocolate"), None))  # its type is gone

    def test_new_months_and_other_configurations_leave_event_tasks_alone(self):
        task = self.add()
        january = month_setup.new_month(self.catalog, self.month, 2027, 1, h.people(), Settings())
        self.assertNotIn(task.id, [t.id for t in january.tasks])
        editing.use_configuration(self.month, self.catalog)
        self.assertIn(task.id, [t.id for t in self.month.tasks])

    def test_event_tasks_follow_into_the_next_month(self):
        self.retreat.start, self.retreat.end = "2026-12-30", "2027-01-02"
        task = self.add(event_days="last")
        january = month_setup.new_month(self.catalog, self.month, 2027, 1, h.people(), Settings())
        self.assertTrue(month_setup.take_linked_items(january, [self.month]))
        self.assertEqual([d for (t, d) in demand.required(january) if t == task.id], ["2027-01-02"])
        self.assertEqual([d for (t, d) in demand.required(self.month) if t == task.id], [])
        month_setup.delete_event_task(self.month, task.id)
        self.assertTrue(month_setup.sync_item(january, "events", self.retreat.id, self.retreat, []))
        self.assertEqual(month_setup.event_tasks(january, self.retreat.id), [])

    def test_parts_of_the_day_from_the_times(self):
        self.assertEqual(editing.periods_for_times("11:00", "15:00"), ["morning", "afternoon"])
        self.assertEqual(editing.periods_for_times("12:00", "14:00"), ["morning"])
        self.assertEqual(editing.periods_for_times("16:00", "19:00"), ["afternoon", "evening"])
        self.assertEqual(editing.periods_for_times("", ""), ["anytime"])
        self.assertEqual(editing.periods_for_times("09:00", ""), ["anytime"])
        self.assertEqual(editing.periods_for_times("soon", "later"), ["anytime"])

    def test_a_part_of_the_day_counts_from_half_an_hour(self):
        parts = editing.periods_for_times
        self.assertEqual(parts("14:00", "17:15"), ["afternoon"])               # a quarter of an hour is not an evening
        self.assertEqual(parts("14:00", "17:30"), ["afternoon", "evening"])    # half an hour is
        self.assertEqual(parts("13:31", "16:00"), ["afternoon"])
        self.assertEqual(parts("13:30", "16:00"), ["morning", "afternoon"])
        self.assertEqual(parts("09:00", "18:00"), ["morning", "afternoon", "evening"])
        # Too short to count anywhere: the part that holds most of it (the earlier one when equal).
        self.assertEqual(parts("09:00", "09:15"), ["morning"])
        self.assertEqual(parts("13:45", "14:20"), ["afternoon"])
        self.assertEqual(parts("13:50", "14:10"), ["morning"])
        # Past midnight is evening, not the next morning.
        self.assertEqual(parts("22:00", "08:00"), ["evening"])
        self.assertEqual(parts("16:00", "01:00"), ["afternoon", "evening"])

    def test_an_event_task_gets_its_parts_by_the_same_rule(self):
        catalog = h.catalog()
        task = editing.save_event_task(catalog, catalog, {"name": "Tea table", "area_id": "kitchen", "people": 1,
                                                          "start": "14:00", "end": "17:15"})[0]
        self.assertEqual(task.periods, ["afternoon"])


class SharedLinesTest(unittest.TestCase):
    """The same task of several events on one line (``month_setup.shared_lines``)."""

    def task(self, task_id, event_id, days, name="Hot chocolate", start="20:30", end="21:00", piece_of=None):
        self.days[task_id] = days
        return Task(task_id, "kitchen", name, start=start, end=end, event_id=event_id, piece_of=piece_of)

    def setUp(self):
        self.days = {}

    def lines(self, tasks, same=None):
        return month_setup.shared_lines(tasks, lambda task: self.days[task.id], same)

    def test_the_same_name_at_another_time_joins(self):
        tasks = [Task("lunch", "kitchen", "Lunch cook"),
                 self.task("a", "retreat", ["2026-12-11"]),
                 self.task("b", "course", ["2026-12-18"], name="HOT CHOCOLATE", start="16:00", end="16:30")]
        self.assertEqual(self.lines(tasks), {"lunch": "lunch", "a": "a", "b": "a"})

    def test_only_tasks_of_different_events_join(self):
        tasks = [self.task("a", "retreat", ["2026-12-11"]), self.task("b", "retreat", ["2026-12-12"]),
                 Task("c", "kitchen", "Hot chocolate", start="20:30", end="21:00")]  # a usual task never joins
        self.assertEqual(self.lines(tasks), {"a": "a", "b": "b", "c": "c"})

    def test_three_events_on_one_line(self):
        tasks = [self.task("a", "retreat", ["2026-12-11"]), self.task("b", "course", ["2026-12-18"]),
                 self.task("c", "silence", ["2026-12-26"])]
        self.assertEqual(self.lines(tasks), {"a": "a", "b": "a", "c": "a"})

    def test_two_events_on_the_same_day_make_a_second_line_others_can_join(self):
        tasks = [self.task("a", "retreat", ["2026-12-11", "2026-12-12"]),
                 self.task("b", "course", ["2026-12-12"]),       # the 12th is taken: a line of its own
                 self.task("c", "silence", ["2026-12-11"]),      # the 11th too: the second line
                 self.task("d", "family", ["2026-12-20"])]       # free on the first line: joins it
        self.assertEqual(self.lines(tasks), {"a": "a", "b": "b", "c": "b", "d": "a"})

    def test_an_archived_task_and_one_without_times_stay_on_their_own_line(self):
        gone = self.task("a", "retreat", [])
        gone.archived = True
        tasks = [gone, self.task("b", "course", ["2026-12-18"]),
                 self.task("c", "silence", ["2026-12-26"], start="", end=""),   # no set time: never under a time
                 self.task("d", "family", ["2026-12-28"])]
        self.assertEqual(self.lines(tasks), {"a": "a", "b": "b", "c": "c", "d": "b"})

    def test_a_task_in_several_times_joins_time_by_time(self):
        tasks = [self.task("a1", "retreat", ["2026-12-11"], name="Registration", start="14:00", end="17:00", piece_of="g1"),
                 self.task("a2", "retreat", ["2026-12-11"], name="Registration", start="17:00", end="19:00", piece_of="g1"),
                 self.task("b1", "course", ["2026-12-18"], name="Registration", start="14:00", end="17:00", piece_of="g2"),
                 self.task("b2", "course", ["2026-12-18"], name="Registration", start="17:00", end="19:00", piece_of="g2"),
                 self.task("c", "silence", ["2026-12-26"], name="Registration", start="14:00", end="17:00")]
        self.assertEqual(self.lines(tasks), {"a1": "a1", "a2": "a2", "b1": "a1", "b2": "a2", "c": "c"})

    def test_what_must_also_be_the_same(self):
        tasks = [self.task("a", "retreat", ["2026-12-11"]), self.task("b", "course", ["2026-12-18"])]
        printed = {"a": True, "b": False}
        self.assertEqual(self.lines(tasks, same=lambda task: printed[task.id]), {"a": "a", "b": "b"})


class OlderFilesTest(unittest.TestCase):
    def test_format_2_asked_each_task_whether_it_was_on_the_monthly_rota(self):
        from rotaplanner.model import Month
        from rotaplanner.store import migrate
        document = {
            "schema_version": 2, "id": "2026-12", "year": 2026, "month": 12,
            "events": [{"id": "e1", "name": "Festival", "start": "2026-12-04", "end": "2026-12-06", "big": True}],
            "tasks": [
                {"id": "usual", "area_id": "kitchen", "name": "Lunch", "on_month_rota": True},
                {"id": "a", "area_id": "kitchen", "name": "Desk", "event_id": "e1", "on_month_rota": False},
                {"id": "b", "area_id": "kitchen", "name": "Car park", "event_id": "e1", "on_month_rota": False},
                {"id": "c", "area_id": "kitchen", "name": "Book stall", "event_id": "e1", "on_month_rota": True},
            ],
        }
        month = Month.from_dict(migrate(document))
        self.assertFalse(month.events[0].tasks_on_main_rota)  # what most of its tasks said
        self.assertEqual([t.on_month_rota for t in month.tasks], [None, None, None, True])  # one exception kept
        self.assertEqual([month.on_main_rota(t) for t in month.tasks], [True, False, False, True])

    def test_format_4_people_have_no_weekly_limit_and_older_programs_refuse_format_5(self):
        import json
        import tempfile
        from pathlib import Path

        from rotaplanner.model import SCHEMA_VERSION, Person
        from rotaplanner.store import Store, StoreError, migrate
        self.assertEqual(SCHEMA_VERSION, 11)
        document = {"schema_version": 4, "people": [{"id": "ana", "name": "Ana B.", "max_tasks_per_day": 1}]}
        migrated = migrate(json.loads(json.dumps(document)))
        self.assertEqual(migrated, dict(document, schema_version=SCHEMA_VERSION))  # nothing else changes
        person = Person.from_dict(migrated["people"][0])
        self.assertIsNone(person.max_shifts_per_week)
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            ana = h.people()[0]
            ana.max_shifts_per_week = 2
            store.save_people([ana])
            saved = json.loads((Path(tmp) / "people.json").read_text())
            self.assertEqual(saved["schema_version"], SCHEMA_VERSION)
            self.assertEqual(saved["people"][0]["max_shifts_per_week"], 2)
            self.assertEqual(store.load_people()[0].max_shifts_per_week, 2)
        # What a program still at format 4 does with it: refuse, rather than drop the limit when saving.
        import rotaplanner.store as store_module
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 4
        try:
            with self.assertRaises(StoreError):
                migrate(dict(saved))
        finally:
            store_module.SCHEMA_VERSION = original

    def test_format_5_targets_in_hours_a_month_are_read_as_hours_a_week(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION
        from rotaplanner.store import Store, StoreError, migrate
        people = {"schema_version": 5, "people": [
            {"id": "ana", "name": "Ana B.", "target_hours": 6, "max_hours": 20},
            {"id": "ben", "name": "Ben C.", "target_hours": None},
            {"id": "cleo", "name": "Cleo D."}]}
        settings = {"schema_version": 5, "centre_name": "Demo centre", "default_target_hours": 15}
        # The step of format 5 changes nothing but the number: older targets are read in model.py.
        self.assertEqual(migrate(json.loads(json.dumps(people))), dict(people, schema_version=SCHEMA_VERSION))
        self.assertEqual(migrate(json.loads(json.dumps(settings))), dict(settings, schema_version=SCHEMA_VERSION))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "people.json").write_text(json.dumps(people))
            (root / "settings.json").write_text(json.dumps(settings))
            store = Store(root)
            loaded = store.load_people()
            self.assertEqual([p.target_hours_per_week for p in loaded], [1.5, None, None])
            self.assertEqual(loaded[0].max_hours, 20)   # "at most a month" stays as it is
            self.assertEqual(store.load_settings().default_target_hours_per_week, 3.5)
            # Making the salt of the e-mail fingerprints rewrites people.json as it was read:
            # the monthly targets stay readable.
            Store(root).email_salt()
            kept = json.loads((root / "people.json").read_text())
            self.assertEqual((kept["schema_version"], kept["people"][0]["target_hours"]), (SCHEMA_VERSION, 6))
            self.assertEqual([p.target_hours_per_week for p in Store(root).load_people()], [1.5, None, None])
            # Once saved, the files are of the current format with the weekly key only.
            store = Store(root)
            store.save_people(store.load_people())
            store.save_settings(store.load_settings())
            saved_people = json.loads((root / "people.json").read_text())
            saved_settings = json.loads((root / "settings.json").read_text())
            self.assertEqual((saved_people["schema_version"], saved_settings["schema_version"]),
                             (SCHEMA_VERSION, SCHEMA_VERSION))
            self.assertEqual([p["target_hours_per_week"] for p in saved_people["people"]], [1.5, None, None])
            self.assertFalse(any("target_hours" in p for p in saved_people["people"]))
            self.assertEqual(saved_settings["default_target_hours_per_week"], 3.5)
            self.assertNotIn("default_target_hours", saved_settings)
            self.assertEqual(len(saved_people["email_salt"]), 32)   # the salt is kept
        # What a program still at format 5 does with them: refuse, rather than drop the weekly targets.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 5
        try:
            for document in (saved_people, saved_settings):
                with self.assertRaises(StoreError):
                    migrate(dict(document))
        finally:
            store_module.SCHEMA_VERSION = original


    def test_format_6_events_have_no_numbers_and_older_programs_refuse_format_7(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION, Catalog, Month
        from rotaplanner.store import Store, StoreError, migrate
        document = {"schema_version": 6, "id": "2026-12", "year": 2026, "month": 12,
                    "events": [{"id": "e1", "name": "Festival", "start": "2026-12-04", "end": "2026-12-06"}]}
        migrated = migrate(json.loads(json.dumps(document)))
        self.assertEqual(migrated, dict(document, schema_version=SCHEMA_VERSION))   # nothing else changes
        self.assertEqual(Month.from_dict(migrated).events[0].needs, {})
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            month = Month.from_dict(migrated)
            month.events[0].needs = {"lunch": 4}
            store.save_month(month)
            catalog = Catalog(event_types=[EventType("t", "Festival", needs={"lunch": 0})])
            store.save_catalog(catalog)
            saved = json.loads((Path(tmp) / "months" / "2026-12.json").read_text())
            saved_catalog = json.loads((Path(tmp) / "catalog.json").read_text())
            self.assertEqual((saved["schema_version"], saved["events"][0]["needs"]), (SCHEMA_VERSION, {"lunch": 4}))
            self.assertEqual(store.load_month("2026-12").events[0].needs, {"lunch": 4})
            self.assertEqual(store.load_catalog().event_types[0].needs, {"lunch": 0})
        # What a program still at format 6 does with them: refuse, rather than drop the numbers when saving.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 6
        try:
            for older in (saved, saved_catalog):
                with self.assertRaises(StoreError):
                    migrate(dict(older))
        finally:
            store_module.SCHEMA_VERSION = original

    def test_format_8_event_day_numbers_are_carried_over_and_older_programs_refuse_format_9(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION, Catalog, ConfigTemplate, Month
        from rotaplanner.store import Store, StoreError, migrate
        task = {"id": "helper", "area_id": "kitchen", "name": "Helper", "headcount": {"sat": 2, "event": 3}}
        month = {"schema_version": 7, "id": "2026-12", "year": 2026, "month": 12, "tasks": [task],
                 "areas": [{"id": "kitchen", "name": "Kitchen"}], "day_types": {},
                 "events": [{"id": "e1", "name": "Festival", "start": "2026-12-04", "end": "2026-12-06",
                             "day_type": "event", "needs": {}}]}
        catalog = {"schema_version": 7, "tasks": [task], "day_types": [{"id": "event", "name": "Event day"}],
                   "event_types": [{"id": "t", "name": "Festival", "needs": {}}]}
        templates = {"schema_version": 7, "templates": [{"id": "x", "name": "Summer", "tasks": [task]}]}
        # The steps change nothing but the number: the numbers are carried over in eventdays.py.
        for document in (month, catalog, templates):
            self.assertEqual(migrate(json.loads(json.dumps(document))), dict(document, schema_version=SCHEMA_VERSION))
        read = Month.from_dict(month)
        self.assertEqual((read.tasks[0].headcount, read.events[0].needs), ({"sat": 2}, {"helper": 3}))
        self.assertEqual(Catalog.from_dict(catalog).event_types[0].needs, {"helper": 3})
        self.assertEqual(ConfigTemplate.from_dict(templates["templates"][0]).tasks[0].headcount, {"sat": 2})
        self.assertEqual(task["headcount"], {"sat": 2, "event": 3})   # the documents given are not changed
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.save_month(read)
            saved = json.loads((Path(tmp) / "months" / "2026-12.json").read_text())
            self.assertEqual(saved["schema_version"], SCHEMA_VERSION)
            self.assertNotIn("day_types", saved)
            self.assertEqual((saved["tasks"][0]["headcount"], saved["events"][0]["needs"]), ({"sat": 2}, {"helper": 3}))
        # What a program still at format 8 does with it: refuse, rather than offer the "Event day" number again.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 8
        try:
            with self.assertRaises(StoreError):
                migrate(dict(saved))
        finally:
            store_module.SCHEMA_VERSION = original


    def test_format_7_people_have_no_address_and_older_programs_refuse_format_8(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION, Person
        from rotaplanner.store import Store, StoreError, migrate
        document = {"schema_version": 7, "people": [{"id": "ana", "name": "Ana B.", "email_fp": ""}]}
        migrated = migrate(json.loads(json.dumps(document)))
        self.assertEqual(migrated, dict(document, schema_version=SCHEMA_VERSION))  # nothing else changes
        self.assertEqual(Person.from_dict(migrated["people"][0]).email, "")
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            ana = h.people()[0]
            ana.email = "ana@example.org"
            store.save_people([ana])
            saved = json.loads((Path(tmp) / "people.json").read_text())
            self.assertEqual((saved["schema_version"], saved["people"][0]["email"]), (SCHEMA_VERSION, "ana@example.org"))
            self.assertEqual(store.load_people()[0].email, "ana@example.org")
        # What a program still at format 7 does with it: refuse, rather than drop the address when saving.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 7
        try:
            with self.assertRaises(StoreError):
                migrate(dict(saved))
        finally:
            store_module.SCHEMA_VERSION = original

    def test_format_8_people_have_nobody_erased_and_older_programs_refuse_format_9(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION
        from rotaplanner.store import Store, StoreError, migrate
        document = {"schema_version": 8, "people": [{"id": "ana", "name": "Ana B."}]}
        migrated = migrate(json.loads(json.dumps(document)))
        self.assertEqual(migrated, dict(document, schema_version=SCHEMA_VERSION))  # nothing else changes
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            self.assertEqual(store.erased(), set())
            store.save_people(h.people(), erased={"p-gone"})
            store.save_people(h.people())  # the list is kept by every later save
            saved = json.loads((Path(tmp) / "people.json").read_text())
            self.assertEqual((saved["schema_version"], saved["erased"]), (SCHEMA_VERSION, ["p-gone"]))
            self.assertEqual(store.erased(), {"p-gone"})
            self.assertEqual(Store(Path(tmp)).erased(), {"p-gone"})
        # What a program still at format 8 does with it: refuse, rather than drop the list when saving.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 8
        try:
            with self.assertRaises(StoreError):
                migrate(dict(saved))
        finally:
            store_module.SCHEMA_VERSION = original

    def test_format_9_settings_keep_14_months_and_older_programs_refuse_format_10(self):
        import json
        import tempfile
        from pathlib import Path

        import rotaplanner.store as store_module
        from rotaplanner.model import SCHEMA_VERSION, Settings
        from rotaplanner.store import Store, StoreError, migrate
        document = {"schema_version": 9, "centre_name": "Demo centre"}
        migrated = migrate(json.loads(json.dumps(document)))
        self.assertEqual(migrated, dict(document, schema_version=SCHEMA_VERSION))  # nothing else changes
        self.assertEqual(Settings.from_dict(migrated).keep_past_months, 14)  # the period promised by default
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.save_settings(Settings(keep_past_months=None))  # empty: kept for ever, never read as 14
            saved = json.loads((Path(tmp) / "settings.json").read_text())
            self.assertEqual((saved["schema_version"], saved["keep_past_months"]), (SCHEMA_VERSION, None))
            self.assertIsNone(store.load_settings().keep_past_months)
            store.save_settings(Settings(keep_past_months=24))
            self.assertEqual(Store(Path(tmp)).load_settings().keep_past_months, 24)
        # What a program still at format 9 does with it: refuse, rather than drop the period when saving.
        original = store_module.SCHEMA_VERSION
        store_module.SCHEMA_VERSION = 9
        try:
            with self.assertRaises(StoreError):
                migrate(dict(saved))
        finally:
            store_module.SCHEMA_VERSION = original


class AvailabilityTest(unittest.TestCase):
    def setUp(self):
        self.month = h.month()
        self.people = h.people()

    def test_parse_days(self):
        self.assertEqual(availability.parse_days("Tue 1, Wed 2, 15th, 40", 2026, 12), ([1, 2, 15], 0))
        self.assertEqual(availability.parse_days("Mon 1", 2026, 12), ([1], 1))  # 1 December is a Tuesday

    def test_preview_matches_names_and_keeps_the_latest_reply(self):
        result = availability.preview(self.month, self.people, text=REPLIES)
        rows = result["rows"]
        self.assertEqual([(r["person_id"], r["match"], r["replaced"]) for r in rows], [
            ("ana", "exact", True), ("ben", "exact", False), ("ana", "close", True),
            (None, "none", False), ("ana", "exact", False)])
        self.assertEqual(rows[1]["unavailable"], ["2026-12-15/afternoon", "2026-12-16/afternoon"])
        self.assertEqual(result["counts"]["unknown"], 1)
        with self.assertRaises(ValueError):
            availability.preview(self.month, self.people, text="just\nsome words")

    def test_apply_set_and_comments(self):
        rows = availability.preview(self.month, self.people, text=REPLIES)["rows"]
        kept = [r for r in rows if r["person_id"] and not r["replaced"]]
        self.assertEqual(availability.apply(self.month, self.people, kept), 2)
        self.assertEqual(self.month.availability["ana"].unavailable, ["2026-12-01/morning"])
        self.assertEqual(self.month.availability["ana"].comment, "Changed my plans")
        availability.set_person(self.month, self.people, "cleo", ["2026-12-03/evening", "2027-01-01/evening", "x"])
        self.assertEqual(self.month.availability["cleo"].unavailable, ["2026-12-03/evening"])
        self.assertTrue(availability.mark_comment(self.month, "ana", True))
        summary = availability.summary(self.month, self.people)
        self.assertEqual([p["replied"] for p in summary["people"]], [True, True, True])  # Dov is not active

    def test_free_regulars_who_are_away(self):
        self.month.assignments = [Assignment("lunch", "2026-12-01", 0, person_id="ana", source="regular"),
                                  Assignment("lunch", "2026-12-02", 0, person_id="ana", source="regular"),
                                  Assignment("supper", "2026-12-01", 0, person_id="ben", source="manual")]
        h.away(self.month, "ana", "2026-12-01/morning")
        h.away(self.month, "ben", "2026-12-01/afternoon")
        self.assertEqual(availability.free_away_regulars(self.month, self.people, Settings()), 1)
        self.assertEqual([(a.person_id, a.date) for a in self.month.assignments],
                         [("ana", "2026-12-02"), ("ben", "2026-12-01")])  # manual ones stay, shown as conflicts


if __name__ == "__main__":
    unittest.main()
