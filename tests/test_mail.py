import json
import re
import smtplib
import tempfile
import threading
import time
import unittest
from pathlib import Path

from rotaplanner import appscript, emails, mail, transfer
from rotaplanner.app import ApiError, App
from rotaplanner.exporters import versions
from rotaplanner.model import Assignment
from rotaplanner.store import Store

from . import helpers as h
from .appscript_fake import URL as SCRIPT_URL
from .appscript_fake import FakeMailScript

CODE = "abcd efgh ijkl mnop"  # shaped like an app password; invented
SENDER = "rota@centre.example"
ANA, BEN, CLEO = "ana.berg@example.org", "ben.cole@example.org", "cleo@example.org"
LIST = "\n".join(["Name\tE-mail", f"Ana Berg\t{ANA}", f"Ben Cole\t{BEN}",
                  f"Cleo Dane\t{CLEO}", "Someone Else\tsomeone@example.org"])


class PretendServer:
    """Stands for the mail server: records what would be sent. No network."""

    def __init__(self):
        self.sent, self.logins, self.refuse, self.wrong_password, self.hold = [], [], set(), False, None

    def connect(self, settings):
        if self.wrong_password:
            raise smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted")
        self.logins.append((settings["address"], settings["password"], settings["host"], settings["port"], settings["security"]))
        return self

    def send_message(self, message):
        if self.hold is not None:
            self.hold.wait(5)
        to = message["To"].addresses[0].addr_spec
        if to in self.refuse:
            raise smtplib.SMTPRecipientsRefused({to: (550, b"No such user")})
        self.sent.append(message)

    def quit(self):
        pass


def wait_done(app, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        status = app.mail_status()
        if status["done"]:
            return status
        time.sleep(0.01)
    raise AssertionError("the sending did not finish")


class MailTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        store = Store(self.root)
        store.save_catalog(h.catalog())
        store.save_people(h.people())
        month = h.month()
        month.assignments = [Assignment("lunch", "2026-12-01", 0, person_id="ana"),
                             Assignment("supper", "2026-12-02", 0, person_id="ana"),
                             Assignment("night", "2026-12-01", 0, person_id="ben")]
        store.save_month(month)
        self.app = App(store)
        self.server = PretendServer()
        self.app.mail.connect = self.server.connect
        self.app.mail.pause = 0

    def tearDown(self):
        self.tmp.cleanup()

    def set_up_account(self):
        self.app.mail_save({"account": {"address": SENDER, "name": "Rota – Demo", "password": CODE}})
        self.app.mail_test({})
        self.server.sent.clear()

    def keep(self, **addresses):
        """Addresses kept with the people, as the coordinator gives them (person id → address)."""
        salt = self.app.store.email_salt()
        for person_id, address in addresses.items():
            emails.remember(self.app.people, person_id, address, salt)

    def everyone(self):
        self.keep(ana=ANA, ben=BEN, cleo=CLEO)

    def to(self):
        return [m["To"].addresses[0].addr_spec for m in self.server.sent]

    # -- off by default ---------------------------------------------------------

    def test_off_until_set_up_and_tested(self):
        self.everyone()
        self.assertEqual(self.app.mail_info()["configured"], False)
        for call in (lambda: self.app.mail_send("2026-12", {}),
                     lambda: self.app.mail_one("2026-12", {"person_id": "ana"})):
            with self.assertRaisesRegex(ApiError, "not set up"):
                call()
        self.app.mail_save({"account": {"address": SENDER, "password": CODE}})
        self.assertEqual(self.app.mail_info()["configured"], False)  # saved, not yet proved to work
        with self.assertRaisesRegex(ApiError, "not set up"):
            self.app.mail_send("2026-12", {})
        self.assertEqual(self.server.logins, [])  # and nothing ever connected
        self.assertFalse(self.server.sent)

    def test_account_file_is_private_local_and_never_shown(self):
        self.set_up_account()
        info = self.app.mail_info()
        self.assertEqual((info["configured"], info["address"], info["has_password"]), (True, SENDER, True))
        self.assertNotIn("abcd", json.dumps(info))
        self.assertEqual(self.server.logins[0], (SENDER, "abcdefghijklmnop", "smtp.gmail.com", 587, "starttls"))
        path = self.root / mail.FILE_NAME
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertNotIn(b"abcdefgh", transfer.export_bytes(self.app.store))  # not in a backup copy
        self.assertNotIn(mail.FILE_NAME, transfer.TOP_LEVEL)                  # so not in the sync file either
        # Changing the account needs a new test; keeping it does not.
        self.app.mail_save({"account": {"address": SENDER, "name": "Other name", "password": ""}})
        self.assertTrue(self.app.mail_info()["configured"])
        with self.assertRaisesRegex(ApiError, "again"):  # the code kept is never sent to another account or server
            self.app.mail_save({"account": {"address": "other@centre.example", "password": ""}})
        with self.assertRaisesRegex(ApiError, "again"):
            self.app.mail_save({"account": {"address": SENDER, "password": "", "host": "mail.elsewhere.example"}})
        self.app.mail_save({"account": {"address": "other@centre.example", "password": CODE}})
        self.assertFalse(self.app.mail_info()["configured"])
        self.app.mail_remove({})
        self.assertFalse(path.exists())
        self.assertEqual(self.app.mail_info()["has_password"], False)

    def test_wrong_app_password_is_explained(self):
        self.app.mail_save({"account": {"address": SENDER, "password": CODE}})
        self.server.wrong_password = True
        with self.assertRaisesRegex(ApiError, "refused the app password"):
            self.app.mail_test({})
        self.assertFalse(self.app.mail_info()["configured"])
        for bad in ({"address": "not an address", "password": CODE}, {"address": SENDER, "password": ""},
                    {"address": SENDER, "password": CODE, "host": "bad host!"}, {"address": SENDER, "password": CODE, "port": "x"}):
            fresh = mail.Mail(Path(self.tmp.name) / "elsewhere")
            with self.assertRaises(mail.MailError):
                fresh.save(bad)

    # -- addresses from a list ------------------------------------------------------

    def test_reading_lists(self):
        entries = mail.read_list("Ana Berg <Ana.Berg@Example.org>\nben.cole@example.org\nnot a line with an address")
        self.assertEqual([(e.name, e.address) for e in entries], [("Ana Berg", ANA), ("", BEN)])
        form = "Timestamp\tEmail address\tFirst name\tLast name\tMorning\n1/11\tana.berg@example.org\tAna\tBerg\tTue 1, Wed 2"
        self.assertEqual([(e.name, e.address) for e in mail.read_list(form)], [("Ana Berg", ANA)])

    def test_a_list_adds_addresses(self):
        preview = self.app.emails_preview({"text": LIST + "\nAna again\tana.berg@example.org"})
        found = {r["name"]: (r["person_id"], r["match"], r["keep"], r["address"]) for r in preview["rows"]}
        self.assertEqual(found["Ana Berg"], ("ana", "name", True, ANA))  # a first address: kept by default
        self.assertEqual(found["Someone Else"], (None, "unknown", False, "someone@example.org"))
        self.assertEqual(found["Ana again"][1:3], ("unknown", False))  # a name that is nobody's: to choose by hand
        self.assertIn("ana", [p["id"] for p in preview["everyone"]])
        rows = [{"row": r["row"], "person_id": r["person_id"]} for r in preview["rows"] if r["keep"]]
        done = self.app.emails_save({"text": LIST, "rows": rows + [{"row": 99, "person_id": "dov"}, {"row": 4, "person_id": "nobody"}]})
        self.assertEqual(done["kept"], 3)  # Ana, Ben, Cleo; a row not in the list or an unknown person: nothing
        self.assertEqual({p.id: p.email for p in self.app.people if p.email}, {"ana": ANA, "ben": BEN, "cleo": CLEO})
        self.assertIn(ANA, json.dumps(done["people"]))  # the People screen shows them at once
        # Given again: recognised, nothing to keep. A different one for Ben: his choice to make.
        again = self.app.emails_preview({"text": "Ana Berg\tana.berg@example.org\nBen Cole\tben.new@example.org"})["rows"]
        self.assertEqual([(r["match"], r["email_status"], r["keep"]) for r in again],
                         [("recognised", "recognised", False), ("name", "changed", False)])

    def test_a_known_address_wins_over_a_name(self):
        salt = self.app.store.email_salt()
        self.app.people[0].email_fp = emails.fingerprint(ANA, salt)  # known by a fingerprint only (an older version)
        rows = self.app.emails_preview({"text": "Ana Berg\tana.old@example.org\nAnita\tana.berg@example.org"})["rows"]
        self.assertEqual([(r["match"], r["keep"]) for r in rows], [("duplicate", False), ("recognised", True)])

    # -- who gets a message ------------------------------------------------------------

    def test_the_plan_is_worked_out_here(self):
        self.keep(ana=ANA, cleo=CLEO)
        plan = self.app.mail_plan("2026-12", {"who": "all"})
        self.assertEqual((plan["count"], plan["send_to"], plan["without_address"], plan["concerned"]), (1, ["ana"], ["Ben C."], 2))
        self.assertEqual(plan["phase"]["state"], "draft")
        self.assertEqual(self.app.mail_plan("2026-12", {"who": "changed"})["count"], 0)  # nothing published yet
        self.assertEqual(self.app.mail_plan("2026-12", {"who": "x"})["count"], 1)  # anything else: everyone
        self.assertNotIn("example.org", json.dumps(plan))

    def test_nobody_to_send_to(self):
        self.set_up_account()
        with self.assertRaisesRegex(ApiError, "Nobody to send to"):
            self.app.mail_send("2026-12", {"who": "all"})  # no address kept
        self.everyone()
        with self.assertRaisesRegex(ApiError, "Nobody to send to"):
            self.app.mail_send("2026-12", {"who": "changed"})

    # -- sending ---------------------------------------------------------------------

    def test_one_message_per_person_with_their_calendar(self):
        self.set_up_account()
        self.everyone()
        started = self.app.mail_send("2026-12", {"who": "all"})
        self.assertEqual(started["total"], 2)  # Cleo has an address but no shift
        status = wait_done(self.app)
        self.assertEqual((status["sent"], status["failed"], status["problem"]), (2, [], ""))
        by_to = {m["To"].addresses[0].addr_spec: m for m in self.server.sent}
        self.assertEqual(sorted(by_to), [ANA, BEN])
        message = by_to[ANA]
        self.assertEqual(len(message["To"].addresses), 1)
        self.assertEqual(message["Subject"], "Your shifts for December 2026")
        self.assertEqual(str(message["From"]), f"Rota – Demo <{SENDER}>")
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("Hello Ana,", body)
        self.assertIn("Lunch cook", body)
        self.assertNotIn("Night guard", body)  # Ben's shift is not in Ana's message
        attachment = next(message.iter_attachments())
        self.assertEqual((attachment.get_content_type(), attachment.get_filename()), ("text/calendar", "Ana B - rota December 2026.ics"))
        calendar = attachment.get_content()
        calendar = calendar.decode("utf-8") if isinstance(calendar, bytes) else calendar
        self.assertIn("METHOD:PUBLISH", calendar)
        self.assertEqual(calendar.count("BEGIN:VEVENT"), 2)
        # Who was e-mailed is remembered (for version 0, a draft).
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 0, "ben": 0})
        found = {p["id"]: (p["has_email"], p["mailed"]) for p in self.app.messages("2026-12")["people"]}
        self.assertEqual((found["ana"], found["cleo"]), ((True, True), (True, False)))

    def test_the_calendar_file_is_optional(self):
        self.set_up_account()
        self.everyone()
        self.app.mail_send("2026-12", {"who": "all", "calendar": False})
        wait_done(self.app)
        self.assertEqual(sorted(self.to()), [ANA, BEN])
        self.assertEqual([list(m.iter_attachments()) for m in self.server.sent], [[], []])
        bodies = " ".join(m.get_body(preferencelist=("plain",)).get_content() for m in self.server.sent)
        self.assertIn("Lunch cook", bodies)  # the shifts are in the messages all the same

    def test_addresses_never_leave_the_people(self):
        self.set_up_account()
        self.everyone()
        answers = [self.app.mail_plan("2026-12", {}), self.app.mail_send("2026-12", {}), wait_done(self.app),
                   self.app.mail_info(), self.app.month_view("2026-12"), self.app.messages("2026-12")]
        for answer in answers:
            self.assertNotIn("example.org", json.dumps(answer))
        for path in self.root.rglob("*"):  # kept with the people, nowhere else
            if path.is_file() and not path.name.startswith("people."):
                self.assertNotIn(b"example.org", path.read_bytes(), path.name)

    def test_only_changed_and_only_not_yet_emailed(self):
        self.set_up_account()
        self.everyone()
        month = self.app.month("2026-12")
        versions.publish(month, self.app.people, self.app.settings)
        self.app.store.save_month(month)
        self.app.mail_send("2026-12", {"who": "all"})
        wait_done(self.app)
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 1, "ben": 1})
        self.server.sent.clear()
        with self.assertRaisesRegex(ApiError, "Nobody to send to"):  # everyone has version 1 already
            self.app.mail_send("2026-12", {"who": "new"})
        self.app.assign("2026-12", {"task_id": "lunch", "date": "2026-12-03", "position": 0, "person_id": "ana"})  # after printing
        self.assertEqual(self.app.mail_plan("2026-12", {"who": "changed"})["send_to"], ["ana"])
        self.app.mail_send("2026-12", {"who": "changed"})
        wait_done(self.app)
        self.assertEqual(self.to(), [ANA])
        self.assertIn("(changed)", self.server.sent[0].get_body(preferencelist=("plain",)).get_content())
        self.app.undo("2026-12", {})  # undoing the shift does not forget who was e-mailed
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 1, "ben": 1})

    def test_a_refused_address_does_not_stop_the_others(self):
        self.set_up_account()
        self.everyone()
        self.server.refuse = {ANA}
        self.app.mail_send("2026-12", {})
        status = wait_done(self.app)
        self.assertEqual(status["sent"], 1)
        self.assertEqual(status["failed"], [{"name": "Ana Berg", "reason": "The address was refused by the mail server."}])
        self.assertEqual(self.app.month("2026-12").mailed, {"ben": 0})

    def test_stop_and_one_sending_at_a_time(self):
        self.set_up_account()
        self.everyone()
        self.server.hold = threading.Event()
        self.app.mail_send("2026-12", {})
        with self.assertRaisesRegex(ApiError, "already being sent"):
            self.app.mail_send("2026-12", {})
        with self.assertRaisesRegex(ApiError, "already being sent"):
            self.app.mail_one("2026-12", {"person_id": "cleo"})
        with self.assertRaisesRegex(ApiError, "being sent"):
            self.app.mail_remove({})
        self.app.mail_stop({})
        self.server.hold.set()
        status = wait_done(self.app)
        self.assertEqual((status["stopped"], status["sent"]), (True, 1))  # the one under way went; the next did not
        self.assertEqual(len(self.app.month("2026-12").mailed), 1)         # and it is recorded at once, not at the end

    def test_a_lost_password_stops_everything(self):
        self.set_up_account()
        self.everyone()
        self.server.wrong_password = True
        self.app.mail_send("2026-12", {})
        status = wait_done(self.app)
        self.assertEqual(status["sent"], 0)
        self.assertIn("refused the app password", status["problem"])

    def test_no_connection_stops_at_once(self):
        self.set_up_account()
        self.everyone()

        def unreachable(_settings):
            raise OSError("network is unreachable")

        self.app.mail.connect = unreachable
        self.app.mail_send("2026-12", {})
        status = wait_done(self.app)
        self.assertEqual((status["sent"], status["failed"]), (0, []))
        self.assertIn("could not be reached", status["problem"])
        self.assertEqual(self.app.month("2026-12").mailed, {})

    def test_headers_cannot_be_injected(self):
        settings = {"address": SENDER, "name": "Rota"}
        message = mail.Mail.build(settings, "ana@example.org", "Ana\nBcc: x@example.org", "Hello\r\nBcc: y@example.org", "text")
        self.assertNotIn("Bcc", message.keys())
        self.assertEqual(len(message["To"].addresses), 1)
        self.assertNotIn("\n", message["Subject"])

    # -- one person ---------------------------------------------------------------------

    def test_one_person_at_the_address_kept(self):
        self.set_up_account()
        self.everyone()
        self.assertEqual(self.app.personal("2026-12", {"person": "ana"})["email"], ANA)
        started = self.app.mail_one("2026-12", {"person_id": "ana"})
        self.assertEqual((started["total"], started["to"], started["keep"]), (1, ANA, False))
        status = wait_done(self.app)
        self.assertEqual((status["sent"], self.to()), (1, [ANA]))
        self.assertEqual(len(list(self.server.sent[0].iter_attachments())), 1)
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 0})
        self.assertTrue(self.app.personal("2026-12", {"person": "ana"})["mailed"])

    def test_one_person_at_an_address_typed(self):
        self.set_up_account()
        with self.assertRaisesRegex(ApiError, "No e-mail address is known for Cleo D.: type it"):
            self.app.mail_one("2026-12", {"person_id": "cleo"})
        with self.assertRaisesRegex(ApiError, "does not look right"):
            self.app.mail_one("2026-12", {"person_id": "cleo", "address": "cleo@"})
        for nobody in ("nobody", ""):
            with self.assertRaisesRegex(ApiError, "Choose a person"):
                self.app.mail_one("2026-12", {"person_id": nobody, "address": CLEO})
        self.app.mail_one("2026-12", {"person_id": "cleo", "address": " Cleo@Example.org ", "keep": False})
        wait_done(self.app)
        self.assertEqual(self.to(), [CLEO])
        body = self.server.sent[0].get_body(preferencelist=("plain",)).get_content()
        self.assertIn("You have no shift", body)  # written to all the same, with no calendar file
        self.assertEqual(list(self.server.sent[0].iter_attachments()), [])
        self.assertEqual(next(p for p in self.app.people if p.id == "cleo").email, "")  # not kept: not asked
        self.server.sent.clear()
        with self.assertRaisesRegex(ApiError, "Type the address of Ana B."):  # the field emptied: not the one kept
            self.app.mail_one("2026-12", {"person_id": "ana", "address": " "})
        started = self.app.mail_one("2026-12", {"person_id": "ana", "address": ANA, "keep": True, "calendar": False})
        wait_done(self.app)
        self.assertEqual((started["keep"], self.to()), (True, [ANA]))
        self.assertEqual(list(self.server.sent[0].iter_attachments()), [])  # the calendar file left out
        self.assertEqual(next(p for p in self.app.people if p.id == "ana").email, ANA)

    def test_an_address_typed_is_kept_only_once_sent(self):
        self.set_up_account()
        self.keep(ana=ANA)
        self.server.refuse = {"ana.typo@example.org"}
        self.app.mail_one("2026-12", {"person_id": "ana", "address": "ana.typo@example.org", "keep": True})
        self.assertEqual(wait_done(self.app)["sent"], 0)
        self.assertEqual(next(p for p in self.app.people if p.id == "ana").email, ANA)  # the good one stays

    def test_looking_writes_nothing(self):
        people = self.root / "people.json"
        before = people.read_bytes()
        self.app.check_email({"person_id": "ana", "address": ANA})
        self.app.emails_preview({"text": LIST})
        self.assertEqual(people.read_bytes(), before)  # not even the salt: these need no pen

    def test_an_archived_person_is_not_written_to(self):
        self.set_up_account()
        self.everyone()
        next(p for p in self.app.people if p.id == "ana").archived = True
        with self.assertRaisesRegex(ApiError, "Choose a person"):
            self.app.mail_one("2026-12", {"person_id": "ana"})
        self.assertEqual(self.app.mail_plan("2026-12", {})["send_to"], ["ben"])

    def test_what_an_address_typed_is(self):
        self.keep(ana=ANA)
        salt = self.app.store.email_salt()
        check = lambda person, address: self.app.check_email({"person_id": person, "address": address})  # noqa: E731
        self.assertEqual(check("ana", " ANA.berg@example.org"), {"state": "recognised", "keep": False, "owner": None})
        self.assertEqual(check("ana", "ana.new@example.org"), {"state": "changed", "keep": False, "owner": None})
        self.assertEqual(check("ben", ANA), {"state": "other", "keep": False, "owner": "Ana Berg"})
        self.assertEqual(check("cleo", CLEO), {"state": "new", "keep": True, "owner": None})
        self.assertEqual(check("cleo", "cleo@")["state"], "invalid")
        self.assertEqual(check("nobody", CLEO)["state"], "invalid")
        self.app.people[1].email_fp = emails.fingerprint(BEN, salt)  # known by a fingerprint only
        self.assertEqual(check("ben", BEN), {"state": "recognised", "keep": True, "owner": None})


class ScriptMailTest(unittest.TestCase):
    """Sending through the coordinator's own Google script (a pretend one), with no app password."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        store = Store(self.root)
        store.save_catalog(h.catalog())
        store.save_people(h.people())
        month = h.month()
        month.assignments = [Assignment("lunch", "2026-12-01", 0, person_id="ana"),
                             Assignment("supper", "2026-12-02", 0, person_id="ana"),
                             Assignment("night", "2026-12-01", 0, person_id="ben")]
        store.save_month(month)
        self.app = App(store)
        self.google = FakeMailScript(address=SENDER)
        self.addCleanup(self.google.close)
        self.app.mail.script_connect = self.google.connect

    def set_up_script(self):
        """As the coordinator does: copy the script shown, paste it at Google, give its address, test."""
        shown = self.app.mail_script({})
        self.google.key = re.search(r"var KEY = '([0-9a-f]{64})';", shown["script"]).group(1)
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL, "name": "Rota – Demo"}})
        answer = self.app.mail_test({})
        self.google.sent.clear()
        self.google.requests.clear()
        return answer

    def send(self, who="all", calendar=True):
        salt = self.app.store.email_salt()
        for person_id, address in (("ana", ANA), ("ben", BEN), ("cleo", CLEO)):
            emails.remember(self.app.people, person_id, address, salt)
        self.app.mail_send("2026-12", {"who": who, "calendar": calendar})
        return wait_done(self.app)

    def test_set_up_tested_and_never_shown(self):
        shown = self.app.mail_script({})
        self.assertIn('"https://www.googleapis.com/auth/script.send_mail"', shown["manifest"])
        self.assertNotIn("gmail", shown["manifest"].lower())  # it cannot read the mail
        self.assertEqual(self.app.mail_script({}), shown)      # the same script however often it is asked for
        self.assertFalse(self.app.mail_info()["configured"])
        answer = self.set_up_script()
        self.assertEqual((answer["sent_to"], answer["configured"], answer["method"], answer["address"]),
                         (SENDER, True, "script", SENDER))
        self.assertFalse(self.app.mail.pending_path.exists())
        key = self.google.key
        self.assertNotIn(key, json.dumps(self.app.mail_info()))
        path = self.root / mail.FILE_NAME
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertNotIn(key.encode(), transfer.export_bytes(self.app.store))  # not in a backup copy
        self.assertEqual(mail.Mail(self.root).describe()["configured"], True)   # read again as it was kept
        # The same script, another name people see: no new test needed. Another address: tested again.
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL, "name": "Other name"}})
        self.assertTrue(self.app.mail_info()["configured"])
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL.replace("Q", "R"), "name": ""}})
        self.assertFalse(self.app.mail_info()["configured"])
        self.app.mail_remove({})
        self.assertFalse(path.exists())

    def test_what_is_said_when_it_cannot_work(self):
        with self.assertRaisesRegex(ApiError, "Make the script first"):
            self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL}})
        self.app.mail_script({})
        with self.assertRaisesRegex(ApiError, "/exec"):
            self.app.mail_save({"account": {"method": "script", "url": "https://example.org/not/a/script"}})
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL}})
        with self.assertRaisesRegex(ApiError, "another key.*Remove"):  # the script at Google is not the one shown here
            self.app.mail_test({})
        self.google.key = re.search(r"'([0-9a-f]{64})'", self.app.mail_script({})["script"]).group(1)
        self.google.version = 7
        with self.assertRaisesRegex(ApiError, "another version"):
            self.app.mail_test({})
        self.google.version, self.google.mode = 1, "signin"
        with self.assertRaisesRegex(ApiError, "Who has access"):
            self.app.mail_test({})
        self.google.mode, self.google.room = "ok", 0
        with self.assertRaisesRegex(ApiError, "limit"):
            self.app.mail_test({})
        self.assertFalse(self.app.mail_info()["configured"])
        self.assertEqual(self.app.mail_info()["has_password"], True)  # saved: the screen offers "Fix…" and Remove

    def test_one_message_per_person_in_few_calls(self):
        self.set_up_script()
        status = self.send()
        self.assertEqual((status["sent"], status["failed"], status["problem"]), (2, [], ""))
        self.assertEqual(self.google.ops.count("send"), 2)  # the test at set-up, then both people in one call
        by_to = {m["to"]: m for m in self.google.sent}
        self.assertEqual(sorted(by_to), ["ana.berg@example.org", "ben.cole@example.org"])
        message = by_to["ana.berg@example.org"]
        self.assertEqual((message["subject"], self.google.sender), ("Your shifts for December 2026", "Rota – Demo"))
        self.assertIn("Hello Ana,", message["text"])
        self.assertNotIn("Night guard", message["text"])  # Ben's shift is not in Ana's message
        self.assertEqual(message["calendar_name"], "Ana B - rota December 2026.ics")
        self.assertEqual(message["calendar"].count("BEGIN:VEVENT"), 2)
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 0, "ben": 0})
        # The key never travels, and nothing goes anywhere but Google.
        self.assertNotIn(self.google.key.encode(), b"".join(r[3] for r in self.google.requests))
        self.assertEqual(set(self.google.hosts), {"script.google.com", "script.googleusercontent.com"})

    def test_the_calendar_file_is_optional(self):
        self.set_up_script()
        self.assertEqual(self.send(calendar=False)["sent"], 2)
        self.assertEqual([m["calendar"] for m in self.google.sent], ["", ""])

    def test_addresses_are_kept_with_the_people_only(self):
        self.set_up_script()
        status = self.send()
        for answer in (status, self.app.mail_info(), self.app.month_view("2026-12")):
            self.assertNotIn("example.org", json.dumps(answer))
        for path in self.root.rglob("*"):
            if path.is_file() and not path.name.startswith("people."):
                self.assertNotIn(b"example.org", path.read_bytes(), path.name)

    def test_a_refused_address_does_not_stop_the_others(self):
        self.set_up_script()
        self.google.refuse.add("ana.berg@example.org")
        status = self.send()
        self.assertEqual((status["sent"], [f["name"] for f in status["failed"]], status["problem"]), (1, ["Ana Berg"], ""))
        self.assertEqual(self.app.month("2026-12").mailed, {"ben": 0})

    def test_the_days_limit_stops_and_says_so(self):
        self.set_up_script()
        self.google.room = 1
        status = self.send()
        self.assertEqual(status["sent"], 1)
        self.assertEqual(len(status["failed"]), 1)
        self.assertIn("limit", status["problem"])
        self.assertEqual(len(self.app.month("2026-12").mailed), 1)  # the other can be written to tomorrow

    def test_a_script_that_no_longer_answers_stops_everything(self):
        self.set_up_script()
        self.google.key = "ef" * 32  # another script was pasted over it
        status = self.send()
        self.assertEqual(status["sent"], 0)
        self.assertIn("another key", status["problem"])
        self.assertEqual(self.app.month("2026-12").mailed, {})

    def test_an_answer_lost_on_the_way_sends_nobody_twice(self):
        self.set_up_script()
        self.google.lose = 1
        status = self.send()
        self.assertEqual((status["sent"], status["failed"], status["problem"]), (2, [], ""))
        self.assertEqual(sorted(m["to"] for m in self.google.sent), ["ana.berg@example.org", "ben.cole@example.org"])
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 0, "ben": 0})

    def test_a_set_up_that_works_keeps_its_key(self):
        """Made on a computer alone; several computers are set up later: saving the window
        again (another name people see) must not ask for the script to be pasted again."""
        self.set_up_script()
        self.app.sync._key = b"k" * 32
        self.assertIn(self.google.key, self.app.mail_script({})["script"])  # the script shown is still this one
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL, "name": "Another name"}})
        self.assertTrue(self.app.mail_info()["configured"])
        self.assertEqual(self.send()["sent"], 2)
        # Removed and set up again, it takes the key every computer works out.
        self.app.mail_remove({})
        self.assertIn(appscript.derived_key(b"k" * 32, b"mail link"), self.app.mail_script({})["script"])

    def test_with_several_computers_one_script_serves_them_all(self):
        """The key then comes from the sync key: another computer only needs the script's address."""
        self.app.sync._key = b"k" * 32  # as once several computers are set up
        shown = self.app.mail_script({})
        key = re.search(r"var KEY = '([0-9a-f]{64})';", shown["script"]).group(1)
        self.assertEqual(key, appscript.derived_key(b"k" * 32, b"mail link"))
        self.assertFalse(self.app.mail.pending_path.exists())  # nothing made here: every computer works it out
        self.google.key = key
        self.app.mail_save({"account": {"method": "script", "url": SCRIPT_URL}})
        self.assertEqual(self.app.mail_test({})["sent_to"], SENDER)

    def test_the_mail_server_way_still_works_after_the_script(self):
        self.set_up_script()
        server = PretendServer()
        self.app.mail.connect = server.connect
        self.app.mail_save({"account": {"address": SENDER, "name": "Rota – Demo", "password": CODE}})
        self.assertEqual(self.app.mail_info()["method"], "smtp")
        self.assertFalse(self.app.mail_info()["configured"])  # another way of sending: tested again
        self.app.mail_test({})
        self.assertTrue(self.app.mail_info()["configured"])
        self.assertEqual(len(server.sent), 1)


if __name__ == "__main__":
    unittest.main()
