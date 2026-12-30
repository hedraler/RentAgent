"""The API may batch startup allocations, but cannot own runtime GC policy."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from backend import _startup


@pytest.fixture
def collector(monkeypatch):
    # Keep the real interpreter's process-wide collector untouched.
    state = SimpleNamespace(enabled=True, policy=(700, 10, 10), history=[])

    def change(*policy):
        state.policy = policy
        state.history.append(policy)

    monkeypatch.setattr(
        _startup,
        "gc",
        SimpleNamespace(
            get_threshold=lambda: state.policy,
            set_threshold=change,
            isenabled=lambda: state.enabled,
        ),
    )
    return state


def test_import_scope_restores_the_original_policy_even_when_nested(collector):
    initial = collector.policy
    with _startup.dependency_imports():
        transient = collector.policy
        assert 0 < initial[0] < transient[0]
        assert transient[1:] == initial[1:]
        with _startup.dependency_imports():
            assert collector.enabled and collector.policy == transient
        assert collector.policy == transient
    assert collector.policy == initial and collector.history == [transient, initial]


@pytest.mark.parametrize("error", [ImportError, RuntimeError, KeyboardInterrupt])
def test_failed_dependency_does_not_leave_a_startup_setting(error, collector):
    initial = collector.policy
    with pytest.raises(error), _startup.dependency_imports():
        assert collector.enabled and collector.policy != initial
        raise error()
    assert collector.policy == initial and collector.enabled


@pytest.mark.parametrize(
    "enabled, policy",
    [(False, (700, 10, 10)), (True, (0, 10, 10)), (True, (700, 20, 10)), (True, (1200, 10, 10))],
)
def test_respect_an_existing_runtime_policy(enabled, policy, collector):
    collector.policy = policy
    collector.enabled = enabled
    with _startup.dependency_imports():
        assert collector.policy == policy and collector.enabled == enabled
    assert not collector.history


def test_keep_an_intervening_change_by_the_host(collector):
    with _startup.dependency_imports():
        collector.policy = (3000, 15, 20)
    assert collector.policy == (3000, 15, 20)
    assert len(collector.history) == 1


def test_background_import_does_not_change_process_settings(collector):
    def inspect():
        with _startup.dependency_imports():
            return collector.policy

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(inspect).result() == (700, 10, 10)
    assert not collector.history


def test_alternative_interpreter_uses_its_own_collector(monkeypatch, collector):
    monkeypatch.setattr(
        _startup, "sys", SimpleNamespace(implementation=SimpleNamespace(name="other"))
    )
    with _startup.dependency_imports():
        assert collector.policy == (700, 10, 10)
    assert not collector.history
