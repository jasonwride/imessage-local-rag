"""Generate a synthetic chat.db + Contacts database + ground-truth eval set.

The fixture exists so the whole pipeline can be developed and tested without
anyone (including a cloud coding agent) reading real messages. It is fully
deterministic for a given seed, and it deliberately contains the messy cases
real databases have:

  text only in `attributedBody` (both typedstream flavours, short and long
  length encodings), tapbacks and their removals, emoji tapbacks, orphaned
  tapbacks, group chats (named, unnamed, duplicate chat rows), group system
  events, edited and unsent messages, attachments of every kind including
  attachment-only rows, stickers, link previews, app messages, inline replies,
  contacts missing from the address book, one person reachable through three
  chat rows (SMS / iMessage phone / iMessage email), recently-deleted rows,
  rows with no chat, corrupt blobs, empty rows, second-resolution dates, and
  (with legacy=True) the older schema that lacks the newer columns.

`build_fixture` returns a manifest whose `expected` section says exactly how
ingestion should classify every row, so tests assert against it.
"""

from __future__ import annotations

import hashlib
import json
import plistlib
import random
import shutil
import sqlite3
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from imrag.fixture.content import (
    DENTAL_LINES,
    DIRECT_ACTIVITY,
    FACTS,
    FILLER_SINGLES,
    FILLER_THREADS,
    GROUP_ACTIVITY,
    GROUPS,
    KEYWORD_TERMS,
    PEOPLE,
    SHORTCODE_LINES,
    UNANSWERABLE_TEMPLATES,
    FactTemplate,
    Person,
)
from imrag.fixture.photos import MESSAGE_TEXTS, PHOTOS_PER_TEMPLATE, REPLIES, make_photos
from imrag.fixture.schema import ADDRESSBOOK_DDL, chat_db_ddl
from imrag.fixture.typedstream_encode import encode_attributed_body
from imrag.ingest.apple_time import APPLE_EPOCH_UNIX, unix_to_apple_ns

PERIOD_START = 1_673_308_800  # 2023-01-10 00:00 UTC
PERIOD_END = 1_760_918_400  # 2025-10-20 00:00 UTC
DAY = 86_400
TEST_FRACTION_PCT = 30

_TAPBACK_VERBS = ("Loved", "Liked", "Disliked", "Laughed at", "Emphasized", "Questioned")
_ATTACHMENT_TYPES: tuple[tuple[str, str | None, str, str], ...] = (
    # (expected kind, mime_type, uti, transfer_name)
    ("image", "image/jpeg", "public.jpeg", "IMG_0001.jpeg"),
    ("image", "image/heic", "public.heic", "IMG_0002.HEIC"),
    ("video", "video/quicktime", "com.apple.quicktime-movie", "IMG_0003.MOV"),
    ("pdf", "application/pdf", "com.adobe.pdf", "receipt.pdf"),
    ("contact", "text/vcard", "public.vcard", "contact.vcf"),
    ("image", None, "public.png", "Screenshot.png"),  # mime type missing: kind comes from the UTI
    ("file", "application/zip", "public.zip-archive", "archive.zip"),
)


@dataclass
class Chat:
    key: str
    guid: str
    identifier: str
    style: int  # 45 direct, 43 group
    service: str
    display_name: str | None
    members: list[str]  # person keys


@dataclass
class Row:
    """One row of chat.db's `message` table, before it is written."""

    guid: str
    ts: float
    chat: str | None  # chat key; None = no chat_message_join row
    sender: str | None  # person key; None = me
    text: str | None = None
    storage: str = "blob"  # blob | mutable | both | text | none | corrupt
    cols: dict[str, Any] = field(default_factory=dict)
    attachments: list[tuple[str, str | None, str, str, int, int]] = field(default_factory=list)
    expect: str = "text"  # text|attachment|system|app|sticker|unsent|empty|reaction|skip_no_chat|skip_deleted
    extra_chats: list[str] = field(default_factory=list)
    deleted: bool = False
    edit: tuple[float, list[str]] | None = None  # (edited_at, earlier versions)
    unsent_at: float | None = None
    seconds_date: bool = False
    no_handle: bool = False
    seq: int = 0

    @property
    def is_normal_text(self) -> bool:
        return self.expect == "text" and not self.cols and not self.attachments


@dataclass
class FixtureResult:
    root: Path
    chat_db: Path
    addressbook_dir: Path
    eval_path: Path
    manifest: dict[str, Any]


class _Builder:
    def __init__(self, seed: int, scale: float, legacy: bool, photos: bool = True) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.scale = scale
        self.legacy = legacy
        self.people = {p.key: p for p in PEOPLE}
        self.chats: dict[str, Chat] = {}
        self.rows: list[Row] = []
        self.eval_items: list[dict[str, Any]] = []
        self.protected: set[str] = set()  # guids that must not be unsent/converted (eval evidence)
        # (row guid, transfer name) -> file bytes for attachments that are on disk with real content;
        # None means the row has a path but the file is missing.
        self.files: dict[tuple[str, str], bytes | None] = {}
        self.with_photos = photos
        self.photo_truth: dict[str, dict[str, str]] = {}  # sha256 -> what a perfect captioner would say
        self._seq = 0
        self._make_chats()

    # -- identifiers ----------------------------------------------------------
    def _guid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4)).upper()

    def _add(self, row: Row) -> Row:
        self._seq += 1
        row.seq = self._seq
        self.rows.append(row)
        return row

    # -- chats ----------------------------------------------------------------
    def _make_chats(self) -> None:
        for p in PEOPLE:
            identifier = p.phone or p.email
            assert identifier
            service = {"shortcode": "SMS", "dental": "SMS", "unknown1": "RCS"}.get(p.key, "iMessage")
            self.chats[p.key] = Chat(p.key, f"{service};-;{identifier}", identifier, 45, service, None, [p.key])
        maya = self.people["maya"]
        assert maya.phone and maya.email
        self.chats["maya_sms"] = Chat("maya_sms", f"SMS;-;{maya.phone}", maya.phone, 45, "SMS", None, ["maya"])
        self.chats["maya_email"] = Chat(
            "maya_email", f"iMessage;-;{maya.email}", maya.email, 45, "iMessage", None, ["maya"]
        )
        for number, (key, title, members) in enumerate(GROUPS, start=1):
            identifier = f"chat{100000000000 + number}"
            self.chats[key] = Chat(key, f"iMessage;+;{identifier}", identifier, 43, "iMessage", title, members)
        trip = self.chats["trip"]
        # The same group seen through a second chat row (happens after service changes).
        self.chats["trip_dup"] = Chat(
            "trip_dup", f"any;+;{trip.identifier}", trip.identifier, 43, "iMessage", None, trip.members
        )

    def _conv_chat(self, conv: str) -> str:
        """Pick the chat row a new thread lands in (conversations can span several)."""
        if conv == "maya":
            return self.rng.choices(["maya", "maya_sms", "maya_email"], weights=[80, 12, 8])[0]
        if conv == "trip":
            return self.rng.choices(["trip", "trip_dup"], weights=[85, 15])[0]
        return conv

    # -- threads --------------------------------------------------------------
    def _speakers(self, conv: str, template_a_is: str | None, n_roles: int) -> dict[str, str | None]:
        chat = self.chats[conv]
        if chat.style == 45:
            them = chat.members[0]
            a_is_me = (template_a_is == "me") if template_a_is else self.rng.random() < 0.5
            return {"A": None if a_is_me else them, "B": them if a_is_me else None, "C": them}
        cast: list[str | None] = [None, *chat.members]
        self.rng.shuffle(cast)
        roles = dict(zip("ABC", cast[: max(n_roles, 3)], strict=False))
        if None not in roles.values() and self.rng.random() < 0.6:
            roles[self.rng.choice("ABC"[:n_roles])] = None  # make sure I take part in most threads
        return roles

    def _emit_thread(
        self, conv: str, start: float, lines: list[tuple[str, str]], a_is: str | None = None
    ) -> list[Row]:
        n_roles = len({speaker for speaker, _ in lines})
        roles = self._speakers(conv, a_is, n_roles)
        chat_key = self._conv_chat(conv)
        ts = start
        out = []
        for speaker, text in lines:
            ts += self.rng.randint(8, 150) if self.rng.random() < 0.9 else self.rng.randint(300, 1500)
            out.append(self._add(Row(self._guid(), ts, chat_key, roles[speaker], text)))
        return out

    def _random_start(self, *, mid_month: bool = False, rng: random.Random | None = None) -> float:
        if mid_month:  # facts sit on days 5-24, 15:00-22:00 UTC, so month labels are timezone-proof
            rng = rng or self.rng
            first_month = 2023 * 12 + 1  # February 2023
            last_month = 2025 * 12 + 8  # September 2025
            index = rng.randint(first_month, last_month)
            year, month = divmod(index, 12)
            day = rng.randint(5, 24)
            hour = rng.randint(15, 21)
            return float(_utc(year, month + 1, day, hour, rng.randint(0, 59)))
        rng = rng or self.rng
        day = rng.randrange(PERIOD_START, PERIOD_END, DAY)
        hour = rng.choices(range(24), weights=[2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 5, 6, 6, 6, 6,
                                               7, 7, 8, 8, 6])[0]
        return float(day + hour * 3600 + rng.randint(0, 3599))

    def _filler(self) -> None:
        for conv, base in {**DIRECT_ACTIVITY, **GROUP_ACTIVITY}.items():
            for _ in range(max(2, round(base * self.scale))):
                start = self._random_start()
                if conv == "shortcode":
                    line = self.rng.choice(SHORTCODE_LINES).format(code=self.rng.randint(100000, 999999))
                    self._emit_thread(conv, start, [("A", line)], a_is="them")
                elif conv == "dental":
                    self._emit_thread(conv, start, [("A", self.rng.choice(DENTAL_LINES))], a_is="them")
                elif self.rng.random() < 0.2:
                    self._emit_thread(conv, start, [("A", self.rng.choice(FILLER_SINGLES))])
                else:
                    lines = [
                        (speaker, text + (" " + self.rng.choice("😂❤️👍🙏🔥") if self.rng.random() < 0.08 else ""))
                        for speaker, text in self.rng.choice(FILLER_THREADS)
                    ]
                    self._emit_thread(conv, start, lines)

    # -- facts and questions ----------------------------------------------------
    def _chat_label(self, conv: str) -> str:
        chat = self.chats[conv]
        if chat.display_name:
            return f"the {chat.display_name} group chat"
        firsts = sorted(self.people[m].first for m in chat.members)
        return "the group chat with " + ", ".join(firsts[:-1]) + " and " + firsts[-1]

    def _facts(self) -> None:
        friends = [p.key for p in PEOPLE if p.in_contacts and p.key != "dental"]
        group_keys = [key for key, _, _ in GROUPS]
        for template in FACTS:
            asked = {slot for q in template.questions for slot in q.must_include}
            capacity = min(len(template.slots[slot]) for slot in asked)
            if template.group_only:
                hosts = self.rng.sample(group_keys, 3)
            else:
                pool = list(friends)
                self.rng.shuffle(pool)
                if template.key in UNANSWERABLE_TEMPLATES:
                    for person in pool[:3]:  # these people never get this fact
                        self._unanswerable(template, person)
                    pool = pool[3:]
                hosts = pool[: self.rng.randint(4, 6)]
            if template.repeatable:
                hosts = hosts + hosts[:2]  # two hosts get a second, later instance
            hosts = hosts[:capacity]

            values = {slot: self.rng.sample(options, len(options)) for slot, options in template.slots.items()}
            repeated = {host for host, count in Counter(hosts).items() if count > 1}
            used_months: dict[str, set[str]] = {}
            for index, host in enumerate(hosts):
                slots = {slot: options[index % len(options)] for slot, options in values.items()}
                while True:
                    start = self._random_start(mid_month=True)
                    month = time.strftime("%B %Y", time.gmtime(start))
                    if month not in used_months.setdefault(host, set()):
                        used_months[host].add(month)
                        break
                self._fact_instance(template, host, slots, start, month if host in repeated else None, index)

    def _fact_instance(
        self, template: FactTemplate, conv: str, slots: dict[str, str], start: float,
        month: str | None, index: int,
    ) -> None:
        lines = [(speaker, text.format(**slots)) for speaker, text in template.lines]
        rows = self._emit_thread(conv, start, lines, template.a_is)
        if self.rng.random() < 0.3:  # an interjection, so evidence is not always contiguous
            anchor = self.rng.choice(rows[1:])
            self._add(Row(self._guid(), anchor.ts + 3, anchor.chat, rows[0].sender, self.rng.choice(FILLER_SINGLES)))

        instance_id = f"{template.key}:{conv}:{index}"
        is_group = self.chats[conv].style == 43
        names = {
            "name": self.people[conv].first if not is_group else self._chat_label(conv),
            "chat": self._chat_label(conv) if is_group else self.people[conv].first,
            "when": f" in {month}" if month else "",
        }
        for q_index, question in enumerate(template.questions):
            evidence = [rows[i].guid for i in question.evidence]
            self.protected.update(evidence)
            self.eval_items.append({
                "qid": f"syn-{template.key}-{conv}-{index}-{q_index}",
                "question": question.text.format(**slots, **names),
                "answer": question.answer.format(**slots),
                "must_include": [slots[slot] for slot in question.must_include],
                "evidence_guids": evidence,
                "answerable": True,
                "kind": "when" if month else ("group" if is_group else "who"),
                "group": instance_id,
                "split": _split_for(instance_id),
                "source": "synthetic",
                "status": "approved",
                "evidence_ts": max(rows[i].ts for i in question.evidence),
            })

        # An exact-term lookup: the question quotes a distinctive term and does not name the person.
        label = self.chats[conv].display_name if is_group else self.people[conv].first
        if template.key in KEYWORD_TERMS and label:
            slot, line = KEYWORD_TERMS[template.key]
            self.protected.add(rows[line].guid)
            self.eval_items.append({
                "qid": f"syn-{template.key}-{conv}-{index}-kw",
                "question": f'Which chat was it where "{slots[slot]}" came up?',
                "answer": label,
                "must_include": [label],
                "evidence_guids": [rows[line].guid],
                "answerable": True,
                "kind": "keyword",
                "group": instance_id,
                "split": _split_for(instance_id),
                "source": "synthetic",
                "status": "approved",
                "evidence_ts": rows[line].ts,
            })

    def _unanswerable(self, template: FactTemplate, person: str) -> None:
        question = template.questions[0]
        slots = {slot: self.rng.choice(options) for slot, options in template.slots.items()}
        names = {"name": self.people[person].first, "chat": self.people[person].first, "when": ""}
        instance_id = f"none:{template.key}:{person}"
        self.eval_items.append({
            "qid": f"syn-none-{template.key}-{person}",
            "question": question.text.format(**slots, **names),
            "answer": "",
            "must_include": [],
            "evidence_guids": [],
            "answerable": False,
            "kind": "unanswerable",
            "group": instance_id,
            "split": _split_for(instance_id),
            "source": "synthetic",
            "status": "approved",
            "evidence_ts": 0,
        })

    # -- photos whose answer is only in the picture (fixture/photos.py) --------
    def _photos(self) -> None:
        """Attach the synthetic photos to messages that say nothing useful, and ask about them.

        Uses its own random generator, so every other row is the same as
        before photos existed.
        """
        rng = random.Random(self.seed * 7919 + 29)

        def guid() -> str:
            return str(uuid.UUID(int=rng.getrandbits(128), version=4)).upper()

        friends = [p.key for p in PEOPLE if p.in_contacts and p.key != "dental"]
        photos = make_photos(self.seed)
        self.photo_truth = {photo.sha256: photo.truth for photo in photos}
        hosts: list[str] = []  # six different people per kind of picture
        for _ in range(0, len(photos), PHOTOS_PER_TEMPLATE):
            hosts += rng.sample(friends, PHOTOS_PER_TEMPLATE)
        for index, (photo, host) in enumerate(zip(photos, hosts, strict=True)):
            ts = self._random_start(rng=rng)
            text = rng.choice(MESSAGE_TEXTS)
            row = self._add(Row(guid(), ts, host, host, None if text is None else "\ufffc" + text,
                                attachments=[("image", photo.mime, photo.uti, photo.name, 0, 0)],
                                expect="text" if text else "attachment"))
            self.files[(row.guid, photo.name)] = photo.data
            self._add(Row(guid(), ts + rng.randint(30, 300), host, None, rng.choice(REPLIES)))

            instance_id = f"photo:{photo.template.key}:{host}:{index}"
            for q_index, (question, answer, must) in enumerate(photo.template.questions):
                self.eval_items.append({
                    "qid": f"syn-photo-{photo.template.key}-{host}-{index}-{q_index}",
                    "question": question.format(**photo.values, name=self.people[host].first),
                    "answer": answer.format(**photo.values),
                    "must_include": [photo.values[slot] for slot in must],
                    "evidence_guids": [row.guid],
                    "answerable": True,
                    "kind": "photo",
                    "group": instance_id,
                    "split": _split_for(instance_id),
                    "source": "synthetic",
                    "status": "approved",
                    "evidence_ts": ts,
                })
            if index == 0:  # the same picture forwarded to a group: one caption serves both
                forward = self._add(Row(guid(), ts + 3600, GROUPS[0][0], None, None,
                                        attachments=[("image", photo.mime, photo.uti, photo.name, 0, 0)],
                                        expect="attachment"))
                self.files[(forward.guid, photo.name)] = photo.data
        # Photos that are in iCloud only: a path, no file. Nothing can be asked about them.
        for index in range(4):
            host = rng.choice(friends)
            name = f"IMG_{9000 + index}.HEIC"
            row = self._add(Row(guid(), self._random_start(rng=rng), host, host, None,
                                attachments=[("image", "image/heic", "public.heic", name, 0, 0)],
                                expect="attachment"))
            self.files[(row.guid, name)] = None

    # -- messy cases ----------------------------------------------------------
    def _other_party(self, row: Row) -> str | None:
        """Someone in the chat other than the row's sender (None = me)."""
        assert row.chat
        chat = self.chats[row.chat]
        candidates: list[str | None] = [None, *chat.members]
        return self.rng.choice([c for c in candidates if c != row.sender])

    def _pick(self, rows: list[Row], fraction: float, minimum: int) -> list[Row]:
        count = min(len(rows), max(minimum, round(len(rows) * fraction)))
        return self.rng.sample(rows, count)

    def _edge_cases(self) -> None:
        rng = self.rng
        normal = [r for r in self.rows if r.is_normal_text]
        free = [r for r in normal if r.guid not in self.protected]
        rng.shuffle(free)

        def take(count: int) -> list[Row]:
            taken = free[:count]
            del free[:count]
            return taken

        n = len(normal)
        # Long bodies: exercise the 2-byte and 4-byte typedstream length encodings.
        for row, size in zip(take(4), (200, 900, 40_000, 300), strict=True):
            row.text = ("this is a very long message " * (size // 28 + 1))[:size].strip() + " 🎉"
            row.storage = "blob"

        # Attachment-only rows and text+attachment rows.
        for row in take(max(len(_ATTACHMENT_TYPES) + 1, round(n * 0.035))):
            kind = rng.randrange(len(_ATTACHMENT_TYPES) + 1)
            row.text, row.expect, row.storage = None, "attachment", "blob"
            if kind == len(_ATTACHMENT_TYPES):  # audio message
                row.cols["is_audio_message"] = 1
                row.attachments = [("audio", "audio/x-m4a", "com.apple.m4a-audio", "Audio Message.caf", 0, 0)]
            else:
                expected, mime, uti, name = _ATTACHMENT_TYPES[kind]
                row.attachments = [(expected, mime, uti, name, 0, 0)]
        for row in take(max(3, round(n * 0.02))):
            row.attachments = [("image", "image/jpeg", "public.jpeg", f"IMG_{i}.jpeg", 0, 0)
                               for i in range(rng.randint(1, 3))]
            row.text = "\ufffc" + (row.text or "")  # placeholder char must be stripped

        # Link previews: the preview payload is an attachment but not user content.
        for i, row in enumerate(take(6)):
            row.text = f"https://example.com/article/{1000 + i}"
            row.cols["balloon_bundle_id"] = "com.apple.messages.URLBalloonProvider"
            row.attachments = [("hidden", None, "com.apple.plugin-payload", f"{i}.pluginPayloadAttachment", 0, i % 2)]

        # App bubbles: some with no text, some with the app's boilerplate caption.
        for i, row in enumerate(take(5)):
            row.text, row.expect, row.storage = ("\ufffc" if i < 3 else "8 Ball"), "app", "blob"
            row.cols["balloon_bundle_id"] = (
                "com.apple.messages.MSMessageExtensionBalloonPlugin:0000000000:com.example.game"
            )

        for row in take(2):
            row.text, row.storage, row.expect = None, "corrupt", "empty"
        for row in take(2):
            row.text, row.storage, row.expect = None, "none", "empty"
        row = take(1)[0]
        row.text, row.storage, row.expect = "   ", "text", "empty"

        for row in take(2):
            row.chat, row.expect = None, "skip_no_chat"
        if not self.legacy:
            for row in take(3):
                row.deleted, row.expect = True, "skip_deleted"
        row = next(r for r in free if r.chat == "maya")
        free.remove(row)
        row.extra_chats = ["maya_sms"]

        for row in [r for r in free if r.sender is not None and self.chats[r.chat or "maya"].style == 45][:2]:
            row.no_handle = True
            free.remove(row)
        for row in [r for r in free if r.chat == "roommates"][:2]:
            row.sender = "chris"  # a former member, no longer in chat_handle_join
            free.remove(row)

        if not self.legacy:
            # Unsent messages: nothing left but the retraction markers.
            for row in take(max(3, round(n * 0.004))):
                row.unsent_at = row.ts + rng.randint(20, 110)
            # Edited messages, including a few that hold eval evidence (latest text must win).
            mine = [r for r in normal if r.sender is None and r.is_normal_text and r.text
                    and len(r.text) > 6 and r.unsent_at is None and r.expect == "text"]
            evidence_rows = [r for r in mine if r.guid in self.protected][:3]
            others = [r for r in mine if r.guid not in self.protected and r in free]
            for row in evidence_rows + self._pick(others, 0.02, 3):
                assert row.text
                typo = row.text[:2] + row.text[3] + row.text[2] + row.text[4:] + " *"
                row.edit = (row.ts + rng.randint(15, 600), [typo])
            for row in self._pick([r for r in free if r.chat], 0.015, 2):
                earlier = [r for r in normal if r.chat == row.chat and r.ts < row.ts]
                if earlier:
                    row.cols["thread_originator_guid"] = earlier[-1].guid
            # Two old rows changed long after they were sent (as happens when a device syncs
            # late). An incremental ingest that ran in between must still pick these up.
            late_edit, late_unsend = take(2)
            late_edit.ts = float(_utc(2024, 3, 1, 18, 0))
            late_edit.text = "see you at the usual spot"
            late_edit.edit = (late_edit.ts + 200 * DAY, ["see you at the usaul spot *"])
            late_unsend.ts = float(_utc(2024, 3, 2, 18, 0))
            late_unsend.unsent_at = late_unsend.ts + 200 * DAY

        # Old rows whose dates are stored in seconds rather than nanoseconds.
        for row in take(2):
            row.ts = PERIOD_START + rng.randint(0, DAY)
            row.seconds_date = True

        # Group system events.
        self._add(Row(self._guid(), PERIOD_START + 2 * DAY, "roommates", "jordan", None, "none",
                      {"item_type": 2, "group_title": "Roommates"}, expect="system"))
        self._add(Row(self._guid(), PERIOD_START + 3 * DAY, "trip", "diego", None, "none",
                      {"item_type": 1, "group_action_type": 0}, expect="system"))
        self._add(Row(self._guid(), PERIOD_START + 4 * DAY, "family", "noah", None, "none",
                      {"item_type": 1, "group_action_type": 1}, expect="system"))
        self._add(Row(self._guid(), PERIOD_START + 5 * DAY, "brunch", "priya", None, "none",
                      {"item_type": 3}, expect="system"))

        self._tapbacks([r for r in normal if r.expect == "text" and r.chat and r.unsent_at is None
                        and not r.deleted and r.text and len(r.text) < 200])

    def _tapbacks(self, targets: list[Row]) -> None:
        rng = self.rng
        chosen = self._pick(targets, 0.06, 12)
        for i, target in enumerate(chosen):
            code = i % 6
            actor = self._other_party(target)
            prefix = "bp:" if i % 10 == 9 else "p:0/"
            cols: dict[str, Any] = {
                "associated_message_guid": prefix + target.guid,
                "associated_message_type": 2000 + code,
            }
            text = f"{_TAPBACK_VERBS[code]} “{target.text}”"
            if not self.legacy and i % 15 == 7:  # iOS 18 emoji tapback
                cols["associated_message_type"] = 2006
                cols["associated_message_emoji"] = "🔥"
                text = f"Reacted 🔥 to “{target.text}”"
            added = self._add(Row(self._guid(), target.ts + rng.randint(5, 600), target.chat, actor,
                                  text, "both", cols, expect="reaction"))
            if i % 7 == 3:  # later removed
                removal = dict(cols, associated_message_type=cols["associated_message_type"] + 1000)
                self._add(Row(self._guid(), added.ts + rng.randint(30, 300), target.chat, actor,
                              f"Removed a reaction from “{target.text}”", "both", removal, expect="reaction"))
        # Tapbacks whose target message is gone.
        for _ in range(2):
            anchor = rng.choice(chosen)
            self._add(Row(self._guid(), anchor.ts + 900, anchor.chat, self._other_party(anchor),
                          "Liked “a message that no longer exists”", "both",
                          {"associated_message_guid": "p:0/" + self._guid(), "associated_message_type": 2001},
                          expect="reaction"))
        # A sticker stuck onto a message.
        for target in chosen[:3]:
            self._add(Row(self._guid(), target.ts + 700, target.chat, self._other_party(target), "\ufffc", "blob",
                          {"associated_message_guid": "p:0/" + target.guid, "associated_message_type": 1000},
                          [("sticker", "image/heic", "public.heic", "sticker.heic", 1, 0)], expect="sticker"))

    def generate(self) -> None:
        self._filler()
        self._facts()
        self._edge_cases()
        for row in self.rows:
            if row.is_normal_text and row.storage == "blob" and row.text and len(row.text) < 150:
                row.storage = self.rng.choices(["blob", "mutable", "both", "text"], weights=[50, 8, 32, 10])[0]
        if self.with_photos:
            self._photos()
        self.rows.sort(key=lambda r: (r.ts, r.seq))


def _utc(year: int, month: int, day: int, hour: int, minute: int) -> int:
    import calendar

    return calendar.timegm((year, month, day, hour, minute, 0))


def _split_for(group_id: str) -> str:
    """Deterministic ~30% test split, keyed by fact so its questions stay together."""
    bucket = int(hashlib.sha1(group_id.encode()).hexdigest()[:8], 16) % 100
    return "test" if bucket < TEST_FRACTION_PCT else "dev"


# ---------------------------------------------------------------------------
# Writing the databases
# ---------------------------------------------------------------------------
def _apple_date(ts: float, *, seconds: bool) -> int:
    return int(ts - APPLE_EPOCH_UNIX) if seconds else unix_to_apple_ns(ts)


# Non-image attachments of these kinds get a small placeholder file on disk; every
# other edge-case attachment is "in iCloud only" (a path, no file), and every
# fourth one has no path at all. Images that should be on disk are real
# pictures, registered in `builder.files` (see fixture/photos.py).
_PLACEHOLDER_KINDS = ("pdf", "contact", "file", "audio", "video")


def _attachment_file(
    builder: _Builder, row: Row, kind: str, name: str, att_guid: str
) -> tuple[str | None, bytes | None]:
    """(path as chat.db would store it, file content or None if the file is not on disk)."""
    digest = hashlib.sha1(att_guid.encode()).hexdigest()
    if kind not in ("hidden", "sticker") and (row.guid, name) not in builder.files and int(digest[:2], 16) % 4 == 0:
        return None, None
    filename = f"~/Library/Messages/Attachments/{digest[:2]}/{digest[2:4]}/{att_guid}/{name}"
    if (row.guid, name) in builder.files:
        return filename, builder.files[(row.guid, name)]
    if kind in _PLACEHOLDER_KINDS:
        return filename, f"synthetic {kind} attachment {att_guid}\n".encode()
    return filename, None


def _write_chat_db(builder: _Builder, path: Path, until: float | None) -> dict[str, Any]:
    """Write chat.db and return the `expected` section of the manifest."""
    legacy = builder.legacy
    path.unlink(missing_ok=True)
    home = path.parent / "home"  # stands in for the user's home: "~" in attachment paths
    shutil.rmtree(home, ignore_errors=True)
    conn = sqlite3.connect(str(path))
    conn.executescript(chat_db_ddl(legacy=legacy))

    handle_ids: dict[tuple[str, str], int] = {}

    def handle_id(person_key: str, service: str, identifier: str | None = None) -> int:
        person = builder.people[person_key]
        ident = identifier or person.phone or person.email
        assert ident
        key = (ident, service)
        if key not in handle_ids:
            cur = conn.execute("INSERT INTO handle(id, country, service) VALUES (?, 'us', ?)", key)
            assert cur.lastrowid is not None
            handle_ids[key] = cur.lastrowid
        return handle_ids[key]

    chat_ids: dict[str, int] = {}
    for chat in builder.chats.values():
        cur = conn.execute(
            "INSERT INTO chat(guid, style, chat_identifier, service_name, display_name) VALUES (?, ?, ?, ?, ?)",
            (chat.guid, chat.style, chat.identifier, chat.service, chat.display_name),
        )
        assert cur.lastrowid is not None
        chat_ids[chat.key] = cur.lastrowid
        for member in chat.members:
            identifier = chat.identifier if chat.style == 45 else None
            conn.execute(
                "INSERT OR IGNORE INTO chat_handle_join(chat_id, handle_id) VALUES (?, ?)",
                (chat_ids[chat.key], handle_id(member, chat.service, identifier)),
            )

    expected: Counter[str] = Counter()
    for row in builder.rows:
        if until is not None and row.ts > until:
            continue
        text, storage, expect = row.text, row.storage, row.expect
        cols = dict(row.cols)
        edited = row.edit is not None and (until is None or row.edit[0] <= until)
        unsent = row.unsent_at is not None and (until is None or row.unsent_at <= until)
        if unsent:
            assert row.unsent_at is not None
            text, storage, expect = None, "none", "unsent"
            cols["date_retracted"] = cols["date_edited"] = unix_to_apple_ns(row.unsent_at)
            cols["message_summary_info"] = plistlib.dumps(
                {"rp": [0], "amc": 1, "ust": True}, fmt=plistlib.FMT_BINARY
            )
        elif edited:
            assert row.edit is not None and text is not None
            edited_at, versions = row.edit
            history = [{"d": float(row.ts - APPLE_EPOCH_UNIX) + i, "t": encode_attributed_body(v)}
                       for i, v in enumerate(versions)]
            history.append({"d": float(edited_at - APPLE_EPOCH_UNIX), "t": encode_attributed_body(text)})
            cols["date_edited"] = unix_to_apple_ns(edited_at)
            cols["message_summary_info"] = plistlib.dumps(
                {"ec": {"0": history}, "ep": [0], "amc": 1, "ust": True}, fmt=plistlib.FMT_BINARY
            )
            expected["edited"] += 1
            expected["edited_with_history"] += 1

        text_col: str | None = None
        blob: bytes | None = None
        if storage in ("blob", "mutable") and text is not None:
            blob = encode_attributed_body(text, mutable=storage == "mutable")
        elif storage == "both" and text is not None:
            text_col, blob = text, encode_attributed_body(text)
        elif storage == "text":
            text_col = text
        elif storage == "corrupt":
            blob = b"\x04\x0bstreamtyped\x81\xe8\x03 this is not a valid archive"

        row_chat = builder.chats[row.chat] if row.chat else None
        is_from_me = row.sender is None
        if row.no_handle:
            sender_handle = 0
        elif row_chat is None:
            sender_handle = handle_id(row.sender or "maya", "iMessage")
        elif row_chat.style == 45:  # direct chats record the partner's handle even on sent messages
            sender_handle = handle_id(row_chat.members[0], row_chat.service, row_chat.identifier)
        else:
            sender_handle = 0 if is_from_me else handle_id(row.sender or "", row_chat.service)

        visible = [att for att in row.attachments if att[0] != "hidden"]
        values: dict[str, Any] = {
            "guid": row.guid, "text": text_col, "attributedBody": blob, "handle_id": sender_handle,
            "service": row_chat.service if row_chat else "iMessage",
            "date": _apple_date(row.ts, seconds=legacy or row.seconds_date),
            "is_from_me": int(is_from_me),
            "cache_has_attachments": int(bool(row.attachments)),
            "cache_roomnames": row_chat.identifier if row_chat and row_chat.style == 43 else None,
            **cols,
        }
        names = ", ".join(values)
        cur = conn.execute(
            f"INSERT INTO message({names}) VALUES ({', '.join('?' * len(values))})", list(values.values())
        )
        message_id = cur.lastrowid

        if row.deleted:
            conn.execute(
                "INSERT INTO chat_recoverable_message_join(chat_id, message_id, delete_date) VALUES (?, ?, 0)",
                (chat_ids[row.chat or "maya"], message_id),
            )
        elif row.chat:
            for chat_key in [row.chat, *row.extra_chats]:
                conn.execute(
                    "INSERT INTO chat_message_join(chat_id, message_id) VALUES (?, ?)",
                    (chat_ids[chat_key], message_id),
                )
        file_states: list[str] = []
        for kind, mime, uti, name, is_sticker, hidden in row.attachments:
            att_guid = f"at_{message_id}_{name}"
            filename, content = _attachment_file(builder, row, kind, name, att_guid)
            if filename is None:
                file_states.append("no_path")
            elif content is None:
                file_states.append("missing")
            else:
                file_states.append("on_disk")
                target = home / filename[2:]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            cur = conn.execute(
                "INSERT INTO attachment(guid, filename, uti, mime_type, transfer_name, total_bytes, "
                "transfer_state, is_sticker, hide_attachment) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (att_guid, filename, uti, mime, name, len(content) if content else 12345,
                 5 if content else 0, is_sticker, hidden),
            )
            conn.execute(
                "INSERT INTO message_attachment_join(message_id, attachment_id) VALUES (?, ?)",
                (message_id, cur.lastrowid),
            )

        # --- bookkeeping: what ingestion should make of this row ---
        expected["rows"] += 1
        if expect in ("skip_no_chat", "skip_deleted"):
            expected[expect] += 1
            continue
        if expect == "reaction":
            expected["reaction_events"] += 1
            if cols["associated_message_type"] >= 3000:
                expected["reaction_removals"] += 1
            continue
        expected["messages"] += 1
        expected[f"kind:{expect}"] += 1
        if expect in ("text", "attachment", "sticker"):
            for kind, *_ in visible:
                expected[f"attachment:{'image' if kind == 'sticker' else kind}"] += 1
            for att, state in zip(row.attachments, file_states, strict=True):
                if att[0] not in ("hidden", "sticker"):
                    expected[f"attachment_file:{state}"] += 1
        # Mirrors ingest.parse.extract_text: the plain column first, then the blob.
        if text_col and text_col.replace("\ufffc", "").strip():
            source = "text"
        elif storage == "corrupt":
            source = "decode_failed"
        elif blob and text and text.replace("\ufffc", "").strip():
            source = "attributed_body"
        else:
            source = "none"
        expected[f"source:{source}"] += 1
        if row.extra_chats:
            expected["in_multiple_chats"] += 1
        if cols.get("thread_originator_guid"):
            expected["inline_replies"] += 1

    conn.commit()
    conn.close()
    return dict(sorted(expected.items()))


def _write_addressbook(root: Path) -> None:
    """Two Contacts sources: the main one, and a second with a duplicate and a conflict."""
    main = root / "Sources" / "FIXTURE-0001"
    extra = root / "Sources" / "FIXTURE-0002"
    for directory in (main, extra):
        directory.mkdir(parents=True, exist_ok=True)
        db = directory / "AddressBook-v22.abcddb"
        db.unlink(missing_ok=True)
        conn = sqlite3.connect(str(db))
        conn.executescript(ADDRESSBOOK_DDL)
        people: list[Person] = [p for p in PEOPLE if p.in_contacts] if directory is main else []
        for pk, person in enumerate(people, start=1):
            conn.execute(
                "INSERT INTO ZABCDRECORD(Z_PK, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION) VALUES (?, ?, ?, ?)",
                (pk, person.first or None, person.last or None, person.organization),
            )
            if person.phone:
                conn.execute(
                    "INSERT INTO ZABCDPHONENUMBER(ZOWNER, ZFULLNUMBER) VALUES (?, ?)",
                    (pk, person.contact_phone_format or person.phone),
                )
            if person.email:
                conn.execute("INSERT INTO ZABCDEMAILADDRESS(ZOWNER, ZADDRESS) VALUES (?, ?)", (pk, person.email))
        if directory is extra:
            # Same person again under the same name (merges), and Jordan's number under a
            # different name (a conflict: the first source wins).
            conn.execute("INSERT INTO ZABCDRECORD(Z_PK, ZFIRSTNAME, ZLASTNAME) VALUES (1, 'Maya', 'Patel')")
            conn.execute("INSERT INTO ZABCDPHONENUMBER(ZOWNER, ZFULLNUMBER) VALUES (1, '+1 555 010 0101')")
            conn.execute("INSERT INTO ZABCDRECORD(Z_PK, ZFIRSTNAME, ZLASTNAME) VALUES (2, 'J', 'Old Entry')")
            conn.execute("INSERT INTO ZABCDPHONENUMBER(ZOWNER, ZFULLNUMBER) VALUES (2, '5550100102')")
            conn.execute("INSERT INTO ZABCDRECORD(Z_PK, ZNICKNAME) VALUES (3, 'No Handles')")
        conn.commit()
        conn.close()


def build_fixture(
    root: Path,
    *,
    seed: int = 7,
    scale: float = 1.0,
    legacy: bool = False,
    until: float | None = None,
    photos: bool = True,
) -> FixtureResult:
    """Create `root/chat.db`, `root/AddressBook/`, `root/eval_synthetic.jsonl`, `root/manifest.json`.

    `scale` shrinks the amount of small talk (facts are always all present).
    `until` (Unix seconds) writes only what existed at that moment, to simulate
    an earlier state of the same database for incremental-ingest tests.
    `photos` adds the synthetic pictures (needs Pillow) and writes
    `root/photo_truth.json`: sha256 of each picture -> its perfect caption.
    """
    root.mkdir(parents=True, exist_ok=True)
    builder = _Builder(seed, scale, legacy, photos)
    builder.generate()

    chat_db = root / "chat.db"
    expected = _write_chat_db(builder, chat_db, until)
    addressbook = root / "AddressBook"
    _write_addressbook(addressbook)

    eval_items = [
        {k: v for k, v in item.items() if k != "evidence_ts"}
        for item in builder.eval_items
        if until is None or item["evidence_ts"] <= until
    ]
    (root / "photo_truth.json").write_text(json.dumps(builder.photo_truth, indent=1, ensure_ascii=False))
    eval_path = root / "eval_synthetic.jsonl"
    eval_path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in eval_items))

    n_people = len(PEOPLE)
    n_resolved = sum(p.in_contacts for p in PEOPLE)
    manifest = {
        "seed": seed, "scale": scale, "legacy": legacy, "until": until,
        "expected": expected,
        "people": n_people, "people_resolved": n_resolved,
        "direct_conversations": n_people, "group_conversations": len(GROUPS),
        "chat_rows": len(builder.chats),
        "photos": len(builder.photo_truth),
        "eval_questions": len(eval_items),
        "eval_by_kind": dict(Counter(item["kind"] for item in eval_items)),
        "eval_by_split": dict(Counter(item["split"] for item in eval_items)),
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return FixtureResult(root, chat_db, addressbook, eval_path, manifest)
