"""A real ASGI instance with an atomic operator file, fake tools and synthetic tenants."""

import asyncio
import json
import os
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.agents.policy import Settings
from backend.agents.runtime import TurnPolicy
from backend.app import PREFIX, create_app
from tests.model_fixtures import body, send
from tests.model_fixtures import pilot as pilot
from tests.test_blueprint_contract import DEFAULT
from tests.test_enjoyrent import Rig


@contextmanager
def restart(p, monkeypatch, *, flow="supervised", roles="search,booking,advisor,route"):
    p.script.set(search=DEFAULT)
    monkeypatch.setenv("RENT_AGENT_FLOW", flow)
    monkeypatch.setenv("RENT_AGENT_ROLES", roles)
    service = create_app(p.db, platform_transport=httpx.MockTransport(p.platform.respond))
    with TestClient(service) as c:
        r = Rig(c, p.platform)
        r.sid, r.path = p.sid, p.path
        p.platform.paths.clear()
        yield r


pytestmark = pytest.mark.skipif(
    not hasattr(os, "O_NOFOLLOW"), reason="HK uses a Linux operator file"
)
ALL = ["search", "booking", "advisor", "route"]


def write(path, *, flow="supervised", roles=ALL, **other):
    temp = path.with_name("next.json")
    temp.write_text(json.dumps(dict(flow=flow, roles=roles, model="qwen-plus", slots=2) | other))
    temp.chmod(0o600)
    temp.replace(path)


def switch_file(pilot, monkeypatch):
    path = Path(pilot.db).parent / "scope.json"
    monkeypatch.setenv("RENT_AGENT_SCOPE_FILE", str(path))
    write(path)
    return path


def test_scoped_changes_replay_and_legacy_do_not_require_a_restart(pilot, monkeypatch):
    path = switch_file(pilot, monkeypatch)
    with restart(pilot, monkeypatch) as app:
        current = body(app.get(), "杭州整租，月租上限3200元")
        v = send(app, current)[-1]["view"]
        assert len(v["units"]) == 2
        pilot.script.frames.clear()
        write(path, roles=[])
        health = app.client.get(PREFIX + "/health").raise_for_status().json()
        assert health["routes"] == "unavailable" and health["orchestration"]["roles"] == []
        assert send(app, current)[-1]["view"] == v
        v = app.run("换一批")
        assert (
            v["lastAction"] == "guidance"
            and [f[0] for f in pilot.script.frames] == ["supervisor"]
            and v["listVersion"] == 1
        )
        write(path, flow="legacy")
        assert (
            app.client.post(
                app.path + "/runs", json=body(v, "杭州整租，月租上限3400元")
            ).status_code
            == 403
        )
        assert app.get() == v
        write(path, roles=["advisor"])
        pilot.script.set(advisor=("compare_homes", dict(positions=[1, 2])))
        v = app.run("比较第一套和第二套")
        assert v["lastAction"] == "compare" and any(
            "compare_homes" in f[1] for f in pilot.script.frames
        )
        assert app.client.get(PREFIX + "/health").json()["orchestration"]["roles"] == ["advisor"]


@pytest.mark.parametrize(
    "kind",
    [
        "permission",
        "symlink",
        "missing",
        "corrupt",
        "array",
        "identity",
        "duplicate_key",
        "duplicate_role",
        "slot",
        "model",
        "role",
        "too_large",
        "fifo",
    ],
)
def test_invalid_policy_denies_new_work_but_keeps_reads_and_replay(pilot, monkeypatch, kind):
    path = switch_file(pilot, monkeypatch)
    with restart(pilot, monkeypatch) as app:
        payload = body(app.get(), "杭州整租，月租上限3200元")
        v = send(app, payload)[-1]["view"]
        if kind == "permission":
            path.chmod(0o644)
        elif kind == "symlink":
            real = path.with_name("other.json")
            path.rename(real)
            path.symlink_to(real)
        elif kind == "missing":
            path.unlink()
        elif kind == "fifo":
            path.unlink()
            os.mkfifo(path, mode=0o600)
        elif kind == "corrupt":
            path.write_bytes(b"oops")
        elif kind == "array":
            path.write_bytes(b"[]")
        elif kind == "identity":
            write(path, subjects=["2"])
        elif kind == "duplicate_key":
            path.write_text('{"flow":"legacy",' + path.read_text()[1:])
        elif kind == "duplicate_role":
            write(path, roles=["advisor", "advisor"])
        elif kind == "slot":
            write(path, slots=3)
        elif kind == "model":
            write(path, model="qwen-flash")
        elif kind == "role":
            write(path, roles=["admin"])
        elif kind == "too_large":
            path.write_text(path.read_text() + " " * 2050)
        pilot.script.frames.clear()
        assert app.client.get(PREFIX + "/health").status_code == 503
        assert app.client.post(app.path + "/runs", json=body(v, "换一批")).status_code == 503
        assert not pilot.script.frames and not app.platform.posts
        assert app.get() == v and send(app, payload)[-1]["view"] == v
        write(path)
        assert app.client.get(PREFIX + "/health").status_code == 200
        assert app.run("杭州房租不超过3400")["version"] == 2


def test_file_cannot_activate_a_role_not_granted_at_launch(tmp_path):
    base = Settings("supervised", "qwen-plus", frozenset({"1"}), frozenset({"search"}), False, 2)
    path = tmp_path / "scope.json"
    policy = TurnPolicy(base, path)
    write(path)
    assert asyncio.run(policy.snapshot()) is None
    write(path, roles=["search"])
    narrow = asyncio.run(policy.snapshot())
    assert narrow.allows("search") and not narrow.allows("route")
    assert narrow.enabled("enjoyrent:1:") and not narrow.enabled("enjoyrent:2:")
    write(path, roles=[])
    assert asyncio.run(policy.snapshot()).roles == frozenset()
    assert narrow.allows("search")
    assert asyncio.run(TurnPolicy(Settings()).snapshot()).flow == "legacy"


def test_role_change_during_model_call_applies_only_to_the_next_turn(pilot, monkeypatch):
    from backend import cloud

    path = switch_file(pilot, monkeypatch)
    original = cloud._request

    async def restricted(*a, **kw):
        write(path, roles=[])
        return await original(*a, **kw)

    monkeypatch.setattr(cloud, "_request", restricted)
    with restart(pilot, monkeypatch) as app:
        first = app.run("杭州整租，月租不超过3200元")
        assert first["lastAction"] == "search" and len(first["units"]) == 2
        assert [f[0] for f in pilot.script.frames] == ["supervisor", "search"]
        pilot.script.frames.clear()
        next_turn = app.run("杭州整租，月租不超过3400元")
        assert next_turn["lastAction"] == "guidance" and [f[0] for f in pilot.script.frames] == [
            "supervisor"
        ]
        assert next_turn["filters"]["budget"] == 3200 and next_turn["listVersion"] == 1


def test_joint_switch_does_not_change_roles_or_allow_other_users(tmp_path):
    path = tmp_path / "scope.json"
    settings = Settings("supervised", "qwen-plus", frozenset({"1"}), frozenset(ALL), True, 2)
    policy = TurnPolicy(settings, path)
    for value in (True, False):
        write(path, jointRead=value)
        result = asyncio.run(policy.snapshot())
        assert result.joint_read is value and result.roles == settings.roles
        assert not result.enabled("enjoyrent:2:")
    from dataclasses import replace

    write(path, jointRead=True)
    disabled = TurnPolicy(replace(settings, joint_read=False), path)
    assert not asyncio.run(disabled.snapshot()).joint_read
    for value in (None, [], 1, 0, "false"):
        write(path, jointRead=value)
        assert asyncio.run(policy.snapshot()) is None
    write(path, joint=False)
    assert asyncio.run(policy.snapshot()) is None
