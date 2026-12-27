"""Check immutable schemas and least privilege again at the outbound transport."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.agents import model as m


def payload(role, names, prior=None):
    messages = [
        dict(
            role="system",
            content="你是享租客站内" + role + "。仅调用一个给定函数，禁止自行执行交易。",
        ),
        dict(role="user", content="{}"),
    ]
    if prior:
        args = {
            "compare_homes": dict(positions=[1, 2]),
            "resolve_destination": dict(scope="results", consent=True),
            "read_rules": dict(topic="other"),
        }.get(prior, {})
        messages.extend(m.Call(prior, m.SCHEMAS[prior](**args), "call_a").exchange({"ok": True}))
    return dict(
        model="qwen-plus",
        messages=messages,
        tools=[m.function(n, prior if prior in m.REVIEW_OPTIONS else None) for n in names],
        tool_choice={"type": "function", "function": {"name": names[0]}}
        if len(names) == 1
        else "required",
        temperature=0,
        enable_thinking=False,
        max_tokens=384,
        parallel_tool_calls=False,
    )


@pytest.mark.parametrize(
    ("role", "names", "prior"),
    [
        ("supervisor", ["plan"], None),
        ("advisor", sorted(m.choices("advisor")), None),
        ("search", ["search_homes", "next_batch", "ask"], None),
        ("search", ["review"], "search_homes"),
        ("advisor", ["advise"], "compare_homes"),
        ("route", sorted(m.choices("route", "resolve_destination")), "resolve_destination"),
        ("booking", sorted(m.choices("booking")), None),
    ],
)
def test_allowed_boundary(role, names, prior):
    assert m.valid_payload(payload(role, names, prior))


@pytest.mark.parametrize(
    ("role", "names", "prior"),
    [
        ("search", ["plan"], None),
        ("supervisor", ["search_homes"], None),
        ("supervisor", ["plan", "search_homes"], None),
        ("search", ["search_homes", "ask"], None),
        ("search", ["ask", "ask"], None),
        ("route", ["resolve_destination", "compare_homes"], None),
        ("booking", ["read_rules"], None),
        ("route", ["review"], "search_homes"),
        ("booking", ["advise"], "compare_homes"),
        ("search", ["next_batch"], "search_homes"),
        ("advisor", ["advise"], None),
        ("advisor", ["advise"], "read_rules"),
        ("other", ["read_window"], None),
        ("route", ["estimate_commute"], None),
    ],
)
def test_role_and_prior_both_matter(role, names, prior):
    assert not m.valid_payload(payload(role, names, prior))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("temperature", 1),
        ("temperature", False),
        ("model", "test-unconfigured"),
        ("max_tokens", 160.0),
        ("tool_choice", "auto"),
        ("tool_choice", {"type": "function", "function": {"name": "read_window"}}),
    ],
)
def test_reject_envelope_substitution(field, value):
    assert not m.valid_payload({**payload("supervisor", ["plan"]), field: value})


@pytest.mark.parametrize(
    "change", ["extra", "raw", "arguments", "call-type", "data", "result-extra", "id"]
)
def test_tool_receipt_has_no_freeform_side_channels(change):
    p = payload("search", ["review"], "search_homes")
    assistant, tool = p["messages"][2:]
    call = assistant["tool_calls"][0]
    if change == "extra":
        assistant["reasoning_content"] = "untrusted"
    if change == "raw":
        call["internal"] = "untrusted"
    if change == "arguments":
        call["function"]["arguments"] = '{"unrecognized": true}'
    if change == "call-type":
        call["type"] = "something-else"
    if change == "data":
        tool["content"] = "not json"
    if change == "result-extra":
        tool["other"] = True
    if change == "id":
        call["id"] = tool["tool_call_id"] = "contains spaces"
    assert not m.valid_payload(p)


def test_mutation_cannot_widen_any_other_dispatched_tool():
    def one(n):
        previous = list(m.REVIEW_OPTIONS)[n % len(m.REVIEW_OPTIONS)]
        f = m.function("review", previous)["function"]
        menu = f["parameters"]["properties"]["decision"]["enum"]
        assert menu == list(m.REVIEW_OPTIONS[previous])
        f["name"] = "something-else"
        menu.append("book_now")
        return previous

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert set(pool.map(one, range(128))) == set(m.REVIEW_OPTIONS)
    for prior in m.REVIEW_OPTIONS:
        assert "book_now" not in json.dumps(m.function("review", prior))


def test_no_schema_regeneration_on_a_warm_dispatch(monkeypatch):
    original = m.function("review", "search_homes")

    def fail(*args, **kwargs):
        pytest.fail("warm transport should reuse an immutable static declaration")

    monkeypatch.setattr(m.Review, "model_json_schema", fail)
    again = m.function("review", "search_homes")
    assert original == again and original is not again
