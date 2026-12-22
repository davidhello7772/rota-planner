"""The "Event day" numbers of older files, carried over (``eventdays.py``).

The proof: a month read from an older file needs, task by task and day by day,
what the older program needed. Old documents are plain dicts written here, as
a program of format 7 saved them; all names are invented.
"""

import copy
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from rotaplanner import demand, eventdays, sync, transfer
from rotaplanner.app import App
from rotaplanner.model import Catalog, ConfigTemplate, Month, Record
from rotaplanner.store import Store

from . import helpers as h

M = "2026-12"   # 1 December 2026 is a Tuesday


def area(area_id, archived=False):
    return {"id": area_id, "name": area_id.title(), "archived": archived}


def task(task_id, headcount, area_id="kitchen", **extra):
    return {"id": task_id, "area_id": area_id, "name": task_id.title(), "periods": ["morning"],
            "start": "09:00", "end": "12:00", "hours": 3, "headcount": headcount, **extra}


def event(event_id, start, end, day_type="event", needs=None, **extra):
    return {"id": event_id, "name": event_id.title(), "start": start, "end": end, "day_type": day_type,
            "big": False, "type_id": None, "tasks_on_main_rota": True, "needs": needs or {}, **extra}


def month(tasks, events=(), year=2026, number=12, **extra):
    """A month as a program of format 7 saved it."""
    document = {"schema_version": 7, "id": f"{year:04d}-{number:02d}", "year": year, "month": number,
                "areas": [area("kitchen"), area("garden", archived=True)], "tasks": list(tasks),
                "day_types": {}, "events": list(events), "markers": [], "demand_overrides": {}}
    document.update(extra)
    return document


def old_needs(document):
    """What the program of format 7 needed for this stored month (its own rule, kept in eventdays)."""
    raw = Record.__dict__["from_dict"].__func__(Month, copy.deepcopy(document))   # built without carrying over
    kinds = [e.get("day_type", "event") for e in document.get("events", [])]
    return eventdays._old_required(raw, document.get("day_types") or {}, kinds)


def day(number, year=2026, month_number=12):
    return f"{year:04d}-{month_number:02d}-{number:02d}"


class MonthTest(unittest.TestCase):
    def read(self, document):
        """The month read the new way; checks the proof and that the document given is not changed."""
        kept = copy.deepcopy(document)
        built = Month.from_dict(document)
        self.assertEqual(document, kept)   # the dict given is never changed
        self.assertEqual(demand.required(built), old_needs(document))   # every day needs what it needed
        self.assertEqual(built.to_dict(), Month.from_dict(copy.deepcopy(document)).to_dict())   # the same everywhere
        for item in built.tasks:   # no old key is left
            self.assertTrue(set(item.headcount) <= {"mon", "tue", "wed", "thu", "fri", "sat", "sun", "default"})
        self.assertNotIn("day_types", built.to_dict())
        self.assertTrue(all("day_type" not in e for e in built.to_dict()["events"]))
        self.assertEqual(Month.from_dict(built.to_dict()).to_dict(), built.to_dict())   # read again: as it is
        return built

    def test_a_task_needed_only_during_events(self):
        document = month([task("tea", {"event": 2})], [event("retreat", day(11), day(13))])
        built = self.read(document)
        self.assertEqual(built.events[0].needs, {"tea": 2})
        self.assertEqual(built.demand_overrides, {})   # nothing else to pin
        self.assertEqual([demand.required(built).get(("tea", day(d))) for d in (10, 11, 12, 13, 14)], [None, 2, 2, 2, None])

    def test_weekday_numbers_above_and_below_the_event_day_number(self):
        # 1 a day, 7 on Sundays, at least 2 on event days: the event says 2, the Sunday keeps its 7.
        document = month([task("cafe", {"default": 1, "sun": 7, "event": 2})], [event("retreat", day(12), day(13))])
        built = self.read(document)
        self.assertEqual(built.events[0].needs, {"cafe": 2})
        self.assertEqual(built.demand_overrides, {"cafe": {day(13): 7}})
        self.assertEqual([demand.required(built)[("cafe", day(d))] for d in (11, 12, 13, 14)], [1, 2, 7, 1])

    def test_an_event_day_number_never_above_the_weekdays_is_no_number_of_the_event(self):
        document = month([task("lunch", {"default": 3, "event": 2})], [event("retreat", day(12), day(13))])
        built = self.read(document)
        self.assertEqual((built.events[0].needs, built.demand_overrides), ({}, {}))

    def test_days_set_by_hand_each_way(self):
        document = month([task("tea", {"default": 1, "event": 3})], [event("retreat", day(11), day(13))],
                         day_types={day(2): "event", day(12): "normal"})
        built = self.read(document)
        self.assertEqual(built.events[0].needs, {"tea": 3})
        # An event day chosen by hand keeps its 3; a usual day chosen in the event keeps its 1.
        self.assertEqual(built.demand_overrides, {"tea": {day(2): 3, day(12): 1}})
        self.assertEqual(demand.day_need(built, built.tasks[0], day(2), 3)["title"],
                         "3 people needed this day (usually 1): set by hand.")

    def test_an_event_whose_days_were_usual_days(self):
        document = month([task("tea", {"default": 1, "event": 3})], [event("open day", day(5), day(5), day_type="normal")])
        built = self.read(document)
        self.assertEqual((built.events[0].needs, built.demand_overrides), ({}, {}))

    def test_a_closed_day_stays_closed(self):
        document = month([task("tea", {"event": 2}), task("lunch", {"default": 1})], [event("retreat", day(11), day(13))],
                         markers=[{"id": "m", "kind": "closed", "label": "Closed", "start": day(12), "end": day(12),
                                   "area_ids": [], "keep_task_ids": []}])
        built = self.read(document)
        self.assertEqual(built.demand_overrides, {})   # an override would beat the closure: none is written
        self.assertNotIn(("tea", day(12)), demand.required(built))

    def test_an_event_that_already_names_the_task_keeps_its_number(self):
        document = month([task("tea", {"event": 2})], [event("retreat", day(11), day(13), needs={"tea": 0})])
        built = self.read(document)
        self.assertEqual((built.events[0].needs, built.demand_overrides), ({"tea": 0}, {}))

    def test_two_events_on_one_day(self):
        # The course says 1 for the task; the fair says nothing, so its "Event day" 3 counted there, but not
        # on the day both run (the course's number won): that day keeps its 1.
        document = month([task("tea", {"event": 3})],
                         [event("course", day(10), day(12), needs={"tea": 1}), event("fair", day(12), day(13))])
        built = self.read(document)
        self.assertEqual([e.needs for e in built.events], [{"tea": 1}, {"tea": 3}])
        self.assertEqual(built.demand_overrides, {"tea": {day(12): 1}})

    def test_an_event_running_into_the_next_month(self):
        # 3 a day, 1 on Fridays, at least 2 on event days; the event runs Wed 30 Dec to Sat 2 Jan.
        tasks = [task("desk", {"default": 3, "fri": 1, "event": 2})]
        both = event("new year", day(30), day(2, 2027, 1))
        december = month(tasks, [both])
        january = month(tasks, [both], year=2027, number=1)
        dec, jan = self.read(december), self.read(january)
        # Only Friday 1 January asked for more, but both copies of the event say the same.
        self.assertEqual(dec.events[0].needs, {"desk": 2})
        self.assertEqual(jan.events[0].needs, dec.events[0].needs)
        self.assertEqual(dec.demand_overrides, {"desk": {day(30): 3, day(31): 3}})
        self.assertEqual(jan.demand_overrides, {"desk": {day(2, 2027, 1): 3}})

    def test_a_task_of_an_event_with_an_event_day_number(self):
        document = month([task("chocolate", {"default": 1, "event": 3}, event_id="retreat", event_days="first")],
                         [event("retreat", day(11), day(13))])
        built = self.read(document)
        self.assertEqual(built.tasks[0].headcount, {"default": 3})
        self.assertEqual((built.events[0].needs, built.demand_overrides), ({}, {}))

    def test_only_some_dates_an_archived_task_and_an_archived_area(self):
        document = month([task("stall", {"event": 2}, only_dates=[day(12)]),
                          task("old", {"event": 2}, archived=True),
                          task("hedge", {"event": 2}, area_id="garden")],
                         [event("fair", day(11), day(13))])
        built = self.read(document)
        self.assertEqual(demand.required(built), {("stall", day(12)): 2})
        self.assertEqual(built.demand_overrides, {})

    def test_a_number_already_typed_for_a_day(self):
        document = month([task("tea", {"sun": 5, "event": 2})], [event("retreat", day(11), day(13))],
                         demand_overrides={"tea": {day(12): 4}})
        built = self.read(document)
        # Saturday 12 keeps the 4 typed for it; Sunday 13 needed its Sunday 5 (above the 2), which the event
        # now says instead: the 5 is kept as a number of that day.
        self.assertEqual(built.demand_overrides, {"tea": {day(12): 4, day(13): 5}})

    def test_a_kind_of_day_that_is_not_a_word_is_no_kind(self):
        document = month([task("tea", {"event": 2})], [event("retreat", day(11), day(13), day_type=["x"])],
                         day_types={day(12): ["x"], day(20): 3})
        built = Month.from_dict(document)   # a damaged file is read, not refused: the event's days are event days
        self.assertEqual(built.events[0].needs, {"tea": 2})

    def test_a_month_without_old_keys_is_read_as_before(self):
        current = h.month()
        current.events = [Month.from_dict(month([], [event("retreat", day(11), day(13), needs={"lunch": 2})])).events[0]]
        document = json.loads(json.dumps(current.to_dict()))
        self.assertFalse(eventdays.month_is_old(document))
        # Every event of format 7 says "day_type": "event": alone it changes nothing.
        document["events"][0]["day_type"] = "event"
        document["day_types"] = {}
        self.assertFalse(eventdays.month_is_old(document))
        self.assertEqual(Month.from_dict(document).to_dict(), current.to_dict())


class TypicalMonthTest(unittest.TestCase):
    def test_event_types_get_the_numbers(self):
        document = {
            "schema_version": 7,
            "areas": [area("kitchen")],
            "tasks": [task("tea", {"event": 2}), task("cafe", {"default": 1, "sun": 7, "event": 2}),
                      task("lunch", {"default": 3, "event": 2}), task("supper", {"default": 1})],
            "day_types": [{"id": "event", "name": "Event day"}],
            "event_types": [
                {"id": "retreat", "name": "Retreat", "needs": {}, "tasks": [
                    task("chocolate", {"default": 1, "event": 3}), task("desk", {"default": 2})]},
                {"id": "quiet", "name": "Quiet week", "needs": {"tea": 0}, "tasks": []},
            ],
        }
        kept = copy.deepcopy(document)
        catalog = Catalog.from_dict(document)
        self.assertEqual(document, kept)
        # The tea (only during events) and the cafe (2 is above its 1 on weekdays); not the lunch (3 every day).
        self.assertEqual([t.needs for t in catalog.event_types], [{"tea": 2, "cafe": 2}, {"tea": 0, "cafe": 2}])
        self.assertEqual([t.headcount for t in catalog.tasks],
                         [{}, {"default": 1, "sun": 7}, {"default": 3}, {"default": 1}])
        self.assertEqual([t.headcount for t in catalog.event_types[0].tasks], [{"default": 3}, {"default": 2}])
        self.assertNotIn("day_types", catalog.to_dict())
        self.assertEqual(Catalog.from_dict(copy.deepcopy(document)).to_dict(), catalog.to_dict())
        self.assertFalse(eventdays.catalog_is_old(catalog.to_dict()))

    def test_a_saved_task_template_drops_the_numbers(self):
        document = {"id": "x", "name": "Summer", "areas": [area("kitchen")],
                    "tasks": [task("tea", {"event": 2}), task("lunch", {"default": 1, "event": 3})]}
        kept = copy.deepcopy(document)
        template = ConfigTemplate.from_dict(document)
        self.assertEqual(document, kept)
        self.assertEqual([t.headcount for t in template.tasks], [{}, {"default": 1}])


class DocumentsTest(unittest.TestCase):
    """Older documents come in through every door, and are not rewritten until someone really saves."""

    def old_documents(self):
        catalog = json.loads(json.dumps(h.catalog().to_dict()))
        catalog["schema_version"] = 7
        catalog["day_types"] = [{"id": "event", "name": "Event day"}]
        next(t for t in catalog["tasks"] if t["id"] == "helper")["headcount"]["event"] = 3
        december = json.loads(json.dumps(h.month().to_dict()))
        december["schema_version"] = 7
        next(t for t in december["tasks"] if t["id"] == "helper")["headcount"]["event"] = 3
        december["events"] = [event("retreat", day(8), day(9))]
        december["day_types"] = {day(15): "event"}
        return catalog, december

    def test_a_backup_copy_and_sync_take_them_as_they_are(self):
        catalog, december = self.old_documents()
        documents = {"catalog.json": catalog, "people.json": {"schema_version": 7, "people": []},
                     f"months/{M}.json": december}
        hashes = {name: sync.content_hash(document) for name, document in documents.items()}
        checked = transfer.checked(copy.deepcopy(documents))
        self.assertEqual({name: sync.content_hash(document) for name, document in checked.items()}, hashes)
        self.assertEqual(checked[f"months/{M}.json"]["day_types"], {day(15): "event"})   # not rewritten

    def test_what_differs_is_said_as_the_program_reads_it(self):
        catalog, december = self.old_documents()
        carried = Month.from_dict(december).to_dict()
        self.assertEqual(sync.difference(f"months/{M}.json", december, carried), "Other changes (notes, closed days, tasks…).")
        self.assertEqual(sync.difference("catalog.json", catalog, Catalog.from_dict(catalog).to_dict()),
                         "Skills, areas or the regular week differ.")

    def test_the_files_change_only_when_a_change_is_saved(self):
        catalog, december = self.old_documents()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            store.save_people(h.people())
            (root / "months").mkdir()
            (root / "catalog.json").write_text(json.dumps(catalog))
            (root / "months" / f"{M}.json").write_text(json.dumps(december))
            month_file, catalog_file = root / "months" / f"{M}.json", root / "catalog.json"
            month_bytes, catalog_bytes = month_file.read_bytes(), catalog_file.read_bytes()
            app = App(store, today=date(2026, 12, 1))
            app.month_view(M)
            store.load_month(M)
            self.assertEqual((month_file.read_bytes(), catalog_file.read_bytes()), (month_bytes, catalog_bytes))
            # A change that changes nothing: the slot is already open.
            app.clear(M, {"task_id": "lunch", "date": day(1), "position": 0})
            self.assertEqual(month_file.read_bytes(), month_bytes)
            self.assertEqual(demand.required(app.month(M)), old_needs(december))
            # A real change: the month is saved in the new form, with what it needed.
            app.assign(M, {"task_id": "lunch", "date": day(1), "position": 0, "person_id": "ana"})
            saved = json.loads(month_file.read_text())
            self.assertNotIn("day_types", saved)
            self.assertNotIn("event", next(t for t in saved["tasks"] if t["id"] == "helper")["headcount"])
            self.assertEqual(saved["events"][0]["needs"], {"helper": 3})
            self.assertEqual(saved["demand_overrides"], {"helper": {day(15): 3}})
            self.assertEqual(demand.required(store.load_month(M)), old_needs(december))
            self.assertEqual(catalog_file.read_bytes(), catalog_bytes)   # the typical month was not touched


if __name__ == "__main__":
    unittest.main()
