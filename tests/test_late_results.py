"""A late result or a transport failure cannot modify an unanswered user request."""

import asyncio
import time

import pytest

from backend.agents.policy import Settings, TurnBudget, Unavailable
from tests.model_fixtures import body, send
from tests.model_fixtures import maps as maps
from tests.model_fixtures import pilot as pilot
from tests.test_blueprint_contract import DEFAULT
from tests.test_model_tools import context as memory
from tests.test_model_tools import route


def turn(pilot, text):
    events = send(pilot, body(pilot.get(), text))
    return events[-1]["view"], next((e["data"] for e in events if e["type"] == "commute"), {})


@pytest.mark.parametrize("kind", ["tool", "chat"])
def test_an_adapter_swallowing_timeout_cannot_release_late_results(kind):
    async def check():
        async def late():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return "discard this"

        budget = TurnBudget(Settings(), time.monotonic() + 0.16, lambda _: None)
        with pytest.raises(Unavailable, match=kind + "_timeout"):
            if kind == "tool":
                await budget.read("search", "search_homes", late)
            else:
                await budget.chat("search", late)
        [result] = budget.ledger
        assert result["status"] == "timeout"
        assert 0 < result["limitMs"] <= 160
        assert result["overdueMs"] >= 0
        assert "discard" not in str(result)

    asyncio.run(check())


def test_caller_disconnect_is_not_a_provider_timeout():
    async def check():
        async def stop():
            raise asyncio.CancelledError

        budget = TurnBudget(Settings(), time.monotonic() + 3, lambda _: None)
        with pytest.raises(asyncio.CancelledError):
            await budget.chat("search", stop)
        assert budget.ledger[0]["status"] == "cancelled"
        assert "overdueMs" not in budget.ledger[0]

    asyncio.run(check())


def test_timer_drift_is_peak_delay_not_elapsed_time_or_cumulative():
    from backend.telemetry import LoopDelay

    class Timer:
        def __init__(self, fn):
            self.fn = fn
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    class Clock:
        value = 0

        def time(self):
            return self.value

        def call_at(self, when, fn):
            self.when = when
            self.timer = Timer(fn)
            return self.timer

    clock = Clock()
    record = {}
    monitor = LoopDelay(record, clock)
    assert clock.when == 0.25
    clock.value = 0.28
    clock.timer.fn()
    assert record["loopLagMaxMs"] == 30
    assert clock.when == pytest.approx(0.53)
    clock.value = 0.54
    clock.timer.fn()
    assert record["loopLagMaxMs"] == 30
    clock.value = 1.19
    monitor.close()
    assert record == {"loopLagMaxMs": 400.0}
    assert clock.timer.cancelled
    clock.value = 5
    monitor.close()
    assert record["loopLagMaxMs"] == 400


def test_chat_trace_reports_numeric_loop_delay_but_no_raw_query(pilot):
    pilot.script.set(search=DEFAULT)
    v = pilot.run("杭州滨江整租，月租3200，先看看")
    stages = v["lastRun"]["stages"]
    assert 0 <= stages["loopLagMaxMs"] <= v["lastRun"]["ms"]
    assert all(isinstance(n, (float, int)) for n in stages.values())
    assert "先看看" not in str(v["lastRun"])


def test_failed_model_call_preserves_the_unsent_search_until_user_retries(pilot, maps):
    pilot.script.set(search=DEFAULT, route=route(day="", departure=""))
    v, _ = turn(pilot, "杭州滨江整租，月租不超3200，公共交通到杭州东站，30分钟以内")
    assert v["lastAction"] == "guidance"
    before = memory(pilot)
    assert before["pendingRoute"]["name"] == "杭州东站"
    pilot.script.set(
        search=("search_homes", {}),
        route=(
            "resolve_destination",
            dict(scope="results", consent=True, day="tomorrow", departure="08:00"),
        ),
    )
    pilot.script.fault = "timeout"
    failed, f = turn(pilot, "明早八点出发")
    assert not f and not maps.calls and not pilot.platform.posts
    assert failed["lastAction"] == "guidance" and failed["listVersion"] == 0
    assert memory(pilot) == before
    pilot.script.fault = None
    final, frame = turn(pilot, "明早八点出发")
    assert frame["conditions"]["name"] == "杭州东站" and frame["conditions"]["departure"] == "08:00"
    assert final["filters"]["budget"] == 3200
    assert final["listVersion"] == 1 and not pilot.platform.posts
