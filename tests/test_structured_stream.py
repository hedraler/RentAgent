"""Exercise the actual writer request, HTTP byte stream, reference validator and turn commit."""

import asyncio
import copy
import json
from contextlib import aclosing

import httpx
import pytest

from backend import cloud, cloud_stream
from backend.agents import reference_frames as rf
from backend.cloud_stream import generate as provider_stream
from backend.structured_stream import InvalidEnvelope, Segments
from tests.model_fixtures import call, send, tenant  # noqa: F401
from tests.test_amenity_review import PROPOSAL, QUESTION
from tests.test_m74_response import completed, event, flowing, natural  # noqa: F401
from tests.test_reference_frames import INFO

pytest_plugins = ("tests.test_reference_frames",)


def part(*parts, source="cards"):
    return {"parts": list(parts), "sources": [source]}


def envelope(*segments):
    return json.dumps({"segments": list(segments)}, ensure_ascii=False, indent=2)


HEAD = part("本批已核验", 51, "。", source="task")
TAIL = part(1, "月租", 11, "。")


def test_every_chunk_boundary_and_escaped_punctuation():
    sample = part('逗号，标点 , 引号 " 反斜线 \\ 都是正文。')
    raw = envelope(sample, TAIL)
    for cut in range(len(raw) + 1):
        reader = Segments(2)
        preview = [r for s in (raw[:cut], raw[cut:]) if (r := reader.feed(s))]
        assert len(preview) == 1 and preview[0].endswith("\n")
        assert json.loads(preview[0]) == sample
        assert json.loads(reader.finish()) == TAIL
    compact = json.dumps({"segments": [sample, TAIL]}, ensure_ascii=True)
    reader = Segments(2)
    assert [json.loads(r) for ch in compact if (r := reader.feed(ch))] == [sample]
    assert json.loads(reader.finish()) == TAIL


def test_single_segment_has_no_early_release():
    reader = Segments(2)
    for c in envelope(HEAD):
        assert reader.feed(c) is None
    assert json.loads(reader.finish()) == HEAD


@pytest.mark.parametrize("value", [False, True, 0, 1.0, 3, "2", None])
def test_no_unbounded_limits(value):
    with pytest.raises(InvalidEnvelope):
        Segments(value)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-json",
        "[]",
        '{"segments":[]}',
        '{"segments":true}',
        '{"parts":["没有容器"],"sources":["tenant"]}',
        '{"segments":[{"parts":[1],"sources":["cards"]}],"extra":0}',
        '{"segments":[{"parts":[1],"sources":["cards"]}],"segments":[]}',
        '{"segments":[{"parts":[1],"parts":[2],"sources":["cards"]}]}',
        '{"segments":[{"parts":[1.0],"sources":["cards"]}]}',
        '{"segments":[{"parts":[NaN],"sources":["cards"]}]}',
        '{"segments":[{"parts":[Infinity],"sources":["cards"]}]}',
        '{"segments":[{"parts":[1],"sources":["cards"],"tool":"confirm"}]}',
        '{"segments":[{}]}',
        envelope(HEAD) + envelope(TAIL),
        envelope(HEAD, TAIL, HEAD),
        envelope(HEAD, TAIL)[:-1],
    ],
)
def test_envelope_must_be_one_closed_object(raw):
    reader = Segments(2)
    reader.feed(raw)
    with pytest.raises(InvalidEnvelope) as err:
        reader.finish()
    assert not str(err.value)


def test_repair_does_not_drop_extra_tail():
    reader = Segments(1)
    assert reader.feed(envelope(HEAD, TAIL)) is None
    with pytest.raises(InvalidEnvelope):
        reader.finish()


def test_only_writer_uses_json_mode_and_immutable_limits():
    writer = rf.payload(INFO)
    meta = json.loads(writer["messages"][1]["content"])
    assert writer["response_format"] == {"type": "json_object"}
    assert writer["stream"] is True and writer["enable_thinking"] is False
    assert meta["段数上限"] == 2 and type(meta["可用引用"][0][0]) is int
    assert rf.valid_payload(writer, "platform_response")
    segment = rf.parse(json.dumps(TAIL), INFO, INFO)
    verifier = rf.payload(INFO, segment=segment)
    assert "response_format" not in verifier and rf.valid_payload(verifier, "platform_verify")
    assert not rf.valid_payload(
        dict(verifier, response_format=writer["response_format"]), "platform_verify"
    )
    for k, v in [
        ("response_format", {"type": "text"}),
        ("stream", False),
        ("enable_thinking", True),
    ]:
        assert not rf.valid_payload(dict(writer, **{k: v}), "platform_response")
    for key, change in [
        ("段数上限", 3),
        ("可用引用", [[11, "cards", "第一套", "月租元", "9999元"]]),
    ]:
        bad = copy.deepcopy(writer)
        bad["messages"][1]["content"] = json.dumps(
            dict(meta, **{key: change}), ensure_ascii=False, separators=(",", ":")
        )
        assert not rf.valid_payload(bad, "platform_response")


def http_writer(monkeypatch, rec, bodies, *, wait_review=False, stop=True):
    """Replace only the HTTP transport of the real writer. No credentials or live I/O."""
    monkeypatch.setattr(cloud, "_secret", lambda **kwargs: "offline-test")
    requests = []
    reviewed = asyncio.Event()
    request = cloud._request

    async def review_or_plan(url, payload, kind, **kwargs):
        result = await request(url, payload, kind, **kwargs)
        if kind == "platform_verify":
            reviewed.set()
        return result

    monkeypatch.setattr(cloud, "_request", review_or_plan)

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, parts):
            self.parts = parts

        async def __aiter__(self):
            for i, s in enumerate(self.parts):
                payload = event(s).encode()
                for j in range(0, len(payload), 7):
                    yield payload[j : j + 7]
                if wait_review and i == 0:
                    async with asyncio.timeout(2):
                        await reviewed.wait()
                        assert rec.checks
            if stop:
                yield event(reason="stop").encode()
                if stop == "no_done":
                    return
                yield b'data: {"choices":[],"usage":{"prompt_tokens":17,"completion_tokens":9}}\n\ndata: [DONE]\n\n'

    def serve(req):
        assert req.method == "POST" and str(req.url) == str(cloud.CHAT)
        data = json.loads(req.content)
        assert data["model"] == "qwen-plus" and data["response_format"] == {"type": "json_object"}
        requests.append(json.loads(data["messages"][1]["content"]))
        assert len(requests) <= len(bodies)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Bytes(bodies[len(requests) - 1]),
        )

    async def stream(unused, request):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(serve), trust_env=False
        ) as client:
            async with aclosing(provider_stream(client, request)) as answer:
                async for piece in answer:
                    yield piece

    monkeypatch.setattr(cloud_stream, "generate", stream)
    return requests


def two_deltas(head=HEAD, tail=TAIL):
    doc = envelope(head, tail)
    end = doc.index("},") + 2
    return [doc[:end], doc[end:]]


def test_first_review_before_writer_completion_and_replay(registered, monkeypatch):
    rec = registered
    calls = http_writer(monkeypatch, rec, [two_deltas()], wait_review=True)
    turn = rec.turn()
    events = send(rec.p, turn)
    msg = completed(events)
    assert msg["responseMode"] == "model" and msg["text"] == "本批已核验3套。\n第一套月租3080元。"
    assert rec.checks == ["本批已核验3套。", "第一套月租3080元。"]
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == [
        rec.checks[0],
        "\n" + rec.checks[1],
    ]
    assert rec.p.get()["messages"][-1] == msg
    assert len(send(rec.p, turn)) == len(calls) == 1


@pytest.mark.parametrize(
    "bad",
    [
        '{"segments":[{"parts":[99],"sources":["cards"]}]}',
        '{"segments":[{"parts":[11],"sources":["task"]}]}',
        '{"segments":[{"parts":["未核验999元"],"sources":["cards"]}]}',
        '{"segments":[{"parts":["坏片段"],"sources":["cards"]}],"ignore":true}',
    ],
)
def test_correction_is_a_single_object_and_never_releases_invalid_values(
    registered, monkeypatch, bad
):
    rec = registered
    calls = http_writer(monkeypatch, rec, [[bad], [envelope(TAIL)]])
    events = send(rec.p, rec.turn())
    assert completed(events)["text"] == "第一套月租3080元。"
    assert rec.checks == ["第一套月租3080元。"]
    assert [i["段数上限"] for i in calls] == [2, 1]
    assert all(s not in str(events) for s in ("坏片段", "未核验999元"))
    assert "坏片段" not in str(calls[1]) and "未核验999元" not in str(calls[1])


def test_repeated_invalid_response_stays_partial(registered, monkeypatch):
    rec = registered
    calls = http_writer(monkeypatch, rec, [[envelope(part(99))], two_deltas()])
    events = send(rec.p, rec.turn())
    assert completed(events)["responseMode"] == "degraded"
    assert events[-1]["data"]["status"] == "partial" and not rec.checks and len(calls) == 2
    assert [e["data"]["degraded"] for e in events if e["type"] == "answer_delta"] == [True]


@pytest.mark.parametrize("end", [False, "no_done"])
def test_missing_done_cannot_publish_last_segment(registered, monkeypatch, end):
    rec = registered
    calls = http_writer(monkeypatch, rec, [two_deltas()], wait_review=True, stop=end)
    prior = rec.p.get()
    events = send(rec.p, rec.turn())
    assert len(calls) == 1 and rec.checks == ["本批已核验3套。"]
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 503
    assert rec.p.get() == prior


def test_denied_repair_cannot_claim_a_verified_answer(registered, monkeypatch):
    rec = registered
    rec.votes = ["F", "F"]
    calls = http_writer(monkeypatch, rec, [[envelope(TAIL)], [envelope(TAIL)]])
    events = send(rec.p, rec.turn())
    assert len(calls) == 2 and rec.checks == ["第一套月租3080元。"] * 2
    assert events[-1]["data"]["status"] == "partial"
    assert completed(events)["responseMode"] == "degraded"


@pytest.mark.parametrize("damage", ["duplicate", "truncated", "extra"])
def test_bad_envelope_after_reviewed_head_never_commits(registered, monkeypatch, damage):
    rec = registered
    first, last = two_deltas()
    end = {"duplicate": ',"segments":[]}', "truncated": "", "extra": "}{}"}[damage]
    rec.votes = ["Y"]
    calls = http_writer(
        monkeypatch, rec, [[first, last[:-1] + end], [envelope(part(999))]], wait_review=True
    )
    before = rec.p.get()
    events = send(rec.p, rec.turn())
    assert len(calls) == 2 and rec.checks == ["本批已核验3套。"]
    assert calls[1]["证据"]["已核验首段"] == rec.checks[0]
    assert [r["data"]["text"] for r in events if r["type"] == "answer_delta"] == rec.checks
    assert events[-1]["type"] == "failed" and rec.p.get() == before
    assert not any(r["type"] == "completed" for r in events)
    assert not rec.p.platform.posts


def test_denied_last_and_bad_repair_preserve_history(registered, monkeypatch):
    rec = registered
    rec.votes = ["Y", "H", "H"]
    bad = part("未经核实的设施。")
    calls = http_writer(monkeypatch, rec, [two_deltas(tail=bad), [envelope(bad)]])
    before = rec.p.get()
    events = send(rec.p, rec.turn())
    assert len(calls) == 2 and len(rec.checks) == 3
    assert rec.checks[1:] == ["未经核实的设施。"] * 2
    assert "未经核实的设施" not in str(events) and "未经核实的设施" not in str(calls[1])
    assert events[-1]["type"] == "failed" and rec.p.get() == before
    assert not rec.p.platform.posts


def test_repaired_supplement_preserves_the_audited_prefix(registered, monkeypatch):
    rec = registered
    rec.votes = ["Y", "S"]
    calls = http_writer(monkeypatch, rec, [two_deltas(tail=part(99)), [envelope(TAIL)]])
    events = send(rec.p, rec.turn())
    assert len(calls) == 2 and len(rec.checks) == 2
    assert calls[1]["段数上限"] == 1 and calls[1]["证据"]["已核验首段"] == rec.checks[0]
    assert completed(events)["text"] == "\n".join(rec.checks)
    assert rec.p.get()["messages"][-1] == completed(events)


def test_malformed_completed_http_reply_keeps_observed_usage(registered, monkeypatch):
    http_writer(monkeypatch, registered, [[envelope(HEAD)[:-1]]])

    async def run():
        with cloud.collect_usage() as usage, pytest.raises(InvalidEnvelope):
            async with aclosing(cloud_stream.generate(None, rf.payload(INFO))) as writer:
                await anext(writer)
        assert usage.summary() == dict(calls=1, inputTokens=17, outputTokens=9)
        assert usage.records[0]["status"] == "invalid_envelope"
        assert "本批已核验" not in str(usage.records)

    asyncio.run(run())


NO_MATCH = "这次没查到能核实符合要求的房源。"
CLARIFY = "允许养猫和采光这两个条件，哪些是必须满足的？"


def amenity_search(rec, monkeypatch, decision):
    script = rec.p.script
    script.set(search=("search_homes", {**PROPOSAL, "count": 1}))
    original = script.request
    decisions = []

    async def request(url, payload, kind, **kwargs):
        if payload["tool_choice"] == {"type": "function", "function": {"name": "verify_amenities"}}:
            cloud._validate(url, payload, kind)
            decisions.append(payload)
            return call("verify_amenities", decision)
        return await original(url, payload, kind, **kwargs)

    monkeypatch.setattr(script, "request", request)
    return decisions


@pytest.mark.parametrize(
    "decision", [{}, {"requiredAmenities": []}, {"requiredAmenities": ["采光"]}]
)
def test_initial_amenity_dispute_only_asks_a_question(registered, monkeypatch, decision):
    rec = registered
    votes = amenity_search(rec, monkeypatch, decision)
    bodies = [[envelope(part(CLARIFY, source="tenant"))]]
    requests = http_writer(monkeypatch, rec, bodies)
    prior = rec.p.get()
    turn = rec.turn(QUESTION)
    events = send(rec.p, turn)
    answer = completed(events)
    after = rec.p.get()
    assert answer["responseMode"] == "model" and answer["text"] == CLARIFY
    assert rec.checks == [CLARIFY] and after["messages"][-1] == answer
    assert not any(e["type"] == "preview" for e in events)
    assert not [a for a in after["lastRun"]["agents"] if a["kind"] == "tool"]
    assert all(after[k] == prior[k] for k in ("filters", "listVersion", "units"))
    assert requests[0]["证据"]["任务结果"]["必要性未确认"]
    assert requests[0]["段数上限"] == 1 and "cards" not in requests[0]["来源"]
    assert len(send(rec.p, turn)) == len(votes) == len(requests) == 1


@pytest.mark.parametrize("damage", ["none", "cards", "extra"])
def test_verified_empty_search_is_one_atomic_reply(registered, monkeypatch, damage):
    rec = registered
    votes = amenity_search(rec, monkeypatch, {"requiredAmenities": ["养猫"]})
    clean = part(NO_MATCH, source="task")
    bodies = [[envelope(clean)]]
    if damage == "extra":
        bodies.insert(0, two_deltas(part("不能提前展示。", source="task"), TAIL))
    if damage == "cards":
        bodies.insert(0, [envelope(TAIL)])
    requests = http_writer(monkeypatch, rec, bodies)
    turn = rec.turn(QUESTION)
    events = send(rec.p, turn)
    answer = completed(events)
    after = rec.p.get()
    assert answer["text"] == NO_MATCH and answer["responseMode"] == "model"
    assert not answer.get("units") and not after["units"]
    assert [a["name"] for a in after["lastRun"]["agents"] if a["kind"] == "tool"] == [
        "search_homes"
    ]
    assert after["messages"][-1] == answer
    assert rec.checks == [NO_MATCH]
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == [NO_MATCH]
    assert "不能提前展示" not in str(events)
    assert all(r["段数上限"] == 1 and "cards" not in r["来源"] for r in requests)
    assert requests[0]["证据"]["任务结果"]["本批展示"] == 0
    assert len(send(rec.p, turn)) == len(votes) == 1 and len(requests) == len(bodies)


def test_empty_search_has_no_phantom_card_example_or_mutable_limit():
    empty = {"租客本轮": QUESTION, "任务结果": {"动作": "search", "本批展示": 0, "当前列表套数": 0}}
    request = rf.payload(empty)
    assert rf.valid_payload(request, "platform_response")
    assert "cards" not in request["messages"][0]["content"]
    data = json.loads(request["messages"][1]["content"])
    assert data["段数上限"] == 1
    assert all(item[1] == "task" for item in data["可用引用"])
    data["段数上限"] = 2
    request["messages"][1]["content"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    assert not rf.valid_payload(request, "platform_response")
    for other in ("通勤核验", "差值", "申请核验", "可租房源核验"):
        mixed = rf.payload({**empty, other: {}})
        assert json.loads(mixed["messages"][1]["content"])["段数上限"] == 2
