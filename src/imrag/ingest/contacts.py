"""Resolve Messages handles (phone numbers, emails) to contact names.

Names come from the macOS Contacts database files (AddressBook-v22.abcddb),
read directly and read-only — no pyobjc and no Contacts permission prompt,
only the same Full Disk Access that chat.db already needs. An optional
`contacts.local.json` ({"+15550100": "Name"}) overrides or fills gaps.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from imrag.db import connect_readonly
from imrag.log import describe_error, get_logger

log = get_logger(__name__)

_NON_DIGITS = re.compile(r"\D")


def normalize_handle(identifier: str) -> str:
    """Canonical form used to match a handle against Contacts.

    Emails are lowercased. Phone numbers keep only digits and then only the
    last ten, so "+1 (555) 010-1234", "5550101234" and "15550101234" all
    match. (Country codes are dropped; two numbers that differ only by
    country code would collide — acceptable for a personal address book.)
    Short codes and alphanumeric sender ids are kept whole.
    """
    value = identifier.strip()
    if "@" in value:
        return value.lower()
    digits = _NON_DIGITS.sub("", value)
    if not digits:
        return value.lower()
    return digits[-10:] if len(digits) >= 10 else digits


@dataclass
class ContactBook:
    """normalized handle -> display name, plus aggregate facts about the load."""

    names: dict[str, str] = field(default_factory=dict)
    n_records: int = 0
    n_sources: int = 0
    n_conflicts: int = 0  # same handle claimed by two different names
    n_overrides: int = 0
    errors: list[str] = field(default_factory=list)  # error classes only

    def lookup(self, identifier: str) -> str | None:
        return self.names.get(normalize_handle(identifier))

    def add(self, identifier: str, name: str, *, override: bool = False) -> None:
        key = normalize_handle(identifier)
        name = name.strip()
        if not key or not name:
            return
        existing = self.names.get(key)
        if existing is not None and existing != name and not override:
            self.n_conflicts += 1
            return  # first source wins
        self.names[key] = name


def _display_name(first: str | None, last: str | None, nickname: str | None, org: str | None) -> str:
    full = " ".join(part.strip() for part in (first, last) if part and part.strip())
    return full or (nickname or "").strip() or (org or "").strip()


def _read_addressbook_file(path: Path, book: ContactBook) -> None:
    conn = connect_readonly(path)
    try:
        names: dict[int, str] = {}
        for row in conn.execute(
            "SELECT Z_PK, ZFIRSTNAME, ZLASTNAME, ZNICKNAME, ZORGANIZATION FROM ZABCDRECORD"
        ):
            name = _display_name(row[1], row[2], row[3], row[4])
            if name:
                names[row[0]] = name
        book.n_records += len(names)
        for owner, number in conn.execute("SELECT ZOWNER, ZFULLNUMBER FROM ZABCDPHONENUMBER"):
            if owner in names and number:
                book.add(number, names[owner])
        for owner, address in conn.execute("SELECT ZOWNER, ZADDRESS FROM ZABCDEMAILADDRESS"):
            if owner in names and address:
                book.add(address, names[owner])
    finally:
        conn.close()


def load_contacts(addressbook_dir: Path, override_file: Path | None = None) -> ContactBook:
    """Load every Contacts source under `addressbook_dir`, then apply overrides.

    Never raises for an unreadable source: ingestion still works without
    names (handles show as raw identifiers), and `errors` reports why.
    """
    book = ContactBook()
    files: list[Path] = []
    try:
        if addressbook_dir.exists():
            files = sorted(addressbook_dir.glob("Sources/*/AddressBook-v22.abcddb"))
            root_file = addressbook_dir / "AddressBook-v22.abcddb"
            if root_file.exists():
                files.append(root_file)
    except OSError as exc:  # e.g. PermissionError without Full Disk Access
        book.errors.append(describe_error(exc))

    for path in files:
        try:
            _read_addressbook_file(path, book)
            book.n_sources += 1
        except (sqlite3.Error, OSError) as exc:
            book.errors.append(describe_error(exc))

    if override_file is not None and override_file.exists():
        try:
            overrides = json.loads(override_file.read_text())
            for identifier, name in overrides.items():
                book.add(str(identifier), str(name), override=True)
                book.n_overrides += 1
        except (json.JSONDecodeError, OSError, AttributeError) as exc:
            book.errors.append(describe_error(exc))

    log.info(
        "contacts: %d sources, %d records, %d handles, %d conflicts, %d overrides, errors=%s",
        book.n_sources, book.n_records, len(book.names), book.n_conflicts, book.n_overrides,
        book.errors or "none",
    )
    return book
