from unittest.mock import Mock

import pytest

from deploy import rollback_drill as drill

CURRENT = {"api": "sha256:" + "a" * 64, "web": "sha256:" + "b" * 64}
OLD = {"api": "sha256:" + "c" * 64, "web": "sha256:" + "d" * 64}


def test_stale_tag_or_wrong_id_never_starts_switch(monkeypatch, tmp_path):
    switch = Mock()
    inspect = Mock(return_value=CURRENT)
    monkeypatch.setattr(drill, "switch", switch)
    monkeypatch.setattr(drill, "image_pair", inspect)
    for tag, target in (("old", OLD), ("old", CURRENT), ("check", CURRENT)):
        with pytest.raises(ValueError):
            drill.run(tag, target, tmp_path / "report.json")
    switch.assert_not_called()


@pytest.mark.parametrize("stage", ["switch", "read", "none"])
def test_restore_even_if_historical_version_throws(monkeypatch, stage):
    def switch(tag, pair):
        if stage == "switch" and tag == "old":
            raise SystemExit("test failure")

    def verify_phase(*args):
        if stage == "read" and args[4] == OLD:
            raise ValueError("lost_state")
        return {"unchangedSession": True}

    switching = Mock(side_effect=switch)
    monkeypatch.setattr(drill, "switch", switching)
    monkeypatch.setattr(drill, "verify_phase", verify_phase)
    monkeypatch.setattr(
        drill, "healthy", lambda _: {"appSha256": drill.app_fingerprint(), "routes": "sample"}
    )
    monkeypatch.setattr(
        drill, "turn", lambda *_: {"units": [{"unitId": k} for k in ("U102", "U103", "U104")]}
    )
    client = Mock()
    client.post.return_value.raise_for_status.return_value.json.return_value = {"sessionId": "test"}
    client.get.return_value.raise_for_status.return_value.json.return_value = {"bookings": []}
    report = {"complete": False}
    if stage == "none":
        drill.exercise(client, report, "old", OLD, CURRENT, {})
        assert report["complete"]
    else:
        with pytest.raises(SystemExit if stage == "switch" else ValueError):
            drill.exercise(client, report, "old", OLD, CURRENT, {})
        assert not report["complete"]
    assert [c.args for c in switching.call_args_list] == [("old", OLD), ("check", CURRENT)]
    assert report["restore"]["unchangedSession"]


def test_apply_pair_only_uses_dedicated_dev_project(monkeypatch):
    manage = Mock(return_value=0)
    monkeypatch.setattr(drill.manage, "main", manage)
    drill.switch("old", OLD)
    manage.assert_called_once_with(
        ["rollback", "--dev", "--tag", "old", "--api-id", OLD["api"], "--web-id", OLD["web"]]
    )
