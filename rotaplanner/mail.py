"""Optional: e-mailing each person their schedule, with their calendar file.

Off until the coordinator sets up a sending account (Settings › Schedules by e-mail) and a
test connection has worked. Until then nothing here ever connects anywhere.

- **The account** is kept in ``<data>/mail.json``: this computer only, never
  exported, never synchronised. The app password has to stay readable (it
  logs in), so this private file is the one place a secret is kept in clear;
  it is never sent to the screen.
- **Two ways to send**, the coordinator's choice: through a mail server with
  an app password (SMTP, Gmail by default), or through a small Google script
  in their own Google account (``appscript.py``, ``scripts/mail.gs``), which
  needs no app password. Either way the connection is encrypted with the
  certificate checked, and made only when a test or Send is asked for.
- **The script's key** is shown inside the script the coordinator pastes at
  Google (the set-up window, each time it is opened on this way of sending),
  and kept like the app password; it never travels otherwise. With several computers set up it
  is worked out from the sync key (``Sync.mail_link``), so one script serves
  them all.
- **Addresses** are kept with the people only when the coordinator chooses
  (``emails.py``). The coordinator gives a list of names and addresses when
  sending; each address is recognised by its fingerprint, else by the name,
  and those ticked "Remember" are kept with their person. Who was e-mailed for
  which version is recorded in the month (``Month.mailed``), never an address.
"""

from __future__ import annotations

import json
import re
import secrets
import smtplib
import ssl
import threading
import time
from dataclasses import dataclass
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import appscript, availability, emails, tls
from .model import Person
from .store import write_private_json

Json = Dict[str, Any]

FILE_NAME = "mail.json"
# The key made for a Google script before it is saved (this computer only, never exported).
PENDING_FILE = "mail-pending.json"
MAIL_VERSION = 1             # the script's own (``VERSION`` in scripts/mail.gs)
AT_ONCE = 8                  # messages in one call to the script: each call costs a second or more
SCRIPT_WAIT_SECONDS = 75     # a script asleep takes up to half a minute to wake
# The script cannot be used as it is: nothing more can work until it is put right.
STOPPING_KINDS = ("auth", "refused", "missing", "tls")
QUOTA = ("The day's limit for sending is reached (Google allows about 100 messages a day from a Gmail account; "
         "the script itself stops at 400). Send to the others tomorrow, with “Only those not e-mailed yet”.")
OTHER_KEY = ("The Google script at this address holds another key than this computer's. Paste the script shown here "
             "again, save it, and deploy a new version (Deploy → Manage deployments → pencil (Edit) → Version: New "
             "version → Deploy). If another computer sends through the same script, press “Remove” there afterwards "
             "and set it up again with the same address: both then use the same key.")
RETRIED_KINDS = ("offline", "busy")  # no answer, or try later: asked once more (a message already sent is not sent twice)
DEFAULT_HOST, DEFAULT_PORT = "smtp.gmail.com", 587
SECURITIES = ("starttls", "ssl")
TIMEOUT_SECONDS = 25
PAUSE_SECONDS = 0.4          # between two messages: gentle with the provider
MAX_ROWS = 1000
MAX_FAILURES_IN_A_ROW = 5    # then stop: something is wrong with the account or the network
ANGLE = re.compile(r"<\s*([^<>\s]+@[^<>\s]+)\s*>")
HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
NAME_WORDS = ("first name", "firstname", "last name", "lastname", "surname", "name", "prénom", "prenom", "nom")
WHO = ("all", "changed", "new")


class MailError(ValueError):
    """Something the coordinator must know (the message is for them)."""


@dataclass
class Outgoing:
    """One message to send. Lives in memory only, for the time of the sending."""

    person_id: str
    name: str
    address: str
    subject: str
    text: str
    calendar_name: str
    calendar: str


@dataclass
class Entry:
    """One line of the list given when sending."""

    row: int
    name: str
    address: str


# --------------------------------------------------------------------------
# The list of names and addresses given when sending
# --------------------------------------------------------------------------


def mask(address: str) -> str:
    """An address shown back for checking: "an•••@example.org"."""
    local, _, domain = address.partition("@")
    return f"{local[:2]}•••@{domain}"


def read_list(text: str = "", file_bytes: bytes = b"", filename: str = "") -> List[Entry]:
    """Names and addresses from a pasted list, a CSV or an Excel file.

    Any table works (the availability form's reply sheet as it is): the
    address is the cell that is an address; the name comes from the columns
    the first row calls a name, else from the first other cell. Lines such as
    ``Ana Berg <ana@example.org>`` work too.
    """
    table = availability.read_table(text, file_bytes, filename)
    entries: List[Entry] = []
    name_columns: List[int] = []
    for index, raw in enumerate(table[:MAX_ROWS]):
        cells = [" ".join(str(cell).split()) for cell in raw]
        address, others, where = "", [], -1
        for position, cell in enumerate(cells):
            found = ANGLE.search(cell)
            candidate = emails.normalise(found.group(1) if found else cell)
            if candidate and not address:
                address, where = candidate, position
                if found and cell[:found.start()].strip():
                    others.append((position, cell[:found.start()].strip().strip('"')))
            elif cell:
                others.append((position, cell))
        if not address:
            if index == 0:  # a first row without an address names the columns
                name_columns = [i for i, cell in enumerate(cells) if any(w in availability.norm(cell) for w in NAME_WORDS)
                                and "user" not in availability.norm(cell)]
            continue
        if name_columns:
            name = " ".join(cell for position, cell in others if position in name_columns or position == where)
        else:
            name = others[0][1] if others else ""
        entries.append(Entry(row=index, name=name[:80], address=address))
    return entries


def preview(entries: List[Entry], people: List[Person], shifts: Dict[str, List[Any]], salt: bytes,
            mailed: Dict[str, int], version: int) -> Json:
    """Who each address is, and who there is to write to. No address leaves here unmasked."""
    candidates = [p for p in people if not p.archived]
    by_id = {p.id: p for p in candidates}
    owners = emails.owners(candidates)
    rows: List[Json] = []
    values = [emails.fingerprint(entry.address, salt) for entry in entries]
    # A known address wins over a name: whoever is recognised by their address is taken first.
    taken: set = set()
    recognised_rows: set = set()
    for index, value in enumerate(values):
        if owners.get(value) and owners[value] not in taken:
            taken.add(owners[value])
            recognised_rows.add(index)
    for index, (entry, value) in enumerate(zip(entries, values)):
        owner = owners.get(value)
        suggestions: List[str] = []
        if owner:
            person_id, match = owner, "recognised"
            duplicate = index not in recognised_rows
        else:
            person_id, how, suggestions = availability.match_name(entry.name, candidates) if entry.name else (None, "none", [])
            match = {"exact": "name", "close": "check"}.get(how, "unknown")
            duplicate = bool(person_id) and person_id in taken
            if person_id and not duplicate and match == "name":
                taken.add(person_id)
        person = by_id.get(person_id) if person_id else None
        rows.append({
            "row": entry.row, "name": entry.name, "address": mask(entry.address), "person_id": person_id,
            "match": "duplicate" if duplicate else match, "suggestions": suggestions,
            # Sent by default when the address is theirs, or the name is exactly theirs.
            "send": match in ("recognised", "name") and not duplicate,
            "email_status": emails.status(person, value, owner),
            "remember": emails.remember_by_default(emails.status(person, value, owner), person),
        })
    with_shifts = [p for p in candidates if shifts.get(p.id)]
    return {
        "rows": rows,
        "people": [{
            "id": p.id, "name": p.name, "shifts": len(shifts[p.id]),
            "changed": any(s.changed for s in shifts[p.id]),
            "new": mailed.get(p.id, -1) != version,
        } for p in sorted(with_shifts, key=lambda p: p.name.lower())],
        "everyone": [{"id": p.id, "name": p.name} for p in sorted(candidates, key=lambda p: p.name.lower())],
        "version": version,
    }


def plan(person_ids: List[str], people: List[Person], shifts: Dict[str, List[Any]], mailed: Dict[str, int],
         version: int, who: str) -> Json:
    """Among the people chosen in the list, who gets a message; and who is concerned but
    not in the list. The one place this is decided: the screen shows it, Send follows it."""
    chosen = list(dict.fromkeys(person_ids))
    known = {p.id: p for p in people if not p.archived}
    send_to = [pid for pid in chosen if pid in known and wanted(who, shifts.get(pid, []), mailed.get(pid, -1), version)]
    concerned = [p for p in known.values() if wanted(who, shifts.get(p.id, []), mailed.get(p.id, -1), version)]
    missing = sorted((p.name for p in concerned if p.id not in set(chosen)), key=str.lower)
    return {"send_to": send_to, "count": len(send_to), "missing": missing,
            "no_shift": sum(1 for pid in chosen if pid in known and not shifts.get(pid))}


def wanted(who: str, person_shifts: List[Any], last_mailed: int, version: int) -> bool:
    """Is this person among those to write to? (everyone with shifts · only where
    something changed since the published version · only those not yet e-mailed for it)"""
    if not person_shifts:
        return False
    if who == "changed":
        return any(s.changed for s in person_shifts)
    if who == "new":
        return last_mailed != version
    return True


# --------------------------------------------------------------------------
# The account, and sending
# --------------------------------------------------------------------------


def _connect(settings: Json) -> Any:
    """A logged-in connection to the mail server, encrypted, its certificate checked."""
    context = tls.context()
    if settings["security"] == "ssl":
        client: Any = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=TIMEOUT_SECONDS, context=context)
    else:
        client = smtplib.SMTP(settings["host"], settings["port"], timeout=TIMEOUT_SECONDS)
        client.ehlo()
        client.starttls(context=context)
        client.ehlo()
    client.login(settings["address"], settings["password"])
    return client


def explain(error: BaseException, host: str = "") -> str:
    """A mail error in plain words."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return ("The mail server refused the app password. Check the address and the code, that 2-Step Verification "
                "is on for the account, and that the code was not removed.")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "The address was refused by the mail server."
    if isinstance(error, smtplib.SMTPSenderRefused):
        return "The mail server refused the sending address."
    if isinstance(error, smtplib.SMTPDataError):
        return "The mail server refused the message (too many messages today, perhaps)."
    if isinstance(error, ssl.SSLError):
        return "The connection to the mail server could not be secured, so nothing was sent."
    if isinstance(error, smtplib.SMTPException):
        return "The mail server answered with an error."
    if isinstance(error, OSError):
        return f"The mail server{f' ({host})' if host else ''} could not be reached. Is this computer connected to the internet?"
    return "Something went wrong while sending."


class Mail:
    """The sending account of one data folder, and the sending in progress."""

    def __init__(self, root: Path, connect: Callable[[Json], Any] = _connect, pause: float = PAUSE_SECONDS,
                 script_connect: Optional[Callable[..., Any]] = None) -> None:
        self.path = Path(root) / FILE_NAME
        self.pending_path = Path(root) / PENDING_FILE
        self.connect = connect
        self.script_connect = script_connect  # a pretend Google, for tests
        self.pause = pause
        self._lock = threading.RLock()
        self._settings: Optional[Json] = None
        self._job: Json = {"running": False, "total": 0, "sent": 0, "failed": [], "stopped": False, "done": False, "problem": ""}
        self._stop = threading.Event()
        self._load()

    # -- the account ----------------------------------------------------------

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("method") == "script":
                if not appscript.KEY_FORMAT.match(str(data["key"])):
                    raise ValueError
                self._settings = {
                    "method": "script", "url": appscript.check_url(data["url"]), "key": str(data["key"]),
                    "address": emails.normalise(str(data.get("address") or "")) or "",
                    "name": str(data.get("name") or "")[:80], "verified": bool(data.get("verified")),
                }
                return
            self._settings = {
                "method": "smtp",
                "address": emails.normalise(data["address"]), "name": str(data.get("name") or "")[:80],
                "password": str(data["password"]), "host": str(data.get("host") or DEFAULT_HOST),
                "port": int(data.get("port") or DEFAULT_PORT),
                "security": data.get("security") if data.get("security") in SECURITIES else "starttls",
                "verified": bool(data.get("verified")),
            }
            if not self._settings["address"] or not self._settings["password"] or not HOST.match(self._settings["host"]):
                self._settings = None
        except (OSError, ValueError, KeyError, TypeError, appscript.ScriptError):
            self._settings = None  # unreadable: as if not set up

    @property
    def configured(self) -> bool:
        """Set up, and a test connection has worked."""
        return bool(self._settings and self._settings["verified"])

    def describe(self) -> Json:
        """For the screen: never the app password, never the script's key."""
        with self._lock:
            s = self._settings
            smtp = bool(s) and s["method"] == "smtp"
            return {
                "configured": self.configured, "has_password": bool(s),
                "method": s["method"] if s else "",
                "address": s["address"] if s else "", "name": s["name"] if s else "",
                "url": s["url"] if s and not smtp else "",
                "host": s["host"] if smtp else DEFAULT_HOST, "port": s["port"] if smtp else DEFAULT_PORT,
                "security": s["security"] if smtp else "starttls",
            }

    # -- through a Google script -------------------------------------------------

    def _script_key(self, link: str = "", make: bool = False) -> str:
        """The key of the Google script: the one already kept (a set-up that works is
        never changed by itself), else the one every computer works out (``link``,
        with several computers set up), else the one made for the script shown here
        (``make``: made now). The script shown and the key saved always go by this."""
        with self._lock:
            if self._settings and self._settings["method"] == "script":
                return self._settings["key"]
            if link:
                return link
            try:
                key = str(json.loads(self.pending_path.read_text(encoding="utf-8"))["key"])
            except (OSError, ValueError, KeyError, TypeError):
                key = ""
            if not appscript.KEY_FORMAT.match(key):
                key = ""
            if not key and make:
                key = appscript.new_key()
                write_private_json(self.pending_path, {"key": key})
            return key

    def script(self, link: str = "") -> Json:
        """The Google script to paste and its settings (``appsscript.json``)."""
        return {"script": appscript.script_text("mail", self._script_key(link, make=True)),
                "manifest": appscript.manifest_text("mail")}

    def _save_script(self, data: Json, link: str) -> None:
        try:
            url = appscript.check_url(str(data.get("url") or ""))
        except appscript.ScriptError as error:
            raise MailError(str(error)) from None
        key = self._script_key(link)
        if not key:
            raise MailError("Make the script first: copy it from this window and follow the steps at Google.")
        name = " ".join(str(data.get("name") or "").split())[:80]
        kept = self._settings if self._settings and self._settings["method"] == "script" else None
        same = bool(kept) and (kept["url"], kept["key"]) == (url, key)
        self._settings = {"method": "script", "url": url, "key": key, "name": name,
                          "address": kept["address"] if same else "", "verified": bool(same and kept["verified"])}
        write_private_json(self.path, self._settings)

    def _script(self, settings: Json) -> appscript.Script:
        return appscript.Script(settings["url"], settings["key"], connect=self.script_connect, timeout=SCRIPT_WAIT_SECONDS)

    def _test_script(self, settings: Json) -> str:
        """The script answers, is this version, and sends one message to its own account."""
        try:
            script = self._script(settings)
            hello = script.call("hello")
            if hello.get("version") != MAIL_VERSION:
                raise MailError("The Google script is another version than this program's. Paste the script shown "
                                "here again and deploy a new version.")
            address = emails.normalise(str(hello.get("address") or ""))
            if not address:
                raise MailError("Google did not say which account the script sends from. Run “authorise” in the "
                                "script again and allow every line.")
            answer = script.call("send", {"name": settings["name"], "messages": [{
                "to": address, "subject": "Rota Planner: test",
                "text": "This is a test from Rota Planner.\n\nIf you read it, sending schedules by e-mail works."}]})
        except appscript.ScriptError as error:
            raise MailError(_words(error)) from None
        result = (answer.get("results") or [""])[0] if isinstance(answer.get("results"), list) else ""
        if result != "sent":
            raise MailError(QUOTA if result == "quota" else "Google did not send the test message. Try again in a moment.")
        with self._lock:
            if self._settings and self._settings.get("key") == settings["key"] and self._settings.get("url") == settings["url"]:
                self._settings.update(address=address, verified=True)
                write_private_json(self.path, self._settings)
                self.pending_path.unlink(missing_ok=True)
        return address

    def save(self, data: Json, link: str = "") -> None:
        """Set or change the account (or the Google script: ``link`` is its key when
        several computers are set up). It counts as set up once ``test`` has worked."""
        with self._lock:
            if self._job["running"]:
                raise MailError("Messages are being sent: wait until it is finished.")
            if data.get("method") == "script":
                self._save_script(data, link)
                return
            kept = self._settings if self._settings and self._settings["method"] == "smtp" else None
            address = emails.normalise(str(data.get("address") or ""))
            if not address:
                raise MailError("Give the address of the account that sends, such as rota@example.org.")
            password = re.sub(r"\s+", "", str(data.get("password") or ""))  # Google shows it in four groups
            host = str(data.get("host") or DEFAULT_HOST).strip().lower()
            # The code kept is for this account on this server: it is never sent to another one.
            if not password and kept and (address, host) == (kept["address"], kept["host"]):
                password = kept["password"]
            if not password:
                raise MailError("Paste the app password of the account"
                                + (" again: the address or the server changed." if kept else "."))
            if len(password) > 200:
                raise MailError("This app password is too long.")
            if not HOST.match(host):
                raise MailError("The mail server's name does not look right.")
            try:
                port = int(data.get("port") or DEFAULT_PORT)
            except (TypeError, ValueError):
                raise MailError("The port is a number, such as 587.") from None
            if not 1 <= port <= 65535:
                raise MailError("The port is a number, such as 587.")
            security = data.get("security") if data.get("security") in SECURITIES else ("ssl" if port == 465 else "starttls")
            name = " ".join(str(data.get("name") or "").split())[:80]
            fresh = {"method": "smtp", "address": address, "name": name, "password": password, "host": host, "port": port,
                     "security": security}
            same = bool(kept) and all(kept[k] == fresh[k] for k in ("address", "password", "host", "port", "security"))
            self._settings = {**fresh, "verified": bool(same and kept["verified"])}
            write_private_json(self.path, self._settings)

    def remove(self) -> None:
        """Turn e-mail off again: the account and its app password (or the script's key) are forgotten."""
        with self._lock:
            if self._job["running"]:
                raise MailError("Messages are being sent: wait until it is finished.")
            self._settings = None
            self.path.unlink(missing_ok=True)
            self.pending_path.unlink(missing_ok=True)

    def test(self) -> str:
        """Connect, log in, and send one message to the account itself. Returns its address."""
        with self._lock:
            if not self._settings:
                raise MailError("Save the account first.")
            settings = dict(self._settings)
        if settings["method"] == "script":
            return self._test_script(settings)
        message = self.build(settings, settings["address"], settings["name"] or "Rota Planner", "Rota Planner: test",
                             "This is a test from Rota Planner.\n\nIf you read it, sending schedules by e-mail works.")
        try:
            client = self.connect(settings)
            try:
                client.send_message(message)
            finally:
                _quit(client)
        except Exception as error:  # noqa: BLE001 — every failure is explained the same way
            raise MailError(explain(error, settings["host"])) from None
        with self._lock:
            if self._settings and all(self._settings[k] == settings[k] for k in ("address", "password", "host", "port")):
                self._settings["verified"] = True
                write_private_json(self.path, self._settings)
        return settings["address"]

    @staticmethod
    def build(settings: Json, address: str, name: str, subject: str, text: str,
              calendar_name: str = "", calendar: str = "") -> EmailMessage:
        """One message to one person. ``EmailMessage`` refuses line breaks in headers."""
        local, _, domain = address.partition("@")
        sender_local, _, sender_domain = settings["address"].partition("@")
        message = EmailMessage()
        message["From"] = Address(display_name=settings["name"], username=sender_local, domain=sender_domain)
        message["To"] = Address(display_name=" ".join(name.split())[:80], username=local, domain=domain)
        message["Subject"] = " ".join(subject.split())[:150]
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain=sender_domain)
        message.set_content(text)
        if calendar:
            message.add_attachment(calendar.encode("utf-8"), maintype="text", subtype="calendar",
                                   filename=calendar_name or "rota.ics", params={"method": "PUBLISH", "charset": "utf-8"})
        return message

    # -- sending ---------------------------------------------------------------

    def status(self) -> Json:
        """Counts and names only: no address."""
        with self._lock:
            return {**self._job, "failed": list(self._job["failed"])}

    def stop(self) -> None:
        self._stop.set()

    def send(self, outgoing: List[Outgoing], on_sent: Callable[[str], None]) -> None:
        """Send in the background, one message per person. ``on_sent`` is told each
        person reached, at once: closing the program half-way loses no record."""
        with self._lock:
            if not self.configured:
                raise MailError("Sending by e-mail is not set up (Settings › Schedules by e-mail).")
            if self._job["running"]:
                raise MailError("Messages are already being sent.")
            if not outgoing:
                raise MailError("Nobody to send to.")
            settings = dict(self._settings or {})
            self._job = {"running": True, "total": len(outgoing), "sent": 0, "failed": [], "stopped": False, "done": False, "problem": ""}
            self._stop.clear()
        run = self._run_script if settings["method"] == "script" else self._run
        threading.Thread(target=run, args=(settings, list(outgoing), on_sent), name="mail-send", daemon=True).start()

    def _went(self, item: Outgoing, on_sent: Callable[[str], None]) -> None:
        """One message is on its way: counted, and the person remembered as written to."""
        with self._lock:
            self._job["sent"] += 1
        try:
            on_sent(item.person_id)
        except Exception:  # noqa: BLE001 — the message went; a record that fails must not stop the rest
            pass

    def _finish(self, outgoing: List[Outgoing], problem: str) -> None:
        outgoing.clear()  # the addresses are not kept
        with self._lock:
            self._job.update(running=False, done=True, stopped=self._stop.is_set(), problem=problem)

    def _run_script(self, settings: Json, outgoing: List[Outgoing], on_sent: Callable[[str], None]) -> None:
        """Through the Google script, a few messages in each call. Each message has a
        number of its own for this sending: asked twice (no answer the first time),
        the script sends it once."""
        problem, failures_in_a_row = "", 0
        try:
            script = self._script(settings)
            for start in range(0, len(outgoing), AT_ONCE):
                if self._stop.is_set():
                    break
                batch = outgoing[start:start + AT_ONCE]
                fields = {"name": settings["name"], "messages": [
                    {"id": secrets.token_hex(8), "to": item.address, "subject": " ".join(item.subject.split())[:150],
                     "text": item.text, "calendar": item.calendar, "calendar_name": item.calendar_name or "rota.ics"}
                    for item in batch]}
                try:
                    try:
                        answer = script.call("send", fields)
                    except appscript.ScriptError as error:
                        if error.kind not in RETRIED_KINDS or self._stop.is_set():
                            raise
                        answer = script.call("send", fields)
                    results = answer.get("results")
                    if not isinstance(results, list) or len(results) != len(batch):
                        raise appscript.ScriptError("other", appscript.NOT_OURS)
                except appscript.ScriptError as error:
                    for item in batch:
                        self._failed(item.name, _words(error))
                    failures_in_a_row += 1
                    if error.kind in STOPPING_KINDS or failures_in_a_row >= 2:
                        problem = _words(error) if error.kind in STOPPING_KINDS else f"Stopped: {error}"
                        break
                    continue
                failures_in_a_row = 0
                for item, result in zip(batch, results):
                    if result == "sent":
                        self._went(item, on_sent)
                    elif result == "quota":
                        problem = QUOTA
                        self._failed(item.name, "Not sent: the day's limit was reached.")
                    else:
                        self._failed(item.name, "The address was refused." if result == "bad_address"
                                     else "Google did not send this message.")
                if problem:
                    break
        except appscript.ScriptError as error:  # the address or the key kept is not usable
            problem = _words(error)
        finally:
            self._finish(outgoing, problem)

    def _run(self, settings: Json, outgoing: List[Outgoing], on_sent: Callable[[str], None]) -> None:
        problem, client, failures_in_a_row = "", None, 0
        try:
            for item in outgoing:
                if self._stop.is_set():
                    break
                try:
                    message = self.build(settings, item.address, item.name, item.subject, item.text,
                                         item.calendar_name, item.calendar)
                except Exception:  # noqa: BLE001 — an address the mail format refuses: only this person
                    self._failed(item.name, "This address cannot be used.")
                    continue
                if client is None:
                    try:
                        client = self.connect(settings)
                    except Exception as error:  # noqa: BLE001 — no connection, or refused: nothing more can work
                        problem = explain(error, settings["host"])
                        break
                try:
                    client.send_message(message)
                    failures_in_a_row = 0
                    self._went(item, on_sent)
                except smtplib.SMTPRecipientsRefused as error:
                    self._failed(item.name, explain(error))
                except Exception as error:  # noqa: BLE001 — one message failing must not lose the others
                    self._failed(item.name, explain(error, settings["host"]))
                    _quit(client)
                    client = None  # a fresh connection for the next one
                    failures_in_a_row += 1
                    if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                        problem = "Several messages in a row could not be sent: stopped. " + explain(error, settings["host"])
                        break
                if self.pause:
                    time.sleep(self.pause)
        finally:
            _quit(client)
            self._finish(outgoing, problem)

    def _failed(self, name: str, reason: str) -> None:
        with self._lock:
            self._job["failed"].append({"name": name, "reason": reason})


def _words(error: appscript.ScriptError) -> str:
    """What the Google script's trouble means for the sending, in plain words."""
    return OTHER_KEY if error.kind == "auth" else str(error)


def _quit(client: Any) -> None:
    if client is None:
        return
    try:
        client.quit()
    except Exception:  # noqa: BLE001 — closing a broken connection may fail: no matter
        pass
