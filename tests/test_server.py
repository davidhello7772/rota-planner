import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from rotaplanner.app import App
from rotaplanner.model import Assignment
from rotaplanner.months import create_month
from rotaplanner.server import PEN_FREE, TOKEN_HEADER, create_server, host_allowed, is_loopback
from rotaplanner.store import Store

from . import helpers as h

TOKEN = "test-token"


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        store = Store(Path(cls.tmp.name))
        store.save_catalog(h.catalog())
        store.save_people(h.people())
        store.save_month(h.month())
        cls.server = create_server(App(store), TOKEN, 0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def request(self, method, path, body=None, token=TOKEN, host=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            headers[TOKEN_HEADER] = token
        payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response, data

    def json(self, method, path, body=None):
        response, data = self.request(method, path, body)
        return response.status, json.loads(data)

    def test_page_is_served_with_a_strict_policy(self):
        response, data = self.request("GET", "/", token=None)
        self.assertEqual(response.status, 200)
        self.assertIn(b"Rota Planner", data)
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")

    def test_the_tab_shows_the_program_icon(self):
        _, page = self.request("GET", "/", token=None)
        self.assertIn(b'rel="icon" href="favicon.ico"', page)
        response, data = self.request("GET", "/favicon.ico", token=None)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "image/x-icon")
        self.assertEqual(data[:6], b"\x00\x00\x01\x00\x03\x00")  # an .ico with three sizes
        self.assertIn(b"\x89PNG\r\n\x1a\n", data)

    def test_print_pages_need_the_token_in_their_address(self):
        response, _ = self.request("GET", "/print/2026-12/month", token=None)
        self.assertEqual(response.status, 403)
        response, data = self.request("GET", f"/print/2026-12/month?paper=a4&t={TOKEN}", token=None)
        self.assertEqual(response.status, 200)
        self.assertIn("Rota — December 2026".encode(), data)
        self.assertIn(b'href="/css/print.css"', data)
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
        response, _ = self.request("GET", f"/print/2026-12/nothing?t={TOKEN}", token=None)
        self.assertEqual(response.status, 404)
        response, _ = self.request("GET", f"/print/2026-12/event?event=nope&t={TOKEN}", token=None)
        self.assertEqual(response.status, 400)

    def test_phase_of_the_rota_through_the_api(self):
        status, month = self.json("GET", "/api/months/2026-12")
        self.assertEqual((status, month["phase"]["state"]), (200, "draft"))
        status, info = self.json("POST", "/api/months/2026-12/versions/publish", {"audience": "manager"})
        self.assertEqual((status, info["phase"]["state"], info["versions"][-1]["audience"]), (200, "checking", "manager"))
        self.assertEqual(self.json("POST", "/api/months/2026-12/versions/publish", {"audience": "the world"})[0], 400)
        status, month = self.json("POST", "/api/months/2026-12/undo", {})  # giving a version can be undone
        self.assertEqual(month["phase"]["state"], "draft")

    def test_everyones_schedule_message_at_once(self):
        status, result = self.json("GET", "/api/months/2026-12/messages")
        self.assertEqual(status, 200)
        self.assertEqual([p["name"] for p in result["people"]], ["Ana B.", "Ben C.", "Cleo D."])  # active people
        self.assertTrue(result["people"][0]["message"].startswith("Hello Ana,"))

    def test_api_needs_the_token_and_the_right_host(self):
        self.assertEqual(self.request("GET", "/api/bootstrap", token=None)[0].status, 403)
        self.assertEqual(self.request("GET", "/api/bootstrap", token="wrong")[0].status, 403)
        self.assertEqual(self.request("GET", "/api/bootstrap", host="evil.example:80")[0].status, 403)
        status, body = self.json("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(body["current"], "2026-12")

    def test_other_site_cannot_post(self):
        def post(origin):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request("POST", "/api/settings/save", body=b'{"settings": {}}',
                         headers={"Host": f"127.0.0.1:{self.port}", TOKEN_HEADER: TOKEN, "Origin": origin,
                                  "Content-Type": "application/json"})
            status = conn.getresponse().status
            conn.close()
            return status
        self.assertEqual(post("http://evil.example"), 403)
        self.assertEqual(post(f"http://127.0.0.1:{self.port}"), 200)

    def test_listens_on_this_computer_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for gone in ("/api/login", "/api/logout", "/api/access", "/api/access/network", "/api/access/password"):
            self.assertEqual(self.request("POST", gone, {})[0].status, 404, gone)

    def test_host_names(self):
        self.assertTrue(host_allowed("127.0.0.1:8765", 8765))
        self.assertTrue(host_allowed("LOCALHOST:8765", 8765))
        self.assertFalse(host_allowed("127.0.0.1:8766", 8765))
        self.assertFalse(host_allowed("127.0.0.1", 8765))
        self.assertFalse(host_allowed("192.168.1.5:8765", 8765))
        self.assertFalse(host_allowed("office-pc.local:8765", 8765))
        self.assertFalse(host_allowed("evil.example:8765", 8765))  # DNS rebinding
        self.assertTrue(is_loopback("127.0.0.1") and is_loopback("::1"))
        self.assertFalse(is_loopback("192.168.1.57") or is_loopback("not an address"))

    def test_no_file_outside_the_web_folder(self):
        for path in ("/../server.py", "/js/../../server.py", "/%2e%2e/server.py", "/..%2fserver.py", "/css/missing.css"):
            self.assertEqual(self.request("GET", path, token=None)[0].status, 404, path)

    def test_bad_requests(self):
        self.assertEqual(self.request("POST", "/api/months/2026-12/assign", raw=b"{not json")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/months/2026-12/assign", raw=b"[1]")[0].status, 400)
        self.assertEqual(self.request("GET", "/api/months/2026-12/unknown")[0].status, 404)
        self.assertEqual(self.request("GET", "/api/months/2031-01")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/months/2026-12/assign", body={"task_id": "lunch"})[0].status, 400)

    def test_assign_conflict_force_undo_redo(self):
        slot = {"task_id": "lunch", "date": "2026-12-10", "position": 0}
        status, body = self.json("POST", "/api/months/2026-12/assign", {**slot, "person_id": "cleo"})
        self.assertEqual(status, 409)
        self.assertEqual(body["findings"][0]["message"], "Not trained for this task")

        status, body = self.json("POST", "/api/months/2026-12/assign", {**slot, "person_id": "cleo", "force": True, "reason": "ok"})
        self.assertEqual(status, 200)
        self.assertEqual(body["cells"]["lunch|2026-12-10"]["slots"][0]["state"], "forced")
        step = body["history"]["undo"]
        self.assertEqual(step["label"], "Cleo D. → Lunch cook, Thu 10 Dec (assigned anyway)")
        self.assertEqual(set(body["history"]), {"undo", "redo", "auto"})

        status, body = self.json("POST", "/api/months/2026-12/undo", {"expect": step["id"]})
        self.assertTrue(body["cells"]["lunch|2026-12-10"]["slots"][0]["open"])
        self.assertEqual(body["did"], {"text": f"Undone: {step['label']}", "back": step["id"], "back_label": "Redo"})
        self.assertEqual(body["history"]["redo"], step)
        status, body = self.json("POST", "/api/months/2026-12/redo")
        self.assertEqual(body["cells"]["lunch|2026-12-10"]["slots"][0]["person"], "cleo")
        status, listed = self.json("GET", "/api/months/2026-12/history")
        self.assertEqual((status, listed["steps"][0]["id"], listed["steps"][0]["count"]), (200, step["id"], 1))
        self.assertEqual(set(listed["steps"][0]), {"id", "label", "kind", "when", "count"})
        status, body = self.json("POST", "/api/months/2026-12/history/go", {"to": step["id"]})
        self.assertTrue(body["cells"]["lunch|2026-12-10"]["slots"][0]["open"])
        status, body = self.json("POST", "/api/months/2026-12/history/go", {"to": step["id"]})
        self.assertEqual(body["cells"]["lunch|2026-12-10"]["slots"][0]["person"], "cleo")
        status, body = self.json("POST", "/api/months/2026-12/undo", {"expect": -1})
        self.assertEqual(status, 409)
        self.json("POST", "/api/months/2026-12/clear", slot)

    def test_highlight_and_headcount(self):
        slot = {"task_id": "lunch", "date": "2026-12-12", "position": 0}
        status, body = self.json("POST", "/api/months/2026-12/highlight", {**slot, "on": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["cells"]["lunch|2026-12-12"]["slots"][0]["wanted"])
        status, body = self.json("POST", "/api/months/2026-12/headcount", {"task_id": "lunch", "date": "2026-12-12", "count": 0})
        self.assertEqual(body["cells"]["lunch|2026-12-12"]["required"], 0)
        status, body = self.json("POST", "/api/months/2026-12/headcount", {"task_id": "lunch", "date": "2026-12-12", "count": None})
        self.assertEqual(body["cells"]["lunch|2026-12-12"]["required"], 1)
        self.assertEqual(self.request("POST", "/api/months/2026-12/headcount", {"task_id": "lunch", "date": "2026-12-12", "count": "x"})[0].status, 400)
        self.json("POST", "/api/months/2026-12/highlight", {**slot, "on": False})

    def test_setup_routes(self):
        status, body = self.json("GET", "/api/setup")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["people"]), 4)
        status, body = self.json("POST", "/api/people/save", {"person": {"first_name": "Eva", "last_name": "Fox"}})
        self.assertIn("Eva F.", [p["name"] for p in body["people"]])
        status, body = self.json("POST", "/api/people/save", {"person": {"first_name": "X", "target_hours_per_week": "x"}})
        self.assertEqual((status, body["error"]), (400, "Target hours a week must be a number."))
        status, body = self.json("POST", "/api/tasks/save", {"task": {"name": "Garden", "area_id": "kitchen",
                                                                      "headcount": {"sun": 1}}, "scope": "2026-12"})
        garden = next(t for t in body["tasks"] if t["name"] == "Garden")
        month = self.json("GET", "/api/months/2026-12")[1]
        self.assertIn(f"{garden['id']}|2026-12-06", month["cells"])  # in December only…
        typical = self.json("GET", "/api/config?scope=typical")[1]
        self.assertNotIn("Garden", [t["name"] for t in typical["tasks"]])  # …not in the typical month
        self.assertTrue(month["history"]["undo"])  # and undoable from the rota
        status, body = self.json("POST", "/api/regulars/set", {"task_id": "lunch", "weekday": "mon", "person_id": "ana"})
        self.assertEqual(len(body["catalog"]["regulars"]), 1)
        status, body = self.json("POST", "/api/people/import/preview", {"text": "Ana Berg\nNew Person"})
        self.assertEqual([r["status"] for r in body["rows"]], ["exists", "new"])

    def test_figures_for_the_screens_come_from_the_program(self):
        setup = self.json("GET", "/api/setup")[1]
        self.assertIsInstance(setup["regular_load"], list)
        totals = self.json("GET", "/api/months/2026-12/setup")[1]["totals"]
        self.assertIn(totals["balance"], ("ok", "warn", "bad"))
        self.assertEqual(totals["hours_short"] > 0, totals["balance"] == "bad")
        report = self.json("GET", "/api/months/2026-12/check")[1]
        self.assertEqual(sorted(report["averages"]), ["evenings", "hours", "target", "weekends"])
        self.assertTrue(all({"ratio", "load", "uneven"} <= set(p) for p in report["balance"]))
        # Balance › Hours: hours a week, week by week, and the earlier months as hours a week.
        self.assertTrue({"calendar_weeks", "previous_short", "balance_text"} <= set(report))
        self.assertTrue(report["balance_text"].startswith("On average "))
        self.assertTrue(report["balance"] and all(
            {"week_text", "month_detail", "by_week", "previous_week"} <= set(p)
            and len(p["by_week"]) == len(report["calendar_weeks"])
            and all("text" in w for w in p["by_week"])
            and len(p["previous_week"]) == len(p["previous"]) == len(report["previous_short"])
            for p in report["balance"]))
        # Hours a week against the target, in words and for the bar: on the rota and in the list for a shift.
        words = {"week_text", "month_text", "month_detail", "week_hours", "ratio", "bar", "hours", "target"}
        people = self.json("GET", "/api/months/2026-12")[1]["people"]
        self.assertTrue(people and all(words | {"presence", "limits"} <= set(p) for p in people))
        self.assertTrue(all(p["week_text"].endswith(" h a week") and p["bar"] in ("", "over", "under") for p in people))
        candidates = self.json("GET", "/api/months/2026-12/candidates?task=lunch&date=2026-12-11&position=0")[1]["candidates"]
        self.assertTrue(candidates and all(words <= set(c) for c in candidates))
        # The hours of each week: every person's weeks aligned with the month's, every day in its week;
        # and each candidate's hours that week.
        month = self.json("GET", "/api/months/2026-12")[1]
        weeks = month["calendar_weeks"]
        self.assertTrue(weeks and all({"start", "label", "short", "title", "cut"} <= set(w) for w in weeks))
        self.assertTrue(all(len(p["by_week"]) == len(weeks) for p in month["people"]))
        self.assertTrue(all({"hours", "level", "far", "that_week_text"} <= set(w) for p in month["people"] for w in p["by_week"]))
        self.assertTrue(all(weeks[d["week"]]["start"] <= d["date"] for d in month["days"]))
        self.assertEqual(sorted({d["week"] for d in month["days"]}), list(range(len(weeks))))
        # The list for a shift: the shift's week and the month, drawn as the program says; time away in words;
        # going over the target is on the bars, not among the reasons.
        for c in candidates:
            load = c["load"]
            self.assertEqual((load["week"]["label"], load["month"]["label"]), ("Week", "Dec"))
            self.assertTrue(all({"segments", "target_at", "figures"} <= set(load[line]) for line in ("week", "month")))
            self.assertTrue(load["title"].startswith("Week of ") and " December: " in load["title"])
            self.assertEqual(set(c["away"]), {"level", "text", "title"})
            self.assertIn(c["away"]["level"], ("", "some", "all"))
            self.assertFalse(any(f["message"].startswith("Over target") for f in c["findings"]))
            self.assertFalse({"that_week", "that_week_text", "free_week", "same_day"} & set(c))
            # The strip of their day: this shift, their other shifts, the parts away, all placed by the program.
            self.assertEqual(set(c["day"]), {"slot", "segments", "marks", "title"})
            self.assertTrue(c["day"]["title"].startswith("Friday 11 December, from "))

    def test_the_example_message_is_written_by_the_program_and_saves_nothing(self):
        before = self.json("GET", "/api/setup")[1]["settings"]
        status, body = self.json("POST", "/api/settings/message/preview",
                                 {"message_greeting": "  Dear   {name},", "message_closing": "See you   soon"})
        lines = body["text"].splitlines()
        self.assertEqual((status, lines[0], lines[-1]), (200, "Dear Ana,", "See you soon"))
        self.assertTrue(lines[2].startswith("Here are your shifts for "))
        self.assertEqual(len([line for line in lines if line.startswith("• ")]), 2)
        self.assertNotIn("Thank you", self.json("POST", "/api/settings/message/preview", {"message_closing": ""})[1]["text"])
        subject = self.json("POST", "/api/settings/message/preview", {"message_subject": "Rota {month} – {month}"})[1]["subject"]
        self.assertRegex(subject, r"^Rota \w+ \d{4} – \w+ \d{4}$")  # every {month}, as when sending
        self.assertTrue(self.json("POST", "/api/settings/message/preview", {"message_subject": "  "})[1]["subject"].startswith("Your shifts for "))
        self.assertEqual(self.json("GET", "/api/setup")[1]["settings"], before)

    def test_the_task_form_asks_the_program_about_its_times(self):
        ask = lambda start, end: self.json("POST", "/api/tasks/times", {"start": start, "end": end})[1]  # noqa: E731
        self.assertEqual(ask("14:00", "17:15"), {"hours": 3.25, "periods": ["afternoon"]})
        self.assertEqual(ask("22:00", "08:00"), {"hours": 10.0, "periods": ["evening"]})
        self.assertEqual(ask("09:00", ""), {"hours": None, "periods": None})  # nothing to say yet
        self.assertEqual(ask("", ""), {"hours": None, "periods": None})
        self.assertEqual(self.json("POST", "/api/tasks/times", {})[0], 200)

    def test_a_skill_is_renamed_and_deleted(self):
        skills = self.json("POST", "/api/skills/save", {"skill": {"name": "First aid"}, "people": ["ana"]})[1]
        skill = next(s for s in skills["catalog"]["skills"] if s["name"] == "First aid")
        renamed = self.json("POST", "/api/skills/save", {"skill": {"id": skill["id"], "name": "First aider"}})[1]
        self.assertIn("First aider", [s["name"] for s in renamed["catalog"]["skills"]])
        self.assertIn(skill["id"], next(p for p in renamed["people"] if p["id"] == "ana")["skills"])
        status, body = self.json("POST", "/api/skills/delete", {"id": skill["id"]})
        self.assertEqual(status, 200)
        self.assertNotIn(skill["id"], [s["id"] for s in body["catalog"]["skills"]])
        self.assertNotIn(skill["id"], next(p for p in body["people"] if p["id"] == "ana")["skills"])  # off everyone who had it
        status, body = self.json("POST", "/api/skills/delete", {"id": "cook"})  # a task still needs it
        self.assertEqual(status, 400)
        self.assertIn("needed for", body["error"])
        self.assertIn("cook", [s["id"] for s in self.json("GET", "/api/setup")[1]["catalog"]["skills"]])

    def test_setup_lists_each_skill_with_people_and_tasks(self):
        setup = self.json("GET", "/api/setup")[1]
        self.assertEqual([s["id"] for s in setup["skills"]], [s["id"] for s in setup["catalog"]["skills"]])
        self.assertTrue(all(set(s) == {"id", "name", "people", "people_text", "tasks", "tasks_text", "can_delete", "why_not"}
                            for s in setup["skills"]))
        cook = next(s for s in setup["skills"] if s["id"] == "cook")
        holders = [p for p in setup["people"] if p["active"] and not p["archived"] and "cook" in p["skills"]]
        self.assertEqual(cook["people"], len(holders))
        self.assertTrue({"Lunch cook", "Supper cook"} <= set(cook["tasks"]))
        self.assertFalse(cook["can_delete"])
        refusal = self.json("POST", "/api/skills/delete", {"id": "cook"})[1]["error"]
        self.assertEqual(cook["why_not"], refusal)  # the list says what deleting would say

    def test_areas_and_the_tasks_of_an_event_type_are_put_in_order(self):
        order = lambda scope: [a["id"] for a in self.json("GET", f"/api/config?scope={scope}")[1]["areas"]]  # noqa: E731
        self.assertEqual(order("typical"), ["kitchen", "security"])
        status, body = self.json("POST", "/api/areas/order", {"ids": ["security", "kitchen"], "scope": "typical"})
        self.assertEqual((status, [a["id"] for a in body["areas"]]), (200, ["security", "kitchen"]))
        self.assertEqual(order("2026-12"), ["kitchen", "security"])  # a month keeps its own order
        self.json("POST", "/api/areas/order", {"ids": ["kitchen", "security"], "scope": "typical"})
        self.assertEqual(order("typical"), ["kitchen", "security"])

        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Open day"}})[1]
        type_id = next(t["id"] for t in made["event_types"] if t["name"] == "Open day")
        for name in ("Welcome desk", "Tea table", "Car park"):
            made = self.json("POST", "/api/event-types/tasks/save",
                             {"task": {"type_id": type_id, "name": name, "area_id": "kitchen", "people": 1}})[1]
        tasks = next(t for t in made["event_types"] if t["id"] == type_id)["tasks"]
        ids = [tasks[2]["id"], tasks[0]["id"], tasks[1]["id"]]
        status, body = self.json("POST", "/api/event-types/tasks/order", {"type_id": type_id, "ids": ids})
        self.assertEqual(status, 200)
        self.assertEqual([t["name"] for t in next(t for t in body["event_types"] if t["id"] == type_id)["tasks"]],
                         ["Car park", "Welcome desk", "Tea table"])
        self.json("POST", "/api/event-types/delete", {"id": type_id})

    def test_an_event_gets_the_tasks_of_its_type(self):
        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Garden day"}})[1]
        type_id = next(t["id"] for t in made["event_types"] if t["name"] == "Garden day")
        for name in ("Weeding", "Lemonade"):
            self.json("POST", "/api/event-types/tasks/save",
                      {"task": {"type_id": type_id, "name": name, "area_id": "kitchen", "people": 1}})
        status, setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {
            "name": "Garden day", "start": "2026-12-05", "end": "2026-12-05", "type_id": type_id}})
        self.assertEqual(status, 200)
        event = next(e for e in setup["events"] if e["name"] == "Garden day")
        self.assertEqual((event["type_id"], sorted(t["name"] for t in event["tasks"])), (type_id, ["Lemonade", "Weeding"]))
        # "Add the tasks of a type…" on an event with no type: it becomes of that type.
        status, setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {
            "name": "Plain day", "start": "2026-12-06", "end": "2026-12-06"}})
        plain = next(e for e in setup["events"] if e["name"] == "Plain day")
        self.assertIsNone(plain["type_id"])
        status, setup = self.json("POST", "/api/months/2026-12/events/tasks/add-type",
                                  {"event_id": plain["id"], "type_id": type_id})
        self.assertEqual((status, setup["added"], setup["left_out"]), (200, 2, 0))
        plain = next(e for e in setup["events"] if e["id"] == plain["id"])
        self.assertEqual((plain["type_id"], len(plain["tasks"])), (type_id, 2))
        for each in (event, plain):
            self.json("POST", "/api/months/2026-12/events/delete", {"id": each["id"]})
        self.json("POST", "/api/event-types/delete", {"id": type_id})

    def test_the_set_up_shows_which_tasks_came_from_the_type(self):
        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Kite day"}})[1]
        type_id = next(t["id"] for t in made["event_types"] if t["name"] == "Kite day")
        self.json("POST", "/api/event-types/tasks/save",
                  {"task": {"type_id": type_id, "name": "String table", "area_id": "kitchen", "people": 1}})
        setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {
            "name": "Kite day", "start": "2026-12-12", "end": "2026-12-12", "type_id": type_id}})[1]
        event = next(e for e in setup["events"] if e["name"] == "Kite day")
        # A task added for this event only.
        status, setup = self.json("POST", "/api/months/2026-12/events/tasks/save", {"task": {
            "event_id": event["id"], "name": "Tail repairs", "area_id": "kitchen", "people": 1}})
        self.assertEqual(status, 200)
        event = next(e for e in setup["events"] if e["id"] == event["id"])
        self.assertEqual(event["type_name"], "Kite day")
        self.assertEqual(sorted((t["name"], t["from_type"]) for t in event["tasks"]),
                         [("String table", True), ("Tail repairs", False)])
        # Its type deleted: no type name, and no task comes from a type any more.
        self.json("POST", "/api/event-types/delete", {"id": type_id})
        setup = self.json("GET", "/api/months/2026-12/setup")[1]
        event = next(e for e in setup["events"] if e["id"] == event["id"])
        self.assertIsNone(event["type_name"])
        self.assertEqual([t["from_type"] for t in event["tasks"]], [False, False])
        self.json("POST", "/api/months/2026-12/events/delete", {"id": event["id"]})

    def test_start_from_lists_usual_type_and_other_event_tasks(self):
        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Picnic"}})[1]
        type_id = next(t["id"] for t in made["event_types"] if t["name"] == "Picnic")
        self.json("POST", "/api/event-types/tasks/save", {"task": {"type_id": type_id, "name": "Rugs", "area_id": "security",
            "times": [{"start": "10:00", "end": "12:00", "people": 2}, {"start": "12:00", "end": "13:00", "people": 1}]}})
        events = {}
        for name, day in (("Fete", "2026-12-26"), ("Market", "2026-12-27")):
            setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {"name": name, "start": day, "end": day}})[1]
            events[name] = next(e["id"] for e in setup["events"] if e["name"] == name)
        self.json("POST", "/api/months/2026-12/events/tasks/save", {"task": {
            "event_id": events["Fete"], "name": "Bunting", "area_id": "kitchen", "people": 2}})
        security = next(a for a in self.json("GET", "/api/config?scope=2026-12")[1]["areas"] if a["id"] == "security")
        self.json("POST", "/api/areas/save", {"scope": "2026-12", "area": {**security, "archived": True}})
        try:
            status, answer = self.json("GET", f"/api/tasks/starting-points?scope=2026-12&event={events['Market']}")
            self.assertEqual(status, 200)
            groups = {g["label"]: g for g in answer["groups"]}
            self.assertEqual(answer["groups"][0]["label"], "Usual tasks")
            usual = [t["label"] for t in groups["Usual tasks"]["tasks"]]
            self.assertIn("Kitchen › Lunch cook", usual)
            self.assertNotIn("Security › Night guard", usual)  # its area is archived in this month
            rugs = groups["Picnic (event type)"]["tasks"][0]
            self.assertEqual(rugs["label"], "Rugs: 10:00–12:00 · 12:00–13:00")
            self.assertIsNone(rugs["fields"]["area_id"])  # not an area this month uses
            self.assertEqual([t["people"] for t in rugs["fields"]["times"]], [2, 1])
            self.assertEqual(groups["Fete"]["kind"], "event")
            self.assertEqual([t["fields"]["times"][0]["people"] for t in groups["Fete"]["tasks"]], [2])
            self.assertNotIn("Market", groups)  # the event being edited
            # For an event type: the typical month's usual tasks and the other types, no event.
            answer = self.json("GET", f"/api/tasks/starting-points?scope=typical&type={type_id}")[1]
            self.assertEqual({g["kind"] for g in answer["groups"]} - {"type"}, {"usual"})
            self.assertNotIn("Picnic (event type)", [g["label"] for g in answer["groups"]])
            self.assertIn("Security › Night guard", [t["label"] for t in answer["groups"][0]["tasks"]])
        finally:
            self.json("POST", "/api/areas/save", {"scope": "2026-12", "area": security})
            for event_id in events.values():
                self.json("POST", "/api/months/2026-12/events/delete", {"id": event_id})
            self.json("POST", "/api/event-types/delete", {"id": type_id})

    def test_config_of_a_month_sends_its_events_as_set_up_does(self):
        setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {
            "name": "Open day", "start": "2026-12-19", "end": "2026-12-19"}})[1]
        event = next(e for e in setup["events"] if e["name"] == "Open day")
        # A task cut into two times, and another of one time, both in the kitchen.
        self.json("POST", "/api/months/2026-12/events/tasks/save", {"task": {
            "event_id": event["id"], "name": "Welcome desk", "area_id": "kitchen",
            "times": [{"start": "10:00", "end": "12:00", "people": 2}, {"start": "12:00", "end": "14:00", "people": 1}]}})
        self.json("POST", "/api/months/2026-12/events/tasks/save", {"task": {
            "event_id": event["id"], "name": "Car park", "area_id": "kitchen", "people": 1}})
        try:
            config = self.json("GET", "/api/config?scope=2026-12")[1]
            setup = self.json("GET", "/api/months/2026-12/setup")[1]
            self.assertEqual(config["events"], setup["events"])  # one function: they cannot differ
            self.assertEqual(config["event_days"], setup["event_days"])
            board = next(e for e in config["events"] if e["id"] == event["id"])
            self.assertEqual(sorted((t["name"], t["origin"]["kind"]) for t in board["tasks"]),
                             [("Car park", "event"), ("Welcome desk", "event")])
            self.assertEqual(board["tasks"][0]["origin"]["text"], "Only for Open day")
            # The kitchen names the event once, with its two tasks (the one in two times counts once).
            self.assertIn({"event_id": event["id"], "label": "Open day", "count": 2}, config["area_event_tasks"]["kitchen"])
            self.assertNotIn("security", config["area_event_tasks"])
            # The legend's words come from the program, the same for the Event view.
            self.assertEqual(config["origin_legend"]["event"], "only for this event")
            self.assertEqual(self.json("GET", "/api/months/2026-12")[1]["origin_legend"], config["origin_legend"])
            # Its tasks stay out of the usual tasks.
            self.assertNotIn("Car park", [t["name"] for t in config["tasks"]])
        finally:
            self.json("POST", "/api/months/2026-12/events/delete", {"id": event["id"]})

    def test_an_event_says_how_many_a_usual_task_needs(self):
        setup = self.json("POST", "/api/months/2026-12/events/save", {"event": {
            "name": "Winter festival", "start": "2026-12-21", "end": "2026-12-22"}})[1]
        event = next(e for e in setup["events"] if e["name"] == "Winter festival")
        try:
            status, setup = self.json("POST", "/api/months/2026-12/events/needs/save",
                                      {"event_id": event["id"], "task_id": "lunch", "people": 3})
            self.assertEqual(status, 200)
            board = next(e for e in setup["events"] if e["id"] == event["id"])
            self.assertEqual(board["usual"], [{
                "task_id": "lunch", "name": "Lunch cook", "area_id": "kitchen", "area": "Kitchen", "color": "orange",
                "people": 3, "text": "3 people (usually 1)", "usually": "1",
                "origin": {"kind": "event", "text": "Only for Winter festival"}}])
            kitchen = next(g for g in board["usual_choices"] if g["area_id"] == "kitchen")
            self.assertNotIn("lunch", [t["task_id"] for t in kitchen["tasks"]])
            # Monday and Tuesday: the helper (weekends only) usually needs nobody.
            self.assertIn({"task_id": "helper", "name": "Kitchen helper", "usually": "none"}, kitchen["tasks"])
            self.assertEqual(setup["need"], {"taken_off": 0, "beyond": 0, "text": ""})
            config = self.json("GET", "/api/config?scope=2026-12")[1]
            self.assertEqual(next(e for e in config["events"] if e["id"] == event["id"])["usual"], board["usual"])
            # The task's form says it, each name a way to the event's board.
            during = next(t for t in config["tasks"] if t["id"] == "lunch")["during"]
            self.assertEqual((during["title"], during["items"], during["hint"], during["card"]),
                             ("During events:", [{"kind": "event", "id": event["id"], "text": "Winter festival: 3 people"}],
                              None, None))
            self.assertEqual(next(t for t in config["tasks"] if t["id"] == "supper")["during"]["items"], [])
            view = self.json("GET", "/api/months/2026-12")[1]
            cell = view["cells"]["lunch|2026-12-21"]
            self.assertEqual((cell["required"], cell["usual"], cell["usual_from"], len(cell["slots"])),
                             (3, 3, "Winter festival", 3))
            self.assertEqual(cell["need"]["title"], "3 people needed this day (usually 1): Winter festival.")
            self.assertIsNone(view["cells"]["lunch|2026-12-20"]["usual_from"])
            lunch = next(t for a in view["areas"] for t in a["tasks"] if t["id"] == "lunch")
            self.assertEqual(lunch["need"]["title"], "Needs 1 person a day. 3 people during Winter festival.")
            status, answer = self.json("POST", "/api/months/2026-12/events/needs/save",
                                       {"event_id": event["id"], "task_id": "lunch", "people": 40})
            self.assertEqual((status, answer["error"]), (400, "Number of people must be between 0 and 30."))
        finally:
            self.json("POST", "/api/months/2026-12/events/delete", {"id": event["id"]})

    def test_an_event_type_says_how_many_a_usual_task_needs(self):
        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Quiet week"}})[1]
        type_id = next(t["id"] for t in made["event_types"] if t["name"] == "Quiet week")
        try:
            status, setup = self.json("POST", "/api/event-types/needs/save",
                                      {"type_id": type_id, "task_id": "supper", "people": 0})
            self.assertEqual(status, 200)
            quiet = next(t for t in setup["event_types"] if t["id"] == type_id)
            self.assertEqual(quiet["usual"], [{"task_id": "supper", "name": "Supper cook", "area_id": "kitchen",
                                               "area": "Kitchen", "color": "orange", "people": 0,
                                               "text": "not needed (usually 1)", "usually": "1"}])
            self.assertIsNone(quiet["usual_elsewhere"])
            self.assertEqual([g["area_id"] for g in quiet["usual_choices"]], ["kitchen", "security"])
            self.assertEqual(next(t for t in setup["catalog"]["event_types"] if t["id"] == type_id)["needs"], {"supper": 0})
            typical = self.json("GET", "/api/config?scope=typical")[1]
            during = next(t for t in typical["tasks"] if t["id"] == "supper")["during"]
            self.assertEqual((during["title"], during["items"]),
                             ("During new events:", [{"kind": "type", "id": type_id, "text": "Quiet week: not needed"}]))
            status, answer = self.json("POST", "/api/event-types/needs/save",
                                       {"type_id": type_id, "task_id": "nowhere", "people": 1})
            self.assertEqual((status, answer["error"]), (400, "Unknown task."))
            setup = self.json("POST", "/api/event-types/needs/save", {"type_id": type_id, "task_id": "supper", "people": None})[1]
            self.assertEqual(next(t for t in setup["event_types"] if t["id"] == type_id)["usual"], [])
        finally:
            self.json("POST", "/api/event-types/delete", {"id": type_id})

    def test_typical_config_sends_no_events(self):
        config = self.json("GET", "/api/config?scope=typical")[1]
        self.assertEqual((config["events"], config["area_event_tasks"]), ([], {}))
        self.assertIn("all", config["event_days"])

    def test_templates_and_using_a_configuration(self):
        status, body = self.json("POST", "/api/templates/save", {"scope": "typical", "name": "Quiet month"})
        template = body["templates"][-1]
        self.assertEqual((template["name"], template["tasks"]), ("Quiet month", 5))
        status, body = self.json("POST", "/api/config/use", {"scope": "2026-12", "source": f"template:{template['id']}"})
        self.assertEqual((status, len(body["tasks"]), body["removed"]), (200, 5, 0))
        self.assertEqual(self.json("POST", "/api/config/use", {"scope": "typical", "source": "typical"})[0], 400)
        self.assertEqual(self.json("POST", "/api/config/use", {"scope": "2026-12", "source": "template:nope"})[0], 400)
        self.json("POST", "/api/templates/delete", {"id": template["id"]})
        self.assertEqual(self.json("GET", "/api/config?scope=typical")[1]["templates"], [])

    def test_create_and_prepare_a_month(self):
        info = self.json("GET", "/api/new-month")[1]
        self.assertEqual((info["choices"][0]["id"], info["default_source"]), ("2027-01", "month:2026-12"))
        status, body = self.json("POST", "/api/months/create", {"year": 2027, "month": 1, "source": info["default_source"]})
        self.assertEqual((status, body["id"]), (200, "2027-01"))
        self.assertIn("2027-01", [m["id"] for m in body["bootstrap"]["months"]])
        self.assertEqual(self.json("POST", "/api/months/create", {"year": 2027, "month": 1})[0], 409)
        status, setup = self.json("POST", "/api/months/2027-01/events/save",
                                  {"event": {"name": "Retreat", "start": "2027-01-08", "end": "2027-01-10"}})
        self.assertEqual(setup["events"][0]["name"], "Retreat")
        self.assertEqual(next(d for d in setup["days"] if d["date"] == "2027-01-08")["day_type"], "event")
        self.assertTrue(setup["history"]["undo"])
        status, body = self.json("POST", "/api/months/2027-01/availability/preview",
                                 {"text": "Name,Morning,Afternoon,Evening\nAna B.,Mon 4,,\n"})
        self.assertEqual(body["rows"][0]["unavailable"], ["2027-01-04/morning"])
        status, body = self.json("POST", "/api/months/2027-01/availability/apply", {"replies": body["rows"]})
        self.assertEqual(body["saved"], 1)
        self.assertTrue(next(p for p in body["people"] if p["id"] == "ana")["replied"])

    def test_prefill_accept_discard_and_undo(self):
        status, body = self.json("POST", "/api/months/2026-12/prefill", {"dates": ["2026-12-20"]})
        proposed = body["prefill"]["proposed"]
        self.assertGreater(proposed, 0)
        self.assertEqual({p["date"] for p in body["proposals"]}, {"2026-12-20"})
        self.assertTrue(any("proposal" in s for s in body["cells"]["lunch|2026-12-20"]["slots"]))
        status, body = self.json("POST", "/api/months/2026-12/proposals/accept", {})
        self.assertEqual((body["accepted"], body["skipped"], body["proposals"]), (proposed, 0, []))
        self.assertIsNone(body["suggested"])   # all accepted: nothing more to say
        self.assertFalse(body["cells"]["lunch|2026-12-20"]["slots"][0].get("open"))
        status, body = self.json("POST", "/api/months/2026-12/undo")
        self.assertTrue(body["cells"]["lunch|2026-12-20"]["slots"][0]["open"])
        self.json("POST", "/api/months/2026-12/prefill", {"dates": ["2026-12-20"]})
        status, body = self.json("POST", "/api/months/2026-12/proposals/discard", {})
        self.assertEqual(body["proposals"], [])
        self.assertEqual(self.json("GET", "/api/months/2026-12/shortages")[0], 200)
        status, report = self.json("GET", "/api/months/2026-12/check")
        self.assertEqual(status, 200)
        self.assertEqual({p["name"] for p in report["balance"]} >= {"Ana B.", "Ben C."}, True)
        self.assertTrue(report["open"])

    def test_prefill_says_what_stays_open_and_can_go_further(self):
        week = [f"2026-12-{d:02d}" for d in range(7, 14)]
        status, body = self.json("POST", "/api/months/2026-12/prefill", {"dates": week})
        self.assertEqual(status, 200)
        first = {p["key"] for p in body["proposals"]}
        suggested = body["suggested"]
        self.assertEqual((suggested["proposed"], suggested["left"]), (len(first), body["prefill"]["left_open"]))
        self.assertGreater(suggested["beyond"], 0)
        self.assertTrue(suggested["left_text"].startswith(f"{suggested['left']} shifts stay open: "))
        self.assertEqual(sum(r["count"] for r in suggested["reasons"]), suggested["left"])
        self.assertEqual(self.json("GET", "/api/months/2026-12")[1]["suggested"], suggested)

        status, body = self.json("POST", "/api/months/2026-12/prefill", {"beyond": True})
        self.assertEqual(status, 200)
        now = {p["key"] for p in body["proposals"]}
        self.assertTrue(first < now)                                   # the first ones stay, new ones are added
        self.assertEqual(body["prefill"]["proposed"], len(now) - len(first))
        self.assertEqual({p["date"] for p in body["proposals"]} - set(week), set())   # the same days
        self.assertEqual(body["suggested"]["beyond"], 0)

        status, body = self.json("POST", "/api/months/2026-12/proposals/discard", {})
        self.assertEqual((body["proposals"], body["suggested"]), ([], None))
        status, body = self.json("POST", "/api/months/2026-12/prefill", {"beyond": True})
        self.assertEqual(status, 409)

    def test_swap_is_all_or_nothing(self):
        self.json("POST", "/api/months/2026-12/assign", {"task_id": "supper", "date": "2026-12-22", "position": 0, "person_id": "ben"})
        status, body = self.json("POST", "/api/months/2026-12/swap", {
            "key": "lunch|2026-12-22|0", "person_id": "ben", "from": "supper|2026-12-22|0", "replacement": "ana"})
        self.assertEqual(status, 200)
        self.assertEqual(body["cells"]["lunch|2026-12-22"]["slots"][0]["person"], "ben")
        self.assertEqual(body["cells"]["supper|2026-12-22"]["slots"][0]["person"], "ana")
        status, body = self.json("POST", "/api/months/2026-12/swap", {   # Cleo cannot cook: nothing changes
            "key": "lunch|2026-12-23|0", "person_id": "cleo", "from": "supper|2026-12-22|0", "replacement": "ben"})
        self.assertEqual(status, 409)
        month = self.json("GET", "/api/months/2026-12")[1]
        self.assertEqual(month["cells"]["supper|2026-12-22"]["slots"][0]["person"], "ana")

    def test_event_over_two_months(self):
        status, setup = self.json("POST", "/api/months/2026-12/events/save",
                                  {"event": {"name": "New Year retreat", "start": "2026-12-30", "end": "2027-02-02"}})
        self.assertEqual(status, 200)
        event_id = setup["events"][-1]["id"]
        missing = [m["id"] for m in setup["missing_months"]]
        self.assertIn("2027-02", missing)
        if "2027-01" not in [m["id"] for m in self.json("GET", "/api/bootstrap")[1]["months"]]:
            self.json("POST", "/api/months/create", {"year": 2027, "month": 1, "source": "month:2026-12"})
        january = self.json("GET", "/api/months/2027-01/setup")[1]
        self.assertIn(event_id, [e["id"] for e in january["events"]])  # came with the new month
        self.assertEqual(next(d for d in january["days"] if d["date"] == "2027-01-02")["day_type"], "event")
        # Changing it in January changes December's copy; deleting it removes both.
        self.json("POST", "/api/months/2027-01/events/save",
                  {"event": {"id": event_id, "name": "Retreat", "start": "2026-12-31", "end": "2027-01-02"}})
        december = self.json("GET", "/api/months/2026-12/setup")[1]
        self.assertEqual(next(e for e in december["events"] if e["id"] == event_id)["start"], "2026-12-31")
        self.json("POST", "/api/months/2026-12/events/delete", {"id": event_id})
        self.assertNotIn(event_id, [e["id"] for e in self.json("GET", "/api/months/2027-01/setup")[1]["events"]])

    def test_candidates_and_eligible(self):
        status, body = self.json("GET", "/api/months/2026-12/candidates?task=lunch&date=2026-12-11&position=0")
        self.assertEqual(status, 200)
        self.assertEqual([c["id"] for c in body["candidates"] if c["group"] == "best"], ["ana", "ben"])
        status, body = self.json("GET", "/api/months/2026-12/people/cleo/eligible")
        self.assertTrue(all(key.split("|")[0] in ("night", "helper", "breakfast") for key in body["slots"]))



class TwoMonthsServed:
    """November and December 2026 in a fresh data folder, served for one test."""

    def serve(self, people, november, december):
        self.tmp = tempfile.TemporaryDirectory()
        store = Store(Path(self.tmp.name))
        store.save_catalog(h.catalog())
        store.save_people(people)
        store.save_month(november)
        store.save_month(december)
        self.server = create_server(App(store), TOKEN, 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def json(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", TOKEN_HEADER: TOKEN, "Content-Type": "application/json"}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        response = conn.getresponse()
        data = json.loads(response.read())
        conn.close()
        return response.status, data


class MonthsNextDoorTest(TwoMonthsServed, unittest.TestCase):
    """A shift late on the last day of November shows as a conflict in December."""

    def setUp(self):
        november = create_month(h.catalog(), 2026, 11)
        november.assignments.append(Assignment("night", "2026-11-30", 0, person_id="ben"))  # 22:00–08:00
        december = h.month()
        december.assignments.append(Assignment("breakfast", "2026-12-01", 0, person_id="ben"))  # 07:00–09:00
        self.serve(h.people(), november, december)

    def breakfast(self):
        status, view = self.json("GET", "/api/months/2026-12")
        self.assertEqual(status, 200)
        return view["cells"]["breakfast|2026-12-01"]["slots"][0]

    def test_conflict_across_the_end_of_the_month(self):
        slot = self.breakfast()
        self.assertEqual(slot["state"], "conflict")
        self.assertTrue(any(f["message"].startswith("Overlaps Night guard") for f in slot["findings"]))
        status, november = self.json("POST", "/api/months/2026-11/clear", {"task_id": "night", "date": "2026-11-30", "position": 0})
        self.assertEqual(status, 200)
        self.assertNotIn("person", november["cells"]["night|2026-11-30"]["slots"][0])
        self.assertNotEqual(self.breakfast()["state"], "conflict")
        # Placing the night again is now refused: it would overlap the breakfast next door.
        status, refused = self.json("POST", "/api/months/2026-11/assign",
                                    {"task_id": "night", "date": "2026-11-30", "position": 0, "person_id": "ben"})
        self.assertEqual(status, 409)
        self.assertTrue(any(f["message"].startswith("Overlaps Breakfast") for f in refused["findings"]))


class ListForAShiftTest(TwoMonthsServed, unittest.TestCase):
    """The list for a shift: the week across two months, the month, time away; no "Over target" among the reasons."""

    def setUp(self):
        november = create_month(h.catalog(), 2026, 11)
        november.assignments.append(Assignment("lunch", "2026-11-30", 0, person_id="ana"))
        december = h.month()
        december.assignments += [Assignment("lunch", f"2026-12-0{d}", 0, person_id="ana") for d in (1, 2, 3)]
        december.assignments.append(Assignment("supper", "2026-12-05", 0, guest_kind="volunteer"))   # name to come
        h.away(december, "ana", "2026-12-20/morning", "2026-12-20/afternoon", "2026-12-20/evening")
        self.serve(h.people(), november, december)

    def test_the_candidates_carry_the_bars_and_the_time_away(self):
        status, body = self.json("GET", "/api/months/2026-12/candidates?task=lunch&date=2026-12-04&position=0")
        self.assertEqual(status, 200)
        ana = next(c for c in body["candidates"] if c["id"] == "ana")
        # 16 h in the week of Monday 30 November (4 of them in November), 12 h in December; 4 h more with this lunch.
        self.assertEqual(ana["load"]["week"]["figures"], [["was", "16 → "], ["after-over", "20"], ["of", " of 2.75 h"]])
        self.assertEqual(ana["load"]["month"]["figures"], [["was", "12 → "], ["after-over", "16"], ["of", " of 11.79 h"]])
        self.assertEqual(ana["load"]["week"]["segments"], [["now", 0.0, 66.67], ["now-over", 66.67, 100.0]])
        self.assertTrue(ana["load"]["title"].startswith("Week of Monday 30 November to Sunday 6 December: 16 h so far, "
                                                        "20 h with this shift"))
        self.assertEqual(ana["away"], {"level": "all", "text": "Away 20 Dec", "title": "Away all day 20 December"})
        self.assertEqual(ana["group"], "best")   # the over-target note would have shown there
        self.assertFalse(any(f["message"].startswith("Over target") for c in body["candidates"] for f in c["findings"]))
        self.assertEqual(next(c for c in body["candidates"] if c["id"] == "ben")["away"]["level"], "")
        # Their day: the lunch outlined, nothing else that day (from 07:00, the breakfast, to midnight, the night guard).
        self.assertEqual(ana["day"], {"slot": [11.76, 35.29], "segments": [], "marks": [41.18, 58.82],
                                      "title": "Friday 4 December, from 07:00 to midnight. This shift: 09:00–13:00. "
                                               "Nothing else that day."})
        # An open shift: nobody on it.
        self.assertEqual((body["current"], body["current_name"], body["current_person"]), (None, None, None))

    def test_the_person_on_the_shift_is_above_the_list_not_in_it(self):
        status, body = self.json("GET", "/api/months/2026-12/candidates?task=lunch&date=2026-12-03&position=0")
        self.assertEqual(status, 200)
        self.assertNotIn("ana", [c["id"] for c in body["candidates"]])
        self.assertEqual((body["current"], body["current_name"]), ("ana", "Ana B."))
        ana = body["current_person"]
        self.assertEqual((ana["id"], ana["name"]), ("ana", "Ana B."))
        # 16 h in the week of Monday 30 November and 12 h in December, this lunch's 4 h among them: no arrow.
        self.assertEqual(ana["load"]["week"]["figures"], [["after-over", "16"], ["of", " of 2.75 h"]])
        self.assertEqual(ana["load"]["month"]["figures"], [["after-over", "12"], ["of", " of 11.79 h"]])
        self.assertEqual([kind for kind, _, _ in ana["load"]["month"]["segments"]], ["now", "add", "add-over"])
        self.assertTrue(ana["load"]["title"].startswith("Week of Monday 30 November to Sunday 6 December: 16 h, "
                                                        "4 h of them this shift, "))
        self.assertIn(" December: 12 h, 4 h of them this shift, of 11.79 h.", ana["load"]["title"])
        self.assertEqual(ana["away"], {"level": "all", "text": "Away 20 Dec", "title": "Away all day 20 December"})
        self.assertEqual(set(ana) - {"id"}, set(body["candidates"][0]) - {"id"})   # the same as a person of the list
        # Their own shift is the outline of their day, not another shift of theirs.
        self.assertEqual(ana["day"], {"slot": [11.76, 35.29], "segments": [], "marks": [41.18, 58.82],
                                      "title": "Thursday 3 December, from 07:00 to midnight. This shift: 09:00–13:00. "
                                               "Nothing else that day."})

    def test_a_guest_on_the_shift(self):
        status, body = self.json("GET", "/api/months/2026-12/candidates?task=supper&date=2026-12-05&position=0")
        self.assertEqual(status, 200)
        self.assertEqual((body["current"], body["current_name"], body["current_person"]), ("Volunteer", "Volunteer", None))
        self.assertEqual(body["current_guest"], {"kind": "volunteer", "name": ""})
        self.assertEqual(len(body["candidates"]), 4)   # everyone on the list of people


class WeeklyLimitNextDoorTest(TwoMonthsServed, unittest.TestCase):
    """Ana does at most one shift a week; the week of 1 December starts on Monday 30 November."""

    def setUp(self):
        people = h.people()
        people[0].max_shifts_per_week = 1
        self.serve(people, create_month(h.catalog(), 2026, 11), h.month())

    def assign_on_the_30th(self):
        status, _ = self.json("POST", "/api/months/2026-11/assign",
                              {"task_id": "lunch", "date": "2026-11-30", "position": 0, "person_id": "ana"})
        self.assertEqual(status, 200)

    def test_accepting_skips_a_suggestion_over_the_weekly_limit(self):
        status, body = self.json("POST", "/api/months/2026-12/prefill", {"dates": ["2026-12-02"], "area_id": "kitchen"})
        hers = [p["key"] for p in body["proposals"] if p["person_id"] == "ana"]
        self.assertEqual(len(hers), 1)  # one shift that week, as her card says
        self.assign_on_the_30th()  # meanwhile, in November
        status, body = self.json("POST", "/api/months/2026-12/proposals/accept", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["skipped"], 1)
        task_id, iso, position = hers[0].split("|")
        self.assertNotIn("person", body["cells"][f"{task_id}|{iso}"]["slots"][int(position)])

    def test_an_exchange_over_the_weekly_limit_is_refused(self):
        self.assign_on_the_30th()
        status, _ = self.json("POST", "/api/months/2026-12/assign",
                              {"task_id": "supper", "date": "2026-12-02", "position": 0, "person_id": "ben"})
        self.assertEqual(status, 200)
        status, refused = self.json("POST", "/api/months/2026-12/swap", {
            "key": "lunch|2026-12-02|0", "person_id": "ben", "from": "supper|2026-12-02|0", "replacement": "ana"})
        self.assertEqual(status, 409)
        self.assertIn("Already has 1 shift that week (limit 1)", refused["error"])
        self.assertEqual(self.json("GET", "/api/months/2026-12")[1]["cells"]["supper|2026-12-02"]["slots"][0]["person"],
                         "ben")


class CopyOrMoveTasksTest(TwoMonthsServed, unittest.TestCase):
    """"Copy or move tasks": what the window shows, the copy itself on both sides, the refusals."""

    def setUp(self):
        self.serve(h.people(), create_month(h.catalog(), 2026, 11), h.month())

    def test_the_window_and_the_copy_in_a_month(self):
        setup = self.json("POST", "/api/months/2026-12/events/save",
                          {"event": {"name": "Winter festival", "start": "2026-12-04", "end": "2026-12-06"}})[1]
        festival = setup["events"][0]["id"]
        status, shown = self.json("GET", "/api/tasks/copy-choices?scope=2026-12&from=usual")
        self.assertEqual(status, 200)
        self.assertEqual((shown["scope"], shown["title"], shown["from"]["label"]),
                         ("2026-12", "Copy or move tasks", "Usual tasks of December 2026"))
        self.assertEqual([p["value"] for p in shown["places"]], [festival])
        status, done = self.json("POST", "/api/months/2026-12/tasks/copy",
                                 {"from": "usual", "to": festival, "ids": ["lunch", "night"], "move": False})
        self.assertEqual(status, 200)
        self.assertEqual(done["copy"]["text"], "2 tasks copied to Winter festival, from the usual tasks")
        self.assertEqual(sorted(t["name"] for t in done["events"][0]["tasks"]), ["Lunch cook", "Night guard"])
        self.assertEqual(done["history"]["undo"]["label"], done["copy"]["text"])
        shown = self.json("GET", f"/api/tasks/copy-choices?scope=2026-12&from={festival}")[1]
        self.assertEqual([p["value"] for p in shown["places"]], ["usual"])
        # Again: the event has those names already; nothing changes and it says why.
        status, refused = self.json("POST", "/api/months/2026-12/tasks/copy",
                                    {"from": "usual", "to": festival, "ids": ["lunch"]})
        self.assertEqual(status, 400)
        self.assertEqual(refused["error"], "Nothing copied: Lunch cook: Winter festival already has a task with this name.")
        self.assertEqual(refused["copy"]["copied"], 0)
        status, view = self.json("POST", "/api/months/2026-12/undo", {})
        self.assertEqual((status, view["did"]["text"]), (200, f"Undone: {done['copy']['text']}"))

    def test_the_copy_in_the_typical_month(self):
        made = self.json("POST", "/api/event-types/save", {"type": {"name": "Retreat"}})[1]
        retreat = made["event_types"][0]["id"]
        status, shown = self.json("GET", "/api/tasks/copy-choices?scope=typical")
        self.assertEqual((status, shown["from"]["label"], shown["places"][0]["value"]),
                         (200, "Usual tasks of the typical month", retreat))
        status, done = self.json("POST", "/api/tasks/copy", {"from": "usual", "to": retreat, "ids": ["supper"], "move": True})
        self.assertEqual(status, 200)
        self.assertEqual(done["copy"]["text"], "Task moved to the “Retreat” type: Supper cook")
        self.assertEqual([t["name"] for t in done["event_types"][0]["tasks"]], ["Supper cook"])
        self.assertTrue(next(t for t in done["catalog"]["tasks"] if t["id"] == "supper")["archived"])

    def test_refusals(self):
        for path, body in (("/api/months/2026-12/tasks/copy", {"from": "usual", "to": "gone", "ids": ["lunch"]}),
                           ("/api/months/2026-12/tasks/copy", {"from": "usual", "to": "usual", "ids": ["lunch"]}),
                           ("/api/months/2026-12/tasks/copy", {"from": "usual", "to": "usual", "ids": []}),
                           ("/api/tasks/copy", {"from": "usual", "to": "type-gone", "ids": ["lunch"]}),
                           ("/api/tasks/copy", {"from": "usual", "to": "usual", "ids": ["nothing"]})):
            status, answer = self.json("POST", path, body)
            self.assertEqual(status, 400, (path, body))
            self.assertTrue(answer["error"])
        self.assertEqual(self.json("GET", "/api/tasks/copy-choices?scope=2026-12&from=gone")[0], 400)
        self.assertEqual(self.json("GET", "/api/tasks/copy-choices?scope=2031-01")[0], 400)
        self.assertEqual(self.json("GET", "/api/months/2026-12/setup")[1]["history"]["undo"], None)  # nothing recorded

    def test_copying_changes_shared_data_so_it_needs_the_pen(self):
        for path in ("/api/tasks/copy", "/api/months/2026-12/tasks/copy"):
            self.assertIsNone(PEN_FREE.fullmatch(path), path)


if __name__ == "__main__":
    unittest.main()


class OtherComputerTest(unittest.TestCase):
    """A request from another computer is refused, even with the right token and host
    (as if the firewall were open and the server reachable)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store = Store(Path(self.tmp.name))
        store.save_catalog(h.catalog())
        store.save_people(h.people())
        store.save_month(h.month())
        self.server = create_server(App(store), TOKEN, 0)
        base = self.server.RequestHandlerClass

        class FromElsewhere(base):
            @property
            def client(self):
                return "192.168.1.57"

        self.server.RequestHandlerClass = FromElsewhere
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_refused_before_anything_else(self):
        for method, path in (("GET", "/"), ("GET", "/api/bootstrap"), ("GET", f"/print/2026-12/month?t={TOKEN}"),
                             ("POST", "/api/settings/save")):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.request(method, path, body=b"{}" if method == "POST" else None,
                         headers={"Host": f"127.0.0.1:{self.port}", TOKEN_HEADER: TOKEN, "Content-Type": "application/json"})
            response = conn.getresponse()
            self.assertEqual((response.status, response.read()), (403, b"Not allowed."), path)
            conn.close()


class OldAccessFileTest(unittest.TestCase):
    def test_left_over_password_file_is_removed_at_start(self):
        from rotaplanner.__main__ import forget_old_access
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "access.json"
            old.write_text('{"mode": "network", "allowed": ["192.168.1.57"], "password": {"hash": "x"}}')
            forget_old_access(Path(tmp))
            self.assertFalse(old.exists())
            forget_old_access(Path(tmp))  # nothing there: nothing happens
