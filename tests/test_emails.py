import json
import tempfile
import unittest
from pathlib import Path

from rotaplanner import availability, editing, emails, people_import
from rotaplanner.app import App
from rotaplanner.store import Store

from . import helpers as h

SALT = bytes(16)
ANA = "ana.berg@example.org"
BEN = "ben.cole@example.org"


def replies(*rows):
    header = "Timestamp\tEmail address\tName\tMorning\tAfternoon\tEvening\tComment"
    return "\n".join([header, *["\t".join(r) for r in rows]])


class FingerprintTest(unittest.TestCase):
    def test_one_way_and_stable(self):
        fp = emails.fingerprint("  Ana.Berg@Example.org ", SALT)
        self.assertEqual(fp, emails.fingerprint(ANA, SALT))
        self.assertTrue(emails.valid(fp))
        self.assertNotIn("ana", fp)
        self.assertNotEqual(fp, emails.fingerprint(ANA, b"\x01" * 16))  # another installation, another fingerprint
        self.assertEqual(emails.fingerprint("not an address", SALT), "")
        self.assertEqual(emails.fingerprint("", SALT), "")
        self.assertFalse(emails.valid("ana@example.org"))

    def test_an_address_belongs_to_one_person(self):
        people = h.people()
        fp = emails.fingerprint(ANA, SALT)
        self.assertTrue(emails.remember(people, "ana", " Ana.Berg@Example.org ", SALT))
        self.assertEqual((people[0].email, people[0].email_fp), (ANA, fp))  # kept as compared, with its fingerprint
        self.assertFalse(emails.remember(people, "ana", ANA, SALT))
        self.assertTrue(emails.remember(people, "ben", ANA, SALT))
        self.assertEqual([p.id for p in people if p.email_fp == fp or p.email == ANA], ["ben"])
        self.assertFalse(emails.remember(people, "ben", "made up", SALT))
        self.assertFalse(emails.remember(people, "nobody", ANA, SALT))
        self.assertFalse(emails.remember(people, "ana", ANA, b""))  # no salt: nothing kept
        self.assertTrue(emails.forget(people[1]))
        self.assertEqual((people[1].email, people[1].email_fp), ("", ""))
        self.assertFalse(emails.forget(people[1]))

    def test_a_fingerprint_only_person_takes_the_address_back(self):
        people = h.people()
        people[0].email_fp = emails.fingerprint(ANA, SALT)  # kept so by an older version
        self.assertTrue(emails.remember_by_default("recognised", people[0]))
        self.assertTrue(emails.remember(people, "ana", ANA, SALT))
        self.assertFalse(emails.remember_by_default("recognised", people[0]))  # now kept: nothing to do
        self.assertTrue(emails.remember_by_default("new", people[1]))
        self.assertFalse(emails.remember_by_default("changed", people[0]))
        self.assertFalse(emails.remember_by_default("other", people[0]))

    def test_public_record_hides_the_fingerprint(self):
        person = h.people()[0]
        person.email_fp = emails.fingerprint(ANA, SALT)
        shown = emails.public(person)
        self.assertNotIn("email_fp", shown)
        self.assertEqual((shown["has_email"], shown["fingerprint_only"], shown["email"]), (False, True, ""))
        person.email = ANA
        shown = emails.public(person)
        self.assertEqual((shown["has_email"], shown["fingerprint_only"], shown["email"]), (True, False, ANA))


class AvailabilityTest(unittest.TestCase):
    def setUp(self):
        self.month = h.month()
        self.people = h.people()
        self.people[0].email_fp = emails.fingerprint(ANA, SALT)

    def test_recognised_by_address_whatever_the_name(self):
        result = availability.preview(self.month, self.people, replies(
            ("1/11", ANA, "Anita", "Tue 1", "", "", ""),
            ("1/11", BEN, "Ben Cole", "", "Wed 2", "", "")), salt=SALT)
        ana, ben = result["rows"]
        self.assertEqual((ana["person_id"], ana["match"], ana["email_owner"]), ("ana", "exact", "ana"))
        self.assertEqual((ben["person_id"], ben["match"], ben["email_owner"]), ("ben", "exact", None))
        self.assertEqual((ana["email"], ben["email"]), (ANA, BEN))  # shown, to keep it if the coordinator says so
        self.assertNotIn("email_fp", json.dumps(result))  # never a fingerprint

    def test_what_to_remember_is_decided_here(self):
        self.people[1].email_fp = emails.fingerprint("old@example.org", SALT)
        rows = availability.preview(self.month, self.people, replies(
            ("1/11", ANA, "Ana Berg", "Tue 1", "", "", ""),
            ("1/11", BEN, "Ben Cole", "", "", "", ""),
            ("1/11", "cleo@example.org", "Cleo Dane", "", "", "", "")), salt=SALT)["rows"]
        # Ana was known by a fingerprint only: recognised, and her address kept.
        self.assertEqual([(r["email_status"], r["remember_email"]) for r in rows],
                         [("recognised", True), ("changed", False), ("new", True)])
        self.people[0].email = ANA  # once kept, recognised with nothing to do
        rows = availability.preview(self.month, self.people, replies(("1/11", ANA, "Ana Berg", "Tue 1", "", "", "")), salt=SALT)["rows"]
        self.assertEqual((rows[0]["email_status"], rows[0]["remember_email"]), ("recognised", False))

    def test_address_and_name_disagree(self):
        result = availability.preview(self.month, self.people, replies(("1/11", ANA, "Ben Cole", "Tue 1", "", "", "")), salt=SALT)
        row = result["rows"][0]
        self.assertEqual((row["match"], row["suggestions"]), ("close", ["ana", "ben"]))

    def test_reply_with_only_an_address(self):
        text = "Username\tMorning\tAfternoon\tEvening\n" + f"{ANA}\tTue 1\t\t"
        row = availability.preview(self.month, self.people, text, salt=SALT)["rows"][0]
        self.assertEqual((row["person_id"], row["match"]), ("ana", "exact"))

    def test_only_the_last_reply_from_an_address_is_ticked(self):
        result = availability.preview(self.month, self.people, replies(
            ("25/11/2026 08:00:03", "cleo@example.org", "Cleo Dane", "Fri 4", "", "", "later"),
            ("20/11/2026 18:02:11", "cleo@example.org", "C. Dane", "Tue 1", "", "", "first"),  # sheet sorted: not by time
            ("21/11/2026 09:15:40", BEN, "Ben Cole", "", "Wed 2", "", "")), salt=SALT)
        rows = result["rows"]
        self.assertEqual([r["replaced"] for r in rows], [False, True, False])
        self.assertEqual([r["repeated"] for r in rows], [True, True, False])
        self.assertEqual(result["repeated"], ["Cleo Dane replied twice: only the one sent 25/11/2026 08:00:03 is ticked."])
        self.assertEqual((result["counts"]["replaced"], result["counts"]["exact"]), (1, 2))

    def test_the_same_person_by_address_or_name(self):
        result = availability.preview(self.month, self.people, replies(
            ("1/11/2026 10:00", ANA, "Ana Berg", "Tue 1", "", "", ""),
            ("2/11/2026 10:00", "other@example.org", "Ana Berg", "Wed 2", "", "", ""),
            ("3/11/2026 10:00", "other@example.org", "Someone", "", "", "", "")), salt=SALT)
        self.assertEqual([r["replaced"] for r in result["rows"]], [True, True, False])
        self.assertEqual(len(result["repeated"]), 1)
        self.assertIn("3 times", result["repeated"][0])

    def test_a_shared_address_keeps_each_persons_reply(self):
        result = availability.preview(self.month, self.people, replies(
            ("1/11/2026 10:00", "home@example.org", "Ben Cole", "Tue 1", "", "", ""),
            ("2/11/2026 10:00", "home@example.org", "Cleo Dane", "Wed 2", "", "", ""),
            ("3/11/2026 10:00", "home@example.org", "Ben Cole", "Thu 3", "", "", "")), salt=SALT)
        self.assertEqual([r["replaced"] for r in result["rows"]], [True, False, False])
        self.assertEqual(result["repeated"], ["Ben Cole and Cleo Dane replied from the same address:"
                                              " each one's last reply is ticked, check them."])

    def test_when_sent(self):
        read = availability.read_sent
        self.assertEqual(read("2026-11-25 08:00:03"), ("exact", (2026, 11, 25, 8, 0, 3)))
        self.assertEqual(read("11/25/2026 8:00:03 PM"), ("a/b", (11, 25, 2026, 20, 0, 3)))
        self.assertEqual(read("46351.5")[1][:4], (2026, 11, 25, 12))  # an Excel number
        self.assertEqual(availability.shown_sent("46351.5"), "2026-11-25 12:00")
        self.assertIsNone(read("yesterday"))
        stamps = [read("3/11/2026 10:00"), read("11/3/2026 10:00")]
        self.assertIsNone(availability._day_first(stamps))  # either way round: the table's order decides
        self.assertEqual(availability.latest([0, 1], stamps, None), 1)
        self.assertEqual(availability.latest([0, 1], [read("5/11/2026 10:00"), read("5/11/2026 09:00")], None), 0)
        self.assertTrue(availability._day_first([read("25/11/2026"), read("3/11/2026")]))
        self.assertFalse(availability._day_first([read("11/25/2026"), read("11/3/2026")]))
        self.assertEqual(availability.latest([0, 1], [None, read("1/1/2020")], True), 1)

    def test_without_an_address_column_as_before(self):
        text = "Name\tMorning\tAfternoon\tEvening\nAna Berg\tTue 1\t\t"
        row = availability.preview(self.month, self.people, text, salt=SALT)["rows"][0]
        self.assertEqual((row["person_id"], row["email"]), ("ana", ""))


class SaltTest(unittest.TestCase):
    def test_salt_is_on_disk_at_once_and_never_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.save_people(h.people())
            salt = store.email_salt()
            self.assertEqual(json.loads((Path(tmp) / "people.json").read_text())["email_salt"], salt.hex())
            Store(Path(tmp)).save_people(h.people())  # a store that never loaded the people
            self.assertEqual(Store(Path(tmp)).email_salt(), salt)


class PeopleImportTest(unittest.TestCase):
    def test_addresses_are_kept_as_chosen(self):
        people, catalog = h.people(), h.catalog()
        emails.remember(people, "ana", "old@example.org", SALT)
        text = "\n".join(["First name\tLast name\tEmail", f"Ana\tBerg\t{ANA}", f"Ben\tCole\t{BEN}",
                          "Zoe\tNew\tzoe@example.org", "Yan\tNew\tnot-an-address", "Xia\tNew\told@example.org"])
        result = people_import.preview(people, catalog, text, salt=SALT)
        self.assertNotIn("email_fp", json.dumps(result))
        ana, ben, zoe, yan, xia = result["rows"]
        self.assertEqual((ana["status"], ana["email_status"], ana["email"]), ("exists", "changed", ANA))
        self.assertEqual((ben["status"], ben["email_status"], ben["remember_email"]), ("exists", "new", True))
        self.assertEqual((zoe["status"], zoe["email"]), ("new", "zoe@example.org"))
        self.assertEqual((yan["email_invalid"], yan["email"]), (True, ""))
        self.assertEqual(xia["email_owner"], "Ana B.")

        ana["remember_email"], ben["remember_email"] = False, True  # keep Ana's known one, keep Ben's
        added = people_import.apply(people, catalog, [ana, ben, zoe, yan, xia], SALT)
        self.assertEqual(people_import.remember_emails(people, [ana, ben, zoe, yan, xia], SALT), 1)
        self.assertEqual([p.first_name for p in added], ["Zoe", "Yan", "Xia"])
        self.assertEqual(people[0].email, "old@example.org")
        self.assertEqual((people[1].email, people[1].email_fp), (BEN, emails.fingerprint(BEN, SALT)))
        self.assertEqual((added[0].email, added[0].email_fp), ("zoe@example.org", emails.fingerprint("zoe@example.org", SALT)))
        self.assertEqual((added[1].email, added[1].email_fp), ("", ""))
        self.assertEqual(added[2].email, "")  # Ana's address is never taken from her by an import


class PersonCardTest(unittest.TestCase):
    def test_give_replace_and_forget(self):
        people, catalog = h.people(), h.catalog()
        editing.save_person(people, catalog, {"id": "ana", "first_name": "Ana", "last_name": "Berg", "email": " Ana.Berg@Example.org"}, salt=SALT)
        self.assertEqual((people[0].email, people[0].email_fp), (ANA, emails.fingerprint(ANA, SALT)))
        with self.assertRaisesRegex(ValueError, "already known for Ana B."):
            editing.save_person(people, catalog, {"id": "ben", "first_name": "Ben", "last_name": "Cole", "email": ANA}, salt=SALT)
        with self.assertRaisesRegex(ValueError, "does not look right"):
            editing.save_person(people, catalog, {"id": "ben", "first_name": "Ben", "last_name": "Cole", "email": "ben@"}, salt=SALT)
        self.assertEqual((people[1].email, people[1].email_fp), ("", ""))  # nothing changed by the refused saves
        editing.save_person(people, catalog, {"id": "ana", "first_name": "Ana", "last_name": "Berg"}, salt=SALT)
        self.assertEqual(people[0].email, ANA)  # saving without an address keeps the one known
        editing.save_person(people, catalog, {"id": "ana", "first_name": "Ana", "last_name": "Berg", "email": "new@example.org"}, salt=SALT)
        self.assertEqual((people[0].email, people[0].email_fp), ("new@example.org", emails.fingerprint("new@example.org", SALT)))
        editing.save_person(people, catalog, {"id": "ana", "first_name": "Ana", "last_name": "Berg", "forget_email": True}, salt=SALT)
        self.assertEqual((people[0].email, people[0].email_fp), ("", ""))


class WhereAddressesGoTest(unittest.TestCase):
    """End to end through App: addresses are in people.json only, and go when forgotten."""

    def test_kept_with_the_people_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.save_catalog(h.catalog())
            store.save_people(h.people())
            store.save_month(h.month())
            app = App(store)
            app.save_person({"person": {"id": "ana", "first_name": "Ana", "last_name": "Berg", "email": ANA}})
            preview = app.availability_preview("2026-12", {"text": replies(("1/11", BEN, "Ben Cole", "Tue 1", "", "", "Away"))})
            row = preview["rows"][0]
            row["remember_email"] = True
            done = app.availability_apply("2026-12", {"replies": [row]})
            self.assertEqual(done["remembered"], 1)
            self.assertEqual({p.id: p.email for p in app.people if p.email}, {"ana": ANA, "ben": BEN})
            # The screens of the month never carry them; the set-up screens show them, never a fingerprint.
            for answer in (done, app.month_view("2026-12"), app.availability("2026-12")):
                self.assertNotIn("example.org", json.dumps(answer))
            self.assertIn(ANA, json.dumps(app.setup()["people"]))
            self.assertNotIn("email_fp", json.dumps(app.setup()["people"]))
            # On disk: people.json only (and its earlier copies), never a month or its backups.
            for path in Path(tmp).rglob("*"):
                if path.is_file() and not path.name.startswith("people."):
                    self.assertNotIn(b"example.org", path.read_bytes(), path.name)
            self.assertIn(ANA, (Path(tmp) / "people.json").read_text())
            # The salt is kept with the people: a restart recognises the same address.
            again = App(Store(Path(tmp)))
            preview = again.availability_preview("2026-12", {"text": replies(("1/11", ANA, "Someone", "Tue 1", "", "", ""))})
            self.assertEqual(preview["rows"][0]["person_id"], "ana")

    def test_forgotten_also_from_the_copies_kept(self):
        import zipfile

        from rotaplanner import transfer
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.save_catalog(h.catalog())
            store.save_people(h.people())
            store.save_month(h.month())
            app = App(store)
            app.save_person({"person": {"id": "ana", "first_name": "Ana", "last_name": "Berg", "email": ANA}})
            app.save_person({"person": {"id": "ben", "first_name": "Ben", "last_name": "Cole", "email": BEN}})
            transfer.keep_safety_copy(store, "before-import")
            # A backup of people.json made with Ana's address in it (a backup is made at most every ten minutes).
            (store.backups_dir / "people.20260101-000000.json").write_text((Path(tmp) / "people.json").read_text())
            app.save_person({"person": {"id": "ana", "first_name": "Ana", "last_name": "Berg", "forget_email": True}})
            for path in store.backups_dir.iterdir():
                raw = path.read_bytes()
                if path.suffix == ".zip":
                    with zipfile.ZipFile(path) as archive:
                        raw = archive.read("people.json")
                self.assertNotIn(ANA.encode(), raw, path.name)
                self.assertNotIn(emails.fingerprint(ANA, store.email_salt()).encode(), raw, path.name)
                if path.suffix == ".zip" or path.name == "people.20260101-000000.json":
                    self.assertIn(BEN.encode(), raw, path.name)  # only what was forgotten goes
            # Replacing an address forgets the old one too.
            app.save_person({"person": {"id": "ben", "first_name": "Ben", "last_name": "Cole", "email": "ben.new@example.org"}})
            for path in store.backups_dir.glob("people.*.json"):
                self.assertNotIn(BEN.encode(), path.read_bytes(), path.name)
