"""Changes to synthetic labels are append-only and must not alter the questions."""

import hashlib
from pathlib import Path

from backend.parse import Filters
from evals.parsing import cases_for


def test_original_extended_set_and_corrections():
    raw = (Path(__file__).parents[1] / "evals/extended.json").read_text(encoding="utf8")
    assert (
        hashlib.sha256(raw.encode()).hexdigest()
        == "ad07dafbe059dae0f0d509004fb23b3ab1fe2c4b4e6e57b9dca6ac1e2dd05171"
    )
    before = cases_for("extended")
    after = cases_for("extended-reviewed")
    assert len(before) == len(after) == 60
    assert [a[:2] for a in before] == [a[:2] for a in after]
    assert [i for i, (x, y) in enumerate(zip(before, after, strict=True), 1) if x != y] == [52, 55]
    for _, previous, changes in after:
        Filters.model_validate({**previous, **changes})
