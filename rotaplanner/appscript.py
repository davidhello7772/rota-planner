"""The coordinator's own Google script: Google Drive and e-mail without a Google Cloud project.

The coordinator pastes a small script made for them (``rotaplanner/scripts``)
into script.google.com and deploys it as a web app ("Execute as: Me", "Who has
access: Anyone"). Rota Planner then talks to its ``/exec`` address. Nobody has
to sign in from here, so the script itself decides whom it answers:

* **Signed requests.** Each request carries the time, a random ``nonce`` and
  ``mac = HMAC-SHA256(key, op \\n ts \\n nonce \\n body)``. The script holds the
  same key and refuses anything not signed with it, older than five minutes or
  already seen. The key itself never travels.
* **One redirect, to one place.** Google answers a request with a redirection
  to ``script.googleusercontent.com``, where the answer waits. That one is
  followed (a GET, with nothing of ours in it); no other ever is.
* **A script that does little.** Each script does only its few gestures
  (Drive: Rota Planner's sealed files in its own folder; e-mail: one message to
  one person) and asks Google for no more than it needs (``*.appscript.json``).

Problems are raised as ``ScriptError`` with a ``kind`` like a meeting place's
(``places.PlaceError``) and a message for the coordinator.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import math
import re
import secrets
import socket
import ssl
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urlsplit

from . import tls

SCRIPTS = Path(__file__).resolve().parent / "scripts"
PLACEHOLDER = "__ROTA_PLANNER_KEY__"
KEY_FORMAT = re.compile(r"^[0-9a-f]{64}\Z")
SCRIPT_HOST = "script.google.com"
ANSWER_HOST = "script.googleusercontent.com"
# /macros/s/<id>/exec, or /a/macros/<domain>/s/<id>/exec for a Google Workspace account.
EXEC_PATH = re.compile(r"^/(?:a/macros/[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,8}|macros)/s/[A-Za-z0-9_-]{20,200}/exec\Z")
TIMEOUT_SECONDS = 30
MAX_ANSWER_BYTES = 2_000_000
# After "busy" (Google's limits, or Drive in trouble for a moment): try again after this
# long. If it goes on, the courier waits longer by itself, round after round.
BUSY_WAIT_SECONDS = 60.0
ANYONE = ("The Google script does not let Rota Planner in. In the script editor: Deploy → Manage deployments → "
          "pencil (Edit): \"Execute as\" must be Me and \"Who has access\" must be Anyone, then Deploy. If \"Anyone\" "
          "is not offered, this Google account's administrator does not allow it: use a personal Google account "
          "for the script, or ask the administrator.")
NOT_OURS = ("That address did not answer like Rota Planner's script. Copy the \"Web app\" address (it ends in /exec) "
            "from Deploy → Manage deployments.")


class ScriptError(Exception):
    """The script could not do what was asked. ``kind``: offline, auth, refused,
    missing, full, busy, tls, other (as ``places.PlaceError``). The message is for the coordinator."""

    def __init__(self, kind: str, message: str, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.kind, self.retry_after = kind, retry_after


def check_url(text: str) -> str:
    """The script's web app address, checked and tidied (``https://script.google.com/…/exec``)."""
    try:
        parts = urlsplit(str(text or "").strip())
        port = parts.port
    except ValueError:
        raise ScriptError("other", NOT_OURS) from None
    if (parts.scheme != "https" or (parts.hostname or "").lower() != SCRIPT_HOST or port is not None
            or parts.username or parts.password or not EXEC_PATH.match(parts.path)):
        raise ScriptError("other", NOT_OURS)
    return f"https://{SCRIPT_HOST}{parts.path}"


def new_key() -> str:
    """A new key for a script: 32 random bytes, in hex."""
    return secrets.token_hex(32)


def derived_key(secret: bytes, purpose: bytes) -> str:
    """A script's key worked out from another key (the sync key): the same on
    every computer that has it, and that other key cannot be found from it."""
    return hmac.new(secret, purpose, hashlib.sha256).hexdigest()


def script_source(name: str) -> str:
    """The script as it is in the program (``scripts/<name>.gs``, then the door every
    script shares, ``scripts/door.gs``): its key not filled in, it never answers."""
    return (SCRIPTS / f"{name}.gs").read_text(encoding="utf-8") + (SCRIPTS / "door.gs").read_text(encoding="utf-8")


def script_text(name: str, key: str) -> str:
    """The script to paste, holding this key."""
    if not KEY_FORMAT.match(str(key or "")):
        raise ValueError("not a key")
    return script_source(name).replace(PLACEHOLDER, key)


def manifest_text(name: str) -> str:
    """The script's settings to paste (``appsscript.json``): only the access it needs."""
    return (SCRIPTS / f"{name}.appscript.json").read_text(encoding="utf-8")


def sign(key: str, op: str, ts: int, nonce: str, body: str) -> str:
    """The request's signature, as the script works it out."""
    return hmac.new(key.encode("ascii"), f"{op}\n{ts}\n{nonce}\n{body}".encode("utf-8"), hashlib.sha256).hexdigest()


def answer_limit(data_bytes: int) -> int:
    """The size of an answer carrying that many bytes (in base64, inside JSON)."""
    return math.ceil(data_bytes / 3) * 4 + 64_000


class Script:
    """One deployed script: its address and its key."""

    def __init__(self, url: str, key: str, connect: Optional[Callable[..., Any]] = None,
                 timeout: float = TIMEOUT_SECONDS) -> None:
        self.url = check_url(url)
        if not KEY_FORMAT.match(str(key or "")):
            raise ScriptError("auth", "The key of the Google script is missing: set it up again.")
        self.key = key
        self.path = urlsplit(self.url).path
        self.timeout = timeout
        self._connect = connect
        self.offset = 0.0  # Google's clock less this computer's, learnt when the script says the time is off

    # -- one call --------------------------------------------------------------

    def call(self, op: str, fields: Optional[Dict[str, Any]] = None, limit: int = MAX_ANSWER_BYTES) -> Dict[str, Any]:
        """The script's answer to one gesture (``{"ok": true, …}``), or ``ScriptError``."""
        answer = self._once(op, fields or {}, limit)
        if answer.get("error") == "stale" and isinstance(answer.get("now"), (int, float)) and math.isfinite(answer["now"]):
            # This computer's clock is off: sign with Google's time instead, once.
            self.offset = float(answer["now"]) / 1000 - time.time()
            answer = self._once(op, fields or {}, limit)
        error = answer.get("error")
        if error:
            raise _refusal(str(error), answer)
        if answer.get("ok") is not True:
            raise ScriptError("other", NOT_OURS)
        return answer

    def _once(self, op: str, fields: Dict[str, Any], limit: int) -> Dict[str, Any]:
        body = json.dumps(fields, separators=(",", ":"))
        ts = int((time.time() + self.offset) * 1000)
        nonce = secrets.token_hex(16)
        request = json.dumps({"op": op, "ts": ts, "nonce": nonce, "body": body,
                              "mac": sign(self.key, op, ts, nonce, body)}, separators=(",", ":")).encode("ascii")
        status, headers, data = self._fetch(SCRIPT_HOST, "POST", self.path, request,
                                            {"Content-Type": "application/json"}, limit)
        if status in (301, 302, 303, 307, 308):
            host, target = _where(headers.get("Location", ""))
            if host != ANSWER_HOST:
                # A Google sign-in page (the web app is not open to "Anyone"), or something else: never followed.
                raise ScriptError("refused", ANYONE)
            status, headers, data = self._fetch(ANSWER_HOST, "GET", target, None, {}, limit)
        return _parsed(status, headers, data)

    def _open(self, host: str) -> Callable[[], Any]:
        def opened() -> Any:
            if self._connect is not None:
                return self._connect(host, 443, self.timeout)
            return http.client.HTTPSConnection(host, 443, timeout=self.timeout, context=tls.context())
        return opened

    def _fetch(self, host: str, method: str, target: str, body: Optional[bytes], headers: Dict[str, str],
               limit: int) -> Tuple[int, Any, bytes]:
        sent = {"User-Agent": "RotaPlanner", "Accept": "application/json", "Connection": "close", **headers}
        if body is not None:
            sent["Content-Length"] = str(len(body))
        try:
            return tls.fetch(self._open(host), method, target, body, sent, limit, self.timeout)
        except tls.TooSlow:
            raise ScriptError("offline", "Google answers too slowly. Rota Planner will try again.") from None
        except tls.TooBig:
            raise ScriptError("other", "The Google script's answer is far too big.") from None
        except ssl.SSLCertVerificationError:
            raise ScriptError("tls", "Google's security certificate was refused, so nothing was sent (a network "
                                     "that inspects connections?).") from None
        except (socket.timeout, TimeoutError):
            raise ScriptError("offline", "Google did not answer in time.") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise ScriptError("offline", "Google cannot be reached. Is this computer connected to the internet?") from None


def _where(location: str) -> Tuple[str, str]:
    """(host, path and query) of a redirection, if it is https on the usual port, else ("", "")."""
    try:
        parts = urlsplit(location)
        port = parts.port
    except ValueError:
        return "", ""
    if parts.scheme != "https" or port is not None or parts.username or parts.password:
        return "", ""
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if any(ord(c) < 33 for c in target):
        return "", ""
    return (parts.hostname or "").lower(), target


def _parsed(status: int, headers: Any, data: bytes) -> Dict[str, Any]:
    """The script's JSON answer, or the error a Google page means."""
    if status == 404:
        raise ScriptError("missing", "No Google script answers at this address (deleted, or its deployment archived). "
                                     "Check the address in Deploy → Manage deployments.")
    if status in (401, 403):
        raise ScriptError("refused", ANYONE)
    if status == 429 or status >= 500:
        raise ScriptError("busy", "Google is busy: Rota Planner will try again shortly.", BUSY_WAIT_SECONDS)
    if status != 200:
        raise ScriptError("other", NOT_OURS)
    try:
        answer = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        page = data[:20000].lower()
        if b"accounts.google.com" in page or b"sign in" in page:
            raise ScriptError("refused", ANYONE) from None
        raise ScriptError("other", NOT_OURS) from None
    if not isinstance(answer, dict):
        raise ScriptError("other", NOT_OURS)
    return answer


def _refusal(code: str, answer: Dict[str, Any]) -> ScriptError:
    """The script's error code in plain words."""
    if code == "forbidden":
        return ScriptError("auth", "The Google script that answers holds another key than this computer's. Paste the "
                                   "script shown in Rota Planner again, save it, then deploy a new version "
                                   "(Deploy → Manage deployments → pencil (Edit) → Version: New version → Deploy).")
    if code == "stale":
        return ScriptError("other", "This computer's clock is far off: set its date and time right, then try again.")
    if code == "too_large":
        return ScriptError("full", "This is too large for the Google script.")
    if code == "not_found":
        return ScriptError("missing", "The file was not found in Google Drive.")
    if code == "busy":
        return ScriptError("busy", "Google is busy, or limits how often the script runs: Rota Planner will try "
                                   "again shortly.", BUSY_WAIT_SECONDS)
    if code == "denied":
        return ScriptError("refused", "Google did not let the script do this: something was not allowed when it was "
                                      "set up. Open the script, choose “authorise” and click Run, tick every line Google "
                                      "lists, and allow; then deploy a new version.")
    if code == "bad_request":
        return ScriptError("other", "The Google script refused the request. Is it an older version? Paste the script "
                                    "shown in Rota Planner again and deploy a new version.")
    detail = " ".join(str(answer.get("message") or "").split())[:150]
    return ScriptError("other", "The Google script failed on Google's side. Try again in a moment."
                       + (f" (Google said: {detail})" if detail else ""))
