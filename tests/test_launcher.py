"""The native starter must know which local process it may reuse before any API work."""

import json
import os
import shutil
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import run_local
from backend.revision import app_fingerprint

PROJECT = run_local.ROOT


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "隔离副本 01"
    (root / "web/dist").mkdir(parents=True)
    (root / "web/dist/index.html").write_text("<div></div>", encoding="utf8")
    (root / "runtime").mkdir()
    monkeypatch.setattr(run_local, "ROOT", root)
    return root


@pytest.mark.parametrize("args", [[], ["--stack"], ["--cloud"], ["--cloud", "--no-rerank"]])
def test_busy_port_cannot_start_or_bill_another_worker(checkout, monkeypatch, args):
    configure = Mock(side_effect=AssertionError("must not initialize"))
    monkeypatch.setattr(run_local, "configure", configure)
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        with pytest.raises(SystemExit, match="Port unavailable"):
            run_local.main(["--port", str(busy.getsockname()[1]), *args])
    configure.assert_not_called()


@pytest.mark.parametrize(
    "change", ["same", "cloud", "rerank", "other", "nginx", "revision", "redirect"]
)
def test_reuse_checks_worker_checkout_options_and_source(checkout, monkeypatch, change):
    args = SimpleNamespace(
        port=18049, stack=True, cloud=change == "cloud", no_rerank=change == "rerank"
    )
    run_local.worker_file(args.port).write_text(
        json.dumps({"id": "local-instance", "stack": True, "noRerank": False}), encoding="utf8"
    )
    opener = MagicMock()
    response = opener.return_value.getresponse.return_value.__enter__.return_value
    response.status = 302 if change == "redirect" else 200
    response.getheader.return_value = {"nginx": None, "other": "different"}.get(
        change, "local-instance"
    )
    response.read.return_value = json.dumps(
        {
            "service": "RentAgent",
            "mode": "demo",
            "parser": "local",
            "storage": "mysql",
            "routes": "sample",
            "vectors": "offline",
            "appSha256": "old" if change == "revision" else app_fingerprint(checkout),
        }
    ).encode()
    monkeypatch.setattr(run_local, "HTTPConnection", opener)
    assert run_local.can_reuse(args) == (change == "same")
    if change == "cloud":
        opener.assert_not_called()
    if change in {"nginx", "other", "redirect"}:
        response.read.assert_not_called()


def test_stop_during_setup_prevents_index_initialization(checkout, monkeypatch):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    def signal_during_setup(args):
        assert args.cloud and args.stack
        (checkout / "runtime" / f"stop-{port}.signal").write_text("stop", encoding="utf8")

    start = Mock(side_effect=AssertionError("must stop before startup"))
    monkeypatch.setattr(run_local, "configure", signal_during_setup)
    monkeypatch.setattr(run_local, "start", start)
    run_local.main(["--port", str(port), "--cloud", "--stack"])
    start.assert_not_called()
    assert not run_local.worker_file(port).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows batch scripts")
@pytest.mark.parametrize("name", ["start-docker.cmd", "stop-docker.cmd"])
def test_docker_entrypoints_accept_explicit_python_without_path(checkout, name):
    (checkout / "deploy").mkdir()
    for path in [name, "deploy/find-python.cmd", "deploy/manage.py"]:
        shutil.copyfile(PROJECT / path, checkout / path)
    env = {key: os.environ[key] for key in ["SYSTEMROOT", "WINDIR", "COMSPEC"]}
    env.update(RENT_PYTHON=sys.executable, PATH="", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [env["COMSPEC"], "/d", "/c", name, "--help"],
        cwd=checkout,
        env=env,
        timeout=15,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0 and b"usage:" in proc.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows batch scripts")
def test_setup_rejects_bad_explicit_interpreter_before_venv(checkout):
    (checkout / "deploy").mkdir()
    for path in ["setup.cmd", "deploy/find-python.cmd"]:
        shutil.copyfile(PROJECT / path, checkout / path)
    proc = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", "setup.cmd"],
        cwd=checkout,
        env={**os.environ, "RENT_PYTHON": str(checkout / "absent.exe")},
        timeout=15,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    assert proc.returncode != 0
    assert not (checkout / ".venv").exists()
    assert b"RENT_PYTHON" in proc.stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows batch scripts")
@pytest.mark.parametrize("name", ["start.cmd", "start-cloud.cmd", "start-docker.cmd"])
def test_batch_stop_precedes_setup_and_worker(checkout, name):
    shutil.copyfile(PROJECT / name, checkout / name)
    (checkout / "runtime/api-usage.STOP.json").write_text("{}", "utf8")
    result = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", name],
        cwd=checkout,
        stdin=subprocess.DEVNULL,
        timeout=10,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 86 and b"BUDGET_STOP" in result.stdout
    assert not (checkout / ".venv").exists()


def test_local_and_eval_launchers_do_not_continue_stopped_execution(checkout, monkeypatch):
    from backend import budget

    path = budget.ledger_path()
    budget.enroll()
    with pytest.raises(budget.BudgetExceeded):
        budget.reconcile(9 * budget.SCALE)
    monkeypatch.setattr(budget, "LIVE", path)
    for existing_marker in (True, False):
        if not existing_marker:
            # Emulate a lost sidecar in the isolated fixture. The row is still authoritative.
            budget.marker().unlink()
        with pytest.raises(SystemExit) as result, budget.cli_guard():
            pytest.fail("launcher continued after budget stop")
        assert result.value.code == budget.STOP_STATUS
        assert budget.marker().is_file()
    assert budget.snapshot()["calls"] == 0


def test_unmetered_fresh_demo_and_terminal_signal(checkout, monkeypatch):
    from backend import budget

    monkeypatch.setattr(budget, "LIVE", checkout / "runtime/api-usage.sqlite3")
    monkeypatch.delenv("RENT_BUDGET_ID", raising=False)
    with budget.cli_guard():
        assert not budget.LIVE.exists()
    with pytest.raises(SystemExit) as result, budget.cli_guard():
        raise budget.BudgetExceeded({"code": "BUDGET_STOP"})
    assert result.value.code == 86
    assert not budget.LIVE.exists()
