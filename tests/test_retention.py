"""How long past months are kept (the retention period): a month that ended too long
ago is deleted everywhere, then the people removed from the list whom no month kept
needs; the same on the other computers. All names are invented."""

import base64
import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from rotaplanner import retention, transfer
from rotaplanner.app import ApiError, App
from rotaplanner.model import Assignment, Month, Person, PersonAvailability, Regular, Settings
from rotaplanner.months import create_month
from rotaplanner.server import TOKEN_HEADER, create_server
from rotaplanner.store import Store

from . import helpers as h
from .test_erasure import everything

TODAY = date(2026, 12, 22)
OLD, KEPT, NOW = "2025-09", "2025-10", "2026-12"   # with 14 months on TODAY: September 2025 goes


def month_id(today: date, back: int) -> str:
    """The id of the month ``back`` months before ``today``'s."""
    index = today.year * 12 + today.month - 1 - back
    return Month.make_id(index // 12, index % 12 + 1)


def make(month_ids):
    catalog = h.catalog()
    return catalog, {m: create_month(catalog, int(m[:4]), int(m[5:])) for m in month_ids}


class PeriodTest(unittest.TestCase):
    def test_a_month_goes_once_it_ended_more_than_the_period_ago(self):
        months = ["2025-08", OLD, KEPT, "2026-11", NOW, "2027-01"]
        self.assertEqual(retention.expired(months, TODAY, 14), ["2025-08", OLD])
        # October 2025 ended on 31 October 2025: kept until 31 December 2026, deleted from 1 January 2027.
        self.assertEqual(retention.expired([KEPT], date(2026, 12, 31), 14), [])
        self.assertEqual(retention.expired([KEPT], date(2027, 1, 1), 14), [KEPT])
        self.assertEqual(retention.expired([OLD], date(2026, 11, 30), 14), [])
        self.assertEqual(retention.expired([OLD], date(2026, 12, 1), 14), [OLD])
        # The shortest period keeps the month before the current one (the rules look into it).
        self.assertEqual(retention.expired(["2026-09", "2026-10", "2026-11"], TODAY, 2), ["2026-09"])

    def test_empty_keeps_everything_and_odd_values_never_delete_more(self):
        self.assertEqual(retention.expired(["2000-01"], TODAY, None), [])
        self.assertEqual([retention.period(v) for v in (None, "14", True, 14.5, 0, 1, 14, 14.0, 500)],
                         [None, None, None, None, None, None, 14, 14, None])
        self.assertEqual(retention.expired(["2000-01", "bad", "2026-13"], TODAY, 0), [])
        self.assertEqual(retention.expired(["bad", "2020-13", "2020-01\n"], TODAY, 14), [])

    def test_orphans_are_people_removed_from_the_list_that_no_month_kept_needs(self):
        catalog, months = make([NOW])
        december = months[NOW]
        people = h.people() + [Person(i, i.title(), archived=True, active=False, removed_on="2026-01-05")
                               for i in ("p-placed", "p-replied", "p-mailed", "p-regular", "p-none")]
        december.assignments.append(Assignment("lunch", "2026-12-02", 0, person_id="p-placed"))
        december.availability["p-replied"] = PersonAvailability(unavailable=["2026-12-05/morning"])
        december.mailed["p-mailed"] = 1
        catalog.regulars.append(Regular("r1", "p-regular", "lunch", "mon"))
        self.assertEqual(retention.orphans(people, catalog, [december], TODAY), ["p-none"])
        self.assertEqual(retention.orphans(people, catalog, [], TODAY), ["p-mailed", "p-none", "p-placed", "p-replied"])

    def test_someone_just_removed_can_still_be_put_back(self):
        catalog, _ = make([NOW])
        sam = Person("p-sam", "Sam Y.", archived=True)
        self.assertEqual(retention.orphans([sam], catalog, [], TODAY), [])  # the day is not noted yet
        retention.mark_removed([sam], TODAY)
        self.assertEqual(sam.removed_on, "2026-12-22")
        retention.mark_removed([sam], TODAY + timedelta(days=20))
        self.assertEqual(sam.removed_on, "2026-12-22")  # the first day counts
        self.assertEqual(retention.orphans([sam], catalog, [], TODAY + timedelta(days=29)), [])
        self.assertEqual(retention.orphans([sam], catalog, [], TODAY + timedelta(days=30)), ["p-sam"])
        sam.removed_on = "nonsense"
        self.assertEqual(retention.orphans([sam], catalog, [], TODAY), [])
        sam.archived = False
        retention.mark_removed([sam], TODAY)
        self.assertEqual(sam.removed_on, "")

    def test_nothing_goes_when_the_newest_month_is_long_past(self):
        self.assertTrue(retention.up_to_date([OLD, "2026-10"], TODAY))
        self.assertFalse(retention.up_to_date([OLD, "2026-09"], TODAY))
        self.assertFalse(retention.up_to_date([], TODAY))

    def test_words(self):
        self.assertEqual(retention.note([OLD], 0, 14), "Rotas older than 14 months deleted: September 2025.")
        self.assertEqual(retention.note([], 2, 14),
                         "2 people removed from the list, on none of the rotas kept, deleted for good.")
        self.assertEqual(retention.note([], 0, 14), "")
        self.assertEqual(retention.warning(["2025-08", OLD], 1),
                         "Saving deletes for good the rotas of August 2025 and September 2025 and 1 person removed "
                         "from the list, on none of the rotas kept. This cannot be undone.")


def fill(store: Store, keep=14) -> None:
    """A centre with a month too old (September 2025), one just kept (October 2025) and
    December 2026; every file saved twice (a backup each), files exported for the two
    older months, and a safety copy. Olga, removed from the list, worked only in
    September 2025; Piet, removed too, replied in October 2025; Rui, removed, keeps a
    regular place; Sam, removed, is in no month at all."""
    catalog, months = make([OLD, KEPT, NOW])
    catalog.regulars.append(Regular("r-rui", "p-rui", "lunch", "mon"))
    months[OLD].assignments.append(Assignment("lunch", "2025-09-03", 0, person_id="p-olga", note="Olga's note"))
    months[OLD].assignments.append(Assignment("lunch", "2025-09-04", 0, person_id="ana"))
    months[KEPT].availability["p-piet"] = PersonAvailability(unavailable=["2025-10-05/morning"])
    months[NOW].assignments.append(Assignment("lunch", "2026-12-02", 0, person_id="ana"))
    people = h.people() + [
        Person("p-olga", "Olga V.", first_name="Olga", last_name="Vance", archived=True, active=False, removed_on="2026-01-05"),
        Person("p-piet", "Piet W.", first_name="Piet", last_name="Wolde", archived=True, active=False, removed_on="2026-01-05"),
        Person("p-rui", "Rui X.", first_name="Rui", last_name="Xavier", archived=True, active=False, removed_on="2026-01-05"),
        Person("p-sam", "Sam Y.", first_name="Sam", last_name="Yates", archived=True, active=False, removed_on="2026-01-05"),
    ]
    for _ in range(2):
        store.save_catalog(catalog)
        store.save_people(people)
        store.save_settings(Settings(keep_past_months=keep))
        for month in months.values():
            store.save_month(month)
    for month_id_ in (OLD, KEPT):
        folder = store.root / "exports" / month_id_
        folder.mkdir(parents=True)
        (folder / "rota.pdf").write_bytes(b"%PDF made for the wall")
    transfer.keep_safety_copy(store, "before-import")


def snapshot(root: Path):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        fill(self.store)
        self.app = App(self.store, today=date(2026, 9, 15))  # in September 2026 every month is still kept…
        self.assertEqual(self.store.list_months(), [OLD, KEPT, NOW])
        self.assertEqual(self.store.erased(), {"p-sam"})  # …but Sam, removed and in no month, is deleted at once

    def zip_names(self):
        (path,) = sorted((self.root / "backups").glob("before-*.zip"))
        with zipfile.ZipFile(path) as archive:
            return {name: archive.read(name) for name in archive.namelist()}

    def test_a_month_too_old_is_gone_from_every_copy_and_the_others_stay(self):
        app = self.app
        app.clear(OLD, {"task_id": "lunch", "date": "2025-09-04", "position": 0})  # a step to undo
        self.assertTrue(app.history.stacks(OLD)[0])
        before_zip = self.zip_names()
        self.assertIn(f"months/{OLD}.json", before_zip)
        kept_backups = sorted(p.name for p in (self.root / "backups").glob(f"{KEPT}.*.json"))
        self.assertTrue(kept_backups)

        done = app.apply_retention(TODAY)

        self.assertEqual(done["months"], [OLD])
        self.assertEqual(done["people"], 1)  # Olga, only in September 2025
        self.assertEqual(done["note"], "Rotas older than 14 months deleted: September 2025. 1 person removed from "
                                       "the list, on none of the rotas kept, deleted for good.")
        self.assertEqual(self.store.list_months(), [KEPT, NOW])
        self.assertEqual(list((self.root / "backups").glob(f"{OLD}.*.json")), [])
        self.assertEqual(sorted(p.name for p in (self.root / "backups").glob(f"{KEPT}.*.json")), kept_backups)
        self.assertFalse((self.root / "exports" / OLD).exists())
        self.assertEqual((self.root / "exports" / KEPT / "rota.pdf").read_bytes(), b"%PDF made for the wall")
        after_zip = self.zip_names()
        self.assertNotIn(f"months/{OLD}.json", after_zip)
        for name in (f"months/{KEPT}.json", f"months/{NOW}.json", "catalog.json", "settings.json"):
            self.assertEqual(after_zip[name], before_zip[name])  # the rest of the copy as it was
        self.assertEqual(json.loads(after_zip[transfer.MANIFEST])["months"], [KEPT, NOW])
        self.assertEqual(app.history.stacks(OLD), ([], []))
        self.assertNotIn(OLD, app._months)
        # Olga and Sam are deleted for good (Part 1's erasure); Piet, Rui and those on the list stay.
        self.assertEqual(self.store.erased(), {"p-olga", "p-sam"})
        self.assertEqual(sorted(p.id for p in app.people), ["ana", "ben", "cleo", "dov", "p-piet", "p-rui"])
        text = everything(self.root)
        for trace in ("p-olga", "Olga", "Vance", "p-sam", "Yates"):
            self.assertNotIn(trace, text)
        self.assertIn("Piet", text)
        # Nothing more to do: a second time deletes nothing and rewrites nothing.
        files = snapshot(self.root)
        self.assertEqual(app.apply_retention(TODAY), {"months": [], "people": 0, "note": ""})
        self.assertEqual(snapshot(self.root), files)

    def test_what_remains_of_a_month_already_gone_goes_too(self):
        (self.root / "months" / f"{OLD}.json").unlink()  # removed by an import, say: its backups and exports stayed
        self.app._months.clear()
        done = self.app.apply_retention(TODAY)
        self.assertEqual(done["months"], [])  # nothing saved to name
        self.assertEqual(list((self.root / "backups").glob(f"{OLD}.*.json")), [])
        self.assertFalse((self.root / "exports" / OLD).exists())
        self.assertNotIn(f"months/{OLD}.json", self.zip_names())

    def test_empty_keeps_everything(self):
        self.app.settings.keep_past_months = None
        self.store.save_settings(self.app.settings)
        files = snapshot(self.root)
        self.assertEqual(self.app.apply_retention(date(2040, 1, 1)), {"months": [], "people": 0, "note": ""})
        self.assertEqual(snapshot(self.root), files)
        self.assertEqual(len(self.app.people), 7)

    def test_a_clock_far_ahead_deletes_nothing(self):
        files = snapshot(self.root)
        self.assertEqual(self.app.apply_retention(date(2031, 1, 1)), {"months": [], "people": 0, "note": ""})
        self.assertEqual(snapshot(self.root), files)
        self.app.sync.today = lambda: date(2031, 1, 1)
        self.assertIn(f"months/{NOW}.json", self.app.sync._local())  # and they are still sent

    def test_a_problem_while_deleting_never_stops_the_program(self):
        quiet = contextlib.redirect_stderr(io.StringIO())
        with mock.patch.object(Store, "delete_month", side_effect=OSError("disk full")), quiet:
            app = App(self.store, today=TODAY)  # starts all the same…
        self.assertIn("could not all be deleted", app.bootstrap(notice=True)["notice"])
        app.daily(TODAY + timedelta(days=1))  # …and it is done the next day
        self.assertEqual(self.store.list_months(), [KEPT, NOW])

    def test_people_are_left_to_the_computer_that_edits(self):
        self.app.sync.pen = lambda: {"read_only": True}  # another computer holds the pen
        done = self.app.apply_retention(TODAY)
        self.assertEqual((done["months"], done["people"]), ([OLD], 0))
        self.assertEqual(len(self.app.people), 7)

    def test_applied_when_the_program_starts_and_said_once_to_the_page(self):
        app = App(self.store, today=TODAY)
        self.assertEqual(self.store.list_months(), [KEPT, NOW])
        self.assertNotIn("notice", app.bootstrap())  # not said to a screen that only asks for the months
        self.assertEqual(app.bootstrap(notice=True)["notice"][:43], "Rotas older than 14 months deleted: Septemb")
        self.assertNotIn("notice", app.bootstrap(notice=True))  # said once

    def test_applied_on_the_first_request_of_a_new_day(self):
        app = self.app
        app.daily(date(2026, 9, 15))  # the day it started: nothing to do
        self.assertEqual(self.store.list_months(), [OLD, KEPT, NOW])
        app.daily(TODAY)
        self.assertEqual(self.store.list_months(), [KEPT, NOW])
        calls = []
        app.apply_retention = lambda today: calls.append(today) or {"note": ""}
        app.daily(TODAY)
        self.assertEqual(calls, [])  # once a day
        app.daily(TODAY + timedelta(days=1))
        self.assertEqual(calls, [TODAY + timedelta(days=1)])


class SettingsTest(unittest.TestCase):
    """Saving the period, from the screen (on the real date: the months are counted back from it)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.today = date.today()
        self.old, self.before = month_id(self.today, 3), month_id(self.today, 1)
        catalog, months = make([self.old, self.before])
        self.store.save_catalog(catalog)
        self.store.save_people(h.people())
        for month in months.values():
            self.store.save_month(month)
        self.app = App(self.store)

    def test_a_shorter_period_that_deletes_at_once_is_asked_first(self):
        with self.assertRaises(ApiError) as asked:
            self.app.save_settings({"settings": {"keep_past_months": "2"}})
        self.assertEqual(asked.exception.status, 409)
        payload = asked.exception.payload
        self.assertTrue(payload["confirm"])
        self.assertEqual(payload["months"], [retention.title(self.old)])
        self.assertIn("This cannot be undone", payload["error"])
        self.assertEqual((self.app.settings.keep_past_months, self.store.load_settings().keep_past_months), (14, 14))
        self.assertEqual(self.store.list_months(), [self.old, self.before])

        answer = self.app.save_settings({"settings": {"keep_past_months": "2"}, "confirmed": payload["error"]})
        self.assertEqual(answer["settings"]["keep_past_months"], 2)
        self.assertEqual(self.store.load_settings().keep_past_months, 2)
        self.assertEqual(self.store.list_months(), [self.before])
        self.assertIn(retention.title(self.old), answer["retention"])

    def test_a_yes_is_for_what_was_shown_only(self):
        body = {"settings": {"keep_past_months": "2"}, "confirmed": "Saving deletes for good something else."}
        with self.assertRaises(ApiError):
            self.app.save_settings(body)
        self.assertEqual(self.store.list_months(), [self.old, self.before])

    def test_the_day_someone_is_removed_is_noted(self):
        ben = {**self.app.people[1].to_dict(), "archived": True}
        self.app.save_person({"person": ben})
        self.assertEqual(self.app.people[1].removed_on, date.today().isoformat())
        self.app.save_person({"person": {**ben, "archived": False}})
        self.assertEqual(self.app.people[1].removed_on, "")

    def test_values_are_checked_and_empty_keeps_everything(self):
        for wrong in ("1", "2.5", "121", "many"):
            with self.assertRaises(ValueError):
                self.app.save_settings({"settings": {"keep_past_months": wrong}})
        answer = self.app.save_settings({"settings": {"keep_past_months": ""}})
        self.assertIsNone(answer["settings"]["keep_past_months"])
        self.assertIsNone(Store(self.store.root).load_settings().keep_past_months)
        self.assertEqual(answer["retention"], "")
        # Other parts of Settings leave the period alone.
        self.app.save_settings({"settings": {"centre_name": "Demo centre"}})
        self.assertIsNone(self.store.load_settings().keep_past_months)

    def test_a_longer_period_saves_without_asking(self):
        answer = self.app.save_settings({"settings": {"keep_past_months": "24"}})
        self.assertEqual((answer["settings"]["keep_past_months"], answer["retention"]), (24, ""))


class ServedTest(unittest.TestCase):
    def test_the_first_request_of_a_new_day_applies_it_and_the_page_is_told(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            now = month_id(date.today(), 0)
            catalog, months = make(["2020-01", now])
            store.save_catalog(catalog)
            store.save_people(h.people())
            store.save_settings(Settings(keep_past_months=None))
            for month in months.values():
                store.save_month(month)
            app = App(store)
            self.assertEqual(store.list_months(), ["2020-01", now])  # kept for ever, for now
            app.settings.keep_past_months = 14
            store.save_settings(app.settings)
            app._day = date.today() - timedelta(days=1)  # the program ran through the night
            server = create_server(app, "test-token", 0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                answers = []
                for _ in range(2):
                    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
                    conn.request("GET", "/api/bootstrap", headers={
                        "Host": f"127.0.0.1:{server.server_address[1]}", TOKEN_HEADER: "test-token"})
                    response = conn.getresponse()
                    answers.append((response.status, json.loads(response.read())))
                    conn.close()
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(store.list_months(), [now])
            self.assertEqual(answers[0][0], 200)
            self.assertEqual(answers[0][1]["notice"], "Rotas older than 14 months deleted: January 2020.")
            self.assertEqual([m["id"] for m in answers[0][1]["months"]], [now])
            self.assertNotIn("notice", answers[1][1])


class ImportTest(unittest.TestCase):
    def test_an_old_backup_copy_brought_back_loses_its_months_too_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            older = Store(Path(tmp) / "older")
            now = month_id(date.today(), 0)
            catalog, months = make(["2020-01", now])
            older.save_catalog(catalog)
            older.save_people(h.people())
            for month in months.values():
                older.save_month(month)  # its settings: the 14 months of every new centre
            copy = transfer.export_bytes(older)
            store = Store(Path(tmp) / "here")
            store.save_catalog(h.catalog())
            store.save_people(h.people())
            app = App(store)
            app.import_apply({"file": base64.b64encode(copy).decode("ascii")})
            self.assertEqual(store.list_months(), [now])
            self.assertEqual(app.bootstrap(notice=True)["notice"], "Rotas older than 14 months deleted: January 2020.")
            self.assertEqual(len(app.people), 4)


class OtherComputersTest(unittest.TestCase):
    """A and B share a folder. A month A deletes by the rule is never offered back by B,
    and B deletes it too once it has the settings; nothing comes back."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        shared = base / "shared"
        shared.mkdir()
        self.store_a, self.store_b = Store(base / "a"), Store(base / "b")
        fill(self.store_a, keep=None)  # everything kept for ever, for now
        self.store_b.root.mkdir()
        self.a, self.b = App(self.store_a, today=TODAY), App(self.store_b, today=TODAY)
        for app in (self.a, self.b):
            app.sync.today = lambda: TODAY
        code = self.a.sync_setup({"action": "start", "name": "Office", "place": str(shared)})["code"]
        self.b.sync_setup({"action": "join", "name": "Front desk", "place": str(shared), "code": code})
        self.assertEqual(self.store_b.list_months(), [OLD, KEPT, NOW])

    def offered(self, app):
        """The units a computer lists, offers or sends."""
        _, _, others, rows = app.sync._units()
        return {r["unit"] for r in rows} | set(app.sync._local())

    def test_a_month_deleted_by_the_rule_is_not_offered_back_and_the_other_deletes_it_too(self):
        a, b = self.a, self.b
        a.settings.keep_past_months = 14
        a.store.save_settings(a.settings)
        self.assertNotIn(f"months/{OLD}.json", a.sync._local())  # no longer sent, even before it is deleted
        a.apply_retention(TODAY)
        self.assertEqual(self.store_a.list_months(), [KEPT, NOW])
        a.sync.publish(force=True)

        # B has not taken the new settings yet: it still has September 2025 and sends it…
        b.sync.exchange()
        self.assertIn(f"months/{OLD}.json", self.offered(b))
        b.sync.publish(force=True)
        a.sync.exchange()
        self.assertTrue(any(f"months/{OLD}.json" in o.get("units", {}) for o in a.sync._others()))
        # …but A never lists it, offers it or takes it.
        self.assertNotIn(f"months/{OLD}.json", self.offered(a))
        self.assertNotIn(OLD, [i["unit"][7:14] for i in a.sync_preview({})["items"]])
        a.sync_auto()
        self.assertEqual(self.store_a.list_months(), [KEPT, NOW])

        # B takes the settings by itself, and applies the rule.
        b.sync.exchange()
        b.sync_auto()
        self.assertEqual(b.settings.keep_past_months, 14)
        self.assertEqual(self.store_b.list_months(), [KEPT, NOW])
        self.assertNotIn(f"months/{OLD}.json", self.offered(b))
        self.assertEqual(list((self.store_b.root / "backups").glob(f"{OLD}.*.json")), [])

        # Nothing comes back, and both have the same people.
        for _ in range(2):
            for one, other in ((a, b), (b, a)):
                one.sync.publish(force=True)
                other.sync.exchange()
                other.sync_auto()
        self.assertEqual(self.store_a.list_months(), [KEPT, NOW])
        self.assertEqual(self.store_b.list_months(), [KEPT, NOW])
        people_a = json.loads((self.store_a.root / "people.json").read_text())
        people_b = json.loads((self.store_b.root / "people.json").read_text())
        self.assertEqual(people_a["people"], people_b["people"])
        self.assertEqual((people_a["erased"], people_b["erased"]), (["p-olga", "p-sam"], ["p-olga", "p-sam"]))
        self.assertFalse([r for r in a.sync._units()[3] if r["state"] in ("get", "both")])


if __name__ == "__main__":
    unittest.main()
