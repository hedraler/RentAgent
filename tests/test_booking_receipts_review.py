"""A bad slot batch or lost receipt must not create a misleading user-visible result."""

import json
from unittest.mock import AsyncMock, Mock

import pytest

from backend import catalog
from tests.test_booking import Rig

SLOT = "2026-12-19T14:00:00+08:00"


@pytest.fixture
def rig(tmp_path):
    setup = Rig(tmp_path / "booking.sqlite3")
    with setup.client:
        yield setup


@pytest.mark.parametrize(
    "times",
    [
        None,
        {"slots": [SLOT]},
        [None],
        [SLOT, {}],
        [SLOT, "2026-02-30T16:00:00+08:00"],
        ["2026-12-19T14:00:00"],
        ["2026-12-19T06:00:00+00:00"],
        ["2026-12-19 14:00:00+08:00"],
        [SLOT, SLOT],
        [f"2026-12-19T{hour}:00:00+08:00" for hour in range(13, 18)],
    ],
)
def test_malformed_slot_batch_cannot_look_empty_or_partial(rig, monkeypatch, times):
    sid = rig.session()
    before = rig.view(sid)
    monkeypatch.setattr(catalog, "read_tool", AsyncMock(return_value=times))
    response = rig.client.get(f"/sessions/{sid}/slots/U102")
    assert response.status_code == 503 and "slots" not in response.json()
    assert rig.view(sid) == before


@pytest.mark.parametrize("times", [[], [SLOT]])
def test_valid_slot_subset_including_empty_schedule(rig, monkeypatch, times):
    monkeypatch.setattr(catalog, "read_tool", AsyncMock(return_value=times))
    assert rig.slots(rig.session()) == times


def change_status_in_place(receipt):
    receipt["status"] = "ACCEPTED"
    return receipt


@pytest.mark.parametrize(
    "deliver",
    [
        lambda r: [r],
        lambda r: {k: v for k, v in r.items() if k != "name"},
        lambda r: {**r, "id": "another-id"},
        lambda r: {**r, "requestId": "another-request"},
        lambda r: {**r, "name": "别的房源"},
        lambda r: {**r, "simulated": 1},
        change_status_in_place,
    ],
)
def test_bad_delivery_keeps_hold_until_original_request_is_reconciled(rig, monkeypatch, deliver):
    sid = rig.session()
    draft = rig.preview(sid)
    submit = Mock(wraps=rig.provider.submit_booking)
    monkeypatch.setattr(rig.provider, "submit_booking", submit)
    monkeypatch.setattr(rig.provider, "deliver", deliver)
    result = rig.confirm(draft)
    assert result.status_code == 202
    view = rig.view(sid)
    assert result.json()["bookingOperation"] == view["bookingOperation"]
    assert view["bookingOperation"]["status"] == "VERIFYING"
    assert view["bookingOperation"]["retryable"] is False
    assert view["booking"] is None and view["draft"] == draft
    assert [row["id"] for row in rig.rows("booking_holds")] == [draft["draftId"]]
    (row,) = rig.rows("bookings")
    original = json.loads(row["result"])
    assert original["status"] == "REQUESTED" and row["id"] == draft["requestId"]
    op = rig.operation(draft).raise_for_status().json()
    assert op["status"] == "COMPLETED"
    assert op["booking"] == {k: v for k, v in original.items() if k != "snapshotHash"}
    assert not rig.rows("booking_holds")
    assert rig.confirm(draft).raise_for_status().json()["booking"] == op["booking"]
    submit.assert_called_once()
