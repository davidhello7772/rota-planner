"""A pretend Google script for the tests: Google's redirection and the Drive
script's gestures (``rotaplanner/scripts/drive.gs``), on this computer only.
``ops`` counts the gestures asked of it, to check that they stay few.

It answers on 127.0.0.1; ``connect`` (given to a place as ``connect=``) sends
there whatever host is asked for, and remembers which hosts were. As Google
does, a POST to the script is answered with a redirection to
script.googleusercontent.com, where the answer waits once. It can pretend to
be in trouble (``mode``): "ok", "signin" (the web app is not open to Anyone),
"html" (a page that is not the script), "missing" (no script there), "busy",
"elsewhere" (a redirection to another host), "quota" (Google's limit reached
inside the script). Its clock can be moved (``skew``, in seconds).
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Tuple
from urllib.parse import parse_qs, urlsplit

KEY = "ab" * 32
SCRIPT_ID = "AKfycbx" + "Q" * 50
URL = f"https://script.google.com/macros/s/{SCRIPT_ID}/exec"
NAME = re.compile(r"^(rota|pen)-c-[0-9a-f]{12}\.rpsync\Z")
BASE64 = re.compile(r"^[A-Za-z0-9+/]*={0,2}\Z")
VERSION = 2
WITH_ONE, WITH_ALL = 3 * 1024 * 1024, 6 * 1024 * 1024


class FakeScript:
    def __init__(self, key: str = KEY) -> None:
        self.key = key
        self.mode = "ok"
        self.skew = 0.0
        self.version = VERSION
        self.files: Dict[str, Tuple[str, int, str]] = {}  # name -> (base64 text, modified in ms, id)
        self.hosts: List[str] = []
        self.requests: List[Tuple[str, str, Dict[str, str], bytes]] = []  # (method, host, headers, body)
        self.seen: set = set()
        self.ops: List[str] = []
        self.lock = threading.Lock()
        self._waiting: Dict[str, bytes] = {}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args) -> None:
                pass

            def _send(self, status: int, body: bytes = b"", headers: Dict[str, str] = None) -> None:
                self.send_response_only(status)
                self.send_header("Content-Length", str(len(body)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with owner.lock:
                    owner.requests.append(("POST", self.headers.get("Host", ""), dict(self.headers), body))
                    mode = owner.mode
                if mode == "missing":
                    return self._send(404, b"<html>Not found</html>", {"Content-Type": "text/html"})
                if mode == "busy":
                    return self._send(429, b"<html>Too many</html>", {"Content-Type": "text/html"})
                if mode == "html":
                    return self._send(200, b"<html><body>Script function not found: doPost</body></html>",
                                      {"Content-Type": "text/html"})
                if mode == "signin":
                    return self._send(302, b"", {"Location": "https://accounts.google.com/ServiceLogin?continue=x"})
                if mode == "elsewhere":
                    return self._send(302, b"", {"Location": "https://example.org/macros/echo?user_content_key=x"})
                answer = json.dumps(owner.answer(body)).encode("utf-8")
                ticket = secrets.token_urlsafe(24)
                with owner.lock:
                    owner._waiting[ticket] = answer
                self._send(302, b"", {"Location": f"https://script.googleusercontent.com/macros/echo?user_content_key={ticket}&lib=M1"})

            def do_GET(self) -> None:
                with owner.lock:
                    owner.requests.append(("GET", self.headers.get("Host", ""), dict(self.headers), b""))
                parts = urlsplit(self.path)
                ticket = parse_qs(parts.query).get("user_content_key", [""])[0]
                with owner.lock:
                    answer = owner._waiting.pop(ticket, None)
                if parts.path != "/macros/echo" or answer is None:
                    return self._send(404, b"<html>Not found</html>", {"Content-Type": "text/html"})
                self._send(200, answer, {"Content-Type": "application/json; charset=utf-8"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    # -- what a place is given -------------------------------------------------

    def connect(self, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        with self.lock:
            self.hosts.append(host)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        original = connection.putrequest

        def putrequest(method, url, skip_host=False, skip_accept_encoding=False):
            original(method, url, skip_host=True, skip_accept_encoding=skip_accept_encoding)
            connection.putheader("Host", host)
        connection.putrequest = putrequest
        return connection

    def now_ms(self) -> int:
        return int((time.time() + self.skew) * 1000)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # -- the script (as scripts/drive.gs) ----------------------------------------

    def answer(self, raw: bytes) -> dict:
        try:
            request = json.loads(raw.decode("utf-8"))
        except ValueError:
            return {"error": "bad_request"}
        if (not isinstance(request, dict) or not isinstance(request.get("op"), str)
                or not isinstance(request.get("body"), str) or not isinstance(request.get("nonce"), str)
                or not isinstance(request.get("mac"), str) or not isinstance(request.get("ts"), int)):
            return {"error": "bad_request"}
        message = f"{request['op']}\n{request['ts']}\n{request['nonce']}\n{request['body']}"
        expected = hmac.new(self.key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request["mac"], expected):
            return {"error": "forbidden"}
        if abs(self.now_ms() - request["ts"]) > 5 * 60 * 1000:
            return {"error": "stale", "now": self.now_ms()}
        with self.lock:
            if request["nonce"] in self.seen:
                return {"error": "forbidden"}
            self.seen.add(request["nonce"])
        try:
            fields = json.loads(request["body"])
        except ValueError:
            return {"error": "bad_request"}
        if self.mode == "quota":
            return {"error": "busy"}
        return self.handle(request["op"], fields)

    def handle(self, op: str, fields: dict) -> dict:
        """One gesture, once the request is let in (the Drive script's)."""
        name = str(fields.get("name") or "")
        known = fields.get("known") if isinstance(fields.get("known"), dict) else {}
        with self.lock:
            self.ops.append(op)
            if op == "hello" or op == "check":
                return {"ok": True, "version": self.version, "now": self.now_ms()}
            if op == "list":
                return self._listing(known, "")
            if not NAME.match(name):
                return {"error": "bad_request"}
            if op == "read":
                if name not in self.files:
                    return {"error": "not_found"}
                return {"ok": True, "data": self.files[name][0]}
            if op == "write":
                data = str(fields.get("data") or "")
                if not data or not BASE64.match(data):
                    return {"error": "bad_request"}
                ident = self.files[name][2] if name in self.files else secrets.token_urlsafe(20)
                modified = max(self.now_ms(), self.files[name][1] + 1 if name in self.files else 0)
                self.files[name] = (data, modified, ident)
                return self._listing(known, name)
            if op == "delete":
                self.files.pop(name, None)
                return self._listing(known, name)
        return {"error": "bad_request"}

    def _listing(self, known: dict, skip: str) -> dict:
        """The files, with the text of those the asker does not have yet (small ones first)."""
        files, wanted, total, contents = [], [], 0, {}
        for name, (text, modified, ident) in self.files.items():
            size = len(text) * 3 // 4
            files.append({"name": name, "id": ident, "modified": modified, "size": size})
            if name != skip and len(text) <= WITH_ONE and known.get(name) != f"{ident}|{modified}|{size}":
                wanted.append(name)
        for name in sorted(wanted, key=lambda n: len(self.files[n][0])):
            total += len(self.files[name][0])
            if total <= WITH_ALL:
                contents[name] = self.files[name][0]
        return {"ok": True, "now": self.now_ms(), "files": files, "contents": contents}


ADDRESS = re.compile(r"^[^\s@<>,;:\"()\[\]\\]{1,64}@[^\s@<>,;:\"()\[\]\\]{1,190}\.[^\s@<>,;:\"()\[\]\\.]{2,24}\Z")


class FakeMailScript(FakeScript):
    """The script that sends (``rotaplanner/scripts/mail.gs``): what it "sent" is kept
    in ``sent``; ``room`` is what Google still allows today."""

    def __init__(self, key: str = KEY, address: str = "rota@example.org") -> None:
        super().__init__(key)
        self.version = 1
        self.address = address
        self.room = 100
        self.sent: List[dict] = []
        self.sender = ""
        self.refuse: set = set()  # addresses the script turns down
        self.ids: set = set()     # the messages already sent, by their number
        self.lose = 0             # this many answers are lost on the way back

    def handle(self, op: str, fields: dict) -> dict:
        with self.lock:
            self.ops.append(op)
            if op == "hello":
                return {"ok": True, "version": self.version, "now": self.now_ms(), "address": self.address, "left": self.room}
            messages = fields.get("messages")
            if op != "send" or not isinstance(messages, list) or not messages or len(messages) > 10:
                return {"error": "bad_request"}
            results = []
            for message in messages:
                to = message.get("to") if isinstance(message, dict) else None
                if not isinstance(to, str) or not ADDRESS.match(to) or to in self.refuse:
                    results.append("bad_address" if isinstance(to, str) else "failed")
                elif not isinstance(message.get("text"), str) or not message["text"]:
                    results.append("failed")
                elif message.get("id") and message["id"] in self.ids:
                    results.append("sent")  # already, when it was first asked for
                elif self.room < 1:
                    results.append("quota")
                else:
                    self.room -= 1
                    self.sender = str(fields.get("name") or "")
                    self.sent.append(message)
                    self.ids.add(message.get("id"))
                    results.append("sent")
            if self.lose:  # the messages went, the answer does not arrive
                self.lose -= 1
                return {"error": "busy"}
            return {"ok": True, "results": results, "left": self.room}
