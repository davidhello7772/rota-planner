"""Where the computers meet: a place that holds one small file per computer.

Three kinds, with the same few gestures (``list``, ``read``, ``write``,
``delete``, ``check``), so that synchronisation (``sync.py``) does not care
which one it talks to, and another kind can be added later:

* ``FolderPlace``: a shared folder already on this computer (Google Drive,
  Synology Drive, a network folder).
* ``WebDavPlace``: a WebDAV server on the internet (Koofr, Nextcloud…), with
  nothing to install. HTTPS with the certificate checked, a user name and an
  app password, no redirect ever followed (the password goes nowhere else).
* ``DrivePlace``: Google Drive, through the coordinator's own Google script
  (``appscript.py``): nothing to install, no Drive program needed, any system.

Everything stored there is already encrypted by ``sync.py``; a place only
sees file names, sizes and times. Problems are raised as ``PlaceError`` with
a ``kind`` the program can act on and a message for the coordinator.
"""

from __future__ import annotations

import base64
import binascii
import http.client
import math
import os
import re
import secrets
import socket
import ssl
import stat
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree
from xml.parsers import expat as pyexpat

from . import appscript, tls
from .xlsx_read import SAFE_EXPAT  # older XML parsers can be made to freeze

# The only names a place is asked about: a computer's data file and its "pen" note.
NAME = re.compile(r"^(rota|pen)-(c-[0-9a-f]{12})\.rpsync\Z")
MAX_FILE_BYTES = 40_000_000    # one computer's whole data, sealed: far more than it ever is
MAX_LISTING_BYTES = 2_000_000
TIMEOUT_SECONDS = 20
# A file "locked" by the server (answer 423: another computer is reading or writing it
# at that very moment) is asked for again after these pauses, then said to be busy.
LOCKED_WAITS = (0.5, 1.5)
LOOPBACK = ("127.0.0.1", "localhost", "::1")
PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop>'
            b"<d:getetag/><d:getcontentlength/><d:getlastmodified/></d:prop></d:propfind>")


class PlaceError(Exception):
    """The place could not do what was asked. ``kind``: offline, auth, refused,
    missing, full, busy, tls, moved, folder, other. The message is for the coordinator."""

    def __init__(self, kind: str, message: str, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.kind, self.retry_after = kind, retry_after


class Entry(NamedTuple):
    signature: str   # changes whenever the file changes
    modified: float  # when it was last written, by the place's clock
    size: int


class Listing(NamedTuple):
    files: Dict[str, Entry]
    now: float       # the place's clock at the time of the listing


# --------------------------------------------------------------------------
# A shared folder
# --------------------------------------------------------------------------


class FolderPlace:
    kind = "folder"
    local = True  # looking costs nothing: the screens may look at once
    # Seconds between two rounds of the courier, and while someone is at the screen (every
    # kind of place says its own).
    rounds, watched = 20, 20

    def __init__(self, folder: str) -> None:
        self.folder = Path(folder)

    def describe(self) -> Dict[str, Any]:
        return {"kind": "folder", "folder": str(self.folder), "label": str(self.folder)}

    def _there(self) -> None:
        if not self.folder.is_dir():
            raise PlaceError("folder", "The shared folder was not found. Is the drive connected?")

    def list(self) -> Listing:
        self._there()
        files = {}
        try:
            for path in self.folder.iterdir():
                if NAME.match(path.name):
                    stat = path.stat()
                    files[path.name] = Entry(f"{stat.st_mtime_ns}-{stat.st_size}", stat.st_mtime, stat.st_size)
        except OSError:
            raise PlaceError("folder", "The shared folder cannot be read.") from None
        return Listing(files, time.time())

    def read(self, name: str, limit: int = MAX_FILE_BYTES) -> bytes:
        _named(name)
        path = self.folder / name
        try:
            # A plain file only (never a link, a pipe or a device), and never more than the limit.
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise PlaceError("other", "Something in the shared folder is not a plain file.")
            with open(path, "rb") as handle:
                data = handle.read(limit + 1)
        except OSError:
            raise PlaceError("missing", "A file in the shared folder cannot be read.") from None
        if len(data) > limit:
            raise PlaceError("other", "A file in the shared folder is far too big to be Rota Planner data.")
        return data

    def write(self, name: str, data: bytes) -> None:
        _named(name)
        self._there()
        own = self.folder / name
        temporary = own.with_name(f".{name}.{secrets.token_hex(4)}.tmp")
        try:
            temporary.write_bytes(data)
            os.replace(temporary, own)
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass
            raise PlaceError("folder", "Rota Planner cannot write in the shared folder.") from None

    def delete(self, name: str) -> None:
        _named(name)
        try:
            (self.folder / name).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise PlaceError("folder", "Rota Planner cannot write in the shared folder.") from None

    def check(self) -> None:
        if not self.folder.is_absolute():
            raise PlaceError("folder", "Give the full path of the shared folder, for example "
                                       "/home/you/Google Drive/Rota or G:\\My Drive\\Rota.")
        if not self.folder.is_dir():
            raise PlaceError("folder", "This folder was not found. Is the drive connected, and the folder created?")
        probe = self.folder / f".rota-planner-check-{secrets.token_hex(4)}"
        try:
            probe.write_bytes(b"")
            probe.unlink()
        except OSError:
            raise PlaceError("folder", "Rota Planner cannot write in this folder.") from None


def _named(name: str) -> None:
    if not NAME.match(name):
        raise PlaceError("other", "Not a Rota Planner file name.")


# --------------------------------------------------------------------------
# A WebDAV server
# --------------------------------------------------------------------------


def webdav_address(url: str) -> Tuple[str, str, int, str]:
    """(scheme, host, port, path ending with /) of a WebDAV folder address, checked."""
    text = str(url or "").strip()
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text if text else text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise PlaceError("other", "This is not a web address.") from None
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise PlaceError("other", "Give the address of the folder on the server, such as "
                                  "https://app.koofr.net/dav/Koofr/Rota/ (the user name and password go in their own boxes).")
    scheme = parts.scheme.lower()
    if scheme != "https" and host not in LOOPBACK:
        raise PlaceError("other", "The address must start with https:// so that the password travels encrypted.")
    path = parts.path or "/"
    if any(ord(c) < 32 for c in unquote(path)):
        raise PlaceError("other", "This is not a web address.")
    if not path.endswith("/"):
        path += "/"
    # As it travels: a space or an accent in a folder's name is written %20, %C3%A9…
    # (typed either way, it becomes the same address).
    path = quote(unquote(path), safe="/")
    return scheme, host, port or (443 if scheme == "https" else 80), path


class WebDavPlace:
    kind = "webdav"
    local = False  # the network: only the background courier ever talks to it
    rounds, watched = 45, 20

    def __init__(self, url: str, user: str, password: str,
                 connect: Optional[Callable[..., Any]] = None, timeout: float = TIMEOUT_SECONDS) -> None:
        self.scheme, self.host, self.port, self.path = webdav_address(url)
        self.user, self.password = str(user or ""), str(password or "")
        self.timeout = timeout
        self._connect = connect
        if pyexpat.version_info < SAFE_EXPAT:
            raise PlaceError("other", "This Python is too old to read the server's answers safely. Please install a recent Python 3.")

    @property
    def url(self) -> str:
        default = 443 if self.scheme == "https" else 80
        port = "" if self.port == default else f":{self.port}"
        return f"{self.scheme}://{self.host}{port}{self.path}"

    def describe(self) -> Dict[str, Any]:
        """Never the password."""
        return {"kind": "webdav", "url": self.url, "user": self.user, "label": f"{self.host}{unquote(self.path)}"}

    # -- one request ---------------------------------------------------------

    def _open(self) -> Any:
        if self._connect is not None:
            return self._connect(self.host, self.port, self.timeout)
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout, context=tls.context())
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _request(self, method: str, name: str = "", body: Optional[bytes] = None,
                 headers: Optional[Dict[str, str]] = None, limit: int = MAX_LISTING_BYTES) -> Tuple[int, Any, bytes]:
        """(status, headers, body). Network trouble is ``PlaceError("offline")``."""
        token = base64.b64encode(f"{self.user}:{self.password}".encode("utf-8")).decode("ascii")
        sent = {"Authorization": f"Basic {token}", "User-Agent": "RotaPlanner", "Accept": "*/*", "Connection": "close"}
        sent.update(headers or {})
        if body is not None:
            sent["Content-Length"] = str(len(body))
        try:
            return tls.fetch(self._open, method, self.path + quote(name), body, sent, limit, self.timeout)
        except tls.TooSlow:
            raise PlaceError("offline", "The server answers too slowly.") from None
        except tls.TooBig:
            raise PlaceError("other", "The server's answer is far too big to be Rota Planner data.") from None
        except ssl.SSLCertVerificationError:
            raise PlaceError("tls", "The server's security certificate was refused, so nothing was sent. "
                                    "Check the address; a server with a home-made certificate cannot be used.") from None
        except (socket.timeout, TimeoutError):
            raise PlaceError("offline", "The server did not answer in time.") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise PlaceError("offline", "The server cannot be reached. Is this computer connected to the internet?") from None

    def _answer(self, method: str, name: str = "", **options: Any) -> Tuple[int, Any, bytes]:
        """``_request``, asked again after a short pause while the server answers that the
        file is locked (423): another computer is reading or writing it just then."""
        answer = self._request(method, name, **options)
        for pause in LOCKED_WAITS:
            if answer[0] != 423:
                break
            time.sleep(pause)
            answer = self._request(method, name, **options)
        return answer

    def _refused(self, status: int, headers: Any, what: str) -> PlaceError:
        """The error for an answer that is not the one hoped for."""
        if status == 401:
            return PlaceError("auth", "The server refuses the user name or the app password. Check them "
                                      "(for Koofr: an app password made in Preferences › Password, not the account's own).")
        if status == 403:
            return PlaceError("refused", "The server does not allow this account to use that folder.")
        if status in (404, 409, 410):
            return PlaceError("missing", "The folder was not found on the server. Check the address.")
        if status == 507 or status == 413:
            return PlaceError("full", "The server's space is full (or the file is too big for it).")
        if status in (423, 429, 502, 503, 504):
            try:
                wait = float(headers.get("Retry-After", "0") or 0)
            except (TypeError, ValueError):
                wait = 0.0
            if not math.isfinite(wait):
                wait = 0.0
            words = ("A file on the server is in use by another computer just now: Rota Planner will try again shortly."
                     if status == 423 else "The server is busy: Rota Planner will try again shortly.")
            return PlaceError("busy", words, min(max(wait, 0.0), 3600.0))
        if 300 <= status < 400:
            return PlaceError("moved", "The server answered with another address. Use the folder's final address "
                                       "(Rota Planner never follows a redirection, so the password goes nowhere else).")
        return PlaceError("other", f"The server could not {what} (answer {status}).")

    # -- the gestures ----------------------------------------------------------

    def list(self) -> Listing:
        status, headers, body = self._answer("PROPFIND", body=PROPFIND,
                                             headers={"Depth": "1", "Content-Type": 'application/xml; charset="utf-8"'})
        if status != 207:
            if status == 200:  # a Wi-Fi sign-in page, a proxy: not the server
                raise PlaceError("offline", "Something answered in place of the server (a Wi-Fi sign-in page?).")
            raise self._refused(status, headers, "list the folder")
        return Listing(_parse_listing(body, self.path), _server_time(headers))

    def read(self, name: str, limit: int = MAX_FILE_BYTES) -> bytes:
        _named(name)
        status, headers, body = self._answer("GET", name, limit=limit)
        if status != 200:
            raise self._refused(status, headers, "give a file")
        return body

    def write(self, name: str, data: bytes) -> None:
        _named(name)
        status, headers, _ = self._answer("PUT", name, body=data, headers={"Content-Type": "application/octet-stream"})
        if status not in (200, 201, 204):
            raise self._refused(status, headers, "store a file")

    def delete(self, name: str) -> None:
        _named(name)
        status, headers, _ = self._answer("DELETE", name)
        if status not in (200, 202, 204, 404):
            raise self._refused(status, headers, "remove a file")

    def check(self) -> None:
        """The folder is there (made if it can be) and this account can write in it."""
        status, headers, _ = self._request("PROPFIND", body=PROPFIND,
                                           headers={"Depth": "0", "Content-Type": 'application/xml; charset="utf-8"'})
        if status in (404, 409):
            made, made_headers, _ = self._request("MKCOL")
            if made not in (201, 405):
                raise self._refused(made, made_headers, "make the folder")
        elif status == 200:
            raise PlaceError("offline", "Something answered in place of the server (a Wi-Fi sign-in page?), or this "
                                        "address is not a WebDAV folder.")
        elif status != 207:
            raise self._refused(status, headers, "open the folder")
        probe = f"rota-c-{secrets.token_hex(6)}.rpsync"  # an allowed name, of no computer
        self.write(probe, b"check")
        try:
            if self.read(probe) != b"check":
                raise PlaceError("other", "The server did not give back what was stored: it cannot be used.")
        finally:
            self.delete(probe)


def _server_time(headers: Any) -> float:
    try:
        return parsedate_to_datetime(headers.get("Date", "")).timestamp()
    except (TypeError, ValueError, AttributeError):
        return time.time()


def _parse_listing(body: bytes, folder_path: str) -> Dict[str, Entry]:
    """The files named in a 207 answer (only Rota Planner's own names are kept)."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise PlaceError("other", "The server's answer is not one Rota Planner can read safely.")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise PlaceError("offline", "The server's answer could not be read (cut off on the way?).") from None
    files: Dict[str, Entry] = {}
    for response in root.iter("{DAV:}response"):
        href = response.findtext("{DAV:}href") or ""
        path = unquote(urlsplit(href).path)
        if path.endswith("/"):
            continue  # the folder itself, or a folder inside it
        name = path.rsplit("/", 1)[-1]
        if not NAME.match(name):
            continue
        etag = length = modified = ""
        for propstat in response.iter("{DAV:}propstat"):
            if " 200" not in (propstat.findtext("{DAV:}status") or ""):
                continue  # properties the server could not give
            prop = propstat.find("{DAV:}prop")
            if prop is None:
                continue
            etag = prop.findtext("{DAV:}getetag") or etag
            length = prop.findtext("{DAV:}getcontentlength") or length
            modified = prop.findtext("{DAV:}getlastmodified") or modified
        try:
            when = parsedate_to_datetime(modified).timestamp() if modified else 0.0
        except (TypeError, ValueError):
            when = 0.0
        try:
            size = int(length or 0)
        except ValueError:
            size = 0
        files[name] = Entry(f"{etag}|{length}|{modified}", when, size)
    return files


# --------------------------------------------------------------------------
# Google Drive, through the coordinator's own Google script
# --------------------------------------------------------------------------


class DrivePlace:
    """Each call to a Google script costs a second or more, so they are kept few:
    a listing comes with the content of the files this computer does not have yet
    (``read`` then asks nothing), and writing or removing a file answers with the
    listing as it is just after (the ``list`` that follows at once asks nothing).
    A file's ``signature`` names one version of it: content is only ever given
    for the version the last listing showed."""

    kind = "gdrive"
    local = False  # the network: only the background courier ever talks to it
    # Slower than a WebDAV server's, as Google limits how often a script runs.
    rounds, watched = 60, 30
    MAX_BYTES = 25_000_000  # what the script carries comfortably (in base64, inside JSON)
    DRIVE_VERSION = 2       # the script's own (``VERSION`` in scripts/drive.gs)
    # A script asleep for a while takes up to half a minute to wake, then talks to Drive: wait longer.
    WAIT_SECONDS = 75
    WITH_BYTES = 6_500_000  # an answer with a listing: the contents that come along (the script's ``WITH_ALL``)
    KEPT_BYTES = 64_000     # a small file (the pen's notes) is kept from one listing to the next, while it is that version
                            # (a larger one, only until it was asked for)
    FRESH_SECONDS = 20      # content that came with a listing is given for this long after it
    READY_SECONDS = 2       # the listing that came back with a write is the answer to a ``list`` asked within this

    def __init__(self, url: str, link: str, connect: Optional[Callable[..., Any]] = None,
                 timeout: float = WAIT_SECONDS) -> None:
        try:
            self.script = appscript.Script(url, link, connect=connect, timeout=timeout)
        except appscript.ScriptError as error:
            raise PlaceError(error.kind, str(error)) from None
        self.url = self.script.url
        self._lock = threading.Lock()
        self._entries: Dict[str, Entry] = {}             # the last listing
        self._taken = 0.0                                # when it came (this computer's steady clock)
        self._kept: Dict[str, Tuple[str, bytes]] = {}    # name -> (signature, content) of files in it
        self._given: set = set()                         # the names whose kept content was asked for (``read``)
        self._have: Dict[str, str] = {}                  # name -> signature of the versions already received or sent
        self._ready: Optional[Tuple[float, Listing]] = None

    def describe(self) -> Dict[str, Any]:
        """Never the key."""
        return {"kind": "gdrive", "url": self.url, "label": "Google Drive (your Rota Planner script)"}

    def _call(self, op: str, fields: Optional[Dict[str, Any]] = None, limit: int = MAX_LISTING_BYTES) -> Dict[str, Any]:
        try:
            return self.script.call(op, fields, limit)
        except appscript.ScriptError as error:
            raise PlaceError(error.kind, str(error), error.retry_after) from None

    def _listed(self, op: str, fields: Dict[str, Any], ready: bool = False) -> Listing:
        """A call that answers with the listing (and the contents not had yet)."""
        with self._lock:
            fields = dict(fields, known=dict(self._have))
        answer = self._call(op, fields, limit=appscript.answer_limit(self.WITH_BYTES) + MAX_LISTING_BYTES)
        files: Dict[str, Entry] = {}
        items = answer.get("files")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            name, ident, modified, size = item.get("name"), item.get("id"), item.get("modified"), item.get("size")
            if (not isinstance(name, str) or not NAME.match(name) or not isinstance(ident, str) or len(ident) > 200
                    or not _number(modified) or not isinstance(size, int) or size < 0):
                continue
            files[name] = Entry(f"{ident}|{int(modified)}|{size}", float(modified) / 1000, size)
        now = answer.get("now")
        listing = Listing(files, float(now) / 1000 if _number(now) else time.time())
        contents = answer.get("contents")
        with self._lock:
            # Kept while it is that version: a small file for good, a large one until it was asked for
            # (it came with a listing the courier only looked at for its own files: wanted at the next).
            kept = {name: held for name, held in self._kept.items()
                    if name in files and files[name].signature == held[0]
                    and (len(held[1]) <= self.KEPT_BYTES or name not in self._given)}
            self._given &= set(kept)
            have = {name: signature for name, signature in self._have.items()
                    if name in files and files[name].signature == signature}
            for name, text in (contents.items() if isinstance(contents, dict) else ()):
                if name not in files or not isinstance(text, str):
                    continue
                try:
                    kept[name] = (files[name].signature, base64.b64decode(text.encode("ascii"), validate=True))
                except (UnicodeEncodeError, binascii.Error):
                    continue  # not a file: asked for again by itself, and said then
                have[name] = files[name].signature
                self._given.discard(name)
            written = fields.get("name") if op == "write" else None
            if written in files:
                have[written] = files[written].signature  # this computer's own: never sent back
            self._entries, self._kept, self._have, self._taken = files, kept, have, time.monotonic()
            self._ready = (self._taken, listing) if ready else None
        return listing

    def list(self) -> Listing:
        with self._lock:
            ready, self._ready = self._ready, None
        if ready is not None and time.monotonic() - ready[0] <= self.READY_SECONDS:
            return ready[1]  # taken by Google just after this computer's own write: nothing newer to ask for
        return self._listed("list", {})

    def read(self, name: str, limit: int = MAX_FILE_BYTES) -> bytes:
        _named(name)
        with self._lock:
            entry, held = self._entries.get(name), self._kept.get(name)
            fresh = time.monotonic() - self._taken <= self.FRESH_SECONDS
        if entry is not None and held is not None and held[0] == entry.signature and fresh:
            content = held[1]  # came with the listing
            with self._lock:
                self._given.add(name)
        else:
            answer = self._call("read", {"name": name}, limit=appscript.answer_limit(limit))
            data = answer.get("data")
            if not isinstance(data, str):
                raise PlaceError("other", "The Google script gave back something that is not a file.")
            try:
                content = base64.b64decode(data.encode("ascii"), validate=True)
            except (UnicodeEncodeError, binascii.Error):
                raise PlaceError("other", "The Google script gave back something that is not a file.") from None
            with self._lock:
                if entry is not None and self._entries.get(name) == entry:
                    self._have[name] = entry.signature  # not sent again with the next listing
                    if len(content) <= self.KEPT_BYTES:
                        self._kept[name] = (entry.signature, content)
        if len(content) > limit:
            raise PlaceError("other", "A file in Google Drive is far too big to be Rota Planner data.")
        return content

    def write(self, name: str, data: bytes) -> None:
        _named(name)
        if len(data) > self.MAX_BYTES:
            raise PlaceError("full", "The data is too large for the Google script (more than 25 MB).")
        self._listed("write", {"name": name, "data": base64.b64encode(data).decode("ascii")}, ready=True)

    def delete(self, name: str) -> None:
        _named(name)
        self._listed("delete", {"name": name}, ready=True)

    def check(self) -> None:
        """The script answers, is this version, and can write, read and remove in its folder
        (it tries that itself: one call)."""
        if self._call("check").get("version") != self.DRIVE_VERSION:
            raise PlaceError("other", "The Google script is another version than this program's. Paste the script "
                                      "shown in Rota Planner again and deploy a new version.")


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


# --------------------------------------------------------------------------
# From the saved settings
# --------------------------------------------------------------------------


def make(settings: Dict[str, Any], connect: Optional[Callable[..., Any]] = None) -> Any:
    """The place described by the saved settings (``sync.json``)."""
    kind = settings.get("kind")
    if kind == "webdav":
        return WebDavPlace(settings.get("url", ""), settings.get("user", ""), settings.get("password", ""), connect=connect)
    if kind == "folder":
        return FolderPlace(settings.get("folder", ""))
    if kind == "gdrive":
        return DrivePlace(settings.get("url", ""), settings.get("link", ""), connect=connect)
    raise PlaceError("other", "Unknown kind of meeting place.")
