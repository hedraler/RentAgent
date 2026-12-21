"""Offline unit checks. No Docker command or workload sent."""

import pytest

from evals import load


@pytest.mark.parametrize("key", [*load.EXPECTED])
def test_guard_rejects_unexpected_or_absent_setting(key):
    load.check_health(load.EXPECTED)
    with pytest.raises(load.StopRun):
        load.check_health({**load.EXPECTED, key: "unexpected"})
    with pytest.raises(load.StopRun):
        load.check_health({k: v for k, v in load.EXPECTED.items() if k != key})


def test_guard_rejects_degraded_index_and_other_ports(monkeypatch):
    with pytest.raises(load.StopRun):
        load.check_health({**load.EXPECTED, "index": {"degraded": ["milvus_sync"]}})
    monkeypatch.setattr(load, "docker", lambda *_args: "127.0.0.1:8018")
    with pytest.raises(load.StopRun):
        load.validate_port()


def test_binary_decimal_and_combined_memory(monkeypatch):
    assert load.size_mib("1.5GiB") == 1536
    assert load.size_mib("2048 KiB") == 2
    assert load.size_mib("1MB") == 1000000 / 2**20
    monkeypatch.setattr(
        load,
        "docker",
        lambda *_args: "\n".join(
            f"{name}|{i}%|{i} MiB / 1 GiB|{i}" for i, name in enumerate(load.SERVICES, 1)
        ),
    )
    data = load.docker_stats()
    assert data["combined"] == {"cpuPct": 10, "memoryMiB": 10, "pids": 10}
    assert data["mysql"]["memoryMiB"] == 3


def test_metrics_exclude_failed_latencies_and_non_streaming_tasks():
    records = [{"ms": i + 1, "firstAnswer": i + 0.5} for i in range(20)]
    records += [
        {"ms": 21, "degraded": True},
        {"ms": 5000, "error": "timeout"},
        {"ms": 1100, "error": "response_or_business"},
    ]
    summary = load.summary(records)
    assert summary["attempts"] == 23
    assert summary["successful"] == 21
    assert summary["timeouts"] == summary["degraded"] == 1
    assert summary["errors"] == {"timeout": 1, "response_or_business": 1}
    assert summary["firstAnswer"] == {
        "n": 20,
        "p50Ms": 9.5,
        "p95Ms": 18.5,
        "maxMs": 19.5,
    }
    assert summary["ms"] == {"n": 21, "p50Ms": 11, "p95Ms": 20, "maxMs": 21}


def test_full_duration_alone_does_not_mean_passed():
    sample = {
        "complete": True,
        "slotReleased": True,
        "measurementErrors": 0,
        "taskSummary": {"attempts": 273, "successful": 273, "degraded": 0},
        "requestSummary": {"attempts": 406, "successful": 406},
        "tasks": [{"phase": "soak", "round": i} for i in range(121) for _ in range(1 + i % 2)],
        "samples": [{"phase": "soak"} for _ in range(61)],
        "before": {s: {"restarts": 0} for s in load.SERVICES.values()},
        "after": {s: {"restarts": 0, "oomKilled": False} for s in load.SERVICES.values()},
    }
    assert load.workload_passed(sample)
    assert not load.workload_passed({**sample, "slotReleased": False})
    assert not load.workload_passed({**sample, "samples": sample["samples"][:-1]})
    assert not load.workload_passed({**sample, "measurementErrors": 1})
    assert not load.workload_passed({**sample, "tasks": sample["tasks"][:-1]})
    sample["after"]["mysql"]["oomKilled"] = True
    assert not load.workload_passed(sample)
