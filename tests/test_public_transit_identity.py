from types import SimpleNamespace

import pytest

from backend.agents.leg_limits import verified


@pytest.mark.parametrize(
    ("mode", "name", "number", "accepted"),
    [
        ("metro", "地铁1号线", 1, True),
        ("metro", "地铁11号线", 1, False),
        ("metro", "地铁11号线", 11, True),
        ("metro", "地铁1号线支线", 1, False),
        ("metro", "杭州轨道交通1号线", 1, True),
        ("metro", "地铁1号线（任意文字）", 1, False),
        ("bus", "地铁1号线", 1, False),
        ("bus", "地铁1号线", None, False),
        ("metro", "机场快线", None, True),
        ("metro", None, 1, False),
        ("metro", "地铁1号线", True, False),
        ("metro", "地铁1号线", "1", False),
        ("metro", "地铁100号线", 100, False),
    ],
)
def test_whole_service_id_only(mode, name, number, accepted):
    route = SimpleNamespace(legs=[SimpleNamespace(mode=mode, line=name)])
    assert verified(route, {"metro": True, "metroLine": number}) is accepted
