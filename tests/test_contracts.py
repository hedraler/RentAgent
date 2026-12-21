"""Validate public JSON against the documented schema using actual offline responses."""

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend import contracts
from backend.app import PREFIX, create_app
from backend.catalog import mcp
from evals.common import ask, new_session

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_published_contracts_match_runtime(tmp_path):
    spec = create_app(tmp_path / "sample.sqlite3").openapi()
    assert spec == json.loads((DOCS / "openapi.json").read_text("utf8"))
    tools = [t.model_dump(mode="json", exclude_none=True) for t in asyncio.run(mcp.list_tools())]
    assert tools == json.loads((DOCS / "mcp.json").read_text("utf8"))["tools"]
    assert {t["name"] for t in tools} == {"check_units", "estimate_routes", "list_viewing_slots"}
    stream = spec["paths"][PREFIX + "/sessions/{sid}/runs"]["post"]["responses"]
    assert list(stream["200"]["content"]) == ["text/event-stream"]
    confirm = spec["paths"][PREFIX + "/booking-drafts/{draft_id}/confirm"]["post"]["responses"]
    assert {"200", "202", "403", "404", "409", "422", "503"} <= set(confirm)
    assert "X-Run-Id" in confirm["202"]["headers"]


def test_integrated_contract_matches_runtime_and_requires_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("ENJOY_RENT_URL", "http://127.0.0.1:18088")
    spec = create_app(tmp_path / "assistant.sqlite3").openapi()
    assert spec == json.loads((DOCS / "openapi-enjoyrent.json").read_text("utf8"))
    assert spec["security"] == [{"EnjoyRent": []}]
    paths = spec["paths"]
    assert paths[PREFIX + "/health"]["get"]["security"] == []
    assert PREFIX + "/profiles/activate" not in paths
    assert PREFIX + "/sessions/{sid}/calendar" not in paths
    assert "401" in paths[PREFIX + "/sessions"]["get"]["responses"]
    responses = paths[PREFIX + "/booking-drafts/{draft_id}/confirm"]["post"]["responses"]
    assert {"200", "202", "401", "403", "404", "409", "422", "503"} <= set(responses)
    assert "X-Run-Id" in responses["202"]["headers"]


def test_offline_payloads_conform_to_the_published_types(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as c:
        contracts.Health.model_validate(c.get(PREFIX + "/health").json())
        contracts.Rule.model_validate(c.get(PREFIX + "/rules/R01").json())
        contracts.Problem.model_validate(c.get(PREFIX + "/rules/R01?version=1").json())
        view = new_session(c)
        contracts.SessionView.model_validate(view)
        path = PREFIX + "/sessions/" + view["sessionId"]
        for text in ("到江陵路站地铁35分钟，滨江整租3200以内", "待确认能撤回吗"):
            view, _ = ask(c, view, text)
            contracts.SessionView.model_validate(view)
        contracts.Preferences.model_validate(
            c.get(PREFIX + "/preferences", params={"sessionId": view["sessionId"]}).json()
        )
        times = contracts.Slots.model_validate(c.get(path + "/slots/U102").json())
        data = {"unitId": "U102", "slot": times.slots[0], "version": view["version"]}
        preview = contracts.SessionView.model_validate(c.post(path + "/drafts", json=data).json())
        draft = preview.draft
        operation = PREFIX + "/booking-operations/" + draft.operationId
        assert contracts.Operation.model_validate(c.get(operation).json()).status == "WAITING"
        endpoint = PREFIX + "/booking-drafts/" + draft.draftId + "/confirm"
        confirmed = c.post(
            endpoint,
            json={"confirmationToken": draft.confirmationToken, "draftVersion": draft.draftVersion},
        )
        result = contracts.SessionView.model_validate(confirmed.json())
        assert result.booking.status == "REQUESTED"
        assert contracts.Operation.model_validate(c.get(operation).json()).status == "COMPLETED"
        assert contracts.Calendar.model_validate(c.get(path + "/calendar").json()).bookings == [
            result.booking
        ]
        withdrawal = c.post(
            path + "/bookings/" + draft.requestId + "/withdraw", json={"confirmed": True}
        )
        assert contracts.Withdrawal.model_validate(withdrawal.json()).booking.status == "WITHDRAWN"
