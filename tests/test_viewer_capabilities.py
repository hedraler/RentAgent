"""Capabilities are short-lived display hints, never authorization tokens."""

from dataclasses import replace

import pytest

from backend import contracts
from backend.agents.runtime import TurnPolicy
from backend.app import PREFIX, create_app
from tests.model_fixtures import pilot as pilot

URL = PREFIX + "/capabilities"


def test_viewer_is_authenticated_and_not_persisted(pilot):
    c = pilot.client
    old = pilot.get()
    assert c.get(URL, headers={"authorization": ""}).status_code == 401
    assert c.get(URL, headers=pilot.other).raise_for_status().json() == {"commute": False}
    result = c.get(URL).raise_for_status()
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == {"commute": True}
    assert contracts.Capabilities.model_validate(result.json()).commute
    assert c.get(URL + "?userId=1", headers=pilot.other).json() == {"commute": False}
    assert "commute" not in c.get(PREFIX + "/health").json()
    assert pilot.get() == old and not pilot.script.frames and not pilot.platform.posts


@pytest.mark.parametrize("cut", ["search", "route", "maps", "legacy", "invalid", "other"])
def test_switches_are_applied_on_each_read(pilot, monkeypatch, cut):
    settings = []

    async def change(self):
        if not settings:
            settings.append(True)
            return self.base
        return {
            "search": replace(self.base, roles=frozenset({"route"})),
            "route": replace(self.base, roles=frozenset({"search", "booking"})),
            "maps": replace(self.base, maps=False),
            "legacy": replace(self.base, flow="legacy"),
            "invalid": None,
            "other": replace(self.base, subjects=frozenset({"2"})),
        }[cut]

    monkeypatch.setattr(TurnPolicy, "snapshot", change)
    assert pilot.client.get(URL).json() == {"commute": True}
    response = pilot.client.get(URL)
    assert response.status_code == (503 if cut == "invalid" else 200)
    assert response.json().get("commute", False) is False
    assert "no-store" in response.headers["cache-control"]
    assert not pilot.script.frames and not pilot.platform.posts


def test_standalone_contract_has_no_platform_capabilities(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_SOURCE", "demo")
    app = create_app(tmp_path / "only.sqlite3")
    assert URL not in app.openapi()["paths"]


def test_platform_endpoint_is_private_in_openapi(pilot):
    spec = pilot.app.openapi()
    get = spec["paths"][URL]["get"]
    assert get.get("security", spec["security"]) == [{"EnjoyRent": []}]
    assert {"401", "503"} <= set(get["responses"])
    assert "commute" in spec["components"]["schemas"]["Capabilities"]["properties"]
