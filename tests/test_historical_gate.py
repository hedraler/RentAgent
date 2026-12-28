"""Archived inputs are immutable data and cannot waive the current publish gate."""

import pytest

from deploy import audit_reports as audit


@pytest.fixture
def different_parser(tmp_path, monkeypatch):
    orig = audit.ROOT
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    for folder in ("backend", "reports/verified"):
        (tmp_path / folder).mkdir(parents=True)
    for name in ("parse.py", "constraints.py"):
        (tmp_path / "backend" / name).write_text("raise RuntimeError\n")
    for name in (
        "freeze.json",
        "prospective-review.json",
        "parsing-prospective.json",
        "archived-parser.bin",
    ):
        rel = "reports/verified/" + name
        (tmp_path / rel).write_bytes((orig / rel).read_bytes())
    return tmp_path / "reports/verified/archived-parser.bin"


def test_archive_integrity_and_live_source_are_independent(different_parser):
    assert audit.parsing()["n"] == 120
    with pytest.raises(ValueError) as error:
        audit.parsing(current=True)
    assert "Parsing source, prompt or sample mismatch" == str(error.value)
    different_parser.write_bytes(b"broken")
    with pytest.raises(ValueError) as error:
        audit.parsing()
    assert str(error.value) == "Historical parser input changed"


def test_publication_never_uses_archived_source(monkeypatch):
    observed = []
    monkeypatch.setattr(audit, "business", lambda sha: {})
    monkeypatch.setattr(audit, "comparison", lambda sha: {})

    def fail(*, current=False):
        observed.append(current)
        raise ValueError

    monkeypatch.setattr(audit, "parsing", fail)
    assert audit.main() == 1 and observed == [True]
