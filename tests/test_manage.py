"""Offline tests. All Docker calls are mocked and all settings live under tmp_path."""

import subprocess
from unittest.mock import Mock

import pytest

from deploy import manage

API_ID = "sha256:" + "a" * 64
WEB_ID = "sha256:" + "b" * 64
ROLLBACK = ["rollback", "--tag", "old", "--api-id", API_ID, "--web-id", WEB_ID]
SETTINGS = "RENT_DB_PASSWORD=demo-password-123\nRENT_DB_ROOT_PASSWORD=demo-password-456\n"


@pytest.fixture
def docker(monkeypatch, tmp_path):
    monkeypatch.setattr(manage, "ROOT", tmp_path)
    monkeypatch.setattr(manage, "DEV_FILE", tmp_path / "compose.env")
    monkeypatch.setattr(manage, "STACK_FILE", tmp_path / "stack.env")
    for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_FILE", "RENT_DB_PASSWORD"):
        monkeypatch.setenv(key, "ignored")
    runner = Mock()
    monkeypatch.setattr(manage.subprocess, "run", runner)
    yield runner
    for call in runner.call_args_list:
        cmd = call.args[0]
        assert cmd[:3] == manage.docker_cli()
        assert call.kwargs["cwd"] == tmp_path
        assert all(
            key not in call.kwargs["env"]
            for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_FILE", "RENT_DB_PASSWORD")
        )
        if cmd[3] != "compose":
            assert call.kwargs["check"]
            assert call.kwargs["stderr"] == subprocess.DEVNULL
            assert call.kwargs["timeout"] > 0


def output(value=""):
    return subprocess.CompletedProcess([], 0, stdout=value.encode("ascii"))


@pytest.mark.parametrize("dev", [False, True])
@pytest.mark.parametrize("volume", ["mysql", "state", "labelled"])
def test_existing_volumes_block_initialization(docker, dev, volume, monkeypatch):
    name, path = manage.project(dev)
    monkeypatch.setattr(manage.secrets, "token_hex", Mock(side_effect=AssertionError))
    docker.side_effect = (
        [output(), output("custom-name\n")]
        if volume == "labelled"
        else [output(f"{name}_{volume}\r\n")]
    )
    with pytest.raises(SystemExit, match="Restore the original"):
        manage.main(["rebuild", "--dev"] if dev else ["init"])
    assert not path.exists()
    assert docker.call_args_list[0].args[0][3:] == ["volume", "ls", "--quiet"]
    if volume == "labelled":
        assert docker.call_args.args[0][-2:] == [
            "--filter",
            f"label=com.docker.compose.project={name}",
        ]


@pytest.mark.parametrize(
    "steps",
    [
        [FileNotFoundError()],
        [subprocess.TimeoutExpired("docker", 15)],
        [output(), subprocess.CalledProcessError(1, "docker")],
    ],
)
def test_volume_check_fails_closed(docker, steps):
    docker.side_effect = steps
    with pytest.raises(SystemExit, match="Cannot verify"):
        manage.main(["up"])
    assert not manage.STACK_FILE.exists()


@pytest.mark.parametrize("args", [["check"], ["status", "--dev"], ["stop"], ROLLBACK])
def test_non_initializing_actions_require_original_file(docker, args):
    with pytest.raises(SystemExit, match="Missing"):
        manage.main(args)
    docker.assert_not_called()
    assert not manage.STACK_FILE.exists() and not manage.DEV_FILE.exists()


@pytest.mark.parametrize(
    ("args", "dev", "port"),
    [
        (["init"], False, 8018),
        (["up"], False, 8018),
        (["db", "--dev"], True, 18028),
        (["rebuild", "--dev", "--tag", "check", "--port", "18029"], True, 18029),
    ],
)
def test_first_start_ignores_other_project_and_reuses_settings(docker, args, dev, port):
    name, path = manage.project(dev)
    assert (name, path.name) == (
        ("rentagent-check", "compose.env") if dev else ("rent-agent", "stack.env")
    )
    other, unused = manage.project(not dev)
    docker.side_effect = [output(f"{other}_mysql\n{other}_state\n"), output(), output()]
    assert manage.main(args) == 0
    saved = path.read_bytes()
    assert f"RENT_PORT={port}\n".encode() in saved and not unused.exists()
    if args[0] == "init":
        assert docker.call_count == 2
    else:
        cmd = docker.call_args.args[0]
        assert cmd[3:10] == ["compose", "--env-file", str(path), "-p", name, "-f", "compose.yaml"]
        assert ("deploy/compose.dev.yaml" in cmd) == dev
        assert ("--build" in cmd) == (args[0] == "rebuild")
        if args[0] == "db":
            assert cmd[-2:] == ["mysql", "redis"]
    docker.reset_mock(side_effect=True)
    assert manage.main(["init", "--dev"] if dev else ["init"]) == 0
    docker.assert_not_called()
    assert path.read_bytes() == saved


def test_concurrent_creation_preserves_original_file(docker):
    def inspect_volumes(cmd, **kwargs):
        if "--filter" in cmd:
            manage.STACK_FILE.write_text(SETTINGS, encoding="utf8")
        return output()

    docker.side_effect = inspect_volumes
    assert manage.main(["init"]) == 0
    assert manage.STACK_FILE.read_text("utf8") == SETTINGS


@pytest.mark.parametrize("action", ["status", "stop", "check", "up"])
def test_existing_file_skips_creation_checks(docker, action, monkeypatch):
    monkeypatch.setattr(manage.secrets, "token_hex", Mock(side_effect=AssertionError))
    manage.STACK_FILE.write_text(SETTINGS, encoding="utf8")
    docker.return_value = output()
    assert manage.main([action]) == 0
    docker.assert_called_once()
    assert docker.call_args.args[0][3] == "compose"
    assert docker.call_args.kwargs["env"]["RENT_TAG"] == "dev"
    assert manage.STACK_FILE.read_text("utf8") == SETTINGS


@pytest.mark.parametrize("bad", ["", SETTINGS + "RENT_PORT=invalid\n"])
def test_invalid_settings_never_replaced(docker, bad):
    manage.STACK_FILE.write_text(bad, encoding="utf8")
    with pytest.raises(SystemExit):
        manage.main(["rebuild"])
    assert manage.STACK_FILE.read_text("utf8") == bad
    docker.assert_not_called()


def test_rollback_checks_local_images_then_starts_only_app(docker):
    manage.DEV_FILE.write_text(SETTINGS, encoding="utf8")
    docker.side_effect = [output(API_ID), output(WEB_ID), output()]
    assert manage.main([*ROLLBACK, "--dev"]) == 0
    api, web, up = docker.call_args_list
    for call, name in [(api, "api"), (web, "web")]:
        assert call.args[0][3:] == [
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            f"rentagent-{name}:old",
        ]
    assert up.args[0] == [
        *manage.command(check=True),
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "210",
        "--no-build",
        "--pull",
        "never",
        "--no-deps",
        "api",
        "web",
    ]
    assert up.kwargs["env"]["RENT_TAG"] == "old"


@pytest.mark.parametrize("web", [output(API_ID), subprocess.CalledProcessError(1, "docker")])
def test_wrong_or_missing_image_refuses_rollback(docker, web):
    manage.STACK_FILE.write_text(SETTINGS, encoding="utf8")
    docker.side_effect = [output(API_ID), web]
    with pytest.raises(SystemExit):
        manage.main(ROLLBACK)
    assert docker.call_count == 2


@pytest.mark.parametrize(
    "args", [["rollback"], [*ROLLBACK[:-1], "short"], ["up", "--api-id", API_ID]]
)
def test_invalid_rollback_arguments(docker, args):
    with pytest.raises(SystemExit) as error:
        manage.main(args)
    assert error.value.code == 2
    docker.assert_not_called()
