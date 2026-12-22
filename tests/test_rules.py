import unittest

from rotaplanner import checks, demand
from rotaplanner import eligibility as rules
from rotaplanner.model import (
    ANYTIME, Assignment, Event, Marker, NeverRule, Person, Settings, Task, TimeChange, week_dates, week_start,
)
from rotaplanner.months import create_month
from rotaplanner.schedule import Schedule

from . import helpers as h


def findings_for(schedule, person_id, task_id, iso):
    person = schedule.people[person_id]
    task = schedule.task_on(task_id, iso)
    return {f.rule: f.severity for f in rules.evaluate(rules.Placement(schedule, person, task, iso))}


class DemandTest(unittest.TestCase):
    def test_weekday_default_and_event_headcounts(self):
        month = h.month()
        needs = demand.required(month)
        self.assertEqual(needs[("lunch", "2026-12-01")], 1)       # default
        self.assertNotIn(("helper", "2026-12-01"), needs)          # Tuesday: nobody
        self.assertEqual(needs[("helper", "2026-12-05")], 2)       # Saturday
        month.events.append(Event("e", "Retreat", "2026-12-08", "2026-12-08"))
        self.assertNotIn(("helper", "2026-12-08"), demand.required(month))   # an event alone changes nothing
        month.events[0].needs = {"helper": 3}
        self.assertEqual(demand.required(month)[("helper", "2026-12-08")], 3)   # the event says how many

    def test_closure_cancels_tasks_except_the_kept_ones(self):
        month = h.month()
        month.markers.append(Marker("m", "closed", "Closed", "2026-12-02", "2026-12-03", keep_task_ids=["night"]))
        needs = demand.required(month)
        self.assertNotIn(("lunch", "2026-12-02"), needs)
        self.assertIn(("night", "2026-12-02"), needs)
        self.assertIn(("lunch", "2026-12-04"), needs)

    def test_area_closure_and_day_override(self):
        month = h.month()
        month.markers.append(Marker("m", "closed", "Kitchen works", "2026-12-02", "2026-12-02", area_ids=["kitchen"]))
        month.demand_overrides = {"supper": {"2026-12-02": 2}}
        needs = demand.required(month)
        self.assertNotIn(("lunch", "2026-12-02"), needs)
        self.assertIn(("night", "2026-12-02"), needs)
        self.assertEqual(needs[("supper", "2026-12-02")], 2)  # typed by hand: wins over closure

    def test_an_event_says_how_many_a_usual_task_needs(self):
        month = h.month()
        month.events.append(Event("e", "Winter festival", "2026-12-04", "2026-12-06", needs={"lunch": 4, "helper": 1}))
        needs = demand.required(month)
        self.assertEqual([needs[("lunch", f"2026-12-0{d}")] for d in (3, 4, 5, 6, 7)], [1, 4, 4, 4, 1])
        # Exactly the event's number, even below the weekend's 2 of the helper.
        self.assertEqual([needs.get(("helper", f"2026-12-0{d}")) for d in (4, 5, 6, 7)], [1, 1, 1, None])
        self.assertEqual(demand.event_need(month.tasks[0], "2026-12-04", month.events), (month.events[0], 4))
        self.assertIsNone(demand.event_need(month.tasks[0], "2026-12-07", month.events))
        task = month.tasks[0]
        self.assertEqual(demand.rule_headcount(task, "2026-12-04", month.events), 4)
        self.assertEqual(demand.rule_headcount(task, "2026-12-04"), 1)   # without events: its own rule

    def test_zero_means_not_needed_and_no_entry_is_as_today(self):
        month = h.month()
        month.events.append(Event("e", "Silent retreat", "2026-12-12", "2026-12-13", needs={"lunch": 0}))
        needs = demand.required(month)
        self.assertNotIn(("lunch", "2026-12-12"), needs)
        self.assertEqual(needs[("supper", "2026-12-12")], 1)   # not named: as usual
        self.assertEqual(needs[("helper", "2026-12-12")], 2)   # not named: its Saturday number

    def test_two_events_on_a_day_the_larger_number(self):
        month = h.month()
        month.events += [Event("a", "Course", "2026-12-10", "2026-12-12", needs={"lunch": 2}),
                         Event("b", "Open day", "2026-12-12", "2026-12-12", needs={"lunch": 3}),
                         Event("c", "Quiet day", "2026-12-12", "2026-12-12", needs={"lunch": 0})]
        needs = demand.required(month)
        self.assertEqual([needs[("lunch", f"2026-12-{d}")] for d in (10, 11, 12)], [2, 2, 3])
        self.assertEqual(demand.event_need(month.tasks[0], "2026-12-12", month.events)[0].name, "Open day")

    def test_closure_and_a_number_by_hand_still_win(self):
        month = h.month()
        month.events.append(Event("e", "Winter festival", "2026-12-04", "2026-12-06", needs={"lunch": 4}))
        month.markers.append(Marker("m", "closed", "Closed", "2026-12-05", "2026-12-05"))
        month.demand_overrides = {"lunch": {"2026-12-06": 2}}
        needs = demand.required(month)
        self.assertEqual((needs[("lunch", "2026-12-04")], needs.get(("lunch", "2026-12-05")), needs[("lunch", "2026-12-06")]),
                         (4, None, 2))

    def test_an_entry_for_a_task_the_month_lacks_changes_nothing(self):
        month = h.month()
        month.events.append(Event("e", "Winter festival", "2026-12-04", "2026-12-06"))
        month.tasks[0].archived = True
        before = demand.required(month)
        month.events[0].needs["gone"] = 4
        month.events[0].needs["lunch"] = 4   # an archived task stays unneeded
        self.assertEqual(demand.required(month), {k: v for k, v in before.items() if k[0] != "lunch"})
        month.events[0].needs = {"supper": "4", "night": -1, "breakfast": True}   # edited by hand: left out
        self.assertEqual(demand.event_needs(month.events[0]), {})
        self.assertEqual(demand.required(month)[("supper", "2026-12-04")], 1)


class RuleTest(unittest.TestCase):
    def setUp(self):
        self.month = h.month()

    def add(self, task_id, iso, person_id, position=0):
        self.month.assignments.append(Assignment(task_id, iso, position, person_id=person_id))

    def test_clean_placement_has_no_findings(self):
        s = h.schedule(self.month)
        self.month.availability = {}
        found = findings_for(s, "ana", "lunch", "2026-12-01")
        self.assertEqual({k: v for k, v in found.items() if v != rules.NOTE}, {})

    def test_inactive_untrained_and_excluded_are_blocked(self):
        ppl = h.people()
        ppl[0].avoid_task_ids = ["supper"]
        s = h.schedule(self.month, ppl)
        self.assertEqual(findings_for(s, "dov", "lunch", "2026-12-01")["inactive"], rules.BLOCK)
        self.assertEqual(findings_for(s, "cleo", "lunch", "2026-12-01")["not_trained"], rules.BLOCK)
        self.assertEqual(findings_for(s, "ana", "supper", "2026-12-01")["excluded"], rules.BLOCK)
        self.assertNotIn("not_trained", findings_for(s, "cleo", "helper", "2026-12-05"))  # anyone

    def test_only_the_tasks_of_their_skills(self):
        ppl = h.people()
        ppl[0].skilled_tasks_only = True   # Ana: cook
        self.month.events.append(Event("e", "Retreat", "2026-12-08", "2026-12-08"))
        self.month.tasks.append(Task("cocoa", "kitchen", "Hot chocolate", periods=["evening"], start="20:30",
                                     end="21:15", hours=0.75, headcount={"default": 1}, event_id="e"))
        s = h.schedule(self.month, ppl)
        # A task anyone can do is kept from her, an event's own task too.
        self.assertEqual(findings_for(s, "ana", "helper", "2026-12-05")["skilled_only"], rules.BLOCK)
        self.assertEqual(findings_for(s, "ana", "cocoa", "2026-12-08")["skilled_only"], rules.BLOCK)
        # A task of her skill is open to her.
        found = findings_for(s, "ana", "lunch", "2026-12-01")
        self.assertNotIn("skilled_only", found)
        self.assertNotIn("not_trained", found)
        # A skill she lacks: only "not trained", once.
        found = findings_for(s, "ana", "night", "2026-12-01")
        self.assertEqual(found["not_trained"], rules.BLOCK)
        self.assertNotIn("skilled_only", found)
        # The box off: the same as before.
        ppl[0].skilled_tasks_only = False
        self.assertNotIn("skilled_only", findings_for(s, "ana", "helper", "2026-12-05"))
        self.assertNotIn("skilled_only", findings_for(s, "ana", "cocoa", "2026-12-08"))

    def test_unavailable_only_for_that_period(self):
        h.away(self.month, "ana", "2026-12-01/morning")
        s = h.schedule(self.month)
        self.assertEqual(findings_for(s, "ana", "lunch", "2026-12-01")["unavailable"], rules.BLOCK)
        self.assertNotIn("unavailable", findings_for(s, "ana", "supper", "2026-12-01"))

    def test_anytime_task_only_blocked_when_away_all_day(self):
        cat = h.catalog()
        cat.tasks.append(Task("toilets", "kitchen", "Toilet check", periods=[ANYTIME], hours=0.5,
                              headcount={"default": 1}))
        month = h.month(cat)
        h.away(month, "ana", "2026-12-01/morning", "2026-12-01/afternoon")
        h.away(month, "ben", *(f"2026-12-01/{p}" for p in ("morning", "afternoon", "evening")))
        s = h.schedule(month)
        self.assertEqual(findings_for(s, "ana", "toilets", "2026-12-01")["partly_away"], rules.NOTE)
        self.assertEqual(findings_for(s, "ben", "toilets", "2026-12-01")["unavailable"], rules.BLOCK)
        self.assertEqual(s.tasks["toilets"].time_text(), "Any time")
        ppl = h.people()
        ppl[2].never = [NeverRule("tue", "any")]
        self.assertEqual(findings_for(h.schedule(month, ppl), "cleo", "toilets", "2026-12-01")["unavailable"], rules.BLOCK)

    def test_task_over_two_parts_of_the_day(self):
        cat = h.catalog()
        cat.tasks.append(Task("long", "kitchen", "Long shift", periods=["morning", "afternoon"], start="11:00", end="15:00",
                              hours=4, headcount={"default": 1}))
        month = h.month(cat)
        h.away(month, "ana", "2026-12-01/afternoon")
        s = h.schedule(month)
        self.assertEqual(findings_for(s, "ana", "long", "2026-12-01")["unavailable"], rules.BLOCK)
        self.assertNotIn("unavailable", findings_for(s, "ana", "long", "2026-12-02"))
        ppl = h.people()
        ppl[1].never = [NeverRule("tue", "afternoon")]
        self.assertEqual(findings_for(h.schedule(month, ppl), "ben", "long", "2026-12-01")["never"], rules.BLOCK)

    def test_never_rule(self):
        ppl = h.people()
        ppl[0].never = [NeverRule("tue", "morning")]
        s = h.schedule(self.month, ppl)
        self.assertEqual(findings_for(s, "ana", "lunch", "2026-12-01")["never"], rules.BLOCK)  # Tuesday
        self.assertNotIn("never", findings_for(s, "ana", "lunch", "2026-12-02"))

    def test_overlap_same_day_and_past_midnight(self):
        self.add("lunch", "2026-12-05", "ben")
        self.add("night", "2026-12-06", "ben")
        s = h.schedule(self.month)
        self.assertEqual(findings_for(s, "ben", "helper", "2026-12-05")["overlap"], rules.BLOCK)
        self.assertNotIn("overlap", findings_for(s, "ben", "supper", "2026-12-05"))
        # Night guard 22:00 on the 6th runs into breakfast at 07:00 on the 7th.
        self.assertEqual(findings_for(s, "ben", "breakfast", "2026-12-07")["overlap"], rules.BLOCK)
        self.assertNotIn("overlap", findings_for(s, "ben", "breakfast", "2026-12-08"))

    def test_a_day_with_other_times(self):
        # Usually 09:00–13:00, so lunch and supper (16:00–19:00) never clash…
        self.add("supper", "2026-12-25", "ben")
        s = h.schedule(self.month)
        self.assertNotIn("overlap", findings_for(s, "ben", "lunch", "2026-12-25"))
        # …but a late Christmas meal at 15:00–18:00 does.
        self.month.time_changes["lunch|2026-12-25"] = TimeChange("15:00", "18:00", 3, "Christmas meal")
        s = h.schedule(self.month)
        self.assertEqual(s.task_on("lunch", "2026-12-25").time_text(), "15:00–18:00 · Christmas meal")
        self.assertEqual(findings_for(s, "ben", "lunch", "2026-12-25")["overlap"], rules.BLOCK)
        self.assertNotIn("overlap", findings_for(s, "ben", "lunch", "2026-12-24"))
        self.add("lunch", "2026-12-25", "ana")
        self.assertEqual(h.schedule(self.month).hours("ana"), 3)

    def test_double_booking_same_task(self):
        self.add("helper", "2026-12-05", "ana")
        s = h.schedule(self.month)
        self.assertEqual(findings_for(s, "ana", "helper", "2026-12-05")["double_booked"], rules.BLOCK)

    def test_daily_limits(self):
        self.add("lunch", "2026-12-01", "ana")
        s = h.schedule(self.month)
        # Centre default of 4 h a day: a warning only.
        self.assertEqual(findings_for(s, "ana", "supper", "2026-12-01")["daily_hours"], rules.WARN)
        ppl = h.people()
        ppl[0].max_hours_per_day = 5
        ppl[0].max_tasks_per_day = 1
        s = h.schedule(self.month, ppl)
        found = findings_for(s, "ana", "supper", "2026-12-01")
        self.assertEqual(found["daily_hours"], rules.BLOCK)
        self.assertEqual(found["daily_tasks"], rules.BLOCK)

    def test_monthly_ceiling_is_hard_target_is_a_note(self):
        for day in range(1, 4):
            self.add("lunch", f"2026-12-0{day}", "ana")
        s = h.schedule(self.month, settings=Settings(default_target_hours_per_week=h.a_week(10)))
        self.assertEqual(findings_for(s, "ana", "lunch", "2026-12-04")["over_target"], rules.NOTE)
        ppl = h.people()
        ppl[0].max_hours = 14
        s = h.schedule(self.month, ppl)
        self.assertEqual(findings_for(s, "ana", "lunch", "2026-12-04")["monthly_hours"], rules.BLOCK)

    def test_the_over_target_note_says_the_average_a_week(self):
        february = create_month(h.catalog(), 2027, 2)    # 3.5 h a week makes exactly 14 h in 28 days
        february.assignments = [Assignment("lunch", f"2027-02-0{d}", 0, person_id="ana") for d in (1, 2, 3)]
        s = h.schedule(february, settings=Settings(default_target_hours_per_week=3.5))
        lunch = rules.Placement(s, s.people["ana"], s.task_on("lunch", "2027-02-04"), "2027-02-04")
        over = next(f for f in rules.evaluate(lunch) if f.rule == "over_target")   # 16 h: 4 h a week
        self.assertEqual((over.severity, over.message), (rules.NOTE, "Over target: would reach 4 h a week"))
        # Exactly on the target (12 + 2 = 14 h): no note.
        self.assertNotIn("over_target", findings_for(s, "ana", "breakfast", "2027-02-04"))

    def test_presence_scales_the_target(self):
        keys = [f"2026-12-{d:02d}/{p}" for d in range(1, 16) for p in ("morning", "afternoon", "evening")]
        h.away(self.month, "ana", *keys)
        s = h.schedule(self.month, settings=Settings(default_target_hours_per_week=3.5))
        self.assertAlmostEqual(s.target("ana"), 3.5 * 16 / 7)   # away 1 to 15 December: 16 days counted
        self.assertEqual(s.target("ben"), 15.5)                 # 3.5 h a week over 31 days

    def test_candidates_are_ranked_clean_first_then_least_loaded(self):
        self.add("supper", "2026-12-02", "ben")
        s = h.schedule(self.month)
        ranked = rules.candidates(s, s.tasks["lunch"], "2026-12-03")
        self.assertEqual([c.person.id for c in ranked if c.group == rules.BEST], ["ana", "ben"])
        self.assertEqual(ranked[-1].group, rules.BLOCKED)


class MonthsNextDoorTest(unittest.TestCase):
    """Rules look a few days into the months next door; those shifts never count in this month."""

    def setUp(self):
        self.november = create_month(h.catalog(), 2026, 11)
        self.night = Assignment("night", "2026-11-30", 0, person_id="ben")  # 22:00–08:00, a Monday
        self.november.assignments.append(self.night)
        self.december = h.month()

    def schedule(self, around=()):
        return Schedule(self.december, h.people(), Settings(), around)

    def test_weeks_run_monday_to_sunday(self):
        self.assertEqual(week_start("2026-12-01"), "2026-11-30")
        self.assertEqual(week_start("2026-11-30"), "2026-11-30")
        self.assertEqual(week_start("2026-12-06"), "2026-11-30")
        self.assertEqual(week_dates("2026-12-03"), ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
                                                     "2026-12-04", "2026-12-05", "2026-12-06"])

    def test_a_night_on_the_last_day_blocks_a_morning_on_the_first(self):
        self.assertNotIn("overlap", findings_for(self.schedule(), "ben", "breakfast", "2026-12-01"))
        s = self.schedule([self.november])
        self.assertEqual(findings_for(s, "ben", "breakfast", "2026-12-01")["overlap"], rules.BLOCK)
        self.assertNotIn("overlap", findings_for(s, "ben", "lunch", "2026-12-01"))  # 09:00, after the night
        self.assertNotIn("overlap", findings_for(s, "cleo", "breakfast", "2026-12-01"))
        # And the other way round: November sees a breakfast already on 1 December.
        self.november.assignments.remove(self.night)
        self.december.assignments.append(Assignment("breakfast", "2026-12-01", 0, person_id="ben"))
        november = Schedule(self.november, h.people(), Settings(), [self.december])
        self.assertEqual(findings_for(november, "ben", "night", "2026-11-30")["overlap"], rules.BLOCK)

    def test_the_month_next_door_keeps_its_own_tasks_and_times(self):
        # A shorter night there, on that day only: no clash.
        self.november.time_changes["night|2026-11-30"] = TimeChange("20:00", "23:00", 0, "")
        self.assertNotIn("overlap", findings_for(self.schedule([self.november]), "ben", "breakfast", "2026-12-01"))
        del self.november.time_changes["night|2026-11-30"]
        # The same task id with other usual times next door.
        next(t for t in self.november.tasks if t.id == "night").end = "23:30"
        s = self.schedule([self.november])
        self.assertNotIn("overlap", findings_for(s, "ben", "breakfast", "2026-12-01"))
        self.assertEqual(s.task_on("night", "2026-11-30").end, "23:30")
        self.assertEqual(s.task_on("night", "2026-12-01").end, "08:00")
        # A task no longer in November: its shift is not known, so it does not clash.
        self.november.tasks = [t for t in self.november.tasks if t.id != "night"]
        s = self.schedule([self.november])
        self.assertFalse(s.knows(self.night))
        self.assertNotIn("overlap", findings_for(s, "ben", "breakfast", "2026-12-01"))
        self.assertEqual(s.shifts_in_week("ben", "2026-12-01"), 0)

    def test_nearby_shifts_never_count_in_the_month(self):
        self.december.assignments.append(Assignment("lunch", "2026-12-05", 0, person_id="ben"))  # a Saturday
        self.november.assignments.append(Assignment("helper", "2026-11-29", 0, person_id="ben"))  # a Sunday
        ana_lunch = Assignment("lunch", "2026-11-30", 0, person_id="ana")
        self.november.assignments.append(ana_lunch)
        self.november.time_changes["lunch|2026-11-30"] = TimeChange("09:00", "14:00", 5, "")
        alone, together = self.schedule(), self.schedule([self.november])
        for person_id in ("ana", "ben", "cleo"):
            self.assertEqual(together.hours(person_id), alone.hours(person_id))
            self.assertEqual(together.weekends(person_id), alone.weekends(person_id))
            self.assertEqual(together.evenings(person_id), alone.evenings(person_id))
        self.assertEqual(len(together.all_assignments()), 1)
        self.assertEqual(together.open_slots(), alone.open_slots())
        self.assertEqual(together.on_day("ben", "2026-11-30"), [self.night])
        self.assertEqual(alone.on_day("ben", "2026-11-30"), [])
        self.assertEqual(together.hours_of(ana_lunch), 5)  # as November has it that day
        self.assertEqual(together.hours("ana"), 0)
        self.assertEqual(together.dates, alone.dates)

    def test_shifts_in_week_count_across_the_two_months(self):
        s = self.schedule([self.november])
        self.assertEqual(s.shifts_in_week("ben", "2026-12-01"), 1)  # the night of Monday 30 November
        self.assertEqual(s.shifts_in_week("ben", "2026-12-06"), 1)
        self.assertEqual(s.shifts_in_week("ben", "2026-12-07"), 0)
        self.assertEqual(self.schedule().shifts_in_week("ben", "2026-12-01"), 0)
        lunch = Assignment("lunch", "2026-12-03", 0, person_id="ben")
        s.add(lunch)
        self.assertEqual(s.shifts_in_week("ben", "2026-12-01"), 2)
        self.assertEqual(s.shifts_in_week("ana", "2026-12-01"), 0)
        s.remove(lunch)
        self.assertEqual(s.shifts_in_week("ben", "2026-12-01"), 1)
        # Only the nearby days: an earlier November week is not this month's business.
        self.november.assignments.append(Assignment("lunch", "2026-11-23", 0, person_id="ben"))
        s = self.schedule([self.november])
        self.assertEqual(s.shifts_in_week("ben", "2026-11-23"), 0)
        self.assertEqual(s.on_day("ben", "2026-11-23"), [])


class WeeklyLimitTest(unittest.TestCase):
    """At most so many shifts a week: a number of shifts, Monday to Sunday, across two months too."""

    def setUp(self):
        self.month = h.month()
        self.people = h.people()
        self.ana = self.people[0]
        self.settings = Settings(default_max_hours_per_day=10)

    def add(self, task_id, iso, person_id="ana", forced=None, month=None):
        made = Assignment(task_id, iso, 0, person_id=person_id, forced_reason=forced)
        (month or self.month).assignments.append(made)
        return made

    def schedule(self, around=()):
        return Schedule(self.month, self.people, self.settings, around)

    def test_a_third_shift_that_week_is_blocked(self):
        self.ana.max_shifts_per_week = 2
        self.add("lunch", "2026-12-07")   # Monday
        self.add("lunch", "2026-12-09")   # Wednesday
        s = self.schedule()
        placement = rules.Placement(s, self.ana, s.task_on("lunch", "2026-12-11"), "2026-12-11")
        found = {f.rule: f for f in rules.evaluate(placement)}
        self.assertEqual(found["weekly_shifts"].severity, rules.BLOCK)
        self.assertEqual(found["weekly_shifts"].message, "Already has 2 shifts that week (limit 2)")
        self.assertEqual(findings_for(s, "ana", "breakfast", "2026-12-13")["weekly_shifts"], rules.BLOCK)  # Sunday
        self.assertNotIn("weekly_shifts", findings_for(s, "ana", "lunch", "2026-12-14"))  # the next Monday
        self.assertNotIn("weekly_shifts", findings_for(s, "ben", "lunch", "2026-12-11"))  # no limit
        self.ana.max_shifts_per_week = None
        self.assertNotIn("weekly_shifts", findings_for(self.schedule(), "ana", "lunch", "2026-12-11"))

    def test_a_zero_hour_shift_counts_like_any_other(self):
        ben = self.people[1]
        ben.max_shifts_per_week = 1
        self.add("night", "2026-12-08", "ben")  # counts for 0 hours
        s = self.schedule()
        found = {f.rule: f.message for f in rules.evaluate(
            rules.Placement(s, ben, s.task_on("lunch", "2026-12-10"), "2026-12-10"))}
        self.assertEqual(found["weekly_shifts"], "Already has 1 shift that week (limit 1)")

    def test_the_week_runs_into_the_month_before(self):
        self.ana.max_shifts_per_week = 1
        november = create_month(h.catalog(), 2026, 11)
        self.add("lunch", "2026-11-30", month=november)  # a Monday
        self.assertNotIn("weekly_shifts", findings_for(self.schedule(), "ana", "lunch", "2026-12-03"))
        s = self.schedule([november])
        for day in ("2026-12-01", "2026-12-06"):
            self.assertEqual(findings_for(s, "ana", "lunch", day)["weekly_shifts"], rules.BLOCK)
        self.assertNotIn("weekly_shifts", findings_for(s, "ana", "lunch", "2026-12-07"))
        # A shift of this month re-checked sees the November one too.
        mine = self.add("lunch", "2026-12-02")
        s = self.schedule([november])
        placement = rules.Placement(s, self.ana, s.task_on("lunch", "2026-12-02"), "2026-12-02", ignore=mine)
        self.assertIn("weekly_shifts", {f.rule for f in rules.evaluate(placement)})

    def test_a_new_placement_and_a_re_check_count_the_same_shifts(self):
        self.ana.max_shifts_per_week = 2
        november = create_month(h.catalog(), 2026, 11)
        self.add("lunch", "2026-11-30", month=november)
        shifts = [self.add("lunch", "2026-12-01"), self.add("breakfast", "2026-12-03"),
                  self.add("lunch", "2026-12-08")]
        self.add("gone", "2026-12-02")   # a task taken off the month: counted by neither
        self.add("supper", "2026-12-04", "ben")
        s = self.schedule([november])

        def walked(p):
            return len(p.counted(o for d in week_dates(p.date) for o in p.others_on(d) if s.knows(o)))

        for shift in shifts:
            recheck = rules.Placement(s, self.ana, s.task_on(shift.task_id, shift.date), shift.date, ignore=shift)
            self.assertTrue(recheck.rechecking)
            self.assertEqual(recheck.shifts_that_week(), walked(recheck))
            new = rules.Placement(s, self.ana, s.task_on("supper", shift.date), shift.date)
            self.assertFalse(new.rechecking)
            self.assertEqual(new.shifts_that_week(), recheck.shifts_that_week() + 1)
        self.assertEqual(rules.Placement(s, self.ana, s.tasks["supper"], "2026-12-05").shifts_that_week(), 3)
        # Someone else's shift under review (the solver asking who could take it): a new placement.
        theirs = rules.Placement(s, self.ana, s.task_on("lunch", "2026-12-01"), "2026-12-01", ignore=shifts[0])
        other = rules.Placement(s, self.people[1], s.task_on("lunch", "2026-12-01"), "2026-12-01", ignore=shifts[0])
        self.assertTrue(theirs.rechecking)
        self.assertFalse(other.rechecking)

    def test_someone_elses_shift_under_review_counts_everything(self):
        self.ana.max_shifts_per_week = 2
        self.add("lunch", "2026-12-07", forced="")
        self.add("lunch", "2026-12-09")
        bens = self.add("supper", "2026-12-10", "ben")
        s = self.schedule()
        placement = rules.Placement(s, self.ana, s.task_on("supper", "2026-12-10"), "2026-12-10", ignore=bens)
        self.assertIn("weekly_shifts", {f.rule for f in rules.evaluate(placement)})

    def statuses(self):
        s = self.schedule()
        return [checks.assignment_status(s, a).state for a in self.month.assignments]

    def test_a_shift_assigned_anyway_does_not_turn_the_others_red(self):
        self.ana.max_shifts_per_week = 2
        for day in ("2026-12-07", "2026-12-09", "2026-12-11"):
            self.add("lunch", day)
        self.assertEqual(self.statuses(), [checks.CONFLICT] * 3)
        self.month.assignments[2].forced_reason = ""
        self.assertEqual(self.statuses(), [checks.OK, checks.OK, checks.FORCED])
        forced = checks.assignment_status(self.schedule(), self.month.assignments[2])
        self.assertIn("Already has 2 shifts that week (limit 2)", [f.message for f in forced.findings])

    def test_two_shifts_assigned_anyway_both_keep_their_flag(self):
        self.ana.max_shifts_per_week = 1
        for day in ("2026-12-07", "2026-12-09"):
            self.add("lunch", day)
        for assignment in self.month.assignments:
            assignment.forced_reason = ""
        self.assertEqual(self.statuses(), [checks.FORCED, checks.FORCED])

    def test_the_same_for_tasks_a_day(self):
        self.ana.max_tasks_per_day = 1
        self.add("breakfast", "2026-12-07")
        self.add("lunch", "2026-12-07")
        self.assertEqual(self.statuses(), [checks.CONFLICT] * 2)
        self.month.assignments[1].forced_reason = "Agreed"
        self.assertEqual(self.statuses(), [checks.OK, checks.FORCED])
        # A new placement still counts the one assigned anyway.
        self.assertEqual(findings_for(self.schedule(), "ana", "supper", "2026-12-07")["daily_tasks"], rules.BLOCK)

    def test_limits_in_words(self):
        self.assertEqual(rules.limits_text(self.ana), [])
        self.ana.max_shifts_per_week, self.ana.max_tasks_per_day = 2, 1
        self.ana.max_hours, self.ana.max_hours_per_day = 20.0, 3.5
        self.assertEqual(rules.limits_text(self.ana), [
            "At most 2 shifts a week", "At most 1 task a day", "At most 20 h a month", "At most 3.5 h a day",
        ])
        self.ana.max_shifts_per_week = 1
        self.assertEqual(rules.limits_text(self.ana)[0], "At most 1 shift a week")
        self.ana.skilled_tasks_only = True
        self.assertEqual(rules.limits_text(self.ana)[-1], "Only the tasks of their skills")


class FairRankingTest(unittest.TestCase):
    """The picker and the suggestions compare people with their own target."""

    def setUp(self):
        self.month = h.month()
        self.big = Person("big", "Big A.", skills=["cook"], target_hours_per_week=h.a_week(12))
        self.small = Person("small", "Small B.", skills=["cook"], target_hours_per_week=h.a_week(6))

    def suppers(self, person, *days):  # 3 h each, Tuesdays of other weeks
        for day in days:
            self.month.assignments.append(Assignment("supper", f"2026-12-{day:02d}", 0, person_id=person.id))

    def ranked(self):
        s = Schedule(self.month, [self.big, self.small], Settings(default_target_hours_per_week=h.a_week(12)))
        found = rules.candidates(s, s.tasks["breakfast"], "2026-12-03")
        return [c.person.id for c in found if c.group == rules.BEST], {c.person.id: c.cost for c in found}

    def test_at_the_same_percentage_the_other_wishes_decide(self):
        self.suppers(self.big, 15, 22)   # 6 h of 12
        self.suppers(self.small, 29)     # 3 h of 6
        _, costs = self.ranked()
        self.assertLess(abs(costs["big"] - costs["small"]), Settings().weights.preference)
        self.small.preferences = {"kitchen": 5}
        self.assertEqual(self.ranked()[0], ["small", "big"])
        self.small.preferences, self.big.preferences = {}, {"kitchen": 5}
        self.assertEqual(self.ranked()[0], ["big", "small"])

    def test_the_one_further_from_their_own_target_comes_first(self):
        self.suppers(self.big, 8, 15, 22, 29)   # 100 % of 12
        self.suppers(self.small, 29)            # 50 % of 6
        self.assertEqual(self.ranked()[0], ["small", "big"])
        self.month.assignments = []
        self.suppers(self.big, 15, 22)          # 50 % of 12
        self.suppers(self.small, 22, 29)        # 100 % of 6
        self.assertEqual(self.ranked()[0], ["big", "small"])


if __name__ == "__main__":
    unittest.main()
