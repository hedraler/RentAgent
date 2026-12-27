"""Bounded online rerank input for already authorized, current platform documents.

The index writer retains its own document format and keys. Only the online
reranker sees this projection. No tenant sentence or listing copy is a field.
"""

from __future__ import annotations

from ..agents.evidence import fact
from ..facility_facts import facility_fact
from .documents import Document

RANK_VERSION = "public-rank-v2"
_MODES = {"WHOLE": "整租", "ROOM": "分间"}
# Only fixed literals cross the boundary, including for facts with a source cue.
_FEATURES = {
    "安静": ("quiet", "安静"),
    "允许养猫": ("cat", "允许养猫"),
    "独卫": ("bath", "独卫"),
    "阳台": ("balcony", "阳台"),
    "书桌": ("desk", "书桌"),
    "采光": ("light", "采光较好"),
    "地铁": ("metro", "近地铁"),
    "客厅": ("lounge", "客厅"),
    "绿地": ("green", "绿地"),
    "电梯": ("lift", "电梯"),
}
_TERMS = frozenset((*_MODES.values(), *_FEATURES, "朝南", "宽敞"))


def _passage(doc: Document, terms: frozenset[str]) -> str:
    row = doc.original
    mode = row.get("rentalMode")
    if (
        doc.kind != "units"
        or doc.deleted
        or row.get("availability") != "AVAILABLE"
        or row.get("unitId") != doc.uid
        or row.get("revision") != doc.revision
        or type(mode) is not str
        or mode not in _MODES
    ):
        raise ValueError("invalid public unit for reranking")
    # A type remains a local filter unless the typed request contains it.
    # A query on other dimensions must not disclose it on a cache miss.
    labels = [_MODES[mode]] if _MODES[mode] in terms else []
    for term, (code, label) in _FEATURES.items():
        if term in terms and fact(row, code).state == "listed":
            labels.append(label)
    if "朝南" in terms and row.get("facing") == "南":
        labels.append("朝南")
    if "宽敞" in terms:
        if facility_fact(row, "宽敞").state == "listed":
            labels.append("宽敞")
        # Use only a bounded, exactly representable catalog measurement.
        # Prices are filtered and ordered locally. There is no price tag in search_terms.
        area = row.get("area")
        if type(area) in (int, float) and 1 <= area <= 9999 and round(area, 3) == area:
            labels.append(f"{area:.3f}".rstrip("0").rstrip(".") + "平方米")
    return " ".join(labels) or "可租房源"


def public_terms(query: str) -> frozenset[str]:
    if type(query) is not str:
        raise ValueError("invalid public search terms")
    terms = frozenset() if query == "可租房源" else frozenset(query.split(" "))
    if terms - _TERMS or (terms and len(terms) != query.count(" ") + 1):
        raise ValueError("invalid public search terms")
    return terms


def rank_documents(query: str, docs: list[Document]) -> list[str]:
    """Validate the closed search_terms protocol again before a cache hit or network call."""
    if type(query) is not str or not 1 <= len(docs) <= 30:
        raise ValueError("invalid public rerank input")
    terms = public_terms(query)
    return [_passage(doc, terms) for doc in docs]
