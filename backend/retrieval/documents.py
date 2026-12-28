"""Versioned, public-only documents. A tombstone has no searchable content."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

INDEX_VERSION = "rent-v1"
SHANGHAI = timezone(timedelta(hours=8))
RULES = json.loads((Path(__file__).resolve().parents[2] / "fixtures/rules.json").read_text("utf8"))
UNIT_FIELDS = frozenset(
    [
        "unitId",
        "propertyId",
        "revision",
        "city",
        "district",
        "name",
        "monthlyRentFen",
        "rentalMode",
        "availability",
        "publicPlaceId",
        "publicDescription",
        "layout",
        "area",
        "facing",
        "petPolicy",
        "attributes",
        "bath",
        "sourceRef",
    ]
)


def active_rules(
    now: datetime | None = None, *, scope: str = "demo", rules=None
) -> dict[str, dict]:
    now = now or datetime.now(SHANGHAI)
    active = {}
    for r in RULES if rules is None else rules:
        if not r["active"] or r["scope"] != scope:
            continue
        if not datetime.fromisoformat(r["validFrom"]) <= now < datetime.fromisoformat(r["validTo"]):
            continue
        if r["id"] not in active or r["version"] > active[r["id"]]["version"]:
            active[r["id"]] = r.copy()
    return active


def rule_matches(query: str, rules: dict[str, dict]) -> set[str]:
    # Abstain if the topic isn't covered. Mere embedding similarity is not sufficient.
    exact = re.search(r"\bR\d{2}\b|R\d{2}(?!\d)", query.upper())
    if exact:
        return {exact.group()} & rules.keys()
    return {
        key
        for key, rule in rules.items()
        if any(topic in query for topic in [rule["title"], *rule.get("topics", [])])
    }


def is_rule_query(query: str) -> bool:
    return bool(
        re.search(r"平台规则|条款|预约规定|R\d{2}(?!\d)", query, re.IGNORECASE)
        or rule_matches(query, active_rules())
    )


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def unit_text(u: dict) -> str:
    terms = [u.get(key) for key in ("city", "district", "name", "layout", "facing")]
    terms += [
        {"WHOLE": "整租", "ROOM": "合租 分间"}.get(u.get("rentalMode")),
        {"CAT_ALLOWED": "允许养猫", "NO_PETS": "禁止养宠物"}.get(u.get("petPolicy")),
        {True: "独卫", False: "共用卫生间"}.get(u.get("bath")),
        u.get("publicDescription"),
    ]
    if "monthlyRentFen" in u:
        terms.append(f"月租{u['monthlyRentFen'] / 100:g}元")
    if "area" in u:
        terms.append(f"{u['area']}平方米")
    return " ".join(s for s in terms if s)


@dataclass(frozen=True)
class Document:
    kind: str
    uid: str
    revision: int
    original: dict
    text: str
    digest: str
    key: str

    @property
    def deleted(self):
        return not self.text


def document(row: dict, kind="units") -> Document:
    if kind == "rules":
        uid, revision = row["id"], row["version"]
        original = row.copy()
        text = f"{row['title']} {row['text']}"
    else:
        uid, revision = row["unitId"], row["revision"]
        deleted = (
            row.get("tombstone") or row.get("deleted") or row.get("availability") != "AVAILABLE"
        )
        original = (
            {"unitId": uid, "revision": revision, "tombstone": True}
            if deleted
            else {k: v for k, v in row.items() if k in UNIT_FIELDS}
        )
        if not deleted and original.get("attributes") is not None:
            # Never widen the existing document allowlist to arbitrary nested data.
            from ..contracts import RentalAttributes

            original["attributes"] = RentalAttributes.model_validate(
                original["attributes"]
            ).model_dump(exclude_none=True)
        text = "" if deleted else unit_text(original)
        if not deleted and not text:
            raise ValueError("empty unit document")
    if not isinstance(uid, str) or not uid or type(revision) is not int or revision < 0:
        raise ValueError("invalid document id or revision")
    digest = sha(json.dumps(original, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    # External engines only receive opaque, safe hex keys. Old revisions cannot match new filters.
    key = sha(f"{INDEX_VERSION}:{kind}:{digest}:{text}")
    return Document(kind, uid, revision, original, text, digest, key)
