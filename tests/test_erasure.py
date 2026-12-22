"""Deleting someone for good (the right to erasure): gone from every file, copy and
undo step, their past shifts kept as "Former resident", and the same on the other
computers. All names are invented."""

import base64
import json
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

from rotaplanner import erasure, transfer
from rotaplanner.app import ERASED_NOTE, ApiError, App
from rotaplanner.exporters import versions
from rotaplanner.history import unpack
from rotaplanner.model import Assignment, Month, Person, PersonAvailability, Regular, Settings
from rotaplanner.months import create_month
from rotaplanner.schedule import Schedule
from rotaplanner.store import Store

from . import helpers as h

GONE_ID, GONE_NAME, GONE_FP, GONE_EMAIL = "p-zq81", "Zora Q.", "fingerprint-zq81", "z.quist@example.org"
# Her id, her names (rota, first, last), her e-mail address and its fingerprint. The list of
# ids deleted for good ("erased" in people.json) is left out of the search: it must keep her id.
TRACES = (GONE_ID, "Zora", "Quist", GONE_EMAIL, GONE_FP)
DEC, NOV = "2026-12", "2026-11"


def zora(archived: bool = True) -> Person:
    return Person(GONE_ID, GONE_NAME, first_name="Zora", last_name="Quist", skills=["cook"], archived=archived,
                  active=not archived, email=GONE_EMAIL, email_fp=GONE_FP, note="Prefers mornings")


def fill(store: Store) -> None:
    """A centre where Zora worked in November and December, then was removed from the
    list; every file saved twice, so each has a backup, and a safety copy made."""
    catalog = h.catalog()
    catalog.regulars = [Regular("r-zora", GONE_ID, "lunch", "wed"), Regular("r-ana", "ana", "supper", "mon")]
    december = h.month(catalog)
    december.assignments += [
        Assignment("lunch", "2026-12-02", 0, person_id=GONE_ID, note="arrives at 10"),
        Assignment("lunch", "2026-12-09", 0, person_id=GONE_ID, forced_reason="she asked"),
        Assignment("lunch", "2026-12-03", 0, person_id="ana"),
    ]
    december.availability[GONE_ID] = PersonAvailability(unavailable=["2026-12-05/morning"], comment="Zora away on the 5th")
    december.availability["ana"] = PersonAvailability(unavailable=["2026-12-06/morning"])
    december.mailed = {GONE_ID: 0, "ana": 0}
    everyone = h.people() + [zora(archived=False)]
    versions.publish(december, everyone, Settings(), today=date(2026, 11, 25))
    november = create_month(catalog, 2026, 11)
    november.assignments.append(Assignment("breakfast", "2026-11-10", 0, person_id=GONE_ID))
    for _ in range(2):  # the second save of each keeps the first as a backup
        store.save_catalog(catalog)
        store.save_month(december)
        store.save_month(november)
    store.save_people(everyone)
    store.save_people(h.people() + [zora(archived=True)])
    transfer.keep_safety_copy(store, "before-import")


def everything(root: Path) -> str:
    """Every file of a data folder as text, the inside of every zip included, without
    the lists of ids deleted for good (people.json's "erased")."""
    def text(raw: bytes) -> str:
        try:
            document = json.loads(raw.decode("utf-8"))
        except ValueError:
            return raw.decode("utf-8", "replace")
        if isinstance(document, dict):
            document.pop("erased", None)
        return json.dumps(document, ensure_ascii=False)

    parts = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                parts += [text(archive.read(name)) for name in archive.namelist()]
        else:
            parts.append(text(path.read_bytes()))
    return "\n".join(parts)


class EraseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        fill(self.store)
        self.app = App(self.store, today=date(2026, 12, 10))

    def test_she_is_gone_from_every_file_and_every_undo_step(self):
        app = self.app
        app.clear(DEC, {"task_id": "lunch", "date": "2026-12-02", "position": 0})  # "… (was Zora Q.)"
        app.clear(DEC, {"task_id": "lunch", "date": "2026-12-09", "position": 0})
        app.undo(DEC, {})                       # one step to undo, one to redo: both hold her
        app.clear(NOV, {"task_id": "breakfast", "date": "2026-11-10", "position": 0})  # November no longer has her, its undo does
        self.assertTrue(all(app.history.stacks(DEC)) and app.history.stacks(NOV)[0])
        text = everything(self.root)
        for trace in TRACES:
            self.assertIn(trace, text)
        self.assertIn(GONE_ID, (self.root / "backups").joinpath(
            next(p.name for p in (self.root / "backups").glob("people.*.json"))).read_text(encoding="utf-8"))

        answer = app.erase_person({"person_id": GONE_ID})

        self.assertNotIn(GONE_ID, [p["id"] for p in answer["people"]])
        self.assertEqual(json.loads((self.root / "people.json").read_text())["erased"], [GONE_ID])  # her id only
        self.assertEqual(Store(self.root).erased(), {GONE_ID})
        text = everything(self.root)
        for trace in TRACES:
            self.assertNotIn(trace, text)
        self.assertTrue(list((self.root / "backups").glob("before-import-*.zip")))  # rewritten, not deleted
        for month_id in (DEC, NOV):
            undo, redo = app.history.stacks(month_id)
            for step in undo + redo:
                self.assertFalse(any(t in json.dumps(unpack(step.snapshot)) + step.label for t in TRACES))
            self.assertEqual((undo, redo), ([], []))
            self.assertEqual(app.history.note(month_id), ERASED_NOTE)
        self.assertNotIn(GONE_ID, [r.person_id for r in app.catalog.regulars])
        self.assertIn("ana", [r.person_id for r in app.catalog.regulars])

    def test_her_past_shifts_stay_as_former_resident_and_count_for_nobody(self):
        app = self.app
        before = Schedule(app.month(DEC), app.people, app.settings)
        others = {p.id: before.hours(p.id) for p in app.people if p.id != GONE_ID}
        self.assertEqual(versions.changes(app.month(DEC), app.people, app.settings), [])

        app.erase_person({"person_id": GONE_ID})

        december = app.store.load_month(DEC)
        former = [a for a in december.assignments if a.guest == erasure.FORMER]
        self.assertEqual(sorted(a.date for a in former), ["2026-12-02", "2026-12-09"])
        for place in former:
            self.assertEqual((place.person_id, place.guest_kind, place.note, place.forced_reason), ("", "", "", None))
        self.assertNotIn(GONE_ID, december.availability)
        self.assertIn("ana", december.availability)  # the others' replies stay
        self.assertEqual(december.mailed, {"ana": 0})
        after = Schedule(app.month(DEC), app.people, app.settings)
        self.assertEqual({p.id: after.hours(p.id) for p in app.people}, others)
        self.assertEqual(after.hours(GONE_ID), 0)
        # The version handed out says "Former resident" where it showed her, with or without the
        # note, and the deletion marks nothing as changed (no ●).
        places = december.versions[0].places
        self.assertEqual(places["lunch|2026-12-02|0"], erasure.FORMER)
        self.assertEqual(places["lunch|2026-12-09|0"], erasure.FORMER)
        self.assertEqual(places["lunch|2026-12-03|0"], "Ana B.")
        self.assertEqual(versions.changes(app.month(DEC), app.people, app.settings), [])
        app.month_view(DEC)  # the screen still draws the month
        self.assertEqual([a.person_id for a in app.store.load_month(NOV).assignments if a.date == "2026-11-10"], [""])

    def test_only_someone_removed_from_the_list(self):
        files = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaisesRegex(ApiError, "Remove Ana B. from the list first"):
            self.app.erase_person({"person_id": "ana"})
        with self.assertRaises(ApiError):
            self.app.erase_person({"person_id": "nobody"})
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, files)
        self.assertEqual(len(self.app.people), 5)


class OlderCopyTest(unittest.TestCase):
    def test_a_copy_made_before_she_was_deleted_never_brings_her_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            fill(store)
            app = App(store, today=date(2026, 12, 10))
            older = transfer.export_bytes(store)  # a backup copy saved on a USB stick, with Zora
            app.erase_person({"person_id": GONE_ID})
            app.import_apply({"file": base64.b64encode(older).decode("ascii")})
            self.assertNotIn(GONE_ID, [p.id for p in app.people])
            self.assertEqual(store.erased(), {GONE_ID})
            self.assertEqual(app.month(DEC).find_assignment("lunch", "2026-12-02", 0).guest, erasure.FORMER)
            text = everything(Path(tmp))
            for trace in TRACES:
                self.assertNotIn(trace, text)


class DocumentsTest(unittest.TestCase):
    def test_a_stored_month_is_scrubbed_as_the_records_are(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            fill(store)
            month = store.load_month(DEC)
            document = month.to_dict()
            people = store.load_people()
            today = date(2026, 12, 5)  # her shift of the 2nd is past, that of the 9th still to come
            erasure.erase(people, store.load_catalog(), [month], {GONE_ID}, today)
            kept = {p.name for p in people}
            self.assertTrue(erasure.scrub_document(f"months/{DEC}.json", document, {GONE_ID}, {GONE_NAME}, today, kept))
            self.assertEqual(Month.from_dict(document).to_dict(), month.to_dict())
            self.assertFalse(erasure.scrub_document(f"months/{DEC}.json", document, {GONE_ID}, {GONE_NAME}, today, kept))

    def test_a_shift_still_to_come_becomes_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            fill(store)
            month, people = store.load_month(DEC), store.load_people()
            erasure.erase(people, store.load_catalog(), [month], {GONE_ID}, date(2026, 12, 5))
            self.assertEqual(month.find_assignment("lunch", "2026-12-02", 0).guest, erasure.FORMER)
            self.assertIsNone(month.find_assignment("lunch", "2026-12-09", 0))  # nobody will come
            self.assertEqual(month.find_assignment("lunch", "2026-12-03", 0).person_id, "ana")

    def test_a_name_she_had_before_is_recognised_where_she_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            fill(store)
            month, people = store.load_month(DEC), store.load_people()
            key = "lunch|2026-12-02|0"
            month.versions[-1].places[key] = "Zora Qa."  # handed out before she was renamed
            erasure.erase(people, store.load_catalog(), [month], {GONE_ID}, date(2026, 12, 20))
            self.assertEqual(month.versions[-1].places[key], erasure.FORMER)
            self.assertNotIn("Zora", json.dumps(month.to_dict()))
            # Ana's place keeps Ana's name: she is still on the list.
            self.assertEqual(month.versions[-1].places["lunch|2026-12-03|0"].split(" (")[0], "Ana B.")

    def test_labels(self):
        self.assertTrue(erasure.shows("Zora Q.", {"Zora Q."}))
        self.assertTrue(erasure.shows("Zora Q. (arrives at 10)", {"Zora Q."}))
        self.assertFalse(erasure.shows("Zora Qu.", {"Zora Q."}))
        self.assertFalse(erasure.shows("", {"Zora Q."}))


class OtherComputersTest(unittest.TestCase):
    """Deleted on one computer: the other deletes her from its own backups and safety
    copies when it takes the new list by itself, never after a choice between versions."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        shared = base / "shared"
        shared.mkdir()
        self.store_a, self.store_b = Store(base / "a"), Store(base / "b")
        fill(self.store_a)
        self.store_b.root.mkdir()
        self.a, self.b = App(self.store_a, today=date(2026, 12, 10)), App(self.store_b, today=date(2026, 12, 10))
        code = self.a.sync_setup({"action": "start", "name": "Office", "place": str(shared)})["code"]
        self.b.sync_setup({"action": "join", "name": "Front desk", "place": str(shared), "code": code})
        self.assertEqual(len(self.b.people), 5)
        # B's own copies with her: a backup of each file, and a safety copy.
        self.store_b.save_people(self.store_b.load_people())
        self.store_b.save_catalog(self.store_b.load_catalog())
        self.store_b.save_month(self.store_b.load_month(DEC))
        transfer.keep_safety_copy(self.store_b, "before-sync")
        self.assertIn(GONE_ID, everything(self.store_b.root / "backups"))

    def test_taken_by_itself_her_copies_go_here_too(self):
        self.a.erase_person({"person_id": GONE_ID})
        self.b.sync.exchange()
        self.b.sync_auto()
        self.assertNotIn(GONE_ID, [p.id for p in self.b.people])
        self.assertEqual(self.b.month(DEC).find_assignment("lunch", "2026-12-02", 0).guest, erasure.FORMER)
        text = everything(self.store_b.root)
        for trace in TRACES:
            self.assertNotIn(trace, text)

    def test_someone_merely_absent_from_a_list_taken_is_not_deleted_from_the_copies(self):
        # An older copy put back on the other computer, or a list cut short: not a deletion.
        self.store_a.save_people([p for p in self.store_a.load_people() if p.id != GONE_ID])
        self.a.sync.publish(force=True)
        self.b.sync.exchange()
        self.b.sync_auto()
        self.assertNotIn(GONE_ID, [p.id for p in self.b.people])  # the list was taken…
        self.assertEqual(self.store_b.erased(), set())
        backups = everything(self.store_b.root / "backups")
        for trace in (GONE_ID, GONE_NAME):
            self.assertIn(trace, backups)  # …and the copies to go back to are untouched

    def test_kept_by_a_choice_elsewhere_she_is_deleted_again(self):
        self.b.save_person({"person": {"id": "ben", "first_name": "Ben", "last_name": "Cole", "note": "Front desk"}})
        self.b.sync.publish()
        self.a.erase_person({"person_id": GONE_ID})
        self.b.sync.exchange()
        preview = self.b.sync_preview({})
        self.b.sync_apply({"plan": preview["plan"], "choices": {"people.json": "mine"}})  # B keeps its list, Zora in it
        self.assertIn(GONE_ID, [p.id for p in self.b.people])
        self.b.sync.publish(force=True)
        self.a.sync.exchange()
        self.a.sync_auto()  # A takes B's list (newer, no choice): Zora is back in it, so A deletes her again
        self.assertNotIn(GONE_ID, [p.id for p in self.a.people])
        self.assertEqual(self.store_a.erased(), {GONE_ID})
        self.assertIn("Ben", [p.first_name for p in self.a.people])  # B's change is kept
        self.a.sync.publish(force=True)
        self.b.sync.exchange()
        self.b.sync_auto()
        self.assertNotIn(GONE_ID, [p.id for p in self.b.people])
        text = everything(self.store_b.root)
        for trace in TRACES:
            self.assertNotIn(trace, text)

    def test_a_choice_between_versions_deletes_nothing(self):
        self.b.save_person({"person": {"id": "ben", "first_name": "Ben", "last_name": "Cole", "note": "Front desk"}})
        self.b.sync.publish()
        self.a.erase_person({"person_id": GONE_ID})
        self.b.sync.exchange()
        preview = self.b.sync_preview({})
        self.assertEqual({i["unit"] for i in preview["items"] if i["state"] == "both"}, {"people.json"})
        self.b.sync_apply({"plan": preview["plan"], "choices": {"people.json": "theirs"}})
        self.assertNotIn(GONE_ID, [p.id for p in self.b.people])  # the list chosen has no Zora…
        self.assertIn(GONE_ID, everything(self.store_b.root / "backups"))  # …but nothing was scrubbed by itself


if __name__ == "__main__":
    unittest.main()
