"""The coordinator's own Google script: its address, its key, signed requests,
and the one redirection that is followed (a pretend Google, on this computer)."""

import base64
import json
import secrets
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from rotaplanner import appscript
from rotaplanner.appscript import Script, ScriptError

from .appscript_fake import KEY, URL, FakeScript


class AddressTest(unittest.TestCase):
    def test_addresses(self):
        self.assertEqual(appscript.check_url(f"  {URL}  "), URL)
        workspace = "https://script.google.com/a/macros/example.org/s/" + "A" * 40 + "/exec"
        self.assertEqual(appscript.check_url(workspace), workspace)
        self.assertEqual(appscript.check_url(URL + "?x=1"), URL)
        for bad in ("", "script.google.com/macros/s/" + "A" * 40 + "/exec", URL.replace("https", "http"),
                    workspace.replace("example.org", ".."), workspace.replace("example.org", "example"),
                    URL.replace("script.google.com", "script.google.com.example.org"),
                    URL.replace("script.google.com", "script.google.com:8443"),
                    URL.replace("https://", "https://me:pw@"), URL.replace("/exec", "/dev"),
                    "https://script.google.com/macros/s/short/exec", "https://example.org/macros/s/" + "A" * 40 + "/exec"):
            with self.assertRaises(ScriptError, msg=bad):
                appscript.check_url(bad)


class ScriptTextTest(unittest.TestCase):
    def test_the_key_is_filled_in(self):
        key = appscript.new_key()
        text = appscript.script_text("drive", key)
        self.assertIn(f"var KEY = '{key}';", text)
        self.assertNotIn(f"var KEY = '{appscript.PLACEHOLDER}'", text)
        self.assertIn("'__ROTA_PLANNER' + '_KEY__'", text)  # the script as published never answers
        with self.assertRaises(ValueError):
            appscript.script_text("drive", "not a key")

    def test_only_the_access_it_needs(self):
        manifest = json.loads(appscript.manifest_text("drive"))
        # Drive: only the files the script created (never the whole Drive, ".../auth/drive").
        self.assertIn("https://www.googleapis.com/auth/drive.file", manifest["oauthScopes"])
        self.assertNotIn("https://www.googleapis.com/auth/drive", manifest["oauthScopes"])
        # ...and, to read those files back, to connect to Google Drive itself: nothing else.
        self.assertEqual(sorted(manifest["oauthScopes"]), ["https://www.googleapis.com/auth/drive.file",
                                                           "https://www.googleapis.com/auth/script.external_request"])
        self.assertEqual(manifest["dependencies"]["enabledAdvancedServices"][0]["userSymbol"], "Drive")
        self.assertEqual(manifest["webapp"], {"executeAs": "USER_DEPLOYING", "access": "ANYONE_ANONYMOUS"})
        self.assertEqual(manifest["exceptionLogging"], "NONE")
        # The script that sends: to send as the account and know its address. Never to read the mail.
        sending = json.loads(appscript.manifest_text("mail"))
        self.assertEqual(sorted(sending["oauthScopes"]), ["https://www.googleapis.com/auth/script.send_mail",
                                                          "https://www.googleapis.com/auth/userinfo.email"])
        self.assertEqual(sending["exceptionLogging"], "NONE")
        self.assertIn(f"var KEY = '{KEY}';", appscript.script_text("mail", KEY))

    def test_a_derived_key_is_a_key(self):
        derived = appscript.derived_key(b"x" * 32, b"drive link")
        self.assertRegex(derived, appscript.KEY_FORMAT)
        self.assertNotEqual(derived, appscript.derived_key(b"x" * 32, b"mail link"))


class CallTest(unittest.TestCase):
    def setUp(self):
        self.google = FakeScript()
        self.addCleanup(self.google.close)
        self.script = Script(URL, KEY, connect=self.google.connect, timeout=3)

    def kind(self, gesture):
        with self.assertRaises(ScriptError) as caught:
            gesture()
        return caught.exception.kind

    def test_a_signed_call_through_googles_redirection(self):
        answer = self.script.call("hello")
        self.assertEqual(answer["version"], 2)
        self.assertEqual(self.google.hosts, ["script.google.com", "script.googleusercontent.com"])
        (post, posted_to, _, body), (get, got_from, _, got_body) = self.google.requests
        self.assertEqual((post, posted_to, get, got_from, got_body),
                         ("POST", "script.google.com", "GET", "script.googleusercontent.com", b""))
        self.assertNotIn(KEY.encode(), body)  # only its signature travels

    def test_a_request_is_good_once(self):
        self.script.call("hello")
        replayed = self.google.requests[0][3]
        self.assertEqual(self.google.answer(replayed), {"error": "forbidden"})

    def test_another_key_is_refused(self):
        self.assertEqual(self.kind(lambda: Script(URL, "cd" * 32, connect=self.google.connect, timeout=3).call("hello")), "auth")
        with self.assertRaises(ScriptError):
            Script(URL, "", connect=self.google.connect)

    def test_a_clock_far_off_is_put_right(self):
        self.google.skew = 3 * 3600
        self.assertTrue(self.script.call("hello")["ok"])
        self.assertAlmostEqual(self.script.offset, 3 * 3600, delta=30)
        self.assertTrue(self.script.call("hello")["ok"])  # straight away, from now on

    def test_what_is_said_when_something_is_wrong(self):
        for mode, kind in (("signin", "refused"), ("elsewhere", "refused"), ("html", "other"), ("missing", "missing"),
                           ("busy", "busy"), ("quota", "busy")):
            self.google.mode = mode
            self.google.hosts.clear()
            self.assertEqual(self.kind(lambda: self.script.call("hello")), kind, mode)
            self.assertNotIn("example.org", self.google.hosts)  # another host is never followed
            self.assertNotIn("accounts.google.com", self.google.hosts)
        self.google.mode = "signin"
        with self.assertRaises(ScriptError) as caught:
            self.script.call("hello")
        self.assertIn("Who has access", str(caught.exception))
        self.google.mode = "quota"
        with self.assertRaises(ScriptError) as caught:
            self.script.call("hello")
        self.assertEqual(caught.exception.retry_after, appscript.BUSY_WAIT_SECONDS)
        self.assertLessEqual(appscript.BUSY_WAIT_SECONDS, 120)  # a hold-up of a moment must not stop syncing for long

    def test_no_google_at_all(self):
        def nowhere(host, port, timeout):
            raise OSError("no network")
        self.assertEqual(self.kind(lambda: Script(URL, KEY, connect=nowhere).call("hello")), "offline")


@unittest.skipUnless(shutil.which("node"), "Node is not installed: the Google script itself is not run")
class TheScriptItselfTest(unittest.TestCase):
    """``scripts/drive.gs`` run by Node against stand-ins for Google's services
    (``drive_script_cases.js``): what the pretend script of the other tests cannot show."""

    def signed(self, op, fields, late=0, mac=None):
        body = json.dumps(fields, separators=(",", ":"))
        ts, nonce = int(time.time() * 1000) - late, secrets.token_hex(16)
        return {"op": op, "ts": ts, "nonce": nonce, "body": body, "mac": mac or appscript.sign(KEY, op, ts, nonce, body)}

    def test_every_case(self):
        name, text = "rota-c-0123456789ab.rpsync", base64.b64encode(b"\x00sealed").decode()
        again = self.signed("hello", {})
        requests = [
            (self.signed("hello", {}), {"ok": True, "version": 2}),
            (self.signed("check", {}), {"ok": True, "version": 2}),
            (self.signed("list", {"known": {}}), {"ok": True, "files": [], "contents": {}}),
            (self.signed("write", {"name": name, "data": text, "known": {}}), {"ok": True, "contents": {}}),
            (self.signed("list", {"known": {}}), {"ok": True, "contents": {name: text}}),
            (self.signed("read", {"name": name}), {"ok": True, "data": text}),
            (self.signed("delete", {"name": name, "known": {}}), {"ok": True, "files": []}),
            (self.signed("read", {"name": name}), {"error": "not_found"}),
            (self.signed("list", {"known": "nonsense"}), {"ok": True, "files": []}),
            # Only Rota Planner's own names, only base64, only the gestures there are.
            (self.signed("write", {"name": "notes.txt", "data": "eA=="}), {"error": "bad_request"}),
            (self.signed("write", {"name": "../" + name, "data": "eA=="}), {"error": "bad_request"}),
            (self.signed("write", {"name": name, "data": "not base64!"}), {"error": "bad_request"}),
            (self.signed("run", {"name": name}), {"error": "bad_request"}),
            # Signed long ago, signed with something else, or said twice: refused.
            (self.signed("hello", {}, late=10 * 60 * 1000), {"error": "stale"}),
            (self.signed("hello", {}, mac="0" * 64), {"error": "forbidden"}),
            (again, {"ok": True}),
            (again, {"error": "forbidden"}),
            ({"op": "hello"}, {"error": "bad_request"}),
        ]
        self.cases("drive", requests)

    def cases(self, name, requests):
        """Runs ``<name>_script_cases.js`` on the script, then these signed requests through its door."""
        with tempfile.TemporaryDirectory() as tmp:
            script, asked = Path(tmp) / f"{name}.js", Path(tmp) / "requests.json"
            script.write_text(appscript.script_text(name, KEY), encoding="utf-8")
            asked.write_text(json.dumps([{"request": r, "expect": e} for r, e in requests]), encoding="utf-8")
            cases = Path(__file__).with_name(f"{name}_script_cases.js")
            done = subprocess.run(["node", str(cases), str(script), str(asked)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-3000:])
        self.assertEqual(done.stdout.strip(), "ok")

    def test_every_case_of_the_script_that_sends(self):
        message = {"to": "ana@example.org", "subject": "Your shifts", "text": "Hello Ana,"}
        again = self.signed("hello", {})
        self.cases("mail", [
            (self.signed("hello", {}), {"ok": True, "version": 1, "address": "rota@example.org", "left": 100}),
            (self.signed("send", {"name": "Rota", "messages": [message, dict(message, to="nobody")]}),
             {"ok": True, "results": ["sent", "bad_address"], "left": 99}),
            (self.signed("send", {"messages": []}), {"error": "bad_request"}),
            (self.signed("read", {"name": "rota-c-0123456789ab.rpsync"}), {"error": "bad_request"}),  # not this script's
            (self.signed("send", {"messages": [message]}, mac="0" * 64), {"error": "forbidden"}),
            (self.signed("send", {"messages": [message]}, late=10 * 60 * 1000), {"error": "stale"}),
            (again, {"ok": True}),
            (again, {"error": "forbidden"}),
        ])

    def test_the_script_as_published_never_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            asked = Path(tmp) / "requests.json"
            asked.write_text(json.dumps([{"request": self.signed("hello", {}), "expect": {"error": "forbidden"}}]), encoding="utf-8")
            probe = Path(tmp) / "probe.js"
            probe.write_text(
                "const vm = require('vm'), fs = require('fs');\n"
                "const box = { ContentService: { MimeType: {}, createTextOutput: (t) => ({ setMimeType: () => t }) } };\n"
                "vm.createContext(box); vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), box);\n"
                "const { request } = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))[0];\n"
                "console.log(box.doPost({ postData: { contents: JSON.stringify(request) } }));\n", encoding="utf-8")
            published = Path(tmp) / "drive.js"
            published.write_text(appscript.script_source("drive"), encoding="utf-8")
            done = subprocess.run(["node", str(probe), str(published), str(asked)], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(done.stdout), {"error": "forbidden"}, done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
