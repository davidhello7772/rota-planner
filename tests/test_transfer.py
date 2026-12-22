import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from rotaplanner import transfer
from rotaplanner.app import ApiError, App
from rotaplanner.model import Event, EventType, Month, PersonAvailability
from rotaplanner.store import Store
from rotaplanner.sync import content_hash

from . import helpers as h


class TransferTest(unittest.TestCase):
    """All the data in one file, to carry to another computer, and back."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.here = self.store("here")
        month = h.month()
        month.availability["ana"] = PersonAvailability(unavailable=["2026-12-03/morning"], comment="Doctor on the 3rd")
        self.here.save_month(month)
        self.here.save_month(Month.from_dict({**month.to_dict(), "id": "2027-01", "year": 2027, "month": 1,
                                               "assignments": [], "availability": {}}))

    def tearDown(self):
        self.tmp.cleanup()

    def store(self, name):
        store = Store(Path(self.tmp.name) / name)
        store.save_catalog(h.catalog())
        store.save_people(h.people())
        return store

    def test_round_trip_leaves_comments_out_unless_asked(self):
        data = transfer.export_bytes(self.here)
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        self.assertIn("months/2026-12.json", names)
        self.assertFalse(any(n.startswith("backups") or "token" in n for n in names))
        self.assertNotIn(b"Doctor", b"".join(zipfile.ZipFile(io.BytesIO(data)).read(n) for n in names))

        there = self.store("there")
        info = transfer.summary(there, data)
        self.assertEqual((info["people"], info["months"], info["here"]["months"]), (4, ["2026-12", "2027-01"], []))
        safety = transfer.replace_data(there, data)
        self.assertTrue((there.backups_dir / safety).exists())
        self.assertEqual(there.list_months(), ["2026-12", "2027-01"])
        moved = there.load_month("2026-12")
        self.assertEqual((moved.availability["ana"].unavailable, moved.availability["ana"].comment), (["2026-12-03/morning"], ""))

        with_comments = transfer.export_bytes(self.here, include_comments=True)
        transfer.replace_data(there, with_comments)
        self.assertEqual(there.load_month("2026-12").availability["ana"].comment, "Doctor on the 3rd")

    def test_refuses_what_is_not_an_export(self):
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as archive:
            archive.writestr("rota-planner.json", '{"format": 1}')
            archive.writestr("catalog.json", "{}")
            archive.writestr("people.json", '{"people": []}')
            archive.writestr("../../evil.json", "{}")
        for data in (b"not a zip", bad.getvalue()):
            with self.assertRaises(transfer.TransferError):
                transfer.read_export(data)
        self.assertEqual(self.here.list_months(), ["2026-12", "2027-01"])  # nothing touched

    def test_the_program_reloads_what_was_imported(self):
        app = App(self.store("there"))
        data = transfer.export_bytes(self.here)
        encoded = base64.b64encode(data).decode()
        self.assertEqual(app.import_preview({"file": encoded})["months"], ["2026-12", "2027-01"])
        result = app.import_apply({"file": encoded})
        self.assertEqual([m["id"] for m in result["bootstrap"]["months"]], ["2026-12", "2027-01"])
        with self.assertRaises(ApiError):
            app.import_apply({"file": base64.b64encode(b"nope").decode()})

    def test_a_backup_copy_with_targets_in_hours_a_month(self):
        older = {
            "catalog.json": dict(h.catalog().to_dict(), schema_version=5),
            "people.json": {"schema_version": 5, "people": [
                {"id": "ana", "name": "Ana B.", "skills": ["cook"], "target_hours": 15},
                {"id": "ben", "name": "Ben C.", "skills": ["cook", "guard"], "target_hours": 6}]},
            "settings.json": {"schema_version": 5, "centre_name": "Demo centre", "default_target_hours": 10},
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(transfer.MANIFEST, json.dumps({"format": transfer.FORMAT, "schema_version": 5}))
            for name, document in older.items():
                archive.writestr(name, json.dumps(document))
        data = buffer.getvalue()
        documents = transfer.read_export(data)["documents"]   # accepted
        for name, document in older.items():
            self.assertEqual(content_hash(documents[name]), content_hash(document), name)  # its content as it was
        there = self.store("there")
        transfer.replace_data(there, data)
        self.assertEqual([p.target_hours_per_week for p in there.load_people()], [3.5, 1.5])
        self.assertEqual(there.load_settings().default_target_hours_per_week, 2.25)

    def test_numbers_of_events_for_usual_tasks_pass_and_bad_ones_are_refused(self):
        month = self.here.load_month("2026-12")
        month.events.append(Event("e", "Winter festival", "2026-12-04", "2026-12-06", needs={"lunch": 4, "gone": 0}))
        self.here.save_month(month)
        catalog = h.catalog()
        catalog.event_types.append(EventType("t", "Festival", needs={"supper": 0}))
        self.here.save_catalog(catalog)
        documents = transfer.checked(transfer._documents(self.here))   # a task the month lacks is fine: inert
        self.assertEqual(documents["months/2026-12.json"]["events"][0]["needs"], {"lunch": 4, "gone": 0})
        for bad in ({"lunch": "4"}, {"lunch": -1}, {"lunch": 2.5}, {"lunch": True}, {"lunch": 31}, ["lunch"], None):
            for name, change in (("months/2026-12.json", lambda d: d["events"][0].__setitem__("needs", bad)),
                                 ("catalog.json", lambda d: d["event_types"][0].__setitem__("needs", bad))):
                documents = json.loads(json.dumps(transfer._documents(self.here)))
                change(documents[name])
                with self.assertRaises(transfer.TransferError, msg=f"{name} {bad}"):
                    transfer.checked(documents)

    def test_what_the_set_up_screens_work_out_is_checked_too(self):
        """A file that would break Tasks & Areas or the Skills list is refused, not only one
        that breaks a month's rota."""
        transfer.checked(transfer._documents(self.here))   # as it is: fine

        def typical_task_without_a_number(documents):
            documents["catalog.json"]["tasks"][0]["headcount"] = {"default": None}

        def type_task_without_a_number(documents):
            task = dict(documents["catalog.json"]["tasks"][0], id="type-task", headcount={"default": "x"})
            documents["catalog.json"]["event_types"] = [{"id": "t", "name": "Festival", "tasks": [task]}]

        def month_task_with_a_skill_and_no_name(documents):
            task = documents["months/2026-12.json"]["tasks"][0]
            task["name"], task["skill_id"] = None, documents["catalog.json"]["skills"][0]["id"]

        def type_task_in_an_area_that_is_not_an_id(documents):
            # Only the window "Copy or move tasks" puts a type's tasks in the order of the areas.
            task = dict(documents["catalog.json"]["tasks"][0], id="type-task", area_id=["kitchen"])
            documents["catalog.json"]["event_types"] = [{"id": "t", "name": "Festival", "tasks": [task]}]

        for change in (typical_task_without_a_number, type_task_without_a_number, month_task_with_a_skill_and_no_name,
                       type_task_in_an_area_that_is_not_an_id):
            documents = json.loads(json.dumps(transfer._documents(self.here)))
            change(documents)
            with self.assertRaises(transfer.TransferError, msg=change.__name__):
                transfer.checked(documents)


if __name__ == "__main__":
    unittest.main()
