"""E-mail addresses: kept to send each person their schedule, and recognised by a fingerprint.

**The address** (``Person.email``) is kept in ``people.json`` only, so it also
travels in a backup copy and in the sealed sync file to the other computers. It
is used to send a person their schedule (``mail.py``), shown in their card on the
People screen and in the e-mail windows, and nowhere else: never in a month, a
printout, an export, a version or a log. Forgetting it (or replacing it) also
removes it from the earlier copies of ``people.json`` kept in ``backups/``
(``Store._write``, ``scrub``).

**The fingerprint** (``Person.email_fp``) is a one-way digest of the address: a
slow hash (PBKDF2-SHA256, present in every Python build, unlike scrypt) of the
address, lower-cased, with a random salt of the installation. It is set with
the address, and recognises the replies to the availability form whatever the
name typed. Before addresses were kept, only fingerprints were: a person may
still have one without an address, until the address is given again (then it is
recognised, and kept). Each fingerprint names its salt (a short tag), so one
made with another salt is never stored where it could not match.

The salt lives in ``people.json`` (``Store.email_salt``), so it always travels
with the fingerprints made with it (moving to another computer, sync).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Set

from .model import Person

PREFIX = "p1:"
ROUNDS = 40_000  # ~15 ms each: a hundred replies stay quick
FINGERPRINT = re.compile(r"^p1:[0-9a-f]{8}:[0-9a-f]{32}$")
ADDRESS = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,253}\.[^@\s]{1,63}$")


def normalise(address: str) -> str:
    """The address as compared: trimmed, lower case. Empty if it is not an address."""
    text = str(address or "").strip().strip("<>").casefold()
    return text if ADDRESS.match(text) else ""


def salt_tag(salt: bytes) -> str:
    return hashlib.sha256(b"salt tag" + salt).hexdigest()[:8]


def fingerprint(address: str, salt: bytes) -> str:
    """The fingerprint of an address, or "" if it is not an address."""
    text = normalise(address)
    if not text:
        return ""
    digest = hashlib.pbkdf2_hmac("sha256", text.encode("utf-8"), salt, ROUNDS, dklen=16)
    return f"{PREFIX}{salt_tag(salt)}:{digest.hex()}"


def valid(value: object, salt: bytes = b"") -> bool:
    """A fingerprint, made with ``salt`` when one is given."""
    if not (isinstance(value, str) and FINGERPRINT.match(value)):
        return False
    return not salt or value.split(":")[1] == salt_tag(salt)


def owners(people: List[Person]) -> Dict[str, str]:
    """Fingerprint → person id, for the people with a known address."""
    return {p.email_fp: p.id for p in people if p.email_fp}


def remember(people: List[Person], person_id: str, address: str, salt: bytes) -> bool:
    """Keep ``address`` as the person's, with its fingerprint; an address belongs to
    one person only (anyone else who had it loses it). Returns whether anything changed."""
    text = normalise(address)
    if not text or not salt:
        return False
    person: Optional[Person] = next((p for p in people if p.id == person_id), None)
    if person is None:
        return False
    value = fingerprint(text, salt)
    changed = False
    for other in people:
        if other is not person and (other.email == text or other.email_fp == value):
            other.email, other.email_fp, changed = "", "", True
    if (person.email, person.email_fp) != (text, value):
        person.email, person.email_fp, changed = text, value, True
    return changed


def forget(person: Person) -> bool:
    """Forget the person's address and its fingerprint. Returns whether they had one."""
    had = bool(person.email or person.email_fp)
    person.email, person.email_fp = "", ""
    return had


def status(person: Optional[Person], value: str, owner: Optional[str]) -> str:
    """A reply's address against a person: "" (no address or no person), "recognised"
    (theirs), "new" (they have none, nobody else has it), "changed" (they have
    another one), "other" (it is someone else's)."""
    if not value or person is None:
        return ""
    if owner == person.id:
        return "recognised"
    if owner is not None:
        return "other"
    return "changed" if person.email_fp else "new"


def remember_by_default(state: str, person: Optional[Person] = None) -> bool:
    """Kept without asking: a first address, known to nobody; or the address of
    someone known so far by its fingerprint only (it is theirs, and recognised)."""
    return state == "new" or (state == "recognised" and person is not None and not person.email)


def public(person: Person) -> dict:
    """A person as the screens get them: their address, never its fingerprint
    (``fingerprint_only``: an address is recognised, but not kept yet)."""
    data = person.to_dict()
    fp = data.pop("email_fp", "")
    data["has_email"] = bool(person.email)
    data["fingerprint_only"] = bool(fp) and not person.email
    return data


# --------------------------------------------------------------------------
# people.json documents (backups): what was forgotten goes from them too
# --------------------------------------------------------------------------


def addresses_in(document: Dict[str, Any]) -> Set[str]:
    """The addresses kept in a ``people.json`` document."""
    found = set()
    for item in document.get("people") or []:
        if isinstance(item, dict):
            text = normalise(str(item.get("email") or ""))
            if text:
                found.add(text)
    return found


def scrub(document: Dict[str, Any], gone: Set[str], known: Optional[Dict[str, Set[str]]] = None) -> bool:
    """Take the addresses ``gone``, and their fingerprints, out of a ``people.json``
    document (a backup of it). ``known`` keeps the fingerprints worked out, by salt,
    for the next document. Returns whether anything changed."""
    salt = document.get("email_salt")
    known = {} if known is None else known
    if isinstance(salt, str) and salt not in known:
        try:
            known[salt] = {fingerprint(a, bytes.fromhex(salt)) for a in gone} if len(salt) == 32 else set()
        except ValueError:
            known[salt] = set()
    prints = known.get(salt, set()) if isinstance(salt, str) else set()
    changed = False
    for item in document.get("people") or []:
        if not isinstance(item, dict):
            continue
        if normalise(str(item.get("email") or "")) in gone or (item.get("email_fp") and item.get("email_fp") in prints):
            for key in ("email", "email_fp"):
                if item.get(key):
                    item[key] = ""
                    changed = True
    return changed
