"""The two remaining cards must be a proved complement inside one preview."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.agents.facility_proof import other_pair_scope, supports_grouped
from backend.agents.grounding import admissible

CARDS = ("第一套", "第二套", "第三套")
ORIGINAL = (
    "这次把采光明确写在资料里的第一套排最前，其余两套资料没提采光，不确认。",
    "第一套明确写了“采光好”，其余两套资料未提采光——按你要求，已把这一套排最前。",
)


def preview(anchor="第一套"):
    return {
        "任务结果": {"动作": "search", "本批展示": 3, "当前列表套数": 3},
        "可租房源核验": {
            card: (
                {"公开资料提及": ["采光较好"], "资料未注明": ["电梯"]}
                if card == anchor
                else {"资料未注明": ["采光"], "公开资料提及": ["电梯"]}
            )
            for card in reversed(CARDS)
        },
    }


@pytest.mark.parametrize("text", ORIGINAL)
def test_actual_public_draft_and_reversed_evidence(text):
    info = preview()
    original = deepcopy(info)
    assert supports_grouped(info, text)
    assert admissible(SimpleNamespace(content=info), text)
    assert info == original
    for card in CARDS:
        changed = deepcopy(info)
        row = changed["可租房源核验"][card]
        row["公开资料提及"], row["资料未注明"] = row["资料未注明"], row["公开资料提及"]
        assert not supports_grouped(changed, text)
        assert not admissible(SimpleNamespace(content=changed), text)


@pytest.mark.parametrize("anchor", CARDS)
@pytest.mark.parametrize(
    "tail",
    [
        "其余两套资料没有提到采光。",
        "其余两套资料没提到采光。",
        "其余两套资料未注明采光。",
        "其余两套资料没写采光。",
        "其余两套都有电梯。",
        "其余两套的采光都未注明。",
    ],
)
def test_remaining_pair_uses_ordinal_labels_not_mapping_order(anchor, tail):
    draft = f"{anchor}明确写了“采光好”，" + tail
    data = preview(anchor)
    assert supports_grouped(data, draft)
    assert admissible(SimpleNamespace(content=data), draft)
    for card in set(CARDS) - {anchor}:
        changed = deepcopy(data)
        changed["可租房源核验"][card] = {}
        assert not supports_grouped(changed, draft)
        assert not admissible(SimpleNamespace(content=changed), draft)


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "这一套，",
        "这批三套，",
        "所选房源，",
        "前两套，",
        "第一套和第二套，",
        "第一、二套，",
        "先看第一套或第二套，",
        "第一套和前者，",
        "第一套，第二套，",
        "第一套。",
        "第一套！",
        "第一套？",
        "第一套；",
        "第一套\n",
        "上一批第一套，",
        "之前的第一套，",
        "上次的第一套，",
        "另一批的第一套，",
    ],
)
def test_no_unique_anchor_in_this_scope_cannot_borrow_one_from_the_user_or_history(prefix):
    info = preview()
    info["租客本轮"] = "我看中第一套"
    info["对话仅作语境"] = [["租客", "第一套的采光怎么样"]]
    # Equal evidence on every card cannot rescue an unbound set of two.
    for card in CARDS:
        info["可租房源核验"][card] = {"资料未注明": ["采光"]}
    draft = prefix + "其余两套资料未提采光。"
    assert not supports_grouped(info, draft)
    assert not admissible(SimpleNamespace(content=info), draft)


@pytest.mark.parametrize(
    "task",
    [
        {"本批展示": 2},
        {"本批展示": 4},
        {"当前列表套数": 2},
        {"本批展示": True},
        {"差值对象": ["第二套", "第三套"]},
        {"动作": "compare"},
    ],
)
def test_scope_never_uses_a_different_count_or_hidden_pair(task):
    data = preview()
    data["任务结果"].update(task)
    assert not supports_grouped(data, ORIGINAL[1])


def test_pair_requires_three_verified_named_cards_and_each_claim_on_its_own_card():
    info = preview()
    for name in CARDS:
        changed = deepcopy(info)
        del changed["可租房源核验"][name]
        assert not supports_grouped(changed, ORIGINAL[1])
    info["可租房源核验"]["第二套"]["公开资料提及"].append("采光好")
    assert not supports_grouped(info, ORIGINAL[1])
    assert not supports_grouped(preview(), "第一套，其他两套都没有采光。")
    assert not supports_grouped(preview(), "第一套，其余两套都没有电梯。")
    assert not supports_grouped(preview(), "第一套，其余两套都没写采光和电梯。")


def test_an_explicit_pair_does_not_become_a_complement():
    info = preview()
    assert supports_grouped(info, "第一套注明了采光好，后两套资料没提采光。")
    assert not supports_grouped(info, "第一套注明了采光好，前两套资料没提采光。")
    assert not supports_grouped(info, "第一套明确写了采光好，两套资料没提采光。")


@pytest.mark.parametrize(
    "group", ["其余两套", "其他两套", "另两套", "另外两套", "剩下两套", "剩下的两套"]
)
def test_complement_handles_one_elliptical_object_with_the_same_strict_evidence(group):
    data = preview("第三套")
    source = "第三套明确提到采光，" + group
    assert other_pair_scope(source, data["可租房源核验"], data["任务结果"]) == {"第一套", "第二套"}
    assert supports_grouped(data, source + "资料没写。")
    assert not supports_grouped(data, source + "也有。")
    data["可租房源核验"]["第二套"]["公开资料提及"].append("采光")
    assert not supports_grouped(data, source + "资料没写。")


@pytest.mark.parametrize(
    "prefix", ["上一轮第一套", "上一页第一套", "前一次第一套", "第一套和第一套"]
)
def test_prefix_is_bound_to_the_current_preview(prefix):
    data = preview()
    draft = prefix + "，其余两套资料未提采光。"
    assert not supports_grouped(data, draft)


def test_an_empty_or_unverified_position_is_not_a_complete_three_card_preview():
    data = preview()
    draft = "第一套，其余两套资料没写采光。"
    data["可租房源核验"]["第一套"] = {}
    assert not supports_grouped(data, draft)
    data["可租房源核验"] = {}
    assert not supports_grouped(data, draft)


@pytest.mark.parametrize("prefix", ["第一套和最后一套，", "第一套和第零套，", "第一套."])
def test_final_verifier_requires_one_unambiguous_anchor_in_the_same_sentence(prefix):
    draft = prefix + "其余两套资料没提采光。"
    assert not admissible(SimpleNamespace(content=preview()), draft)
