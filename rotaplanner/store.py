"""Reading and writing the data folder.

Each document is a readable JSON file. Writes are atomic (write to a temporary
file, then rename) so a crash never leaves a half-written file, and the
previous content is kept in ``backups/`` so a mistake can be undone by hand.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from . import emails
from .model import SCHEMA_VERSION, Catalog, ConfigTemplate, Month, Person, Settings

MONTH_ID = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])\Z")
PEOPLE_FILE = "people.json"
BACKUPS_KEPT_PER_FILE = 30
BACKUP_MIN_INTERVAL_SECONDS = 10 * 60

Migration = Callable[[Dict[str, Any]], Dict[str, Any]]

def _tasks_get_periods(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 1 → 2: a task's single ``period`` becomes a list, ``periods``.

    Tasks live in the catalog, in each month and in templates; they are the
    records with both an ``area_id`` and a ``period``.
    """
    def upgrade(value: Any) -> Any:
        if isinstance(value, dict):
            if "area_id" in value and "period" in value:
                value["periods"] = [value.pop("period")]
            for child in value.values():
                upgrade(child)
        elif isinstance(value, list):
            for child in value:
                upgrade(child)
        return value

    return upgrade(document)


def _events_decide_main_rota(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 2 → 3: whether event tasks show on the main rota is said once per
    event (and per event type); a task only keeps its own answer when it differs."""
    def settle(owner: Dict[str, Any], tasks: list) -> None:
        answers = [task.get("on_month_rota", True) is not False for task in tasks]
        shown = sum(answers) * 2 >= len(answers) if answers else not owner.get("big", False)
        owner["tasks_on_main_rota"] = shown
        for task, answer in zip(tasks, answers):
            task["on_month_rota"] = None if answer == shown else answer

    tasks = document.get("tasks") or []
    for event in document.get("events") or []:
        settle(event, [t for t in tasks if t.get("event_id") == event.get("id")])
    for event_type in document.get("event_types") or []:
        settle(event_type, event_type.get("tasks") or [])
    usual = [t for t in tasks if not t.get("event_id")]
    usual += [t for template in document.get("templates") or [] for t in template.get("tasks") or []]
    for task in usual:
        task["on_month_rota"] = None
    return document


def _fields_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 3 → 4: nothing to transform. The number changes because the files
    now hold things an older program would silently drop when saving (who a
    version was for, e-mail fingerprints and their salt): with a higher number
    it refuses them instead, on a second computer not yet updated for example."""
    return document


def _weekly_limit_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 4 → 5: nothing to transform. People now carry a weekly limit (at
    most so many shifts a week): an older program would silently drop it when
    saving the people, so with a higher number it refuses the newer files
    instead, on a second computer not yet updated for example."""
    return document


def _weekly_targets_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 5 → 6: nothing to transform. A target is now hours a week
    (``Person.target_hours_per_week``, ``Settings.default_target_hours_per_week``):
    an older program would drop it when saving and fall back on its own
    monthly default, so with a higher number it refuses the newer files
    instead (the store, a backup copy through ``transfer.checked``, and sync:
    "Another computer has a newer Rota Planner: update this one first.").

    The monthly targets of older files are read where the records are built
    (``Person.from_dict``, ``Settings.from_dict`` in ``model.py``), not here:
    other computers compare documents by their content (``sync.rank``), and a
    transform here would give the same data two hashes, one on each side of
    an update (a false "both changed"), or a new version on every computer at
    update time. Read at record level, a document does not change until
    someone really saves it."""
    return document


def _event_numbers_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 6 → 7: nothing to transform. An event and an event type can now
    say how many people a usual task needs during the event (``Event.needs``,
    ``EventType.needs``): an older program would silently drop these numbers
    when saving, so with a higher number it refuses the newer files instead,
    on a second computer not yet updated for example."""
    return document


def _email_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 7 → 8: nothing to transform. People now carry their e-mail
    address (``Person.email``, to send them their schedule): an older program
    would silently drop it when saving the people, so with a higher number it
    refuses the newer files instead, on a second computer not yet updated for
    example."""
    return document


def _erased_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 8 → 9: nothing to transform. ``people.json`` now lists the ids of the
    people deleted for good (``"erased"``), so that the other computers and the
    older copies know them: an older program would silently drop the list when
    saving the people, so with a higher number it refuses the newer files instead."""
    return document


def _retention_older_programs_would_drop(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 9 → 10: nothing to transform. ``settings.json`` now says how long past
    months are kept (``keep_past_months``; absent: 14), and ``people.json`` the day
    someone was removed from the list (``removed_on``): an older program would
    silently drop them when saving, so with a higher number it refuses the newer
    files instead."""
    return document


def _event_day_numbers_carried_over(document: Dict[str, Any]) -> Dict[str, Any]:
    """Format 10 → 11: nothing to transform. A usual task no longer has an "Event
    day" number, nor a day a kind chosen by hand: an event says its own number
    for a usual task instead (``Event.needs``). An older program would still
    offer both, and what is typed there would come back here as an older form
    to carry over again, the numbers of the events mixed with "Event day"
    numbers: so with a higher number it refuses the newer files instead, on a
    second computer not yet updated for example.

    The numbers of older files are carried over where the records are built
    (``eventdays.py``, through ``Month.from_dict``, ``Catalog.from_dict`` and
    ``ConfigTemplate.from_dict``), not here: other computers compare documents
    by their content (``sync.rank``), and a transform here would give the same
    data two hashes, one on each side of an update (a false "both changed"),
    or a new version of every month on every computer at update time. Read
    at record level, a document does not change until someone really saves it."""
    return document


MIGRATIONS: Dict[int, Migration] = {
    1: _tasks_get_periods,
    2: _events_decide_main_rota,
    3: _fields_older_programs_would_drop,
    4: _weekly_limit_older_programs_would_drop,
    5: _weekly_targets_older_programs_would_drop,
    6: _event_numbers_older_programs_would_drop,
    7: _email_older_programs_would_drop,
    8: _erased_older_programs_would_drop,
    9: _retention_older_programs_would_drop,
    10: _event_day_numbers_carried_over,
}
"""Upgrade steps, keyed by the version they upgrade *from*.

To change the file format: bump ``SCHEMA_VERSION`` and register here a
function turning a version-N document into a version-N+1 document.
"""


def erased_in(document: Any) -> Set[str]:
    """The ids of the people deleted for good that a ``people.json`` document names."""
    found = document.get("erased") if isinstance(document, dict) else None
    return {str(i) for i in found if isinstance(i, str) and i} if isinstance(found, list) else set()


def write_private_json(path: Path, document: Dict[str, Any]) -> None:
    """A small settings file of this computer only (``sync.json``, ``mail.json``):
    written whole (temporary file, then rename), readable by this user only, no backup."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        temporary.chmod(0o600)
    except OSError:
        pass  # not every file system has permissions (Windows keeps its own)
    os.replace(temporary, path)


class StoreError(Exception):
    """A data file is missing, unreadable or from a newer program version."""


def migrate(document: Dict[str, Any]) -> Dict[str, Any]:
    version = document.get("schema_version", 1)
    if version > SCHEMA_VERSION:
        raise StoreError(
            f"This file was written by a newer version of Rota Planner "
            f"(format {version}, this program reads up to {SCHEMA_VERSION})."
        )
    while version < SCHEMA_VERSION:
        document = MIGRATIONS[version](document)
        version += 1
        document["schema_version"] = version
    return document


class Store:
    """All file access for one data folder."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.months_dir = self.root / "months"
        self.backups_dir = self.root / "backups"
        self._email_salt: Optional[str] = None

    # -- documents ---------------------------------------------------------

    def is_empty(self) -> bool:
        return not (self.root / "catalog.json").exists()

    def load_catalog(self) -> Catalog:
        return Catalog.from_dict(self._read(self.root / "catalog.json", default={}))

    def save_catalog(self, catalog: Catalog) -> None:
        self._write(self.root / "catalog.json", catalog.to_dict())

    def load_people(self) -> List[Person]:
        document = self._read(self.root / "people.json", default={"people": []})
        salt = document.get("email_salt")
        self._email_salt = salt if isinstance(salt, str) and len(salt) == 32 else None
        return [Person.from_dict(item) for item in document["people"]]

    def save_people(self, people: List[Person], erased: Iterable[str] = ()) -> None:
        """Save the list of people. ``erased``: ids of people just deleted for good, added
        to those the file already names (the list is never shortened: see ``erased``)."""
        document: Dict[str, Any] = {"people": [p.to_dict() for p in people]}
        salt = self._email_salt or self._stored_salt()  # never dropped, even by a store that did not load
        if salt:
            document["email_salt"] = salt
        gone = self.erased() | {str(i) for i in erased}
        if gone:
            document["erased"] = sorted(gone)
        self._write(self.root / "people.json", document)

    def erased(self) -> Set[str]:
        """Ids of the people deleted for good (``App.erase``), kept in ``people.json``:
        the other computers delete them from their own copies when they take it
        (``Sync._take``), and an older copy put back never brings them back
        (``App.import_apply``). Opaque ids only, never a name."""
        return erased_in(self._read(self.root / "people.json", default={}))

    def _stored_salt(self) -> Optional[str]:
        salt = self._read(self.root / "people.json", default={}).get("email_salt")
        return salt if isinstance(salt, str) and len(salt) == 32 else None

    def existing_email_salt(self) -> bytes:
        """The salt if there is one yet, else b"" (nothing written: for screens that only look;
        without a salt no fingerprint can be known)."""
        salt = self._stored_salt()
        return bytes.fromhex(salt) if salt else b""

    def email_salt(self) -> bytes:
        """The salt of the e-mail fingerprints (``emails.py``), kept with the people.

        Read from ``people.json``; made and saved there at once the first time
        it is needed, so it is never only in memory.
        """
        salt = self._stored_salt()
        if salt is None:
            salt = secrets.token_hex(16)
            document = self._read(self.root / "people.json", default={"people": []})
            document["email_salt"] = salt
            self._write(self.root / "people.json", document)
        self._email_salt = salt
        return bytes.fromhex(salt)

    def load_settings(self) -> Settings:
        return Settings.from_dict(self._read(self.root / "settings.json", default={}))

    def save_settings(self, settings: Settings) -> None:
        self._write(self.root / "settings.json", settings.to_dict())

    def load_templates(self) -> List[ConfigTemplate]:
        document = self._read(self.root / "templates.json", default={"templates": []})
        return [ConfigTemplate.from_dict(item) for item in document["templates"]]

    def save_templates(self, templates: List[ConfigTemplate]) -> None:
        self._write(self.root / "templates.json", {"templates": [t.to_dict() for t in templates]})

    def list_months(self) -> List[str]:
        """Ids of the months saved ("2026-12"); other files in the folder are ignored."""
        if not self.months_dir.is_dir():
            return []
        return sorted(path.stem for path in self.months_dir.glob("*.json") if MONTH_ID.match(path.stem))

    def load_month(self, month_id: str) -> Month:
        path = self._month_path(month_id)
        if not path.exists():
            raise StoreError(f"No rota saved for {month_id}.")
        return Month.from_dict(self._read(path, default={}))

    def save_month(self, month: Month) -> None:
        self._write(self._month_path(month.id), month.to_dict())

    # -- files -------------------------------------------------------------

    def _month_path(self, month_id: str) -> Path:
        # Month ids come from URLs; refuse anything that is not YYYY-MM so a
        # crafted id can never point outside the months folder.
        year, sep, month = month_id.partition("-")
        if not (sep and len(year) == 4 and len(month) == 2 and (year + month).isdigit()):
            raise StoreError(f"Invalid month id: {month_id!r}")
        return self.months_dir / f"{month_id}.json"

    def _read(self, path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
        if not path.exists():
            return default
        try:
            with path.open(encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError) as error:
            raise StoreError(f"Cannot read {path.name}: {error}") from error
        return migrate(document)

    def _write(self, path: Path, document: Dict[str, Any]) -> None:
        gone = self._addresses_gone(path, document)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._back_up(path)
        payload = dict(document, schema_version=SCHEMA_VERSION)
        temporary = path.with_name(path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        if gone:
            self.forget_addresses(gone)

    def _addresses_gone(self, path: Path, document: Dict[str, Any]) -> Set[str]:
        """The e-mail addresses that ``people.json`` holds now and will no longer hold
        (forgotten, replaced, or their person deleted), whoever writes it (a screen, sync)."""
        if path.name != PEOPLE_FILE or path.parent != self.root or not path.exists():
            return set()
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return emails.addresses_in(before) - emails.addresses_in(document)

    def forget_addresses(self, gone: Set[str]) -> int:
        """Take these addresses out of the earlier copies of ``people.json`` (``backups/``)
        and of the copies kept before an import, a sync or an update. Returns how many
        files were rewritten."""
        prints: Dict[str, Set[str]] = {}  # by salt: each fingerprint worked out once
        return (self.scrub_backups("people", lambda document: emails.scrub(document, gone, prints))
                + self.rewrite_safety_copies(lambda name, document: name == PEOPLE_FILE and emails.scrub(document, gone, prints)))

    def rewrite_safety_copies(self, scrub: Callable[[str, Dict[str, Any]], bool],
                              drop: Callable[[str], bool] = lambda name: False) -> int:
        """Apply ``scrub(name, document)`` to each JSON document of the copies kept before
        an import, a sync or an update (``backups/before-*.zip``), rewriting the copies it
        changed; the documents ``drop(name)`` names are taken out of them (a month
        deleted, ``App.apply_retention``), the rest of each copy kept as it was.
        Returns how many were rewritten."""
        rewritten = 0
        for path in sorted(self.backups_dir.glob("before-*.zip")):  # before-import-…, before-sync-…
            try:
                with zipfile.ZipFile(path) as archive:
                    contents = {name: archive.read(name) for name in archive.namelist()}
            except (OSError, zipfile.BadZipFile):
                continue
            gone = [name for name in contents if drop(name)]
            for name in gone:
                del contents[name]
            changed = bool(gone)
            for name, raw in contents.items():
                if not name.endswith(".json"):
                    continue
                try:
                    document = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    continue
                if isinstance(document, dict) and scrub(name, document):
                    contents[name] = json.dumps(document, ensure_ascii=False, indent=1).encode("utf-8")
                    changed = True
            if changed:
                temporary = path.with_name(path.name + ".tmp")
                with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                    for name, raw in contents.items():
                        archive.writestr(name, raw)
                temporary.replace(path)
                rewritten += 1
        return rewritten

    def delete_month(self, month_id: str) -> None:
        """Delete a month for good: its file and its backups (``App.apply_retention``;
        the safety copies are the caller's, through ``rewrite_safety_copies``)."""
        path = self._month_path(month_id)  # a YYYY-MM id only: never a path elsewhere
        path.unlink(missing_ok=True)
        for backup in sorted(self.backups_dir.glob(f"{month_id}.*.json")):
            backup.unlink(missing_ok=True)

    def backed_up_months(self) -> List[str]:
        """Ids of every month that has a backup, whether the month still exists or not."""
        if not self.backups_dir.is_dir():
            return []
        return sorted({path.name[:7] for path in self.backups_dir.glob("*.json") if MONTH_ID.match(path.name[:7])})

    def backed_up_stems(self) -> List[str]:
        """The files that have backups, by the name before their date: ``people``,
        ``catalog``, ``settings``, a month's id…, whether the file still exists or not."""
        if not self.backups_dir.is_dir():
            return []
        return sorted({path.name.split(".", 1)[0] for path in self.backups_dir.glob("*.json")})

    def scrub_backups(self, stem: str, scrub: Callable[[Dict[str, Any]], bool]) -> int:
        """Apply ``scrub`` to every backup of one file, rewriting those it changed.

        ``stem`` names the file: a month's id, or ``people``, ``catalog``…
        Used to delete information that must not be kept (comments that may
        say something about someone's health; with ``"people"``, an e-mail address
        forgotten; someone deleted for good). Returns how many were rewritten.
        """
        rewritten = 0
        for backup in sorted(self.backups_dir.glob(f"{stem}.*.json")):
            try:
                document = json.loads(backup.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if scrub(document):
                temporary = backup.with_name(backup.name + ".tmp")
                temporary.write_text(json.dumps(document, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(temporary, backup)
                rewritten += 1
        return rewritten

    def _back_up(self, path: Path) -> None:
        """Keep the version about to be replaced, at most once per interval."""
        if not path.exists():
            return
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(self.backups_dir.glob(f"{path.stem}.*.json"))
        if existing and time.time() - existing[-1].stat().st_mtime < BACKUP_MIN_INTERVAL_SECONDS:
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (self.backups_dir / f"{path.stem}.{stamp}.json").write_bytes(path.read_bytes())
        for stale in existing[: max(0, len(existing) + 1 - BACKUPS_KEPT_PER_FILE)]:
            stale.unlink()
