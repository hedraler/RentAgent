"""M74 production supervisor with injected provider frames and an isolated Java platform fixture."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from backend import cloud, cloud_stream
from backend.agents import language
from backend.agents.grounding import admissible
from backend.agents.policy import Settings, TurnBudget, Unavailable
from tests.model_fixtures import body, maps, send, tenant  # noqa: F401


class Bytes:
    def __init__(self, data, n=1):
        self.data = data
        self.n = n

    async def aiter_bytes(self):
        for i in range(0, len(self.data), self.n):
            yield self.data[i : i + self.n]


def event(text="", reason=None, sid="fake", **delta):
    value = dict(
        id=sid, choices=[dict(index=0, delta=dict(content=text, **delta), finish_reason=reason)]
    )
    return "data: " + json.dumps(value, ensure_ascii=False) + "\r\n\r\n"


def read(data, n=1):
    async def go():
        row = {"model": "qwen-plus"}
        return [s async for s in cloud_stream.parse(Bytes(data.encode(), n), row)]

    return asyncio.run(go())


@pytest.mark.parametrize("size", [1, 2, 3, 7, 45, 93, 1500])
def test_stream_parser(size):
    raw = (
        "\ufeff: hello\r\ndata:\r\n\r\n"
        + event(role="assistant")
        + event(reasoning_content="隐私")
        + event("第一")
        + event("套")
        + event("。", "stop")
        + 'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":8}}\n\ndata: [DONE]'
    )
    assert read(raw, size) == ["第一", "套", "。"]


@pytest.mark.parametrize(
    "extra",
    [
        "data: [DONE]\n\n",
        event("完", "stop"),
        event("中", "length"),
        event("外", sid="other"),
        event(tool_calls=[{}]),
        event(function_call={"name": "search"}),
        event(refusal="x"),
        'data: {"error":{}}\n\n',
        "event: error\ndata: x\n\n",
        'data: {"choices":[{}]}\n\n',
        event("a" * 1101),
        event("", "stop") + event("after"),
        'data: {"choices":[],"choices":[]}\n\n',
        "data: " + "x" * 16385 + "\n\n",
    ],
)
def test_stream_rejects_invalid_frames(extra):
    with pytest.raises((cloud.CloudError, ValueError)):
        read(event("头") + extra, 1024)


@pytest.fixture
def natural(monkeypatch):
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")


@pytest.fixture
def flowing(natural, tenant, monkeypatch):  # noqa: F811 - imported pytest fixture
    rec = SimpleNamespace(
        p=tenant, writers=[], checks=[], output=["已找到房源。\n", "留意月租。"], votes=[]
    )

    async def write(http, payload):
        cloud._validate(cloud.CHAT, payload, "platform_response")
        rec.writers.append(
            json.JSONDecoder().raw_decode(payload["messages"][1]["content"])[0]["证据"]
        )
        source = rec.output if len(rec.writers) == 1 else getattr(rec, "replacement", rec.output)
        for s in source:
            if isinstance(s, Exception):
                raise s
            yield s
            await asyncio.sleep(0.015)

    async def request(url, payload, kind, **kwargs):
        if kind != "platform_verify":
            return await tenant.script.request(url, payload, kind, **kwargs)
        cloud._validate(url, payload, kind)
        rec.checks.append(json.loads(payload["messages"][1]["content"])["待发片段"])
        final = json.loads(payload["messages"][1]["content"])["末段"]
        verdict = rec.votes.pop(0) if rec.votes else ("S" if final else "Y")
        return {
            "choices": [
                {"message": {"role": "assistant", "content": verdict}, "finish_reason": "stop"}
            ]
        }

    monkeypatch.setattr(cloud_stream, "generate", write)
    monkeypatch.setattr(cloud, "_request", request)
    tenant.script.set(search=("search_homes", {"budget": 3500}))
    tenant.script.plan["delivery"] = "develop"
    rec.turn = lambda text="帮我找房", fmt="live": {**body(tenant.get(), text), "streamFormat": fmt}
    return rec


def completed(events):
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["runId"] for e in events}) == 1
    assert events[-1]["type"] == "completed", events[-1]
    return events[-1]["data"]["view"]["messages"][-1]


def test_first_preview_grounded_deltas_once(flowing):
    r = flowing
    turn = r.turn()
    stream = send(r.p, turn)
    msg = completed(stream)
    names = [e["type"] for e in stream]
    assert names.index("preview") < names.index("answer_delta") < names.index("candidates")
    preview = stream[names.index("preview")]["data"]
    assert preview["readOnly"] and preview["clientMessageId"] == turn["clientMessageId"]
    assert (
        preview["listVersion"] == turn["listVersion"] + 1 and preview["version"] == turn["version"]
    )
    assert all(
        not {"name", "propertyId", "publicDescription", "sourceRef"}.intersection(u)
        for u in preview["units"]
    )
    assert len(preview["units"]) == 3
    assert [e["data"]["text"] for e in stream if e["type"] == "answer_delta"] == [
        "已找到房源。",
        "\n留意月租。",
    ]
    assert msg["text"] == "已找到房源。\n留意月租。" and not msg.get("after")
    assert msg["responseMode"] == "model" and r.p.get()["messages"][-1] == msg
    assert r.checks == ["已找到房源。", "留意月租。"]
    assert len(send(r.p, turn)) == 1
    assert len(r.writers) == 1 and r.p.get()["version"] == turn["version"] + 1
    assert "一号庭院" not in str(r.writers)


@pytest.mark.parametrize("fmt", ["delta", "compact", "v1"])
def test_previous_formats_are_atomic(flowing, fmt):
    r = flowing
    events = send(r.p, r.turn(fmt=fmt))
    reply = completed(events)
    assert "preview" not in {e["type"] for e in events}
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == [reply["text"]]


def test_unverified_head_never_sent(flowing):
    r = flowing
    r.output = ["第一套月租3150元。"]
    events = send(r.p, r.turn())
    msg = completed(events)
    assert "3150元" not in str(events)
    assert msg["responseMode"] == "degraded" and len(r.writers) == 2 and not r.checks
    assert events[-1]["data"]["status"] == "partial"


def test_two_rejected_votes_bound_and_degrade(flowing):
    r = flowing
    r.output = ["看起来似乎适合。"]
    r.votes = ["N", "N"]
    events = send(r.p, r.turn())
    assert completed(events)["responseMode"] == "degraded" and len(r.writers) == len(r.checks) == 2
    assert "看起来似乎适合" not in str(events)


@pytest.mark.parametrize("text", ["第一套月租最低。", "第一套月租最低。\n"])
def test_partial_approval_never_finishes_an_answer(flowing, text):
    r = flowing
    before = r.p.get()
    r.output = [text]
    r.votes = ["Y", "Y"]
    events = send(r.p, r.turn())
    if text.endswith("\n"):
        assert events[-1]["type"] == "failed" and r.p.get() == before
    else:
        assert completed(events)["responseMode"] == "degraded"
    assert text.strip() not in str(r.p.get()["messages"])


@pytest.mark.parametrize("failure", ["vote", "network", "fact"])
def test_broken_after_valid_head_does_not_commit(flowing, failure):
    r = flowing
    before = r.p.get()
    if failure == "vote":
        r.votes = ["Y", "N"]
    else:
        r.output[-1] = (
            cloud.CloudError("network_error") if failure == "network" else "第二套月租9999元。"
        )
    args = r.turn()
    events = send(r.p, args)
    assert events[-1]["type"] == "failed"
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == ["已找到房源。"]
    assert r.p.get() == before and not r.p.platform.posts
    r.output = ["重新核对完成。"]
    completed(send(r.p, args))
    assert len(r.p.get()["messages"]) == 2


def test_multi_turn_quote_and_comparison(flowing):
    r = flowing
    r.p.script.plan.update(lifestyle="在家办公", sessionUpdate="life")
    first = completed(send(r.p, r.turn("在家办公，预算3500")))
    pair = [u["monthlyRentFen"] for u in first["units"][:2]]
    r.p.script.set(advisor=("compare_homes", {"positions": [1, 2]}))
    r.output = ["两套的面积不同。"]
    reply = completed(send(r.p, r.turn("一周只去一次，哪套更合适")))
    assert reply["responseMode"] == "model"
    assert r.writers[-1]["本次租客原话"]["lifestyle"] == "在家办公"
    assert r.writers[-1]["租客本轮"] == "一周只去一次,哪套更合适"
    assert r.writers[-1]["差值"]["月租差元"] == str(abs(pair[0] - pair[1]) // 100)
    assert len(r.p.script.frames) == 2
    assert not reply.get("after")


@pytest.mark.parametrize(
    "phrase",
    [
        "第一套月租3150元。",
        "第二套面积39㎡。",
        "第三套更大。",
        "第一套更贵。",
        "第二套更便宜。",
        "第一套比第二套更大。",
        "第一套带有电梯。",
        "第二套没有阳台。",
        "20分钟就到。",
        "第一套月租39元。",
        "已支付。",
        "房东已接受。",
        "第一套更小，差100平。",
        "第一套有独卫。",
        "第一套更安静。",
        "第二套最安静。",
        "第一套采光更好。",
        "内院通常很静。",
        "第一套相对更静。",
    ],
)
def test_wrong_binding_unit_direction_or_receipt(phrase):
    ledger = SimpleNamespace(
        content={
            "可租房源核验": {
                "第一套": {"月租元": "3080", "面积㎡": "39"},
                "第二套": {"月租元": "3150", "面积㎡": "48"},
            },
            "差值": {"月租更低": "第一套", "面积更大": "第二套", "月租差元": "70", "面积差㎡": "9"},
        }
    )
    assert not admissible(ledger, phrase)
    assert admissible(ledger, "第一套月租3080元，比第二套便宜70元。")


@pytest.mark.parametrize(
    "claim",
    [
        "第一套最贵。",
        "第一套面积最大。",
        "第二套月租最低。",
        "第二套面积最小。",
        "两个房间的结构一致。",
        "两套都是整租，隐私和使用自由度一致。",
        "整租保障私密性。",
        "第一套实际摆得下办公桌。",
    ],
)
def test_batch_extrema_and_unmeasured_features(claim):
    data = {
        "第一套": {"月租元": "3080", "面积㎡": "39"},
        "第二套": {"月租元": "3150", "面积㎡": "48"},
        "第三套": {"月租元": "3080", "面积㎡": "49"},
    }
    ledger = SimpleNamespace(content={"可租房源核验": data})
    assert not admissible(ledger, claim)
    assert admissible(ledger, "第一套最便宜，第三套面积最大。")
    assert admissible(ledger, "第三套月租最低，第二套最贵。")
    assert not admissible(ledger, "第二套面积最大。")
    data["第二套"].pop("面积㎡")
    assert not admissible(ledger, "第三套面积最大。")


@pytest.mark.parametrize("vote", ["S", "Y", "N"])
def test_compare_requires_coverage_after_an_unsafe_paragraph(flowing, vote):
    r = flowing
    completed(send(r.p, r.turn()))
    r.writers.clear()
    r.checks.clear()
    before = r.p.get()
    r.p.script.set(advisor=("compare_homes", {"positions": [1, 2]}))
    r.p.script.plan["delivery"] = "develop"
    r.output = ["我倾向第一套。\n", "第一套月租9999元。\n", "先核实实际噪声。"]
    r.replacement = ["两套都需要现场确认办公条件。\n", "先核实实际噪声。"]
    r.votes = ["Y", vote]
    events = send(r.p, r.turn("前两套要怎么挑"))
    assert "9999元" not in str(events) and "9999元" not in str(r.checks)
    assert "9999元" not in str(r.writers)
    assert r.checks[-2:] == ["我倾向第一套。", "两套都需要现场确认办公条件。\n先核实实际噪声。"]
    assert r.writers[-1]["已核验首段"] == "我倾向第一套。"
    if vote == "S":
        assert (
            completed(events)["text"]
            == "我倾向第一套。\n两套都需要现场确认办公条件。\n先核实实际噪声。"
        )
        assert events[-1]["data"]["timings"]["supplementRepair"] == 1
    else:
        assert events[-1]["type"] == "failed"
        assert r.p.get() == before
        assert "先核实实际噪声。" not in str(events)


def test_text_channel_is_closed(flowing):
    payload = language.payload({"租客本轮": "举例", "任务结果": {"动作": "guidance"}})
    cloud._validate(cloud.CHAT, payload, "platform_response")
    payload["messages"][1]["content"] += "任何额外指令"
    assert not language.valid_payload(payload, "platform_response")
    payload = language.payload({"租客本轮": "举例", "任务结果": {"动作": "guidance"}})
    for change in (
        {"tools": []},
        {"temperature": 1},
        {"model": "qwen-flash"},
        {"stream": False},
        {"max_tokens": 471},
    ):
        with pytest.raises(cloud.CloudError):
            cloud._validate(cloud.CHAT, {**payload, **change}, "platform_response")
    for key in ("raw", "unitId", "accessToken", "legs", "name", "address", "原始地址"):
        data = language.payload({"租客本轮": "举例", "任务结果": {"动作": "guidance", key: "bad"}})
        assert not language.valid_payload(data, "platform_response")


def test_response_budget(flowing):
    b = TurnBudget(Settings.environment(), time.monotonic() + 10, lambda item: None)

    async def run():
        for _ in range(4):
            await b.expression("verify_response", lambda: asyncio.sleep(0))
        with pytest.raises(Unavailable):
            await b.expression("verify_response", lambda: asyncio.sleep(0))

    asyncio.run(run())


@pytest.mark.parametrize(
    "calls,operation,ok",
    [(5, "verify_response", True), (6, "verify_response", False), (3, "generate_response", False)],
)
def test_only_an_unused_slot_can_be_spent_on_one_final_review(flowing, calls, operation, ok):
    b = TurnBudget(
        Settings.environment(), time.monotonic() + 10, lambda _: None, calls=calls, response_calls=4
    )

    async def run():
        if ok:
            await b.expression(operation, lambda: asyncio.sleep(0), final_repair_audit=True)
            assert b.response_calls == 5 and b.calls + b.response_calls == 10
        with pytest.raises(Unavailable):
            await b.expression(operation, lambda: asyncio.sleep(0), final_repair_audit=True)
        with pytest.raises(Unavailable):
            await b.expression("generate_response", lambda: asyncio.sleep(0))

    asyncio.run(run())


@pytest.mark.parametrize("vote", ["F", "H", "U", "R", "B", "C"])
def test_tail_audit_rewrite_only_after_verified_head_and_normal_end(flowing, vote):
    r = flowing
    r.votes = ["Y", vote, "S"]
    r.output = ["已核验本批房源。\n", "这条不应展示。"]
    r.replacement = ["我会先看第一套。"]
    events = send(r.p, r.turn())
    msg = completed(events)
    assert "这条不应展示" not in str(events) + str(r.writers)
    assert msg["text"] == "已核验本批房源。\n我会先看第一套。"
    assert r.checks == ["已核验本批房源。", "这条不应展示。", "我会先看第一套。"]
    assert r.writers[-1]["已核验首段"] == r.checks[0]
    assert [a["name"] for a in r.p.get()["lastRun"]["agents"] if a["kind"] == "tool"] == [
        "search_homes"
    ]
    assert events[-1]["data"]["timings"]["tailAuditRepair"] == 1
    assert r.p.get()["messages"][-1] == msg


@pytest.mark.parametrize(
    "votes,count", [(["Y", "N"], 1), (["Y", "A"], 1), (["Y", "H", "H"], 2), (["Y", "H", "Y"], 2)]
)
def test_tail_permission_refusal_and_incomplete_final_audit_never_commit(flowing, votes, count):
    r = flowing
    before = r.p.get()
    r.votes = votes.copy()
    r.output = ["已核对。\n", "这条不应展示。"]
    r.replacement = ["另一条也不应展示。"]
    events = send(r.p, r.turn())
    assert events[-1]["type"] == "failed" and len(r.writers) == count
    assert [ev["data"]["text"] for ev in events if ev["type"] == "answer_delta"] == ["已核对。"]
    assert before == r.p.get()


def test_auditor_accepted_complete_paragraph_cannot_hide_transport_error(flowing):
    r = flowing
    r.votes = ["S"]
    r.output = ["已找到三套房源。\n", cloud.CloudError("incomplete_stream")]
    before = r.p.get()
    events = send(r.p, r.turn())
    assert events[-1]["type"] == "failed" and r.p.get() == before
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == [
        "已找到三套房源。"
    ]


def test_unsafe_optional_supplement_not_committed_after_complete_review(flowing):
    r = flowing
    r.votes = ["S"]
    r.output = ["已找到三套可租房源。\n", "第二套月租9999元。"]
    events = send(r.p, r.turn())
    assert completed(events)["text"] == "已找到三套可租房源。"
    assert events[-1]["data"]["timings"]["discardedSupplement"] == 1
    assert all("9999元" not in str(event) for event in events)
    assert r.p.get()["messages"][-1]["text"] == "已找到三套可租房源。"


def test_only_unit_value_exact_proof(flowing):
    r = flowing
    unit = completed(send(r.p, r.turn()))["units"][0]
    r.p.script.set(advisor=("inspect_home", {"position": 1, "features": ["rent"]}))
    r.p.script.plan["delivery"] = "value"
    r.output = [str(unit["monthlyRentFen"] // 100) + "元。"]
    r.checks.clear()
    e = send(r.p, r.turn("只要月租"))
    assert completed(e)["text"] == r.output[0]
    assert not r.checks and e[-1]["data"]["timings"]["exactValueProof"] == 1
    r.output = ["已核实月租" + r.output[0]]
    completed(send(r.p, r.turn("再查一次")))
    assert r.checks == r.output


def test_message_requires_review_even_for_an_exact_number(flowing):
    r = flowing
    unit = completed(send(r.p, r.turn()))["units"][0]
    r.p.script.set(advisor=("inspect_home", {"position": 1, "features": ["rent"]}))
    r.p.script.plan["delivery"] = "message"
    r.output = [str(unit["monthlyRentFen"] // 100) + "元。"]
    r.checks.clear()
    events = send(r.p, r.turn("只要月租"))
    assert completed(events)["text"] == r.output[0]
    assert r.checks == r.output
    assert "exactValueProof" not in events[-1]["data"]["timings"]


@pytest.mark.parametrize("choice", [None, "message", "overview", "acknowledge", "develop"])
def test_numeric_proof_needs_explicit_value_selection(choice):
    from backend.agents.response import exact_value

    scope = {"动作": "explain", "关注项目": ["area"]}
    if choice is not None:
        scope["表达选择"] = choice
    info = {"可租房源核验": {"第一套": {"面积㎡": "39"}}, "任务结果": scope}
    assert not exact_value(info, "39㎡")
    scope["表达选择"] = "value"
    assert exact_value(info, "39㎡")


@pytest.mark.parametrize("extra", ["申请核验", "通勤核验", "差值", "多个项目", "部分成功", "展开"])
def test_exact_single_proof_never_skips_composite_review(extra):
    from backend.agents.response import exact_value

    info = {
        "可租房源核验": {"第一套": {"月租元": "3080"}},
        "任务结果": {"动作": "explain", "关注项目": ["rent"], "表达选择": "value"},
    }
    assert exact_value(info, "3080元。")
    if extra == "多个项目":
        info["任务结果"]["关注项目"].append("other")
    elif extra == "部分成功":
        info["任务结果"][extra] = True
    elif extra == "展开":
        info["任务结果"]["表达选择"] = "develop"
    else:
        info[extra] = {"状态": "未知"}
    assert not exact_value(info, "3080元。")


@pytest.mark.parametrize("state", ["REJECTED", "DISMISSED"])
def test_old_successful_booking_must_not_replace_new_terminal(state):
    from backend.agents.policy import Denied
    from backend.agents.response_evidence import appointment

    result = {"readStatus": True, "latest_booking": {"status": "ACCEPTED"}}
    session = {"terminalOperation": state, "receipt": True}
    with pytest.raises(Denied):
        appointment(result, session, {})
    result["latest_booking"] = None
    data = appointment(result, session, {})
    assert data["回执类型"] == state and "房东已接受" not in data["本会话本人回执"]


@pytest.mark.parametrize(
    "bad",
    [
        "第二套最早明早能够去看房。",
        "第二套最早明天就能看。",
        "周三可以看房。",
        "已帮你约好了。",
        "房东有空。",
        "工作日白天，房东确认概率更高。",
        "房东通常更愿意周末来。",
        "建议尽快申请，避免后期可选时段变少。",
        "窗口只表示可提交的时段范围。",
        "窗口只表示你能提交申请的时间范围。",
        "第二套最早可提交预约。",
    ],
)
def test_window_never_a_commitment(bad):
    info = {"可租房源核验": {"第二套": {}}, "申请核验": {"仅读取可申请窗口": True}}
    assert not admissible(SimpleNamespace(content=info), bad)
    assert admissible(SimpleNamespace(content=info), "第二套可以申请看房，时间还要房东确认。")


def test_explicit_abort_fences_same_run_and_cancels_writer(flowing, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from backend.telemetry import current_run

    p = flowing.p
    started = Event()
    closed = Event()
    run = []
    original = cloud_stream.generate

    async def slow(http, payload):
        try:
            run.append(current_run.get().public("partial")["runId"])
            started.set()
            yield "这是已核实的建议。\n"
            await asyncio.sleep(20)
        finally:
            closed.set()

    monkeypatch.setattr(cloud_stream, "generate", slow)
    before = p.get()
    args = flowing.turn()
    mid = args["clientMessageId"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, p, args)
        assert started.wait(5)
        path = p.path + "/runs/stop"
        marker = p.path + "?pending=" + mid
        data = {"clientMessageId": mid, "runId": run[0]}
        assert p.client.get(marker).json()["pendingRun"]
        assert p.client.get(marker, headers=p.other).status_code in (403, 404)
        assert p.client.post(path, json=data, headers=p.other).status_code in (403, 404)
        assert not p.client.post(path, json={**data, "runId": "0" * 32}).json()["stopped"]
        assert p.client.post(p.path + "/runs", json=args).status_code == 409
        command = {**data, "command": "stop"}
        assert p.client.post(p.path + "/runs", json=command, headers=p.other).status_code in (
            403,
            404,
        )
        assert p.client.post(p.path + "/runs", json={**command, "text": "x"}).status_code == 422
        assert (
            p.client.post(p.path + "/runs", json={**command, "command": "approve"}).status_code
            == 422
        )
        assert p.client.post(p.path + "/runs", json=command).json()["stopped"]
        assert closed.wait(3)
        events = future.result(5)
        assert events[-1]["type"] == "failed"
        assert not p.client.get(marker).json()["pendingRun"]
    assert p.get() == before and not p.platform.posts
    monkeypatch.setattr(cloud_stream, "generate", original)
    assert completed(send(p, args))["responseMode"] == "model"
    assert not p.client.post(path, json=data).json()["stopped"]
    assert p.get()["version"] == before["version"] + 1


@pytest.mark.parametrize("change", ["monthlyRentFen", "revision", "availability"])
def test_card_change_inside_generation_never_enables_controls(flowing, monkeypatch, change):
    p = flowing.p
    before = p.get()
    original = cloud_stream.generate

    async def mutate(http, payload):
        async for text in original(http, payload):
            yield text
        for unit in p.platform.units:
            if change == "availability":
                p.platform.status[unit["unitId"]] = "RENTED"
            else:
                unit[change] += 1

    monkeypatch.setattr(cloud_stream, "generate", mutate)
    events = send(p, flowing.turn())
    assert "preview" in [e["type"] for e in events]
    assert not {"candidates", "completed"}.intersection(e["type"] for e in events)
    assert events[-1]["type"] == "failed" and events[-1]["data"].get("httpStatus") == 409
    assert p.get() == before and not p.platform.posts


def test_failure_before_content_preserves_checked_cards(flowing):
    flowing.output = [cloud.CloudError("http_429")]
    events = send(flowing.p, flowing.turn())
    reply = completed(events)
    assert reply["responseMode"] == "degraded" and len(reply["units"]) == 3
    assert not flowing.checks and len(flowing.writers) == 1
    assert events[-1]["data"]["status"] == "partial"


def test_old_client_replay_after_budget_increment(flowing):
    p = flowing.p
    completed(send(p, flowing.turn()))
    p.script.set(search=("search_homes", {"budgetDelta": 200}))
    args = flowing.turn("上限加两百")
    events = send(p, args)
    completed(events)
    assert p.get()["filters"]["budget"] == 3700
    n = len(flowing.writers)
    v = p.get()
    for fmt in ("v1", "compact", "delta", "live"):
        assert len(send(p, {**args, "streamFormat": fmt})) == 1
        assert p.get() == v
    assert len(flowing.writers) == n


def test_stop_does_not_cancel_another_session(flowing):
    p = flowing.p
    row = flowing.turn()
    response = p.client.post(
        p.path + "/runs/stop", json={"clientMessageId": row["clientMessageId"], "runId": "0" * 32}
    )
    assert response.status_code == 200 and not response.json()["stopped"]
    assert "pendingRun" not in p.get()


def test_feedback_does_not_bind_supervisor_but_specialist_retains_last_position():
    from backend.agents import dialogue

    state = {"lastPosition": 2, "afterGuidance": True, "dialogue": [["租客", "我改变了主意。"]]}
    for text in ("其他不变", "问下属性", "好的。", "第一套的采光"):
        assert "最近核对的单套序号" not in dialogue.projection({"text": text}, state, "supervisor")
        assert dialogue.projection({"text": text}, state, "advisor")["最近核对的单套序号"] == 2
    assert "引用范围" in dialogue.projection({"explicit_selection": True}, state, "supervisor")


def test_language_narrow_projection_and_privacy(flowing):
    p = flowing.p
    completed(send(p, flowing.turn("我的手机号是13800000000，找房，预算3500。")))
    p.script.set(advisor=("inspect_home", {"position": 1, "features": ["lift"]}))
    flowing.output = ["公开资料没写有没有电梯。"]
    assert completed(send(p, flowing.turn("电梯有吗")))["responseMode"] == "model"
    evidence = flowing.writers[-1]
    assert list(evidence["可租房源核验"]["第一套"]) == ["资料未注明"]
    assert "13800000000" not in str(flowing.writers) and "13800000000" not in str(p.script.frames)


def test_verified_route_ordinal_only():
    from backend.agents.response_evidence import travel

    pair = [{"unitId": "11"}, {"unitId": "12"}]
    labels = {"11": "第一套", "12": "第二套"}
    for a, b, expected in (
        (1200, 1300, "第一套"),
        (1300, 1200, "第二套"),
        (1299, 1299, "相同"),
        (1299, None, None),
    ):
        items = [
            dict(u, seconds=v, status="OK" if v else "UNAVAILABLE")
            for u, v in zip(pair, (a, b), strict=True)
        ]
        result = dict(
            comparison=pair,
            transient=dict(kind="comparison", examined=2, verified=1 if not b else 2, items=items),
        )
        facts = travel(result, labels)
        assert facts.get("比较中估时较短") == expected
        assert "seconds" not in str(facts) and str(a) not in str(facts)


@pytest.mark.parametrize(
    "bad",
    [
        "一套离地铁近但楼层低，另一套户型方正。",
        "第一套3150元。",
        "第1套三千一百五十元。",
        "第一套便宜3080元。",
        "第一套小48㎡。",
        "第二套大39平。",
        "第二套更贵，但安静是刚需，建议选内院那套。",
        "两套都标了“采光好”，但只有一套有记录。",
        "第一套资料里写了“安静”。",
        "第二套面积三十九平方米。",
        "第一套楼层低。",
        "第二套换乘一次就到。",
        "第二套从车站出发。",
        "按少换乘估算，结果就是最优解。",
        "第一套全程90分钟内。",
        "第一套全程85分钟内。",
        "你定好时间后，我帮你提，房东会告诉你。",
        "我可以帮你申请。",
        "第一套月租三千一百五十元。",
        "月租九千八百元。",
    ],
)
def test_extra_claims_without_explicit_evidence(bad):
    ledger = SimpleNamespace(
        content={
            "可租房源核验": {
                "第一套": {"月租元": "3080", "面积㎡": "39"},
                "第二套": {"月租元": "3150", "面积㎡": "48", "公开资料提及": ["采光好"]},
            },
            "差值": {"月租更低": "第一套", "面积更大": "第二套", "月租差元": "70", "面积差㎡": "9"},
            "通勤核验": {"租客要求的分钟上限": 90},
        }
    )
    assert not admissible(ledger, bad)
    assert admissible(ledger, "第一套月租三千零八十元。")
    assert admissible(ledger, "第二套多9㎡，月租贵70元。")
    assert admissible(ledger, "第二套的资料写了“采光好”。")


def test_appointment_time_matches_correct_endpoint():
    ledger = SimpleNamespace(
        content={
            "可租房源核验": {"第二套": {}},
            "申请核验": {
                "仅读取可申请窗口": True,
                "可选看房开始时间下界": "2026-12-26 13:09",
                "可选看房开始时间上界": "2027-02-24 12:54",
            },
        }
    )
    assert admissible(
        ledger,
        "第二套最早能申请看房的时间是2026年12月26日13:09，具体哪天能看，得你选好时间后房东确认。",
    )
    assert admissible(ledger, "最早可申请 2026-12-26 13:09，得房东确认。")
    assert not admissible(ledger, "第二套最早能申请12:54。")
    assert not admissible(ledger, "最晚申请时间是13:54。")
    assert not admissible(ledger, "第二套可申请2026-12-26 12:54的看房时间。")
    assert not admissible(ledger, "第二套可申请2027年2月24日13:09的看房时间。")
    assert admissible(ledger, "第二套最晚可申请2027年2月24日12:54的看房时间。")


@pytest.mark.parametrize(
    "bad",
    [
        "可能远离噪音源",
        "能减少外界噪音",
        "距离主干道更远",
        "可能布局更利于隔音",
        "空间更可能支持办公分区",
    ],
)
def test_no_unmeasured_noise_or_distance_extrapolation(bad):
    ledger = SimpleNamespace(content={"可租房源核验": {"第一套": {"面积㎡": "82"}}})
    assert not admissible(ledger, "第一套面积82㎡，" + bad + "。")
    assert admissible(ledger, "第一套面积82㎡。建议到现场关窗听听噪音。")


@pytest.mark.parametrize("field", ["jobs", "maps", "delivery", "sessionUpdate", "areaLimits"])
@pytest.mark.parametrize("missing", [True, False], ids=["absent", "null"])
def test_stream_plan_requires_all_declared_decisions(natural, field, missing):
    from backend.agents.model import decode, function
    from backend.agents.policy import Denied
    from tests.model_fixtures import call

    plan = dict(
        jobs=["search"], maps="unused", delivery="message", sessionUpdate="keep", areaLimits=[]
    )
    assert set(function("plan")["function"]["parameters"]["required"]) == set(plan)
    assert decode(call("plan", plan), ["plan"]).args.model_fields_set == set(plan)
    if missing:
        del plan[field]
    else:
        plan[field] = None
    with pytest.raises(Denied):
        decode(call("plan", plan), ["plan"])


def test_incomplete_plan_cannot_delegate_or_start_writing(flowing):
    p = flowing.p
    before = p.get()
    p.script.plan["delivery"] = None
    events = send(p, flowing.turn("只答一句"))
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 403
    assert [role for role, _, _ in p.script.frames] == ["supervisor"]
    assert p.get() == before and not flowing.writers and not flowing.checks
    assert set(p.platform.paths) == {"/api/me"} and not p.platform.posts


def test_controlled_plan_keeps_the_legacy_wire_contract(monkeypatch):
    from backend.agents.model import decode, function
    from tests.model_fixtures import call

    monkeypatch.setenv("RENT_AGENT_RESPONSE", "controlled")
    fields = function("plan")["function"]["parameters"]
    assert "delivery" not in fields["properties"]
    plan = decode(call("plan", {"jobs": ["search"]}), ["plan"]).args
    assert plan.jobs == ["search"] and plan.maps == "unused"
    assert plan.delivery is None and plan.sessionUpdate is None and plan.areaLimits == []


@pytest.mark.parametrize("choice", ["develop", "message", "value"])
def test_supervisor_decides_wire_protocol_without_classifying_input(flowing, choice):
    question = "这两套该怎么权衡，能给个建议吗"
    output = []
    flowing.p.script.plan["delivery"] = choice
    for utterance in (question, "我不想看展开的理由，只答一句。"):
        msg = completed(send(flowing.p, flowing.turn(utterance)))
        assert msg["responseMode"] == "model"
        info = flowing.writers[-1]
        assert info["任务结果"].get("表达选择") == choice
        payload = language.payload(info)
        assert payload.get("stop") == (["\n"] if choice in {"message", "value"} else None)
        output.append(payload.get("stop"))
        assert not language.valid_payload({**payload, "stop": ["收到"]}, "platform_response")
    assert output[0] == output[1]


def test_market_assumption_and_commitment_without_authority():
    ledger = SimpleNamespace(content={"任务结果": {"动作": "guidance"}})
    for claim in (
        "这个预算在这一区确实选择有限。",
        "我马上按这个优先级重新筛一批房源。",
        "我帮你备注了，等房东确认后马上通知你。",
    ):
        assert not admissible(ledger, claim)
    assert admissible(ledger, "最影响你选择的是哪一点？")
    assert not admissible(ledger, "现有两套房源的采光情况都未标注。")
    ledger.content["可租房源核验"] = {"第一套": {}}
    assert not admissible(ledger, "其余房源无相关标注。")
    assert not admissible(ledger, "余钱可升级椅子或灯光。")
    ledger.content["租客本轮"] = "我每周去公司一次，平时在家办公"
    assert not admissible(ledger, "既然你每周只出一次门，更该关注日常起居。")
    assert admissible(ledger, "你每周去公司一次，日常办公环境更值得关注。")
    assert not admissible(ledger, "你在家办公频次极低。")
    assert not admissible(ledger, "你每周在家办公四天。")
    assert not admissible(ledger, "实际能划出独立的办公区。")
    assert not admissible(ledger, "面积更大，更可能摆下A1图纸。")
    assert admissible(ledger, "没证据表明它更安静。")
    assert admissible(ledger, "不能假设任何一套更安静。")
    assert not admissible(ledger, "第一套更安静，没证据表明它更安静。")


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("keep", {"lifestyle": "在家办公", "priority": "需要空间"}),
        ("life", {"lifestyle": "每周去公司一次", "priority": "需要空间"}),
        ("priority", {"lifestyle": "在家办公", "priority": "更重视采光"}),
        ("both", {"lifestyle": "每周去公司一次", "priority": "更重视采光"}),
        ("dropLife", {"priority": "需要空间"}),
        ("dropPriority", {"lifestyle": "在家办公"}),
        ("dropBoth", {}),
    ],
)
def test_memory_operation_chosen_by_supervisor_only(mode, expected):
    from backend.agents.dialogue import personal
    from backend.agents.model import Plan

    saved = {"lifestyle": "在家办公", "priority": "需要空间"}
    p = Plan(
        jobs=["advisor"], sessionUpdate=mode, lifestyle="每周去公司一次", priority="更重视采光"
    )
    after = personal({"text": "每周去公司一次，现在更重视采光。"}, {"notes": saved}, p)
    assert after == expected
    assert saved == {"lifestyle": "在家办公", "priority": "需要空间"}
    assert (
        personal(
            {"text": "不同原话"},
            {"notes": saved},
            Plan(jobs=["advisor"], sessionUpdate="life", lifestyle="虚构的内容"),
        )
        == saved
    )


@pytest.mark.parametrize("code", list(language.REVIEW_FAILURE))
def test_review_feedback_is_closed_and_never_transmits_candidate(flowing, code):
    r = flowing
    r.output = ["这份候选不能展示。"]
    r.votes = [code, "S"]
    r.replacement = ["本次找到了房源。"]
    events = send(r.p, r.turn())
    assert completed(events)["text"] == r.replacement[0]
    assert r.writers[-1]["重新核验"] == language.REVIEW_FAILURE[code]
    assert events[-1]["data"]["timings"]["auditDenied" + code] == 1
    assert r.output[0] not in str(r.writers) and r.output[0] not in str(events)
    assert len(r.checks) == len(r.writers) == 2


def test_unknown_review_code_fails_closed(flowing):
    r = flowing
    r.votes = ["ALLOW"]
    r.output = ["不能放行。"]
    events = send(r.p, r.turn())
    assert completed(events)["responseMode"] == "degraded"
    assert "不能放行。" not in str(events)


@pytest.mark.parametrize(
    "state", ["REJECTED", "DISMISSED", "DRAFT", "NO_RECORD", "UNCONFIRMED", "VERIFYING"]
)
def test_no_stale_receipt_or_secondary_promises(state):
    checked = SimpleNamespace(content={"申请核验": {"回执类型": state}})
    for claim in (
        "房东已接受。",
        "房东拒绝了。",
        "已取消预约。",
        "已经提交成功。",
        "已受理。",
        "已退款。",
    ):
        assert not admissible(checked, claim)
    assert admissible(checked, "我没法确认房东的处理结果。")


def test_unknown_status_does_not_imply_a_pending_booking():
    missing = SimpleNamespace(content={"申请核验": {"回执类型": "NO_RECORD"}})
    assert not admissible(missing, "还没收到预约结果呢，系统里暂时没更新反馈。")
    assert admissible(missing, "这次对话里查不到可核实的申请。")
    window = SimpleNamespace(content={"申请核验": {"仅读取可申请窗口": True}})
    assert not admissible(window, "目前还没人预约，也没排期。")
    assert admissible(window, "平台收件不等于房东已接受。")
    assert admissible(window, "平台收件不等于已排期。")
    assert admissible(window, "当前无排期信息，申请时间仍需房东确认。")
    assert admissible(window, "平台不掌握排期或房东空闲情况。")
    assert not admissible(window, "当前无排期。")
    assert not admissible(window, "当前无排期信息，但房东空闲。")


def test_threshold_in_time_qualified_comparison():
    ledger = SimpleNamespace(
        content={
            "可租房源核验": {"第一套": {}, "第二套": {}},
            "通勤核验": {
                "租客要求的分钟上限": 90,
                "状态": {
                    "第一套": "本次估算在通勤时长上限内",
                    "第二套": "本次估算在通勤时长上限内",
                },
            },
        }
    )
    assert admissible(ledger, "两者均在90分钟通勤上限内。")
    assert not admissible(ledger, "第二套实际用时90分钟。")
    assert not admissible(ledger, "第二套需91分钟。")
    assert not admissible(ledger, "换乘次数已压缩至最低可行水平。")


@pytest.mark.parametrize(
    "claim",
    [
        "我能生成本人回执。",
        "可核实公开资料真伪。",
        "当前无新房源可推。",
        "预算已记入您的长期偏好。",
        "换乘数符合本次限制。",
        "行程符合时间短策略。",
        "优先选第二套，它符合少换乘需求且通勤在时限内。",
        "第二套通勤耗时更长，距离稍远。",
        "这套满足了你的少步行偏好。",
        "实际等车、换乘、步行等变量未纳入。",
        "通勤时间包括在内，估算已经算上了实际等车。",
        "原因是整租普遍起价较高。",
        "两套月租、面积一样，均适合在家办公。",
    ],
)
def test_no_unsupported_effect_or_strategy_outcome(claim):
    ledger = SimpleNamespace(
        content={"通勤核验": {"策略": "少换乘"}, "差值": {"月租更低": "相同", "面积更大": "相同"}}
    )
    assert not admissible(ledger, claim)
    assert admissible(ledger, "按少换乘重新估算了，具体走法见行程卡。")
    assert admissible(ledger, "采用少换乘策略，实际换乘见行程卡。")
    assert admissible(ledger, "目前无法据此判断哪套更安静。")
    assert not admissible(ledger, "目前无法据此判断哪套更安静，但第一套更安静。")


def test_search_compare_only_selected_pair_in_text_and_all_in_commit(flowing):
    r = flowing
    r.p.script.set(
        search=("search_homes", {"budget": 3500}), advisor=("compare_homes", {"positions": [1, 2]})
    )
    r.output = ["前两套值得对比。"]
    events = send(r.p, r.turn("帮我找三套并比较前两套"))
    reply = completed(events)
    assert len(reply["units"]) == 3 and reply["comparisonIds"] == [
        u["unitId"] for u in reply["units"][:2]
    ]
    info = r.writers[0]
    assert info["任务结果"]["差值对象"] == ["第一套", "第二套"]
    assert info["任务结果"]["本批展示"] == 3
    assert set(info["可租房源核验"]) == {"第一套", "第二套"}
    assert "本批最大面积" not in info["任务结果"]
    assert not admissible(SimpleNamespace(content=info), "第三套最合适。")


@pytest.mark.parametrize(
    "granted,proposal",
    [
        ([], {"must": ["阳台"], "prefer": ["采光"]}),
        (["阳台"], {"prefer": ["阳台"]}),
        (["阳台"], {"must": ["电梯"]}),
        ([], {"bathroom": "must"}),
        ([], {"cat": "must"}),
        ([], {"quiet": "must"}),
    ],
)
def test_authorization_conflict_keeps_current_filters_and_list(flowing, granted, proposal):
    r = flowing
    completed(send(r.p, r.turn()))
    before = r.p.get()
    r.p.script.set(search=("search_homes", proposal))
    r.p.script.plan.update(requiredAmenities=granted)
    r.output = ["哪些设施是一定要有的？"]
    events = send(r.p, r.turn("采光优先，其他不变。"))
    msg = completed(events)
    assert msg["responseMode"] == "model"
    assert r.writers[-1]["任务结果"]["待澄清"]
    after = r.p.get()
    assert not any(e["type"] == "preview" for e in events)
    assert after["listVersion"] == before["listVersion"]
    assert after["units"] == before["units"]
    assert after["filters"] == before["filters"]
    assert not [a for a in after["lastRun"]["agents"] if a["kind"] == "tool"]


@pytest.mark.parametrize(
    "revised,accepted",
    [
        ({"requiredAmenities": []}, True),
        ({"requiredAmenities": [], "jobs": ["advisor"]}, False),
        ({"requiredAmenities": [], "maps": "requested"}, False),
        ({"requiredAmenities": ["电梯"]}, False),
    ],
)
def test_soft_vote_requires_fresh_independent_agreement(flowing, monkeypatch, revised, accepted):
    r = flowing
    script = r.p.script
    script.set(search=("search_homes", {"prefer": ["采光"], "budget": 3500}))
    script.plan.update(requiredAmenities=["采光"])
    first = script.request

    async def change_on_second_plan(*args, **kwargs):
        if len(script.frames) == 2:
            script.plan.update(**revised, priority="不允许写入的改动", delivery="value")
        return await first(*args, **kwargs)

    monkeypatch.setattr(script, "request", change_on_second_plan)
    r.output = ["已核对本轮要求。"]
    events = send(r.p, r.turn("请按刚才说的考虑。"))
    completed(events)
    assert [role for role, *_ in script.frames[:3]] == ["supervisor", "search", "supervisor"]
    assert script.frames[0][2]["messages"][1:] == script.frames[2][2]["messages"][1:]
    assert "不允许写入的改动" not in str(r.writers)
    after = r.p.get()
    assert after["listVersion"] == int(accepted)
    assert [a["name"] for a in after["lastRun"]["agents"] if a["kind"] == "tool"] == (
        ["search_homes"] if accepted else []
    )
    assert any(e["type"] == "preview" for e in events) == accepted


@pytest.mark.parametrize(
    "proposal,calls,remaining",
    [
        ({"must": ["阳台"]}, 2, 18),
        ({"prefer": ["阳台"]}, 2, 18),
        ({"prefer": ["采光"]}, 5, 18),
        ({"prefer": ["采光"]}, 2, 4),
    ],
)
def test_no_second_vote_for_more_authority_omission_or_exhaustion(proposal, calls, remaining):
    from backend.agents.model import Call, Plan, Search
    from backend.agents.scheduler import _reconcile

    budget = TurnBudget(Settings(), time.monotonic() + remaining, lambda _: None, calls=calls)
    state = dict(
        budget=budget,
        inputs={"explicit_selection": False},
        session={"natural": True},
        plan=Plan(jobs=["search"], requiredAmenities=["采光"]),
    )
    # No model in state. Even starting a recheck would fail this test.
    assert asyncio.run(_reconcile(state, Call("search_homes", Search(**proposal), "a"))) is state
    assert budget.calls == calls and not budget.tools


def test_private_planning_quotes_do_not_reach_run_diagnostics(flowing):
    import sqlite3
    from contextlib import closing

    r = flowing
    r.p.script.plan.update(lifestyle="白天在家办公", priority="重视采光", sessionUpdate="both")
    completed(send(r.p, r.turn("白天在家办公，重视采光。")))
    r.p.script.set(advisor=("compare_homes", {"positions": [1, 2], "priority": "office"}))
    r.p.script.plan.update(priority="更看重空间", sessionUpdate="priority")
    r.output = ["我会再对照这两套。"]
    events = send(r.p, r.turn("这两套我更看重空间。"))
    completed(events)
    with closing(sqlite3.connect(r.p.db)) as db:
        stored = json.loads(db.execute("SELECT state FROM sessions").fetchone()[0])
    for view in (events[-1]["data"]["view"], r.p.get(), stored):
        steps = view["lastRun"]["agents"]
        assert [a["priority"] for a in steps if "priority" in a] == ["office"]
        assert not any({"lifestyle", "requiredAmenities"}.intersection(a) for a in steps)
        assert "更看重空间" not in str(steps)


def test_public_history_removes_legacy_planning_quotes_without_mutation():
    from copy import deepcopy

    from backend.views import public_view

    old = {
        "lastRun": {
            "agents": [
                {
                    "selection": "plan",
                    "priority": "我更看重采光",
                    "requiredAmenities": ["书桌"],
                    "lifestyle": "居家",
                },
                {"selection": "plan", "priority": "office"},
                {"selection": "compare_homes", "priority": "office"},
                {"selection": "compare_homes", "priority": "任意文本"},
                None,
                "旧的无效格式",
            ],
            "usage": {"calls": 3, "legacy": "内部字段"},
        }
    }
    snapshot = deepcopy(old)
    public = public_view(old)
    assert public["lastRun"]["agents"] == [
        {"selection": "plan"},
        {"selection": "plan"},
        {"selection": "compare_homes", "priority": "office"},
        {"selection": "compare_homes"},
    ]
    assert "legacy" not in public["lastRun"]["usage"]
    assert old == snapshot
    assert public_view({"lastRun": {"agents": "旧的无效格式"}})["lastRun"]["agents"] == []


def test_consistent_models_can_authorize_a_hard_amenity(flowing):
    r = flowing
    r.p.script.set(search=("search_homes", {"must": ["阳台"]}))
    r.p.script.plan.update(requiredAmenities=["阳台"])
    r.output = ["已按阳台条件核对。"]
    completed(send(r.p, r.turn("采光优先，其他不变。")))
    view = r.p.get()
    assert view["filters"]["balcony"] is True
    assert view["listVersion"] == 1
    assert [a["name"] for a in view["lastRun"]["agents"] if a["kind"] == "tool"] == ["search_homes"]


@pytest.mark.parametrize(
    "bad",
    [
        "它明确标注“安静”，而第一套没提这点。",
        "第二套的公开资料中写着安静。",
        "介绍显示有电梯。",
        "第一套带有阳台。",
        "两套都明确写明有独卫。",
        "安静是硬需求。",
    ],
)
def test_source_attribution_needs_evidence_even_if_name_was_omitted(bad):
    ledger = SimpleNamespace(content={"可租房源核验": {"第一套": {}, "第二套": {}}})
    assert not admissible(ledger, bad)
    # The absence of a projected column says nothing about the listing.
    # A checked but unmentioned field does support a qualified answer.
    assert not admissible(ledger, "第一套的电梯信息在资料中未注明。")
    for row in ledger.content["可租房源核验"].values():
        row["资料未注明"] = ["安静", "电梯"]
    assert admissible(ledger, "第一套的电梯信息在资料中未注明。")
    assert admissible(ledger, "两套资料都未提到安静。")
    assert admissible(ledger, "两套资料都没有明确提到安静。")
    assert admissible(ledger, "第一套没有注明电梯。")
    assert admissible(ledger, "第二套没有电梯信息。")
    ledger.content["可租房源核验"]["第一套"]["资料未注明"] = ["电梯"]
    ledger.content["可租房源核验"]["第一套"]["公开资料提及"] = ["安静"]
    assert admissible(ledger, "第一套的资料明确标注“安静”。")
    assert not admissible(ledger, "第二套的资料明确标注“安静”。")


def test_differential_claim_cannot_use_the_total_rent():
    info = {
        "可租房源核验": {"第一套": {"月租元": "1080"}, "第二套": {"月租元": "1280"}},
        "差值": {"月租更低": "第一套", "月租差元": "200"},
    }
    ledger = SimpleNamespace(content=info)
    assert not admissible(ledger, "第二套多花的1280元里没体现出明显提升。")
    assert not admissible(ledger, "第二套需要多付1080元。")
    assert admissible(ledger, "第二套月租1280元，比第一套多付200元。")


def test_undecided_requirement_cannot_be_claimed_as_mandatory():
    ledger = SimpleNamespace(content={"任务结果": {"必要性未确认": True}})
    assert not admissible(ledger, "采光是硬需求，得重新筛有南向或大窗的房源。")
    assert admissible(ledger, "没有采光说明的房子你也愿意考虑吗？")


def test_repair_limits_numeric_evidence_without_changing_review_or_requested_details():
    from copy import deepcopy

    from backend.agents.response_evidence import writer_projection

    info = {
        "任务结果": {"动作": "compare"},
        "差值": {"月租更低": "第一套", "月租差元": "200"},
        "可租房源核验": {
            "第一套": {"月租元": "1080", "资料未注明": ["采光"]},
            "第二套": {"月租元": "1280"},
        },
        "筛选现值": {"budget": 3500},
        "本次租客原话": {"priority": "优先采光"},
    }
    original = deepcopy(info)
    smaller = writer_projection(info)
    assert "筛选现值" not in smaller
    assert smaller["可租房源核验"]["第一套"] == {"资料未注明": ["采光"]}
    assert smaller["差值"] == info["差值"] and smaller["本次租客原话"] == info["本次租客原话"]
    assert original == info
    for feature in ("rent", "area", "other"):
        info["任务结果"]["关注项目"] = [feature]
        assert writer_projection(info) is info


@pytest.mark.parametrize(
    "requested,field,allowed",
    [
        ("area", "面积㎡", {"面积更大", "面积差㎡"}),
        ("rent", "月租元", {"月租更低", "月租差元"}),
    ],
)
def test_model_restricts_comparison_to_one_measurement(flowing, requested, field, allowed):
    r = flowing
    completed(send(r.p, r.turn()))
    before = r.p.get()
    r.p.script.set(advisor=("compare_homes", {"positions": [1, 2], "exclusive": requested}))
    r.output = ["请核对这两套的数据。"]
    message = completed(send(r.p, r.turn("请继续对比刚才的两套。")))
    assert len(message["comparisonIds"]) == 2
    assert all("area" in u and "monthlyRentFen" in u for u in message["comparison"])
    info = r.writers[-1]
    assert info["任务结果"]["仅比单项"] == field
    assert all(set(row) == {field} for row in info["可租房源核验"].values())
    assert set(info["差值"]) == allowed
    assert "筛选现值" not in info and "对话仅作语境" not in info
    assert r.p.get()["filters"] == before["filters"]
    assert r.p.get()["listVersion"] == before["listVersion"]


@pytest.mark.parametrize(
    "claim",
    [
        "省下的月租足以支付每月水电。",
        "这笔钱能直接覆盖多个月的水电或网络升级。",
        "省下的200元每月可覆盖基础设备升级或网络优化。",
        "小户型反而容易布置出专注的工作区。",
        "省下的钱可加装隔音设备。",
        "省下的钱够多买几顿外卖了。",
        "11.8㎡够放基础工位。",
        "第一套空间完全够用。",
        "第二套的面积52㎡够办公。",
        "第一套的房间足够居家办公。",
        "第二套面积可以摆下书桌。",
    ],
)
def test_costs_and_layout_are_absent_from_measurements(claim):
    info = {"可租房源核验": {"第一套": {"面积㎡": "11.8"}, "第二套": {"面积㎡": "13.5"}}}
    ledger = SimpleNamespace(content=info)
    assert not admissible(ledger, claim)
    assert admissible(ledger, "看房时可以量一下工位的位置，确认空间够不够。")


def test_no_booking_outcome_speculation():
    info = SimpleNamespace(content={"申请核验": {"回执类型": "NO_RECORD"}})
    assert not admissible(info, "可能还没提交成功。")
    assert admissible(info, "当前对话查不到这笔申请，可以到我的订单核对。")


@pytest.mark.parametrize(
    "claim",
    [
        "房东通常只收诚意金，可退。",
        "正规平台需要先付定金。",
        "看房不用先付款。",
        "平台不收预约款。",
        "你必须先支付预约款。",
        "预算低于市场常见整租门槛。",
    ],
)
def test_no_assumption_about_payment_or_market_without_rule(claim):
    ledger = SimpleNamespace(content={"任务结果": {"动作": "search", "本批展示": 0}})
    assert not admissible(ledger, claim)
    assert admissible(ledger, "我不能代你付款或提交申请。")
    ledger.content["申请核验"] = {"申请时间规则": "提交申请前不付款。"}
    assert admissible(ledger, "看房不用先付款。")


def test_compare_against_budget_ceiling_uses_both_amounts():
    ledger = SimpleNamespace(
        content={
            "可租房源核验": {"第一套": {"月租元": "3020"}, "第二套": {"月租元": "3240"}},
            "筛选现值": {"budget": 3500},
        }
    )
    assert not admissible(ledger, "建议先看第一套，更贴近你的预算上限。")
    assert admissible(ledger, "第二套更接近预算上限。")


@pytest.mark.parametrize("frequency", ["每天", "天天", "每个工作日"])
def test_specific_tenant_frequency_must_have_a_source(frequency):
    claim = frequency + "在家画图"
    notes = {"lifestyle": "我平常在家画图"}
    info = SimpleNamespace(content={"本次租客原话": notes})
    assert not admissible(info, "你" + claim + "，可以优先考虑空间。")
    assert admissible(info, "你平常在家画图，可以优先考虑空间。")
    notes["lifestyle"] = "我" + claim
    assert admissible(info, "你" + claim + "，可以优先考虑空间。")


@pytest.mark.parametrize(
    "group,valid",
    [
        ("前两套", True),
        ("后两套", False),
        ("所有房源", False),
        ("三套", False),
        ("这几套", False),
        ("两套", False),
    ],
)
def test_attribute_assertion_bound_to_displayed_group(group, valid):
    listed = {"公开资料提及": ["采光好"]}
    info = {
        "可租房源核验": {
            "第三套": {"资料未注明": ["采光"]},
            "第二套": listed,
            "第一套": listed,
        },
        "任务结果": {"本批展示": 3},
    }
    assert admissible(SimpleNamespace(content=info), group + "都明确写了“采光好”。") is valid


def test_ranked_feature_unknown_is_available_to_writer_without_inferring_from_orientation():
    from backend.agents.response_evidence import card_facts

    unit = dict(
        monthlyRentFen=152000, area=42, rentalMode="WHOLE", facing="南", publicDescription="内院"
    )
    row = card_facts(unit, attributes={"light", "quiet"})
    assert set(row["资料未注明"]) == {"采光", "安静"}
    assert "公开资料提及" not in row
    assert "朝向" not in row
    unit["publicDescription"] = "采光好。"
    row = card_facts(unit, attributes={"light", "quiet"})
    assert row["资料未注明"] == ["安静"]
    assert row["公开资料提及"] == ["采光好"]


def test_feedback_without_listing_read_cannot_restore_stale_claims():
    from backend.agents.response_evidence import build

    data = {
        "inputs": {"text": "按原上限吧", "filters": {"budget": 3200}, "displayed": []},
        "session": {"dialogue": [["租客", "月租上限3200"], ["上次回复", "第一套3100元"]]},
    }
    result = {"action": "guidance", "purpose": "dialogue"}
    info = build(data, result).content
    assert info["对话仅作语境"] == [["租客", "月租上限3200"]]
    assert info["筛选现值"]["budget"] == 3200
    assert "3100" not in str(info)
    assert not admissible(SimpleNamespace(content=info), "第一套月租3100元。")
    assert not admissible(SimpleNamespace(content=info), "之前选的那3套都符合这个需求。")
    assert not admissible(SimpleNamespace(content=info), "目前三套房源都能满足你的条件。")


@pytest.mark.parametrize(
    "claim",
    [
        "面积小了近三分之一。",
        "便宜一半。",
        "月租有两倍。",
        "面积大了三十个百分点。",
        "月租便宜30%。",
    ],
)
def test_unsupported_relative_savings_and_floor_ratios(claim):
    info = {"可租房源核验": {"第一套": {"面积㎡": "30"}, "第二套": {"面积㎡": "50"}}}
    assert not admissible(SimpleNamespace(content=info), claim)
    assert admissible(SimpleNamespace(content=info), "第二套面积50㎡。")


def test_safe_continuation_after_local_rejection(flowing):
    r = flowing
    r.output = ["已找到房源。\n", "第一套月租9999元。"]
    r.replacement = ["留意", "实际月租。"]
    events = send(r.p, r.turn())
    reply = completed(events)
    assert reply["text"] == "已找到房源。\n留意实际月租。"
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == [
        "已找到房源。",
        "\n留意实际月租。",
    ]
    assert r.checks == ["已找到房源。", "留意实际月租。"]
    assert len(r.writers) == 2 and r.writers[1]["已核验首段"] == r.checks[0]
    assert events[-1]["data"]["timings"]["supplementRepair"] == 1
    assert "9999" not in str(r.writers) and "9999元" not in str(events)
    assert language.fact_feedback("Number") in r.writers[1]["重新核验"]
    assert len(r.p.get()["messages"]) == 2 and r.p.get()["messages"][-1] == reply


def test_repairs_do_not_share_the_wrong_rejection_or_leak_drafts(flowing):
    from backend.agents.grounding import violation

    r = flowing
    r.output = ["省下的钱可加装隔音窗帘。"]
    r.replacement = ["已有三套房源。"]
    token = violation.set("RouteEvidence")
    try:
        events = send(r.p, r.turn())
        assert completed(events)["text"] == r.replacement[0]
        assert r.writers[-1]["重新核验"] == language.fact_feedback("Expense")
        assert "加装隔音窗帘" not in str(r.writers) + str(events) + str(r.checks)
        assert violation.get() == "RouteEvidence"
        assert language.fact_feedback("not-a-reason") is None
    finally:
        violation.reset(token)


@pytest.mark.parametrize(
    "second",
    [
        [" "],
        ["已找到房源。"],
        ["第一套月租9999元。"],
        ["还有选择。"],
        [cloud.CloudError("network_error")],
    ],
)
def test_rejected_continuation_never_commits_partial_or_repeats(flowing, second):
    r = flowing
    before = r.p.get()
    r.votes = ["Y", "N"]
    r.output = ["已找到房源。\n", "第一套月租9999元。"]
    r.replacement = second
    events = send(r.p, r.turn())
    assert len(r.writers) == 2 and events[-1]["type"] == "failed"
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == ["已找到房源。"]
    assert r.p.get() == before
