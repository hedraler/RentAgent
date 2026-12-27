"""Versioned, per-conversation search interests. No transcript, embeddings or map data."""

from __future__ import annotations

from dataclasses import dataclass

from ..facility_facts import facility_fact

INTERESTS = ("书桌", "采光", "地铁", "阳台", "电梯", "客厅", "绿地", "宽敞")


@dataclass(frozen=True)
class Interests:
    rank: tuple[str, ...]
    must: tuple[str, ...]

    @classmethod
    def load(cls, prior: dict | None):
        p = prior if isinstance(prior, dict) else {}
        return cls(
            *(tuple(k for k in INTERESTS if k in p.get(name, ())) for name in ("rank", "must"))
        )

    def wire(self):
        return dict(rank=list(self.rank), must=list(self.must))

    def accepts(self, unit, *, require=None):
        keys = self.must if require is None else require
        return all(facility_fact(unit, key).state == "listed" for key in keys)
