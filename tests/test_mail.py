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
LIST = "\n".join(["Name\tE-mail", "Ana Berg\tana.berg@example.org", "Ben Cole\tben.cole@example.org",
                  "Cleo Dane\tcleo@example.org", "Someone Else\tsomeone@example.org"])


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

    def rows(self, preview, **changes):
        return [{"row": r["row"], "person_id": changes.get(r["name"], r["person_id"]), "remember": r["remember"]}
                for r in preview["rows"] if r["send"] or r["name"] in changes]

    # -- off by default ---------------------------------------------------------

    def test_off_until_set_up_and_tested(self):
        self.assertEqual(self.app.mail_info()["configured"], False)
        for call in (lambda: self.app.mail_preview("2026-12", {"text": LIST}),
                     lambda: self.app.mail_send("2026-12", {"text": LIST, "rows": [{"row": 1, "person_id": "ana"}]})):
            with self.assertRaisesRegex(ApiError, "not set up"):
                call()
        self.app.mail_save({"account": {"address": SENDER, "password": CODE}})
        self.assertEqual(self.app.mail_info()["configured"], False)  # saved, not yet proved to work
        with self.assertRaisesRegex(ApiError, "not set up"):
            self.app.mail_preview("2026-12", {"text": LIST})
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

    # -- the list -----------------------------------------------------------------

    def test_reading_lists(self):
        entries = mail.read_list("Ana Berg <Ana.Berg@Example.org>\nben.cole@example.org\nnot a line with an address")
        self.assertEqual([(e.name, e.address) for e in entries], [("Ana Berg", "ana.berg@example.org"), ("", "ben.cole@example.org")])
        form = "Timestamp\tEmail address\tFirst name\tLast name\tMorning\n1/11\tana.berg@example.org\tAna\tBerg\tTue 1, Wed 2"
        self.assertEqual([(e.name, e.address) for e in mail.read_list(form)], [("Ana Berg", "ana.berg@example.org")])
        self.assertEqual(mail.mask("ana.berg@example.org"), "an•••@example.org")

    def test_preview_recognises_by_fingerprint_then_name_and_shows_no_address(self):
        self.set_up_account()
        salt = self.app.store.email_salt()
        emails.remember(self.app.people, "ana", "ana.berg@example.org", salt)
        preview = self.app.mail_preview("2026-12", {"text": LIST + "\nAna again\tana.berg@example.org"})
        found = {r["name"]: (r["person_id"], r["match"], r["send"], r["remember"]) for r in preview["rows"]}
        self.assertEqual(found["Ana Berg"], ("ana", "recognised", True, False))
        self.assertEqual(found["Ben Cole"], ("ben", "name", True, True))        # a first address: remembered by default
        self.assertEqual(found["Someone Else"], (None, "unknown", False, False))
        self.assertEqual(found["Ana again"][1:3], ("duplicate", False))
        self.assertNotIn("ana.berg", json.dumps(preview))
        self.assertEqual(preview["rows"][0]["address"], "an•••@example.org")
        self.assertEqual([p["id"] for p in preview["people"]], ["ana", "ben"])  # those with shifts
        self.assertEqual(preview["phase"]["state"], "draft")

    def test_a_known_address_wins_over_a_name(self):
        self.set_up_account()
        salt = self.app.store.email_salt()
        emails.remember(self.app.people, "ana", "ana.berg@example.org", salt)
        rows = self.app.mail_preview("2026-12", {"text": "Ana Berg\tana.old@example.org\nAnita\tana.berg@example.org"})["rows"]
        self.assertEqual([(r["match"], r["send"]) for r in rows], [("duplicate", False), ("recognised", True)])

    def test_the_plan_is_worked_out_here(self):
        chosen = {"rows": [{"row": 1, "person_id": "ana"}, {"row": 3, "person_id": "cleo"}, {"row": 9, "person_id": "ana"}]}
        plan = self.app.mail_plan("2026-12", {**chosen, "who": "all"})
        self.assertEqual((plan["count"], plan["send_to"], plan["missing"], plan["no_shift"]), (1, ["ana"], ["Ben C."], 1))
        self.assertEqual(self.app.mail_plan("2026-12", {**chosen, "who": "changed"})["count"], 0)  # nothing published yet
        self.assertEqual(self.app.mail_plan("2026-12", {"rows": "nonsense", "who": "x"})["count"], 0)

    def test_nothing_is_remembered_if_the_sending_does_not_start(self):
        self.set_up_account()
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        with self.assertRaisesRegex(ApiError, "Nobody to send to"):
            self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": "changed"})
        self.assertFalse(any(p.email_fp for p in self.app.people))

    # -- sending ---------------------------------------------------------------------

    def test_one_message_per_person_with_their_calendar(self):
        self.set_up_account()
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        started = self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": "all"})
        self.assertEqual(started["total"], 2)  # Cleo is in the list but has no shift
        status = wait_done(self.app)
        self.assertEqual((status["sent"], status["failed"], status["problem"]), (2, [], ""))
        by_to = {m["To"].addresses[0].addr_spec: m for m in self.server.sent}
        self.assertEqual(sorted(by_to), ["ana.berg@example.org", "ben.cole@example.org"])
        message = by_to["ana.berg@example.org"]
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
        # Who was e-mailed is remembered (for version 0, a draft); Ben's address kept, since it was his first.
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 0, "ben": 0})
        self.assertEqual(next(p for p in self.app.people if p.id == "ben").email, "ben.cole@example.org")

    def test_addresses_are_kept_with_the_people_only(self):
        self.set_up_account()
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        answers = [preview, self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)}), wait_done(self.app),
                   self.app.mail_info(), self.app.month_view("2026-12")]
        for answer in answers:  # at most masked ("an•••@example.org"), in the check of the list just given
            for whole in ("ana.berg", "ben.cole", "cleo@", "someone@"):
                self.assertNotIn(whole, json.dumps(answer))
        for answer in answers[1:]:
            self.assertNotIn("example.org", json.dumps(answer))
        for path in self.root.rglob("*"):  # those ticked "Remember" are with the people, nowhere else
            if path.is_file() and not path.name.startswith("people."):
                self.assertNotIn(b"example.org", path.read_bytes(), path.name)

    def test_only_changed_and_only_not_yet_emailed(self):
        self.set_up_account()
        month = self.app.month("2026-12")
        versions.publish(month, self.app.people, self.app.settings)
        self.app.store.save_month(month)
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": "all"})
        wait_done(self.app)
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 1, "ben": 1})
        self.server.sent.clear()
        with self.assertRaisesRegex(ApiError, "Nobody to send to"):  # everyone has version 1 already
            self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": "new"})
        self.app.assign("2026-12", {"task_id": "lunch", "date": "2026-12-03", "position": 0, "person_id": "ana"})  # after printing
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.assertEqual({p["id"]: p["changed"] for p in preview["people"]}, {"ana": True, "ben": False})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": "changed"})
        wait_done(self.app)
        self.assertEqual([m["To"].addresses[0].addr_spec for m in self.server.sent], ["ana.berg@example.org"])
        self.assertIn("(changed)", self.server.sent[0].get_body(preferencelist=("plain",)).get_content())
        self.app.undo("2026-12", {})  # undoing the shift does not forget who was e-mailed
        self.assertEqual(self.app.month("2026-12").mailed, {"ana": 1, "ben": 1})

    def test_a_refused_address_does_not_stop_the_others(self):
        self.set_up_account()
        self.server.refuse = {"ana.berg@example.org"}
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)})
        status = wait_done(self.app)
        self.assertEqual(status["sent"], 1)
        self.assertEqual(status["failed"], [{"name": "Ana Berg", "reason": "The address was refused by the mail server."}])
        self.assertEqual(self.app.month("2026-12").mailed, {"ben": 0})

    def test_stop_and_one_sending_at_a_time(self):
        self.set_up_account()
        self.server.hold = threading.Event()
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)})
        with self.assertRaisesRegex(ApiError, "already being sent"):
            self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)})
        with self.assertRaisesRegex(ApiError, "being sent"):
            self.app.mail_remove({})
        self.app.mail_stop({})
        self.server.hold.set()
        status = wait_done(self.app)
        self.assertEqual((status["stopped"], status["sent"]), (True, 1))  # the one under way went; the next did not
        self.assertEqual(len(self.app.month("2026-12").mailed), 1)         # and it is recorded at once, not at the end

    def test_a_lost_password_stops_everything(self):
        self.set_up_account()
        self.server.wrong_password = True
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)})
        status = wait_done(self.app)
        self.assertEqual(status["sent"], 0)
        self.assertIn("refused the app password", status["problem"])

    def test_no_connection_stops_at_once(self):
        self.set_up_account()

        def unreachable(_settings):
            raise OSError("network is unreachable")

        self.app.mail.connect = unreachable
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview)})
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

    def rows(self, preview):
        return [{"row": r["row"], "person_id": r["person_id"], "remember": r["remember"]} for r in preview["rows"] if r["send"]]

    def send(self, who="all"):
        preview = self.app.mail_preview("2026-12", {"text": LIST})
        self.app.mail_send("2026-12", {"text": LIST, "rows": self.rows(preview), "who": who})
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
