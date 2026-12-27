"""Current room evidence, negation, and precision boundaries in public advertisements."""

import pytest

from backend import graph
from backend.agents import evidence
from backend.agents.interests import Interests
from backend.enjoy import live


def room(name, text="", mode="ROOM"):
    return {"name": name, "publicDescription": text, "rentalMode": mode, "layout": ""}


@pytest.fixture(autouse=True)
def platform():
    token = live.set(object())
    try:
        yield
    finally:
        live.reset(token)


@pytest.mark.parametrize(
    "name,description,expected",
    [
        ("合成苑 · 书桌次卧", "主卧通阳台，公共厨房开放。", True),
        ("合成苑 · 书桌小卧", "共用厨房。", True),
        ("合成苑 · 次卧", "本房间配有书桌。", True),
        ("合成苑 · 南向主卧", "主卧带办公桌，次卧有窗。", True),
        ("合成苑 · 北次卧", "次卧配有书桌，主卧有独卫。", True),
        ("合成苑 · 小卧", "每间卧室均有写字台。", True),
        ("合成苑 · 南卧", "室内带电脑桌。", True),
        ("合成苑 · 东卧", "西卧带书桌。", False),
        ("合成苑 · 次卧", "主卧带书桌。", False),
        ("合成苑 · 主卧", "次卧书桌，客厅共用。", False),
        ("合成苑 · 书桌小卧", "房间内不提供书桌。", False),
        ("合成苑 · 次卧", "共用客厅配有书桌。", False),
        ("合成苑 · 次卧", "这间卧室可以放一张书桌。", False),
        ("书桌公寓 · 次卧", "仅有衣柜。", False),
        ("书桌公寓 · 次卧", "合租房间。", False),
        ("合成苑 · 规划书桌次卧", "书桌尚未安装。", False),
        ("合成苑 · 书桌次卧", "次卧的书桌需自带。", False),
        ("合成苑 · 可放书桌次卧", "", False),
        ("合成苑 · 主卧", "书桌自备。", False),
        ("合成苑 · 次卧", "本房间不带书桌，但主卧有书桌。", False),
    ],
)
def test_room_desk_scope(name, description, expected):
    row = room(name, description)
    assert Interests(("书桌",), ("书桌",)).accepts(row) is expected
    assert (evidence.grade(row, "desk") == "listed") is expected


@pytest.mark.parametrize(
    "mode,name,description,expected",
    [
        ("WHOLE", "湖畔阳光两居", "公开房源，独立阳台，地铁步行十分钟。", True),
        ("WHOLE", "示例苑 · 带生活阳台的三居", "开放式厨房。", True),
        ("WHOLE", "一居", "阳台朝南。", True),
        ("WHOLE", "示例苑 · 南向阳台一居", "阳台朝南。", True),
        ("WHOLE", "样例苑 · 带阳台", "阳台尚未建好。", False),
        ("WHOLE", "样例苑 · 带生活阳台", "不含阳台。", False),
        ("WHOLE", "样例苑 · 带生活阳台", "实际没有独立阳台。", False),
        ("WHOLE", "样例苑 · 带阳台", "阳台已封闭，无法使用。", False),
        ("WHOLE", "阳台公寓 · 两室", "靠窗。", False),
        ("WHOLE", "两居", "客厅通阳台，但阳台已拆除。", False),
        ("WHOLE", "两居", "计划增设独立阳台。", False),
        ("ROOM", "庭院 · 南向主卧", "主卧通阳台。", True),
        ("ROOM", "庭院 · 书桌次卧", "主卧通阳台。", False),
        ("ROOM", "庭院 · 主卧", "次卧带阳台。", False),
        ("ROOM", "庭院 · 带阳台次卧", "共用厨房。", True),
        ("ROOM", "阳台公寓 · 次卧", "公共客厅带阳台。", False),
        ("ROOM", "庭院 · 次卧", "本卧室带独立阳台。", True),
        ("ROOM", "庭院 · 次卧", "主卧带阳台，本卧室没有阳台。", False),
        ("ROOM", "庭院 · 卧室", "另一间卧室带阳台。", False),
        ("ROOM", "庭院 · 东次卧", "西次卧带阳台。", False),
        ("ROOM", "庭院 · 主卧", "公共厨房通阳台。", False),
    ],
)
def test_balcony_is_grounded_in_current_unit(mode, name, description, expected):
    u = room(name, description, mode)
    assert graph.balcony_evidence(u) is expected
    assert (evidence.grade(u, "balcony") == "listed") is expected


@pytest.mark.parametrize(
    "name,text,key",
    [
        ("书桌公寓 · 没有书桌的次卧", "仅供展示。", "desk"),
        ("A · 书桌次卧", "未配书桌，家具需自备。", "desk"),
        ("B · 书桌次卧", "次卧必须自行购置书桌。", "desk"),
        ("C · 书桌主卧", "本次出租的卧室没有书桌。", "desk"),
        ("D · 次卧", "其他房间都有书桌，次卧放衣柜。", "desk"),
        ("E · 次卧", "另一间次卧有书桌。", "desk"),
        ("F · 次卧", "次卧预留写字台位置。", "desk"),
        ("G · 次卧", "本卧室已移走书桌。", "desk"),
        ("H · 主卧", "书桌摆在客厅，主卧靠窗。", "desk"),
        ("I · 主卧", "本卧室不含阳台，主卧外有共用阳台。", "balcony"),
    ],
)
def test_unproven_details_never_count_as_positive(name, text, key):
    assert evidence.grade(room(name, text), key) == "unknown"
